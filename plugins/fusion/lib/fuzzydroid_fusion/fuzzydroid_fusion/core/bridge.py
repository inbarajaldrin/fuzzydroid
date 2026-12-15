r"""Bridge client for communicating with the Fusion 360 add-in.

The fusion_bridge add-in runs a small JSON server inside Fusion 360, at a
fixed address that only this computer reaches:
  - macOS/Linux: Unix domain socket at ~/.config/fuzzydroid/fusion_bridge.sock.
  - Windows: the named pipe \\.\pipe\fuzzydroid-fusion-<user SID> of the
    account Fusion runs as, open to that account, SYSTEM and Administrators.
An agent on another computer runs this CLI on Fusion's computer, over ssh.

On startup the add-in writes a JSON discovery file at
config_dir/fusion_bridge.json describing the live endpoint:
    {"transport": "uds", "path": "...", "pid": 123}
    {"transport": "pipe", "pipe": "\\\\.\\pipe\\fuzzydroid-fusion-S-1-5-...", "pid": 123}
An older add-in serves TCP on 127.0.0.1 on Windows, an address any account
of the computer can take, and says so in its discovery file. This client
never connects to it: a command that finds it running reports
`bridge_serves_tcp` (legacy_tcp_error).

This client resolves the endpoint in priority order (env overrides, this
account's discovery file, default socket or pipe; on Windows then the fixed
pipe of the other account running Fusion here, which an administrator may
reach), and verifies every candidate before trusting it. With Fusion running
as several other accounts, that is the account signed in on the PC's screen;
with none of them signed in there, there is no telling whose bridge a command
is for, and it is refused (`bridge_ambiguous`). A pipe must be a bridge pipe
of this computer, owned by the account its name carries, with the bridge's
access list and at least medium integrity (core.winpipe). Nothing another
account wrote is
read: not its discovery file, whose endpoint could name a file, a pipe of
another computer or a remote host. Then only a reply to a ping carrying
"bridge": "fusion_bridge" counts, so a stale discovery file or a foreign
process at the address is skipped, not mistaken for the bridge. A pipe that
is not the bridge's is refused by name (`bridge_untrusted`).

Protocol: newline-delimited JSON, one request and one reply per connection;
skills/fusion/references/bridge-protocol.md documents it.
"""

import json
import os
import socket
import sys
from pathlib import Path
from typing import Any, Iterator, Optional

from fuzzydroid_fusion.core import winpipe

VERIFY_TIMEOUT = 2  # seconds; endpoint probes must fail fast
# The add-in protocol this client speaks; ping reports the add-in's. Version 2
# cancels a command its caller's timeout outran, reports startup state, and adds
# the model-baseline commands.
PROTOCOL = 2
# The add-in answers a timed-out request itself; the socket waits this much
# longer, so the add-in's answer (cancelled or not) arrives first.
REPLY_GRACE = 5.0
# Platforms where `fzd-fusion launch` starts Fusion (see lifecycle._PLATFORMS).
LAUNCH_PLATFORMS = ("darwin", "win32")


class Refused(Exception):
    """A candidate endpoint that must not be used, and why."""


class Ambiguous(Exception):
    """Fusion runs as several other accounts here, none of them the user
    signed in on the PC's screen: `accounts` lists their SIDs."""

    def __init__(self, accounts: list[str]):
        super().__init__(", ".join(accounts))
        self.accounts = list(accounts)

    def error(self) -> dict:
        named = ", ".join(_named(sid) for sid in self.accounts)
        return {
            "status": "error",
            "error": "bridge_ambiguous",
            "message": (f"This account's own bridge does not answer, and Fusion runs as several "
                        f"other accounts here ({named}), none of them the user signed in on this "
                        "PC's screen, so there is no telling whose bridge the command is for."),
            "accounts": self.accounts,
            "remedy": ("Run the command as the account whose Fusion it is for (connect as that "
                       "user), or ask the users to quit every Fusion but that one."),
        }


# ── Endpoint resolution ──────────────────────────────────────────────────────

def _config_dir() -> Path:
    from fuzzydroid_fusion import _common
    return _common.config_dir()


def _default_uds_path() -> Path:
    return _config_dir() / "fusion_bridge.sock"


def _discovery_file() -> Path:
    return _config_dir() / "fusion_bridge.json"


def _is_bridge_response(data: bytes) -> bool:
    """True if `data` is a fusion_bridge ping response (not a foreign service)."""
    try:
        obj = json.loads(data.decode("utf-8").strip())
    except Exception:
        return False
    return isinstance(obj, dict) and obj.get("bridge") == "fusion_bridge"


def _probe(endpoint: dict) -> bool:
    """Send a verification ping to a candidate endpoint. Fast, short timeout.
    Refused if its pipe is not the bridge's."""
    try:
        sock = _open_socket(endpoint, timeout=VERIFY_TIMEOUT)
    except winpipe.UntrustedServer as e:
        raise Refused(str(e)) from e
    except OSError:
        return False
    try:
        sock.sendall(b'{"cmd":"ping"}\n')
        buf = b""
        while b"\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        return _is_bridge_response(buf)
    except OSError:
        return False
    finally:
        try:
            sock.close()
        except OSError:
            pass


def _on_windows() -> bool:
    return os.name == "nt"


def _own_pipe() -> Optional[str]:
    """Windows: the bridge pipe of the account this process runs as."""
    try:
        return winpipe.pipe_name(winpipe.current_user_sid())
    except (OSError, ValueError):
        return None


def _fusion_users() -> list[str]:
    """Windows: the SIDs of the other accounts that run Fusion here. Reading
    another account's process takes an administrator; for anyone else this
    is empty."""
    from fuzzydroid_fusion.core import handoff, windows

    me = winpipe.current_user_sid()
    users: list[str] = []
    for pid in windows.running_pids():
        sid = handoff.process_sid(pid)
        if sid and sid != me and sid not in users:
            users.append(sid)
    return users


def _console_user() -> Optional[str]:
    """Windows: the SID of the user signed in on this PC's screen, or None."""
    from fuzzydroid_fusion.core import handoff

    return handoff.console_sid()


def _named(sid: str) -> str:
    """`sid`, with its account's name where Windows can say it."""
    from fuzzydroid_fusion.core import handoff

    try:
        name = handoff.account_name(sid)
    except Exception:
        name = None
    return f"{sid} ({name})" if name else sid


def _other_account(others: list[str]) -> list[str]:
    """Of the other accounts running Fusion, the one whose pipe to try: the
    only one, or of several, the user signed in on the PC's screen.
    Ambiguous when none of several is."""
    if len(others) <= 1:
        return others
    try:
        console = _console_user()
    except Exception:
        console = None
    if console not in others:
        raise Ambiguous(others)
    return [console]


def _advertised(path: Path) -> Optional[dict]:
    """What this account's discovery file says, or None."""
    try:
        info = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None


def _discovered(path: Path) -> Optional[dict]:
    """The endpoint this account's discovery file advertises, or None: a pipe
    or a Unix socket, never an older add-in's TCP endpoint."""
    info = _advertised(path)
    if info is None:
        return None
    if info.get("transport") == "pipe" and isinstance(info.get("pipe"), str):
        return info
    if info.get("transport") == "uds" and isinstance(info.get("path"), str):
        return info
    return None


def legacy_tcp_pid() -> Optional[int]:
    """The pid of the Fusion whose add-in, an older one, serves TCP, as this
    account's discovery file says; None if it says nothing of the kind."""
    try:
        info = _advertised(_discovery_file())
    except Exception:
        return None
    pid = info.get("pid") if info and info.get("transport") == "tcp" else None
    return pid if isinstance(pid, int) and not isinstance(pid, bool) else None


def legacy_tcp_error(pids: Optional[list[int]] = None) -> Optional[dict]:
    """The error for a running Fusion (one of `pids`, default every Fusion
    running) whose add-in, an older one, serves TCP (`bridge_serves_tcp`);
    None if none does."""
    pid = legacy_tcp_pid()
    if pid is None:
        return None
    if pids is None:
        from fuzzydroid_fusion.core import lifecycle

        pids = lifecycle.fusion_pids()
    if pid not in pids:
        return None
    return {
        "status": "error",
        "error": "bridge_serves_tcp",
        "message": (f"Fusion (pid {pid}) runs an older fusion_bridge add-in, which serves TCP on "
                    "127.0.0.1, an address any account of this computer can take, so this CLI "
                    "does not connect to it."),
        "pid": pid,
        "remedy": ("Ask the user to save their work and quit Fusion by hand (File > Exit); then "
                   "run the setup workflow, and run `fzd-fusion launch`."),
    }


def _env_pipe(value: str) -> str:
    r"""FUSION_BRIDGE_PIPE as a pipe path: a bare name is taken as \\.\pipe\<name>."""
    return value if value.startswith("\\\\") else "\\\\.\\pipe\\" + value


def _candidates() -> Iterator[dict]:
    """Endpoint candidates in priority order (unverified), each looked up only
    when the ones before it did not answer."""
    # 1. Explicit env overrides — trusted as stated, still verified below
    env_pipe = os.environ.get("FUSION_BRIDGE_PIPE")
    if env_pipe and _on_windows():
        yield {"transport": "pipe", "pipe": _env_pipe(env_pipe)}
    env_sock = os.environ.get("FUSION_BRIDGE_SOCKET")
    if env_sock:
        yield {"transport": "uds", "path": env_sock}

    # 2. JSON discovery file written by this account's add-in
    try:
        found = _discovered(_discovery_file())
    except Exception:
        found = None
    if found:
        yield found

    # 3. The fixed address: the default socket, or this account's pipe
    if not _on_windows():
        p = _default_uds_path()
        if p.exists():
            yield {"transport": "uds", "path": str(p)}
        return
    own = _own_pipe()
    if own:
        yield {"transport": "pipe", "pipe": own}

    # 4. Windows: the fixed pipe of the other account running Fusion here (for
    #    an administrator over ssh, say); of several, the console user's, else
    #    Ambiguous. Their discovery files are never read: another account
    #    writes them.
    try:
        others = _fusion_users()
    except Exception:
        others = []
    for sid in _other_account(others):
        yield {"transport": "pipe", "pipe": winpipe.pipe_name(sid)}


def _check(endpoint: dict) -> None:
    """Refused unless `endpoint` is one this client may open: a bridge pipe of
    this computer, or a Unix socket."""
    if endpoint.get("transport") == "pipe":
        try:
            winpipe.pipe_account(endpoint.get("pipe"))
        except winpipe.NotABridgePipe as e:
            raise Refused(str(e)) from None


def resolve() -> tuple[Optional[dict], list[str]]:
    """The first live, verified bridge endpoint (or None), and the reason for
    each address refused on the way. Ambiguous if none answered before
    several other accounts' bridges were left to choose from."""
    seen, refused = set(), []
    for ep in _candidates():
        key = (ep.get("transport"), ep.get("path"), ep.get("pipe"))
        if key in seen:
            continue
        seen.add(key)
        try:
            _check(ep)
            if _probe(ep):
                return ep, refused
        except Refused as e:
            refused.append(str(e))
    return None, refused


def resolve_endpoint(verify: bool = True) -> Optional[dict]:
    """Return the first live, verified bridge endpoint, or None.

    With verify=False, returns the top-priority candidate without probing
    (used only for composing error messages).
    """
    try:
        if not verify:
            return next(_candidates(), None)
        return resolve()[0]
    except Ambiguous:
        return None


def describe_endpoint(ep: Optional[dict]) -> str:
    if not ep:
        return "no live endpoint"
    if ep.get("transport") == "pipe":
        return f"pipe:{ep.get('pipe')}"
    return f"uds:{ep.get('path')}"


def checked() -> str:
    """Where endpoint resolution looks, for messages about finding none."""
    if _on_windows():
        return ("env overrides, the discovery file, and the named pipe of this account and of "
                "the account running Fusion here")
    return "env overrides, the discovery file, and the default socket"


def _open_socket(endpoint: dict, timeout: float):
    """A connection to `endpoint` with the socket calls the client uses (a
    socket, or a named pipe connection); OSError if it cannot be made in time,
    winpipe.UntrustedServer if the pipe is not the bridge's."""
    if endpoint["transport"] == "pipe":
        try:
            return winpipe.connect(endpoint["pipe"], timeout)
        except winpipe.NotABridgePipe as e:
            raise OSError(str(e)) from None
    unix = getattr(socket, "AF_UNIX", None)
    if unix is None:
        raise OSError("this Python has no Unix sockets (Windows serves a named pipe)")
    sock = socket.socket(unix, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    sock.connect(endpoint["path"])
    return sock


def _get_timeout() -> int:
    return int(os.environ.get("FUSION_BRIDGE_TIMEOUT", "300"))


# ── Low-level transport ──────────────────────────────────────────────────────

def send_command(cmd_dict: dict, timeout: Optional[float] = None) -> dict:
    """Send a JSON command to the Fusion bridge and return the parsed response.

    Opens a new connection per call (short-lived, matches bridge protocol).
    Resolves + verifies the endpoint on every call, so a bridge that came
    back (Fusion restarted) is found again without client restarts.

    The timeout travels with the command: the add-in cancels a command that
    Fusion's main thread has not started by then, so a command never runs
    after its caller gave up.

    Args:
        cmd_dict: Command payload — must contain a "cmd" key.
        timeout: Seconds to wait for the reply (default FUSION_BRIDGE_TIMEOUT).

    Returns:
        dict with at minimum a "status" key ("ok" or "error").
    """
    try:
        endpoint, refused = resolve()
    except Ambiguous as e:
        return e.error()
    if endpoint is None:
        return untrusted_error(refused) if refused else unreachable_error()

    if timeout is None:
        timeout = _get_timeout()
    try:
        sock = _open_socket(endpoint, timeout=timeout + REPLY_GRACE)
    except winpipe.UntrustedServer as e:
        return untrusted_error([str(e)])
    except OSError as e:
        return {"status": "error", "message": f"Connection error ({describe_endpoint(endpoint)}): {e}"}
    try:
        payload = json.dumps(dict(cmd_dict, timeout=timeout)) + "\n"
        sock.sendall(payload.encode("utf-8"))
        buf = b""
        while True:
            chunk = sock.recv(8192)
            if not chunk:
                break
            buf += chunk
            if b"\n" in buf:
                break
        return json.loads(buf.decode("utf-8").strip())
    except socket.timeout:
        return {
            "status": "error",
            "error": "bridge_timeout",
            "cancelled": None,  # the add-in never answered, so whether it ran is unknown
            "message": (
                f"Fusion bridge did not answer within {timeout + REPLY_GRACE:g}s. Cloud operations "
                "(search, open) can be slow — try increasing FUSION_BRIDGE_TIMEOUT. "
                "If `ping` answers but other commands hang, a Fusion dialog is "
                "blocking its main thread: "
                + ("run `fzd-fusion launch`, which reports it." if sys.platform in LAUNCH_PLATFORMS
                   else "ask the user what Fusion shows.")
            ),
        }
    except Exception as e:
        return {"status": "error", "message": f"Connection error ({describe_endpoint(endpoint)}): {e}"}
    finally:
        try:
            sock.close()
        except OSError:
            pass


def untrusted_error(refused: list[str]) -> dict:
    """The error for "no bridge answered, and an address was refused"."""
    return {
        "status": "error",
        "error": "bridge_untrusted",
        "message": "No bridge answered, and this CLI refused to use: " + "; ".join(refused) + ".",
        "remedy": ("Tell the user what `message` says: another program holds the bridge's "
                   "address, or an override names an address that is not a bridge's. Once that "
                   "program is closed (or the override is unset), run `fzd-fusion launch`."),
    }


def unreachable_error() -> dict:
    """The error for "no bridge answered", saying whether Fusion is running at all."""
    from fuzzydroid_fusion.core import lifecycle

    looked = f"checked {checked()}"
    # Where `launch` runs (macOS and Windows) it starts Fusion; elsewhere the user does.
    can_launch = sys.platform in LAUNCH_PLATFORMS
    load_addin = ("in Fusion, Shift+S -> Add-Ins -> fusion_bridge -> Run (tick Run on "
                  "Startup), or run the doctor workflow.")
    pids = lifecycle.fusion_pids()
    legacy = legacy_tcp_error(pids)
    if legacy:
        return legacy
    if not pids:
        return {
            "status": "error",
            "error": "fusion_not_running",
            "message": f"Fusion is not running ({looked}).",
            "remedy": ("Start it with `fzd-fusion launch`, which waits until the bridge is ready."
                       if can_launch else
                       "Ask the user to start Fusion, then ping again once it has finished "
                       "starting."),
        }
    return {
        "status": "error",
        "error": "bridge_not_loaded",
        "message": (f"Fusion is running (pid {', '.join(map(str, pids))}) but the fusion_bridge "
                    f"add-in is not answering ({looked})."),
        "pid": pids[0],
        "remedy": ("If Fusion is still starting, run `fzd-fusion launch`: it waits for the "
                   "bridge and reports what blocks it. Otherwise the add-in is not loaded: "
                   + load_addin if can_launch else
                   "If Fusion is still starting, ping again once it has finished. Otherwise "
                   "ask the user to load the add-in: " + load_addin),
    }


# ── High-level commands ──────────────────────────────────────────────────────

def ping() -> dict:
    """Check bridge connectivity."""
    return send_command({"cmd": "ping"})


def get_document(document: Optional[str] = None, document_id: Optional[str] = None) -> dict:
    """A document's `name`, `id`, state and body and occurrence counts: the
    one `document_id` (Fusion's creationId) or `document` (a unique name)
    names, else the active one."""
    return send_command({"cmd": "get_document", **_which(document, document_id)})


def _which(document: Optional[str], document_id: Optional[str]) -> dict:
    """The fields that name a document in a command, if any."""
    return {k: v for k, v in (("document", document), ("document_id", document_id)) if v}


def list_projects() -> dict:
    """List all projects in the data hub."""
    return send_command({"cmd": "list_projects"})


def list_bodies() -> dict:
    """List bodies in the active design's root component."""
    return send_command({"cmd": "list_bodies"})


def list_components() -> dict:
    """List component occurrences in the active design."""
    return send_command({"cmd": "list_components"})


def get_bounding_box() -> dict:
    """Get axis-aligned bounding box (min/max XYZ in cm)."""
    return send_command({"cmd": "get_bounding_box"})


def get_timeline() -> dict:
    """Get the design timeline (feature history)."""
    return send_command({"cmd": "get_timeline"})


def open_file(project: str, file: str, folders: Optional[list[str]] = None) -> dict:
    """Open a file from the Fusion data hub.

    Args:
        project: Project name (e.g., 'Default Project').
        file: File name (e.g., 'allen_key').
        folders: Optional subfolder path list.
    """
    cmd: dict[str, Any] = {"cmd": "open_file", "project": project, "file": file}
    if folders:
        cmd["folders"] = folders
    return send_command(cmd)


def search_files(term: str) -> dict:
    """Search files across all projects (cloud, slow 30-60s)."""
    return send_command({"cmd": "search_files", "term": term})


def cache_files() -> dict:
    """Build local file index by scanning all projects (takes 1-3 min)."""
    return send_command({"cmd": "cache_files"})


def search_cached(term: str) -> dict:
    """Search the local file cache (instant, requires cache_files first)."""
    return send_command({"cmd": "search_cached", "term": term})


def export(fmt: str, path: Optional[str] = None, document: Optional[str] = None,
           document_id: Optional[str] = None, overwrite: bool = False) -> dict:
    """Export a document's design (default: the active one's).

    Args:
        fmt: Export format — 'step', 'stl', or 'f3d'.
        path: Absolute output file path; Fusion resolves a relative one against
            its own working folder. Without one, the add-in writes
            <temp folder>/<document>.<fmt>.
        document, document_id: The document to export, as `get_document` takes them.
        overwrite: Replace an existing file; without it the add-in refuses
            (`export_exists`).
    """
    cmd: dict[str, Any] = {"cmd": f"export_{fmt}", "overwrite": overwrite,
                           **_which(document, document_id)}
    if path:
        cmd["path"] = path
    return send_command(cmd)


def save_document(
    document: Optional[str] = None,
    description: str = "",
    project: Optional[str] = None,
    folders: Optional[list[str]] = None,
    name: Optional[str] = None,
    document_id: Optional[str] = None,
) -> dict:
    """Save a document to the user's Fusion cloud.

    Args:
        document, document_id: The open document to save, as `get_document`
            takes them (default: the active one).
        description: Version description.
        project: Project to save it into, with `folders` inside it, as `name`
            (needed with `project`). A document never saved needs it; a saved
            one gets a new version where it is without it.
    """
    cmd: dict[str, Any] = {"cmd": "save_document", "description": description,
                           **_which(document, document_id)}
    if project:
        cmd.update(project=project, folders=list(folders or []), name=name or "")
    return send_command(cmd)


def api_call(
    api_path: str,
    args: Optional[list] = None,
    kwargs: Optional[dict] = None,
    store_as: Optional[str] = None,
    return_properties: Optional[list[str]] = None,
) -> dict:
    """Call any Fusion API method/property via dotted path.

    Args:
        api_path: Dotted path (e.g., 'rootComponent.bRepBodies.count').
        args: Positional arguments.
        kwargs: Keyword arguments.
        store_as: Name to store result for later $name references.
        return_properties: Properties to extract from the result.
    """
    cmd: dict[str, Any] = {"cmd": "api_call", "api_path": api_path}
    if args:
        cmd["args"] = args
    if kwargs:
        cmd["kwargs"] = kwargs
    if store_as:
        cmd["store_as"] = store_as
    if return_properties:
        cmd["return_properties"] = return_properties
    return send_command(cmd)


def api_docs(search_term: str, category: str = "class_name", max_results: int = 5) -> dict:
    """Search Fusion API docs via runtime introspection."""
    return send_command({
        "cmd": "api_docs",
        "search_term": search_term,
        "category": category,
        "max_results": max_results,
    })


def online_docs(class_name: str, member_name: Optional[str] = None) -> dict:
    """Fetch Autodesk online API documentation."""
    cmd: dict[str, Any] = {"cmd": "online_docs", "class_name": class_name}
    if member_name:
        cmd["member_name"] = member_name
    return send_command(cmd)


def record_baseline(reason: str, document_id: Optional[str] = None) -> dict:
    """Record a document's model fingerprint as its baseline: the one
    `document_id` names, else the active one.

    Call it after anything that keeps the model as it is, such as an export
    run through `exec_python`; `quit` closes a document without saving only
    when its model still matches its baseline.
    """
    cmd = {"cmd": "record_baselines", "reason": reason, "scope": "active"}
    if document_id:
        cmd["document_id"] = document_id
    return send_command(cmd)


def clear_context() -> dict:
    """Clear stored API object references."""
    return send_command({"cmd": "clear_context"})


def exec_python(
    code: str,
    session_id: Optional[str] = None,
    persistent: bool = False,
) -> dict:
    """Execute Python code inside Fusion 360's runtime.

    Args:
        code: Python source code to execute.
        session_id: Session ID for persistent variable scope.
        persistent: Whether to keep variables for future calls.
    """
    cmd: dict[str, Any] = {"cmd": "exec_python", "code": code}
    if session_id:
        cmd["session_id"] = session_id
        cmd["persistent"] = persistent
    return send_command(cmd)
