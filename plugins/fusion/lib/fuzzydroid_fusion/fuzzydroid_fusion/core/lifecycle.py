"""Start and stop Autodesk Fusion the way a person would, and prove it worked.

`launch` starts Fusion in the background (or adopts a running one) and waits
until it can take work. Its readiness signal is Fusion's own: the
fusion_bridge add-in hears Fusion's `startupCompleted` event, reports it in
`ping` and rewrites its discovery file, whose folder `launch` watches. Then
`launch` asks Fusion's main thread directly for its state. The app log is
supporting evidence only: it can tell `launch` sooner that Fusion waits for
the user to sign in, crashed, started without the add-in, or will show
"Recovered Documents", which `launch` closes with its Close button (that
keeps every file). Finally it
records a model fingerprint of each open document it has not seen before in
this Fusion session (see the add-in's `model_baseline`).

`quit` closes every document without saving and runs Fusion's own Exit
command, but only when that loses no model change: a document whose
fingerprint differs from its baseline, which was already modified when first
seen (unsaved work from before fzd-fusion), or which has no baseline and
Fusion marks modified, stops `quit` with `model_changed` unless the caller passes
`discard_unsaved`. A camera pan changes Fusion's modified flag but not the
fingerprint. Before Exit it waits for the "Autodesk Assistant" panel's web
content to finish loading, since exiting while it loads deadlocks Fusion's
process exit. If cloud uploads are queued, Fusion asks "Cannot close until
jobs in progress complete" and offers **Pause jobs** or **Cancel**; `quit`
presses Pause jobs, which keeps the jobs queued and resumes them on the next
launch. It then waits for the process to end, checks Fusion's log closed
normally, and waits for Autodesk's crash reporter to finish any dump of this
process before reporting its crash reports.

`quit` force-stops Fusion in one state only: every document closed, the log
holding the normal shutdown sequence through `AppLogMgr::get()->shutdown()`,
and the process still alive EXIT_AFTER_SHUTDOWN later, hung in its own exit.
Then it runs the platform's stop steps (macOS: SIGTERM, then SIGKILL if that
is ignored; Windows: TerminateProcess) and reports `force_stopped`. In every
other state it never stops the process.

The flow is the same on macOS and Windows: module `desktop` describes the
platform interface it drives, which `macos` and `windows` implement. Both
commands wait on events (process exit, file writes, new-window events,
bridge replies) under a deadline, and fail with a `LifecycleError` whose
`code` names what blocked them. Neither brings Fusion to the front, except
`launch` once when Fusion's log says "Recovered Documents" is coming and
the accessibility layer cannot see it (on macOS it can sit on another Space).
"""
from __future__ import annotations

import functools
import importlib
import json
import queue
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fuzzydroid_fusion.core import addins
from fuzzydroid_fusion.core import bridge
from fuzzydroid_fusion.core import fusion_state as fs
from fuzzydroid_fusion.core import names
from fuzzydroid_fusion.core.desktop import Event, PlatformError

# Accessibility identifiers (Windows: automation ids) of the Fusion dialogs
# `launch` and `quit` answer.
RECOVERY_KIND = "QTFileRecovery"
RECOVERY_CLOSE_ID = "QTApplication.QTFileRecovery.Content.Footer.CloseButton2"
UPLOAD_KIND = "uploadShutdownDialog"
UPLOAD_PAUSE_ID = "QTApplication.uploadShutdownDialog.standardActions.pauseJobsButton"
# "Active Sessions Exceeded": Fusion is signed in on more computers than the
# subscription allows, and asks which session to end. A Fusion that did not
# exit cleanly (a crash, a forced reboot) leaves its session listed.
# `launch` answers it only for a session that is provably this computer's
# own and stale (see `_answer_sessions`).
SESSIONS_KIND = "QTSessionBlockedStartup"
SESSIONS_TABLE_ID = "QTApplication.QTSessionBlockedStartup.SessionDialogBody.SystemTable"
SESSIONS_CONTINUE_ID = "QTApplication.QTSessionBlockedStartup.SessionDialogFooter.PrimaryButton"
# The option that ends the session of the computer selected in the table and
# continues here, as Fusion's English UI labels it; in another UI language
# the option is not found and `launch` answers nothing.
SESSIONS_SUSPEND_LABEL = "Suspend Fusion on the computer selected below"
SESSIONS_COLUMNS = ("system", "opened", "last_activity")
# How "Last activity" reads, in the formats Fusion may show it. A date that
# reads two ways (1/2 as January 2 or February 1) must pass under both.
SESSION_TIME_FORMATS = ("%m/%d/%Y %I:%M %p", "%d/%m/%Y %I:%M %p", "%m/%d/%Y %H:%M", "%d/%m/%Y %H:%M",
                        "%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p")
# Fusion's server and this computer's clock may disagree by this much.
CLOCK_SLACK = 120.0
# Fusion360.exe started while one runs (on Windows, e.g. by the Startup folder
# racing `launch`) asks "Fusion is already open" in a Win32 task dialog and
# starts nothing until answered; Cancel ends that process, Launch starts a second
# Fusion. The prompt is recognised by its English title, so in another UI
# language it is left for the user.
DUPLICATE_TITLE = "Fusion is already open"
DUPLICATE_KIND = "Win32:" + DUPLICATE_TITLE
DUPLICATE_DECLINE_ID = "2"  # IDCANCEL: the Cancel button's control id
# How long a declined duplicate start may take to exit.
DUPLICATE_EXIT_WAIT = 30.0
# Floating panels (Browser, Comments, Text Commands) can be listed as dialogs
# too (on macOS they are AXDialog windows); they never block anything.
PANEL_KIND_PREFIX = "QTToolFrame"
# After startup completes Fusion opens its default document (on Windows, its
# Home tab with no document) within seconds; past this, `launch` stops
# waiting for it and reports its absence.
DEFAULT_DOCUMENT_WAIT = 60.0
# Fingerprinting and closing documents scale with their size, so they get
# longer than a state probe.
BASELINE_TIMEOUT = 120.0
CLOSE_TIMEOUT = 120.0
# Once Fusion is gone, how long `quit` waits for the crash reporter to finish
# a dump of it that has started.
CRASH_REPORT_WAIT = 60.0
# Before Exit, how long `quit` waits for the Autodesk Assistant panel's web
# content to finish loading (it takes a few seconds after startup).
ASSISTANT_WAIT = 60.0
# A clean shutdown ends the process within seconds of the log closing; one
# still alive this long after is hung in its own exit.
EXIT_AFTER_SHUTDOWN = 30.0
# How long a force-stop waits for the process to end after a step that may be
# ignored (SIGTERM), and after the last step.
TERM_WAIT = 15.0
KILL_WAIT = 10.0
# Upload log lines that say why a job is not uploading.
UPLOAD_REASON_KINDS = ("upload_not_reserved", "upload_failed", "upload_on_delay")
# Bridge errors after which the Exit command may still have run: its reply is
# lost when Fusion exits at once, so the process events decide.
EXIT_REPLY_LOST = ("bridge_timeout", "bridge_error", "fusion_not_running", "bridge_not_loaded")
# What each model_baseline verdict means for an agent reading `model_changed`.
VERDICT_NOTES = {
    "changed": "The model differs from its baseline in the sections listed under `changed`.",
    "unsaved_when_first_seen": "Fusion already marked it modified when fzd-fusion first saw it, so "
                               "it holds unsaved work from before (likely the user's own). It counts "
                               "as changed until it is saved as .f3d through fzd-fusion or to the "
                               "cloud; an STL, STEP or URDF export does not save it.",
    "no_baseline": "fzd-fusion never recorded this document and Fusion marks it modified, so it "
                   "is treated as changed.",
    "not_a_design": "This document has no design to fingerprint and Fusion marks it modified, so "
                    "it is treated as changed.",
    "unreadable": "Its fingerprint could not be read (see `error`) and Fusion marks it modified, "
                  "so it is treated as changed.",
}


class LifecycleError(Exception):
    """A typed failure: `code` tells the calling agent what is blocking Fusion."""

    def __init__(self, code: str, message: str, remedy: str = "", **details: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.remedy = remedy
        self.details = details

    def to_dict(self) -> dict:
        out = {"status": "error", "error": self.code, "message": self.message}
        if self.remedy:
            out["remedy"] = self.remedy
        out.update(self.details)
        return out


def _typed_errors(fn):
    """Turn an unreadable Fusion state file into a typed `state_file_unreadable`,
    and a platform failure into the LifecycleError it names."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except fs.StateFileError as e:
            raise LifecycleError(
                "state_file_unreadable", f"A Fusion state file could not be read: {e.reason}.",
                "Fusion may have been writing it; run the command again. If it fails the same "
                "way, tell the user which file.", path=str(e.path))
        except PlatformError as e:
            raise LifecycleError(e.code, e.message, e.remedy)
    return wrapper


# ── Process discovery without PyObjC or comtypes (used by every bridge error) ──

_FUSION_EXE_RE = re.compile(r"/Autodesk Fusion\.app/Contents/MacOS/Autodesk Fusion(\s|$)")


def parse_ps(output: str) -> list[int]:
    """Pids of the Fusion app in `ps -axo pid=,args=` output."""
    pids = []
    for line in output.splitlines():
        line = line.strip()
        pid, _, args = line.partition(" ")
        if pid.isdigit() and _FUSION_EXE_RE.search(args):
            pids.append(int(pid))
    return sorted(pids)


def fusion_pids() -> list[int]:
    """Pids of running Fusion processes (macOS: the app; Windows: Fusion360.exe)."""
    if sys.platform == "darwin":
        out = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout
        return parse_ps(out)
    if sys.platform == "win32":
        from fuzzydroid_fusion.core import windows
        return windows.running_pids()
    return []


# The platform module of each supported OS, and the packages its launch and
# quit need beyond the standard library.
_PLATFORMS = {
    "darwin": ("macos", ("AppKit", "ApplicationServices", "Quartz")),
    "win32": ("windows", ("comtypes",)),
}


def _platform():
    """This OS's implementation of the `desktop` interface, its dependencies checked."""
    if sys.platform not in _PLATFORMS:
        raise LifecycleError(
            "unsupported_platform",
            f"`launch` and `quit` support macOS and Windows (this is {sys.platform}).",
            "Start and quit Fusion by hand on this platform.")
    name, deps = _PLATFORMS[sys.platform]
    for dep in deps:
        try:
            importlib.import_module(dep)
        except ImportError as e:
            raise LifecycleError(
                "runtime_outdated",
                f"The plugin venv lacks a dependency of launch/quit ({e.name}).",
                "Re-run the setup workflow: the plugin's dependencies changed since it was installed.")
    return importlib.import_module(f"fuzzydroid_fusion.core.{name}")


def _require_protocol(P, pong: dict, pid: int) -> None:
    """Refuse a bridge add-in that lacks what `quit` needs: cancelling late
    jobs, and model baselines."""
    have = pong.get("protocol", 1)
    if have < bridge.PROTOCOL:
        raise LifecycleError(
            "bridge_outdated",
            f"Fusion (pid {pid}) runs an older fusion_bridge add-in (protocol {have}) than this "
            f"CLI needs (protocol {bridge.PROTOCOL}). Fusion loads the add-in when it starts.",
            f"Ask the user to save what they need and quit Fusion by hand ({P.QUIT_BY_HAND}); "
            "then run launch, which loads the current add-in.", pid=pid)


def _require_installed_copy(pong: dict, pid: int) -> None:
    """Refuse a bridge served by any copy of the add-in but the installed one,
    or by code other than the installed files' (`bridge_restart_required`):
    commands would run that code."""
    m = addins.serving_mismatch(pong, addins.installed_folder())
    if m:
        details = {k: v for k, v in m.items() if k not in ("error", "message", "remedy")}
        raise LifecycleError(m["error"], m["message"], m["remedy"], pid=pid, **details)


# ── Code run inside Fusion through the bridge ───────────────────────────────

_STATE_CODE = """
import json, os
import adsk.core
app = adsk.core.Application.get()
ui = app.userInterface
def get(fn):
    # While Fusion starts, some properties raise until its session exists.
    try:
        return fn()
    except Exception:
        return None
prod = get(lambda: app.activeProduct)
docs = [{"name": d.name, "id": d.creationId, "modified": d.isModified, "saved": d.isSaved,
         "active": d.isActive} for d in app.documents]
print(json.dumps({
    "pid": os.getpid(),
    "startup_complete": app.isStartupComplete,
    "has_active_jobs": app.hasActiveJobs,
    "offline": app.isOffLine,
    "documents": docs,
    "active_product": prod.productType if prod else None,
    "viewport": get(lambda: app.activeViewport is not None),
    "workspace": get(lambda: ui.activeWorkspace.id if ui.activeWorkspace else None),
}))
"""

_EXIT_CODE = """
import json
import adsk.core
cmd = adsk.core.Application.get().userInterface.commandDefinitions.itemById("ExitApplicationCommand")
print(json.dumps({"found": cmd is not None, "executed": bool(cmd and cmd.execute())}))
"""

_JOBS_CODE = """
import json
import adsk.core
print(json.dumps({"has_active_jobs": adsk.core.Application.get().hasActiveJobs}))
"""


def _bridge_call(cmd: dict, timeout: float) -> dict:
    """Send one bridge command; a failure becomes a LifecycleError with the bridge's code."""
    r = bridge.send_command(cmd, timeout=timeout)
    if r.get("status") != "ok":
        details = {"cancelled": r["cancelled"]} if "cancelled" in r else {}
        raise LifecycleError(r.get("error", "bridge_error"), r.get("message", "bridge error"),
                             r.get("remedy", ""), **details)
    return r


def _run_in_fusion(code: str, timeout: float) -> dict:
    """Run a snippet on Fusion's main thread; return the JSON it prints."""
    r = _bridge_call({"cmd": "exec_python", "code": code}, timeout)
    out = (r.get("output") or "").strip()
    if out.startswith("ERROR:"):
        raise LifecycleError("bridge_exec_failed", f"Fusion raised: {out[:600]}")
    try:
        return json.loads(out.splitlines()[-1])
    except (IndexError, ValueError):
        raise LifecycleError("bridge_exec_failed", f"unexpected bridge output: {out[:600]!r}")


# ── Shared session: one event queue fed by the platform's watchers and bridge threads


class _Session:
    def __init__(self, P, pid: int, deadline: float, started_at: Optional[float] = None):
        self.P = P
        self.pid = pid
        self.deadline = deadline
        self.started_at = started_at  # when this Fusion process started (epoch), if known
        self.events: "queue.Queue[Event]" = queue.Queue()
        self.watcher = P.Watcher(self.events)
        self.alive = self.watcher.watch_exit(pid)
        self.ui_events = P.ui_access(pid) and P.watch_new_windows(pid, self.events)
        self.log: Optional[fs.LogFollower] = None
        self.log_before_sign_in = False  # `log` is the sign-in phase's, not the user's
        self.log_events: list[fs.LogEvent] = []
        self.probe_inflight = False

    def follow_log(self, path: Path, from_start: bool, before_sign_in: bool = False) -> None:
        self.log = fs.LogFollower(path, from_start=from_start)
        self.log_before_sign_in = before_sign_in
        self.watch(path, "log")

    def watch(self, path: Path, tag: str) -> None:
        try:
            self.watcher.watch_path(path, tag)
        except FileNotFoundError:
            raise fs.StateFileError(path, "it was deleted before it could be watched")
        except OSError as e:
            raise fs.StateFileError(path, f"it could not be watched ({e.strerror or e})")

    def new_log_events(self) -> list[fs.LogEvent]:
        if self.log is None:
            return []
        evs = self.log.read_new_events()
        self.log_events.extend(evs)
        return evs

    def next_event(self, until: Optional[float] = None):
        """The next event, or None once `until` (default: the session deadline) passes."""
        remaining = min(self.deadline, until or self.deadline) - time.monotonic()
        if remaining <= 0:
            return None
        try:
            return self.events.get(timeout=remaining)
        except queue.Empty:
            return None

    def probe(self, code: str, timeout: float) -> None:
        """Run a snippet on Fusion's main thread in the background; the reply is an Event."""
        self.probe_inflight = True
        sent = time.monotonic()

        def run():
            try:
                payload: Any = _run_in_fusion(code, timeout)
            except LifecycleError as e:
                payload = e
            self.events.put(Event("probe", tag=f"{time.monotonic() - sent:.1f}", payload=payload))

        threading.Thread(target=run, name="fzd-probe", daemon=True).start()

    def ui(self) -> bool:
        """Whether this process may read and press Fusion's dialogs."""
        return self.P.ui_access(self.pid)

    def blocking_dialogs(self) -> list:
        return [d for d in self.P.dialogs(self.pid) if not d.kind.startswith(PANEL_KIND_PREFIX)]

    def dialog_dicts(self) -> list[dict]:
        """The blocking dialogs for an error report, or [] without access to them."""
        return [d.to_dict() for d in self.blocking_dialogs()] if self.ui() else []

    def last_log_lines(self, n: int = 5) -> list[str]:
        return [e.line[:300] for e in self.log_events[-n:]]


def _recovery_summary(user_dir: Optional[Path], dialog) -> dict:
    """What the "Recovered Documents" window offered; `dialog` None when it is still to come."""
    on_disk = fs.read_recovery_list(fs.recovery_list_path(user_dir)) if user_dir else []
    kept = [d for d in on_disk if d.backup_exists]
    summary = {
        "dialog": "Recovered Documents",
        "answered": "Close" if dialog is not None else None,
        "files_kept": True,
        "reopen_via": "File > Recover Documents",
        "rows_shown": len(dialog.cells) // 3 if dialog is not None else 0,
        "entries_listed": len(kept),
        "newest": [f"{d.name} ({d.saved_time})" for d in kept[:10]],
    }
    if dialog is None:
        summary["note"] = ("Fusion started at its Home tab, and shows this window when the first "
                           "document opens; until it is closed, Fusion's main thread waits. "
                           "`launch` (run again) or `quit` closes it with Close.")
    return summary


def _answer_recovery(s: _Session, user_dir: Optional[Path], dialog) -> dict:
    summary = _recovery_summary(user_dir, dialog)
    if not s.P.press(s.pid, RECOVERY_CLOSE_ID):
        raise LifecycleError(
            "dialog_answer_failed",
            "Fusion shows 'Recovered Documents' but its Close button could not be pressed.",
            "Ask the user to click Close in that window (it keeps every file), then run launch again.",
            recovered_documents=summary)
    return summary


def _duplicate_prompt(P, pid: int):
    """The "Fusion is already open" prompt, if it is all this Fusion process shows."""
    if not P.ui_access(pid) or P.window_titles(pid) != [DUPLICATE_TITLE]:
        return None
    shown = P.dialogs(pid)
    if len(shown) == 1 and shown[0].kind == DUPLICATE_KIND and DUPLICATE_DECLINE_ID in shown[0].buttons:
        return shown[0]
    return None


def _one_fusion(P, pids: list[int]) -> tuple[int, Optional[dict]]:
    """The one Fusion to work with among several processes, declining a duplicate start.

    A second Fusion360.exe whose only window is "Fusion is already open" is a
    start racing this one: it is answered Cancel and waited for until it
    exits, and returned as (pid, parent). One that exits by itself first is
    returned as None. Any other second Fusion is the user's to sort out.
    """
    prompts = {pid: _duplicate_prompt(P, pid) for pid in pids}
    keep = [pid for pid, prompt in prompts.items() if prompt is None]
    duplicates = [pid for pid, prompt in prompts.items() if prompt is not None]
    if len(keep) != 1 or len(duplicates) != 1:
        raise LifecycleError(
            "multiple_fusion_processes",
            f"Fusion runs as {len(pids)} processes on this computer (pid "
            f"{', '.join(map(str, pids))}), and they are not one Fusion and one start "
            f"waiting at '{DUPLICATE_TITLE}' (a prompt recognised by that English title only).",
            "Tell the user which processes run and what their windows show; they choose which "
            "Fusion to keep. Never kill either.",
            pids=pids, windows={str(p): P.window_titles(p) for p in pids})
    dup = duplicates[0]
    exits: "queue.Queue[Event]" = queue.Queue()
    parent = P.parent_pid(dup)
    if not P.Watcher(exits).watch_exit(dup):
        return keep[0], None  # it exited by itself
    if not P.press(dup, DUPLICATE_DECLINE_ID):
        raise LifecycleError(
            "dialog_answer_failed",
            f"A second Fusion start (pid {dup}) asks '{DUPLICATE_TITLE}', and its Cancel button "
            "could not be pressed.",
            "Ask the user to answer Cancel there (it keeps the running Fusion); then run launch "
            "again.", pids=pids)
    try:
        exits.get(timeout=DUPLICATE_EXIT_WAIT)
    except queue.Empty:
        raise LifecycleError(
            "duplicate_start_hung",
            f"A second Fusion start (pid {dup}) was answered Cancel but did not exit within "
            f"{DUPLICATE_EXIT_WAIT:.0f}s.",
            "Tell the user; it was not killed.", pids=pids,
            windows={str(dup): P.window_titles(dup)})
    return keep[0], {"pid": dup, "parent": parent}


def _listed_sessions(dialog) -> list[dict]:
    """The sessions "Active Sessions Exceeded" lists: system, opened, last_activity."""
    return [dict(zip(SESSIONS_COLUMNS, row)) for row in dialog.rows(len(SESSIONS_COLUMNS))]


def same_computer(listed: str, names: set[str]) -> bool:
    """Whether a system name Fusion lists is exactly one of this computer's names.

    Compared whole and without case. The platform's `computer_names` already
    holds each form Fusion may list (see `desktop.computer_names_from`), so no
    domain or other part of the listed name is cut away here.
    """
    key = listed.strip().casefold()
    return bool(key) and key in {n.strip().casefold() for n in names if n.strip()}


def session_minutes(text: str, now: Optional[float] = None) -> list[float]:
    """Each minute (its start, as epoch seconds in local time) that a "Last
    activity" value can mean, among SESSION_TIME_FORMATS. A reading in the
    future is impossible and left out."""
    now = time.time() if now is None else now
    out = set()
    for fmt in SESSION_TIME_FORMATS:
        try:
            out.add(datetime.strptime(text.strip(), fmt).timestamp())
        except ValueError:
            continue
    return sorted(m for m in out if m <= now + CLOCK_SLACK)


def stale_session_doubt(session: dict, started_at: Optional[float],
                        last_log_end: Optional[float]) -> Optional[str]:
    """Why a session listed under this computer's name may not be a stale one of
    this computer, or None when every reading of its last activity says it is.

    A stale session of this computer is one a Fusion here left behind: its
    last activity is before this Fusion started, and no later than the last
    write to the log of the Fusion that left it (CLOCK_SLACK allowed).
    """
    shown = session.get("last_activity", "")
    minutes = session_minutes(shown)
    if not minutes:
        return f"its last activity ({shown!r}) could not be read as a date and time"
    if started_at is None:
        return "this Fusion's start time is unknown"
    if last_log_end is None:
        return "no earlier Fusion on this computer left a log to match it against"
    if len(minutes) > 1 and any(m + 60 > started_at or m > last_log_end + CLOCK_SLACK for m in minutes):
        return f"its last activity ({shown!r}) reads as more than one date"
    for m in minutes:
        if m + 60 > started_at:
            return "it was active after this Fusion started"
        if m > last_log_end + CLOCK_SLACK:
            return ("it was active after the last Fusion on this computer stopped writing its log, "
                    "so a Fusion elsewhere under the same computer name may be using it")
    return None


def _refuse_sessions(s: _Session, sessions: list, names: set, why: str, ask: str,
                     others_here: list) -> LifecycleError:
    return LifecycleError(
        "active_sessions_exceeded",
        "Fusion says this account has more active sessions than its subscription allows ("
        + "; ".join(f"{x['system']}, last active {x.get('last_activity', '?')}" for x in sessions)
        + f"), and {why}. Fusion waits for an answer before it starts.",
        ask + " They answer it in Fusion's window; then run launch again.",
        pid=s.pid, sessions=sessions, this_computer=sorted(names), other_fusion_pids=others_here)


def _answer_sessions(s: _Session, dialog, answered: list, declined: list) -> Optional[dict]:
    """Answer "Active Sessions Exceeded" only when the session to end is
    provably a stale one of this computer.

    That needs all of: exactly one listed session carries one of this
    computer's names; no other Fusion process runs here, for any user (a
    duplicate start asking "Fusion is already open" is declined first); and
    its last activity predates both this Fusion's start and the end of the
    last log a Fusion here wrote (`stale_session_doubt`). Suspending it then
    ends nothing that runs. Anything else may cut off a session in use, so
    it is the user's call. The dialog is answered once; if it stays, `launch`
    times out and reports it.
    """
    if answered:
        return None  # Qt runs a pressed button a moment later, so the window can still show
    sessions = _listed_sessions(dialog)
    names = s.P.computer_names()
    ours = [x for x in sessions if same_computer(x["system"], names)]
    pids = s.P.running_pids()
    if len(pids) > 1 and ours and _duplicate_prompt(s.P, s.pid) is None:
        keep, dup = _one_fusion(s.P, pids)
        if keep == s.pid and dup is not None:
            declined.append(dup)
        pids = s.P.running_pids()
    others_here = sorted((set(pids) | set(fusion_pids())) - {s.pid})
    ask = ("Ask the user which session to end: answering would cut off a session that may be "
           "in use.")
    if not ours:
        raise _refuse_sessions(s, sessions, names, "none of them is this computer",
                               "Ask the user whether to suspend Fusion on "
                               + ", ".join(x["system"] for x in sessions)
                               + ": answering would cut off a session that may be in use.", others_here)
    if len(ours) > 1:
        raise _refuse_sessions(s, sessions, names,
                               f"{len(ours)} of them carry this computer's name, so which one is "
                               "stale cannot be told", ask, others_here)
    if others_here:
        raise _refuse_sessions(s, sessions, names,
                               "this computer's session may be live: another Fusion process runs "
                               f"here (pid {', '.join(map(str, others_here))})",
                               "Tell the user that Fusion runs twice on this computer and which "
                               "session it asks about; they choose which to keep.", others_here)
    stale = ours[0]
    last_log_end = fs.last_log_write_before(s.started_at) if s.started_at is not None else None
    doubt = stale_session_doubt(stale, s.started_at, last_log_end)
    if doubt:
        raise _refuse_sessions(s, sessions, names,
                               f"the session listed under this computer's name ({stale['system']}) "
                               f"may be in use: {doubt}", ask, others_here)
    option = next((i for i, label in dialog.options.items()
                   if label.startswith(SESSIONS_SUSPEND_LABEL)), None)
    steps = [("the suspend option could not be chosen",
              lambda: option is not None and s.P.press(s.pid, option) and s.P.is_selected(s.pid, option)),
             (f"the row of {stale['system']} could not be selected",
              lambda: s.P.select_row(s.pid, SESSIONS_TABLE_ID, stale["system"])),
             ("the suspend option was no longer chosen once the row was selected",
              lambda: s.P.is_selected(s.pid, option)),
             ("Continue could not be pressed", lambda: s.P.press(s.pid, SESSIONS_CONTINUE_ID))]
    for failure, step in steps:
        if not step():
            raise LifecycleError(
                "dialog_answer_failed",
                f"Fusion asks which session to end, and its stale session on this computer "
                f"({stale['system']}) can be ended, but {failure}."
                + ("" if failure.startswith("Continue") else " Continue was not pressed."),
                "Ask the user to choose 'Suspend Fusion on the computer selected below' with "
                f"{stale['system']} selected, press Continue, then run launch again.",
                pid=s.pid, sessions=sessions, dialogs=[dialog.to_dict()])
    answered.append(stale)
    return stale


def _needs_ui(P, pid: Optional[int],
              why: str = "Fusion is showing a dialog this command must answer") -> LifecycleError:
    """The platform's typed error for a step that needs Fusion's dialogs without access to them."""
    code, reason, remedy = P.ui_access_error(pid)
    return LifecycleError(code, f"{why}, but {reason}.", remedy)


# ── launch ──────────────────────────────────────────────────────────────────


@_typed_errors
def launch(timeout: float = 300.0, probe_timeout: float = 45.0) -> dict:
    """Start Fusion (or adopt the running one) and wait until it can take work."""
    P = _platform()

    t0 = time.monotonic()
    focus = P.focus_mark()
    app = P.resolve_app()
    if app is None:
        raise LifecycleError(
            "not_installed", P.not_installed_message(),
            "Install Fusion from autodesk.com and open it once by hand, then run launch again.")

    pids = P.running_pids()
    declined = []
    if len(pids) > 1:
        keep, dup = _one_fusion(P, pids)
        pids, declined = [keep], [dup] if dup is not None else []
    launched = not pids
    if launched:
        if P.LAUNCH_NEEDS_DESKTOP and not P.ui_access(None):
            raise _needs_ui(P, None, "`launch` must start Fusion on the user's desktop")
        started_at = time.time() - 1
        try:
            pid = P.open_in_background(app, timeout=min(60.0, timeout))
        except (OSError, TimeoutError) as e:
            raise LifecycleError("launch_failed", f"Fusion could not be started from {app.path}: {e}")
    else:
        pid = pids[0]
        started_at = (P.launch_date(pid) or time.time()) - 1

    s = _Session(P, pid, deadline=t0 + timeout, started_at=started_at)
    if not s.alive:
        raise LifecycleError("fusion_exited", f"Fusion (pid {pid}) exited right after starting.",
                             "Open Fusion by hand once to see what it shows.")
    for d in fs.log_dirs():
        s.watch(d, "logs_dir")
    if fs.pre_sign_in_log_dir().is_dir():
        s.watch(fs.pre_sign_in_log_dir(), "logs_dir")
    config_dir = bridge._config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    s.watch(config_dir, "config")  # the add-in's discovery file: endpoint and startup state

    st: dict[str, Any] = {
        "bridge": False,            # the bridge of this pid answers ping
        "startup_complete": False,  # Fusion finished starting (bridge's report, or the log)
        "addins_end": False,
        "idle_copies": [],          # log lines of add-in copies that stayed idle, and why
        "recovery_pending": False, "recovery": None,
        "sessions": [],             # stale sessions of this computer that launch suspended
        "declined": declined,       # duplicate Fusion starts launch answered Cancel
        "signing_in": False, "signed_in": False, "sign_in_shown": False,
        # A fresh start is ready once Fusion has opened its default document
        # (on Windows, its Home tab with no document).
        "document": not launched, "document_deadline": None,
        "probe_due": True,          # something happened since the last main-thread probe
        "ready": None, "activated": False, "notes": [],
    }

    def find_log() -> None:
        """Follow this start's log: the sign-in phase's until Fusion knows the
        user, then the one it opens in the user's folder."""
        if s.log is None or s.log_before_sign_in:
            log = fs.newest_log(born_after=started_at)
            if log is not None:
                s.follow_log(log, from_start=True)
                return
        if s.log is None:
            early = fs.newest_pre_sign_in_log(born_after=started_at)
            if early is not None:
                s.follow_log(early, from_start=True, before_sign_in=True)

    def mark_startup_complete() -> None:
        if not st["startup_complete"]:
            st["startup_complete"] = True
            st["document_deadline"] = time.monotonic() + DEFAULT_DOCUMENT_WAIT

    def check_bridge() -> None:
        if st["bridge"] and st["startup_complete"]:
            return
        r = bridge.ping()
        if r.get("error") in ("bridge_untrusted", "bridge_serves_tcp", "bridge_ambiguous"):
            # Another program holds the bridge's address, Fusion runs an older add-in
            # this CLI does not reach, or several other accounts run Fusion: no wait
            # makes the bridge answer.
            raise LifecycleError(r["error"], r["message"], r["remedy"], pid=pid)
        if r.get("status") != "ok" or r.get("pid") != pid:
            return
        _require_installed_copy(r, pid)
        st["bridge"] = True
        if r.get("startup_complete"):
            mark_startup_complete()

    def on_log_events(evs: list[fs.LogEvent]) -> None:
        for ev in evs:
            if ev.kind == "sign_in_started":
                st["signing_in"] = True
            elif ev.kind == "signed_in":
                st["signed_in"] = True
            elif ev.kind == "sign_in_shown":
                st["sign_in_shown"] = ev.line
            elif ev.kind == "addins_end":
                st["addins_end"] = True
            elif ev.kind == "bridge_addin_idle":
                st["idle_copies"].append(ev.line)
            elif ev.kind == "recovery_dialog_pending" and launched:
                # Only a fresh start's log predicts the window; a running
                # Fusion may have shown and closed it long ago.
                st["recovery_pending"] = True
            elif ev.kind == "startup_complete":
                mark_startup_complete()
                if not st["bridge"]:
                    # Add-ins start before startup completes, and the bridge
                    # listens from its start; the ping just made found none.
                    if addins.installed_folder() is None:
                        raise LifecycleError(
                            "setup_required",
                            f"Fusion (pid {pid}) finished starting, and no copy of fusion_bridge "
                            "serves: no fusion state file names an existing installed add-in, so no "
                            "copy can tell it is the installed one.",
                            "Run the setup workflow, then ask the user to quit Fusion (or Run "
                            "fusion_bridge in Shift+S -> Add-Ins) and run launch again.",
                            pid=pid, idle_copies=st["idle_copies"])
                    raise LifecycleError(
                        "addin_not_loaded",
                        f"Fusion (pid {pid}) finished starting, and the fusion_bridge add-in "
                        f"does not answer.",
                        "Load it once by hand: in Fusion, Shift+S -> Add-Ins -> fusion_bridge -> "
                        "Run, and tick Run on Startup. If it is missing from the list, run the "
                        "setup workflow.", pid=pid, idle_copies=st["idle_copies"],
                        last_log_lines=s.last_log_lines())
            elif (ev.kind == "default_document_ready"
                  or ev.kind == "home_tab_opened" and P.HOME_TAB_IS_READY) and st["startup_complete"]:
                st["document"] = True
            elif ev.kind == "crashed":
                raise LifecycleError("fusion_crashed", "Fusion logged a crash while starting.",
                                     "Open Fusion by hand once to see what it shows.",
                                     log_line=ev.line[:300])
        if st["sign_in_shown"] and not st["signed_in"]:
            # Fusion showed its sign-in window and the login has not ended: it
            # waits for the user, however long launch would wait.
            raise LifecycleError(
                "sign_in_required",
                f"Fusion (pid {pid}) waits for the user to sign in to Autodesk: it shows its "
                "sign-in window, and starts no further until someone signs in.",
                "Ask the user to sign in to Autodesk in Fusion's window (its Sign In button opens "
                "their web browser), then run launch again. Never type credentials for them. "
                "Fusion is left running.",
                pid=pid, windows=P.window_titles(pid), log_line=st["sign_in_shown"][:300])

    def user_dir() -> Optional[Path]:
        return fs.user_dir_of_log(s.log.path) if s.log and not s.log_before_sign_in else None

    def scan_dialogs() -> bool:
        """Answer the dialogs launch answers; True if it answered one."""
        if not s.ui_events and not s.ui():
            return False
        answered = False
        for d in s.blocking_dialogs():
            if d.kind == RECOVERY_KIND and st["recovery"] is None:
                st["recovery"] = _answer_recovery(s, user_dir(), d)
                answered = True
            elif d.kind == SESSIONS_KIND and \
                    _answer_sessions(s, d, st["sessions"], st["declined"]) is not None:
                answered = True
        return answered

    def advance() -> None:
        """Called after every event: move toward 'ready' as far as the facts allow."""
        evs = s.new_log_events()
        find_log()  # after reading the sign-in log to its end, in case it is left for the user's
        evs += s.new_log_events()
        check_bridge()  # after reading the log, so no log line read is newer than the ping
        on_log_events(evs)
        if st["recovery_pending"] and st["recovery"] is None:
            scan_dialogs()
        # Fusion's main thread is asked only once Fusion says startup is
        # complete, and again only after something new happened.
        if st["bridge"] and st["startup_complete"] and st["ready"] is None \
                and st["probe_due"] and not s.probe_inflight:
            st["probe_due"] = False
            s.probe(_STATE_CODE, probe_timeout)

    advance()
    # A dialog shown before the window watch began sends no event of its own: a
    # running Fusion's "Recovered Documents", or a fresh start's "Active
    # Sessions Exceeded".
    scan_dialogs()

    def recovery_deferred() -> bool:
        """Fusion said it will offer Recovered Documents but sits at its Home tab:
        it shows that window only once a document opens."""
        return (st["ready"] is not None and st["recovery_pending"] and st["recovery"] is None
                and not st["ready"].get("documents"))

    while True:
        if st["ready"] is not None and (not st["recovery_pending"] or st["recovery"] is not None
                                        or recovery_deferred()):
            break
        waiting_for_document = st["startup_complete"] and not st["document"]
        ev = s.next_event(until=st["document_deadline"] if waiting_for_document else None)
        if ev is None and waiting_for_document and time.monotonic() < s.deadline:
            st["document"] = True
            st["probe_due"] = True
            st["notes"].append(f"Fusion finished starting but opened no default document within "
                               f"{DEFAULT_DOCUMENT_WAIT:.0f}s.")
            advance()
            continue
        if ev is None:
            raise _launch_timeout(s, st, pid, timeout)
        if ev.source == "proc_exit":
            raise LifecycleError("fusion_exited", f"Fusion (pid {pid}) exited while starting.",
                                 "Open Fusion by hand once to see what it shows.",
                                 last_log_lines=s.last_log_lines())
        if ev.source == "probe":
            s.probe_inflight = False
            if isinstance(ev.payload, LifecycleError):
                if ev.payload.code != "bridge_timeout":
                    raise ev.payload
                st["probe_due"] = True  # a timed-out probe took probe_timeout already
                _main_thread_blocked(s, st, scan_dialogs, pid)
            elif not ev.payload.get("startup_complete"):
                st["startup_complete"] = False  # the log ran ahead; wait for Fusion's own word
            else:
                if ev.payload.get("documents"):
                    st["document"] = True
                if st["document"]:
                    st["ready"] = ev.payload
        else:
            st["probe_due"] = True
        if ev.source == "window" and scan_dialogs():
            st["ready"] = None  # the state read before the window closed is stale
        advance()
        if st["ready"] is not None and st["recovery_pending"] and st["recovery"] is None \
                and not recovery_deferred():
            _reveal_recovery(s, st, scan_dialogs)
            if st["recovery"] is not None:
                st["ready"] = None
                st["probe_due"] = True
                advance()

    state = st["ready"]
    late = P.running_pids()
    if len(late) > 1:  # another Fusion started while launch waited
        _, dup = _one_fusion(P, late)
        if dup is not None:
            st["declined"].append(dup)
    baselines = _bridge_call({"cmd": "record_baselines", "reason": "launch", "scope": "all",
                              "only_new_in_session": True}, BASELINE_TIMEOUT)["documents"]
    design_active = state.get("active_product") == "DesignProductType" and state.get("viewport")
    ud = user_dir()
    queue_entries = fs.read_upload_queue(fs.upload_queue_path(ud)) if ud else []
    result = {
        "status": "ok",
        "pid": pid,
        "endpoint": bridge.describe_endpoint(bridge.resolve_endpoint()),
        "app": app.path,
        "launched": launched,
        "seconds": round(time.monotonic() - t0, 1),
        "recovered_documents": st["recovery"] if not recovery_deferred()
        else _recovery_summary(user_dir(), None),
        "suspended_stale_session": st["sessions"][0] if st["sessions"] else None,
        "declined_duplicate_start": st["declined"][0] if st["declined"] else None,
        "windows": P.window_titles(pid),
        "documents": state.get("documents"),
        "baselines": baselines,
        "active_product": state.get("active_product"),
        "workspace": state.get("workspace"),
        "design_active": bool(design_active),
        "has_active_jobs": state.get("has_active_jobs"),
        "upload_queue": [q.to_dict() for q in queue_entries],
        "brought_forward": st["activated"],
        # Fusion took the foreground by itself while starting, and launch gave it back.
        "focus_returned": not st["activated"] and P.focus_restore(focus, pid),
    }
    if st["notes"]:
        result["notes"] = st["notes"]
    if not design_active:
        result["note"] = (
            "No design is active (Fusion's Home page may be showing), so viewport and camera "
            "calls will fail. Activate one first, e.g. `app.documents.item(0).activate()`, or "
            "create one with `app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)`.")
    return result


def _reveal_recovery(s: _Session, st: dict, scan_dialogs) -> None:
    """The log says "Recovered Documents" is coming and the accessibility layer
    cannot see it (on macOS it can sit on another Space). Bring Fusion
    forward, once, to answer it."""
    if st["activated"] or not s.ui():
        return
    s.P.activate(s.pid)
    st["activated"] = True
    scan_dialogs()


def _main_thread_blocked(s: _Session, st: dict, scan_dialogs, pid: int) -> None:
    """The bridge answered but Fusion's main thread did not: find the dialog."""
    if not s.ui():
        raise _needs_ui(s.P, pid)
    if scan_dialogs():
        return  # answered; the next probe goes through
    blocking = [d for d in s.blocking_dialogs() if d.kind not in (RECOVERY_KIND, SESSIONS_KIND)]
    if blocking:
        raise LifecycleError(
            "blocked_by_dialog",
            "A Fusion dialog is blocking its main thread, so the bridge cannot run commands.",
            "Tell the user what the dialog says and let them answer it; then run launch again.",
            pid=pid, dialogs=[d.to_dict() for d in blocking], windows=s.P.window_titles(pid))
    if st["recovery_pending"] and st["recovery"] is None:
        _reveal_recovery(s, st, scan_dialogs)


def _launch_timeout(s: _Session, st: dict, pid: int, timeout: float) -> LifecycleError:
    if not st["bridge"]:
        phase = ("Fusion is still signing in to Autodesk" if st["signing_in"] and not st["signed_in"]
                 else "Fusion has not finished loading its add-ins" if not st["addins_end"]
                 else "the fusion_bridge add-in never answered")
        code = "bridge_not_ready"
    elif not st["startup_complete"]:
        phase, code = "the bridge answers but Fusion never reported that it finished starting", \
            "startup_incomplete"
    elif st["ready"] is None:
        phase, code = "the bridge answers but Fusion's main thread does not", "main_thread_blocked"
    else:
        phase, code = ("Fusion logged that it will show 'Recovered Documents', but the window "
                       "never appeared"), "recovery_dialog_missing"
    return LifecycleError(
        code, f"Fusion (pid {pid}) was not ready after {timeout:.0f}s: {phase}.",
        "A login or other dialog may be waiting for the user; tell them what `windows` and "
        "`dialogs` show. Fusion is left running.",
        pid=pid, windows=s.P.window_titles(pid), dialogs=s.dialog_dicts(),
        last_log_lines=s.last_log_lines())


# ── quit ────────────────────────────────────────────────────────────────────


# What a document's id and file name may hold in a suggested command: nothing
# any shell reads specially, so the command runs as written.
_SHELL_SAFE = re.compile(r"[\w.{}-]+")


def _keep_commands(docs: list[dict], open_docs: list[dict]) -> None:
    """Give each of `docs` the commands that keep its changes:
    `save_command` (to the user's Fusion cloud; a document never saved needs a
    place) and `export_command` (an .f3d in outputs/, named apart from every
    open document's, `open_docs`, so no two share a file). A command names
    the document by its id, and its file by the document's name with every
    character a shell reads specially made an underscore; a document whose
    id is not plain letters, digits and {}._- gets no commands."""
    def plain(d: dict) -> dict:
        return dict(d, name=re.sub(r"[^\w.-]+", "_", d.get("name") or ""))

    by_doc = dict(zip(map(id, open_docs), names.distinct_file_names(list(map(plain, open_docs)))))
    for d in docs:
        stem = by_doc.get(id(d)) or names.distinct_file_names([plain(d)])[0]
        if not _SHELL_SAFE.fullmatch(d.get("id") or ""):
            d["save_command"] = d["export_command"] = None
            continue
        which = f"--document-id {d['id']}"
        place = "" if d.get("saved") else " --project <project> --name <name>"
        d["save_command"] = f"fzd-fusion --json save {which}{place}"
        d["export_command"] = f"fzd-fusion --json export f3d {which} --path outputs/{stem}.f3d"


def _model_changed(docs: list[dict], pid: int, open_docs: Optional[list[dict]] = None) -> LifecycleError:
    """The typed refusal for `docs`, the documents whose changes closing would
    lose; `open_docs` are every open document (default: `docs`)."""
    for d in docs:
        d["note"] = VERDICT_NOTES.get(d.get("verdict"), "")
    _keep_commands(docs, open_docs if open_docs is not None else docs)
    listed = ", ".join(repr(d["name"]) for d in docs)
    return LifecycleError(
        "model_changed",
        f"Closing without saving would lose model changes in {listed}. Nothing was closed and "
        f"Fusion was not quit.",
        "For each document in `documents`, as the user chooses: save it to their Fusion cloud "
        "(its `save_command`; for one never saved, ask the user for the project and name), save "
        "it as .f3d (its `export_command`, which writes a file of its own), or discard the "
        "changes deliberately by running quit again with --discard-unsaved. `documents` shows "
        "which sections changed.",
        pid=pid, documents=docs)


def _close_documents(pid: int, discard_unsaved: bool, timeout: float) -> dict:
    """Close every document without saving, as one step on Fusion's main thread."""
    try:
        r = _bridge_call({"cmd": "close_documents", "discard_unsaved": discard_unsaved}, timeout)
    except LifecycleError as e:
        if e.code != "bridge_timeout":
            raise
        cancelled = e.details.get("cancelled")
        outcome = {True: "The close was cancelled before it started; no document was closed.",
                   False: "The close started and runs to completion inside Fusion.",
                   None: "The bridge did not answer, so whether documents closed is unknown."}
        raise LifecycleError(
            "document_close_timeout",
            f"Fusion did not finish closing documents within {timeout:.0f}s. "
            f"{outcome.get(cancelled, outcome[None])} Fusion was not quit.",
            "Tell the user; a dialog may be holding Fusion's main thread. Run quit again once "
            "it is answered.", pid=pid, cancelled=cancelled)
    if r["refused"]:
        # A document changed after the first check; the close refused as a whole.
        raise _model_changed(r["refused"], pid)
    if r["failed"]:
        raise LifecycleError(
            "document_close_failed", "Fusion refused to close some documents; it was not quit.",
            "Look at those documents in Fusion; then run quit again.", pid=pid,
            failed=r["failed"], closed=r["closed"])
    return r


def _run_exit(s: _Session, pid: int, probe_timeout: float) -> None:
    """Run Fusion's Exit command; fail at once if it is missing, refused or never ran."""
    try:
        r = _run_in_fusion(_EXIT_CODE, probe_timeout)
    except LifecycleError as e:
        if e.code == "bridge_timeout" and e.details.get("cancelled") is True:
            raise LifecycleError(
                "blocked_by_dialog",
                f"Fusion's main thread did not take the Exit command within {probe_timeout:.0f}s, "
                f"so it was cancelled. The documents are already closed; Fusion is still running.",
                "Tell the user what `dialogs` show and let them answer; then run quit again.",
                pid=pid, dialogs=s.dialog_dicts(), windows=s.P.window_titles(pid))
        if e.code not in EXIT_REPLY_LOST:
            raise
        return
    if not r.get("found"):
        raise LifecycleError(
            "exit_command_failed", "Fusion has no ExitApplicationCommand, so quit cannot exit it.",
            "Tell the user; this Fusion version may have renamed its Exit command. The documents "
            "are already closed.", pid=pid)
    if not r.get("executed"):
        raise LifecycleError(
            "exit_command_failed", "Fusion refused to run its Exit command.",
            "Tell the user what Fusion shows; the documents are already closed.", pid=pid,
            windows=s.P.window_titles(pid))


@_typed_errors
def quit(wait_uploads: bool = False, upload_timeout: float = 600.0, timeout: float = 180.0,
         probe_timeout: float = 45.0, discard_unsaved: bool = False,
         close_timeout: float = CLOSE_TIMEOUT) -> dict:
    """Close every document without saving, then exit Fusion through its own Exit command.

    Refuses with `model_changed` when that would lose a model change, unless
    `discard_unsaved`.
    """
    P = _platform()

    t0 = time.monotonic()
    pids = P.running_pids()
    if not pids:
        return {"status": "ok", "already_stopped": True, "message": "Fusion is not running."}
    # Which Fusion to quit, and whose log is whose, is clear only with one.
    pid, declined = _one_fusion(P, pids) if len(pids) > 1 else (pids[0], None)

    ping = bridge.ping()
    if ping.get("error") in ("bridge_serves_tcp", "bridge_ambiguous"):
        raise LifecycleError(ping["error"], ping["message"], ping["remedy"], pid=pid)
    if ping.get("status") != "ok" or ping.get("pid") != pid:
        raise LifecycleError(
            "bridge_unreachable",
            f"Fusion is running (pid {pid}) but its bridge does not answer, so its documents "
            "cannot be closed safely.",
            "Run `fzd-fusion launch`: it waits for the bridge and reports what blocks it. Never "
            "kill Fusion.", pid=pid, bridge=ping)
    _require_protocol(P, ping, pid)

    log = fs.newest_log(born_after=(P.launch_date(pid) or 0) - 1)
    user_dir = fs.user_dir_of_log(log) if log else None
    queue_path = fs.upload_queue_path(user_dir) if user_dir else None
    queue_before = fs.read_upload_queue(queue_path) if queue_path else []
    crashes = fs.CrashWatch.start()

    # Fusion can show "Recovered Documents" long after it started (on Windows,
    # when the first document opens). Its Close keeps every file, so quit
    # answers it as launch does instead of failing on a blocked main thread.
    recovered = None
    if P.ui_access(pid):
        shown = next((d for d in P.dialogs(pid) if d.kind == RECOVERY_KIND), None)
        if shown is not None:
            if not P.press(pid, RECOVERY_CLOSE_ID):
                raise LifecycleError(
                    "dialog_answer_failed",
                    "Fusion shows 'Recovered Documents' but its Close button could not be pressed.",
                    "Ask the user to click Close in that window (it keeps every file), then run "
                    "quit again.", pid=pid)
            recovered = _recovery_summary(user_dir, shown)

    try:
        state = _run_in_fusion(_STATE_CODE, probe_timeout)
    except LifecycleError as e:
        if e.code != "bridge_timeout":
            raise
        dialogs = [d.to_dict() for d in P.dialogs(pid) if not d.kind.startswith(PANEL_KIND_PREFIX)] \
            if P.ui_access(pid) else []
        raise LifecycleError(
            "blocked_by_dialog",
            "Fusion's main thread does not answer, so documents cannot be closed. A dialog is "
            "probably open.",
            "Tell the user what the dialog says and let them answer it, then run quit again.",
            pid=pid, dialogs=dialogs, windows=P.window_titles(pid))
    # Before anything waits or closes: would closing lose a model change?
    changes = _bridge_call({"cmd": "model_changes"}, BASELINE_TIMEOUT)["documents"]
    at_risk = [d for d in changes if d["would_lose_changes"]]
    if at_risk and not discard_unsaved:
        raise _model_changed(at_risk, pid, changes)
    if state["has_active_jobs"] and not wait_uploads and not P.ui_access(pid):
        raise _needs_ui(P, pid)  # Fusion will ask to pause its jobs; fail before closing anything

    s = _Session(P, pid, deadline=time.monotonic() + timeout)
    if log is not None:
        s.follow_log(log, from_start=False)

    if wait_uploads:
        # Before touching any document, so a failed wait leaves Fusion as it was.
        _wait_for_uploads(s, pid, upload_timeout, queue_path)
        s.deadline = time.monotonic() + timeout

    closed = _close_documents(pid, discard_unsaved, close_timeout)
    jobs = bool(closed["has_active_jobs"])
    if jobs and not s.ui():
        raise _needs_ui(P, pid)

    assistant = _await_assistant_panel(s, pid, log)
    s.deadline = time.monotonic() + timeout
    _run_exit(s, pid, probe_timeout)

    upload_dialog: Optional[dict] = None
    force_stop: Optional[dict] = None
    exit_seen = exit_now = False
    shutdown_at: Optional[float] = None  # when quit saw the log close
    while True:
        until = shutdown_at + EXIT_AFTER_SHUTDOWN if shutdown_at is not None else None
        ev = s.next_event(until=until)
        if ev is None:
            crashed = any(e.kind == "crashed" for e in s.log_events)
            if shutdown_at is not None and exit_now and not crashed:
                # Fusion shut down cleanly, every document already closed, and
                # only its process is left, hung in its own exit.
                force_stop = _force_stop(s, pid, shutdown_at)
                break
            if exit_seen or shutdown_at is not None:
                raise LifecycleError(
                    "exit_hung",
                    f"Fusion (pid {pid}) started shutting down but did not finish: "
                    + ("its log closed without the normal shutdown sequence"
                       if shutdown_at is not None else "its log never closed")
                    + ", and the process is still running.",
                    "Tell the user what `last_log_lines` show. quit stops a Fusion only after a "
                    "complete, clean shutdown; this one is not, so it was left running.",
                    pid=pid, last_log_lines=s.last_log_lines())
            raise LifecycleError(
                "quit_timeout",
                f"Fusion (pid {pid}) was still running {timeout:.0f}s after its Exit command.",
                "Tell the user what `dialogs` show and let them answer. Never kill Fusion.",
                pid=pid, exit_started=exit_seen, dialogs=s.dialog_dicts(), windows=P.window_titles(pid),
                last_log_lines=s.last_log_lines())
        if ev.source == "proc_exit":
            break
        for le in s.new_log_events():
            if le.kind == "exit_requested":
                exit_seen = True
            elif le.kind == "exit_now":
                exit_now = True
            elif le.kind == "log_closed" and shutdown_at is None:
                shutdown_at = time.monotonic()
            elif le.kind == "shutdown_cancelled":
                raise LifecycleError(
                    "shutdown_cancelled",
                    "Fusion's exit was cancelled (someone pressed Cancel in 'Cannot close until "
                    "jobs in progress complete'). Fusion is still running.",
                    "Ask the user before quitting again; `quit` answers Pause jobs, which keeps "
                    "the uploads queued.", pid=pid)
        if upload_dialog is None and s.ui():
            for d in s.blocking_dialogs():
                if d.kind == UPLOAD_KIND:
                    upload_dialog = {
                        "dialog": "Cannot close until jobs in progress complete",
                        "jobs_remaining": next((t for t in d.texts if t.startswith("Jobs remaining")), None),
                        "answered": "Pause jobs",
                    }
                    if not P.press(pid, UPLOAD_PAUSE_ID):
                        raise LifecycleError(
                            "dialog_answer_failed",
                            "Fusion asks to pause its upload jobs but 'Pause jobs' could not be pressed.",
                            "Ask the user to click Pause jobs (it keeps the uploads queued).",
                            pid=pid)

    s.new_log_events()  # the lines Fusion wrote while shutting down
    all_events = s.log_events
    crashed = [e.line[:300] for e in all_events if e.kind == "crashed"]
    log_closed = any(e.kind == "log_closed" for e in all_events)
    dumps, dump_incomplete = _await_crash_dumps(s, crashes, pid)
    reports = crashes.reports_for(pid, log)
    queue_after = fs.read_upload_queue(queue_path) if queue_path else []
    verified = {
        "process_gone": True,
        "log_closed_cleanly": log_closed if log is not None else None,
        "new_crash_reports": reports,
        "upload_queue_before": len(queue_before),
        "upload_queue_after": len(queue_after),
    }
    if force_stop is not None:
        # The force-stop, not Fusion, may have made these; they are recorded, not an error.
        force_stop["crash_reports"] = reports
        force_stop["crash_dumps"] = [asdict(d) for d in dumps]
    elif dumps or reports or crashed:
        raise LifecycleError(
            "crash_report_created",
            "Fusion is gone, but it crashed on the way out: Autodesk's crash reporter "
            + ("was still writing a report when quit stopped waiting." if dump_incomplete
               else "wrote a report."),
            f"Tell the user; the report is under {fs.CER_DIR}.",
            pid=pid, verified=verified, crash_lines=crashed,
            crash_dumps=[asdict(d) for d in dumps])
    if log is not None and not log_closed:
        raise LifecycleError(
            "unclean_exit", "Fusion is gone, but its log did not record a normal shutdown.",
            "Tell the user; Fusion may offer recovered documents on its next launch.",
            pid=pid, verified=verified, last_log_lines=s.last_log_lines())
    return {
        "status": "ok",
        "pid": pid,
        "seconds": round(time.monotonic() - t0, 1),
        "recovered_documents": recovered,
        "declined_duplicate_start": declined,
        "closed_documents": [d["name"] for d in closed["closed"]],
        "discarded_changes": [{k: d[k] for k in ("name", "verdict", "changed") if k in d}
                              for d in closed["closed"] if d["would_lose_changes"]],
        "uploads_pending_at_quit": jobs,
        "upload_dialog": upload_dialog,
        "upload_queue_kept": [q.to_dict() for q in queue_after],
        "assistant_panel": assistant,
        "force_stopped": force_stop is not None,
        **({"force_stop": force_stop} if force_stop is not None else {}),
        "verified": verified,
        "log": str(log) if log else None,
    }


def _await_assistant_panel(s: _Session, pid: int, log: Optional[Path]) -> dict:
    """Wait until the Autodesk Assistant panel's web content has loaded, or
    there is no panel to wait for.

    Exiting while that web view still loads deadlocks Fusion's process exit.
    The panel appears about a second after the default document and loads in
    a few more, so a quit right after launch meets it. Read after a
    main-thread bridge call, the log shows Fusion's UI callbacks whole.
    Past ASSISTANT_WAIT, quit goes on and says so: a hang after a clean
    shutdown is still recovered by `_force_stop`.
    """
    if log is None:
        return {"state": "unknown", "waited_s": 0.0, "note": "Fusion's log was not found."}
    t0 = time.monotonic()
    events = fs.LogFollower(log, from_start=True).read_new_events()
    state = fs.assistant_panel_state(events)
    until = t0 + ASSISTANT_WAIT
    s.deadline = max(s.deadline, until)
    while state in fs.ASSISTANT_PENDING:
        ev = s.next_event(until=until)
        if ev is None:
            return {"state": state, "waited_s": round(time.monotonic() - t0, 1),
                    "note": f"The Assistant panel did not report it had loaded within "
                            f"{ASSISTANT_WAIT:.0f}s; quit went on."}
        if ev.source == "proc_exit":
            raise LifecycleError("fusion_exited", f"Fusion (pid {pid}) exited before its Exit command.",
                                 "Tell the user.", pid=pid, last_log_lines=s.last_log_lines())
        events += s.new_log_events()
        state = fs.assistant_panel_state(events)
    return {"state": state, "waited_s": round(time.monotonic() - t0, 1)}


def _stop_process(s: _Session, pid: int, step: str) -> None:
    s.watcher.stop(pid, step)


def _force_stop(s: _Session, pid: int, shutdown_at: float) -> dict:
    """Stop a Fusion that shut down cleanly but hangs in its process exit.

    Only reached when every document was closed, the log holds the normal
    shutdown sequence through `AppLogMgr::get()->shutdown()`, and the process
    outlived EXIT_AFTER_SHUTDOWN. Runs the platform's STOP_STEPS in order
    (macOS: SIGTERM, then SIGKILL if it is ignored; Windows: TerminateProcess);
    each waits on the process-exit event under a deadline.
    """
    shutdown_lines = [e.line[:300] for e in s.log_events
                      if e.kind in ("exit_requested", "exit_now", "log_closed")]
    hung_for = round(time.monotonic() - shutdown_at, 1)
    signals = []
    steps = s.P.STOP_STEPS
    for i, name in enumerate(steps):
        wait = KILL_WAIT if i == len(steps) - 1 else TERM_WAIT
        if pid not in s.P.running_pids():
            break
        try:
            _stop_process(s, pid, name)
        except OSError as e:
            if pid not in s.P.running_pids():
                break  # it ended by itself meanwhile
            raise LifecycleError(
                "force_stop_failed",
                f"Fusion (pid {pid}) shut down cleanly but hung in its exit, and {name} failed: {e}.",
                "Tell the user: the process could not be stopped from here. Nothing is open in it.",
                pid=pid, signals=signals, failed_step=name,
                os_error=getattr(e, "winerror", None) or e.errno, shutdown_lines=shutdown_lines)
        signals.append(name)
        until = time.monotonic() + wait
        s.deadline = max(s.deadline, until)
        while True:
            ev = s.next_event(until=until)
            if ev is None or ev.source == "proc_exit":
                break
        if ev is not None:
            return {"signals": signals, "seconds_after_shutdown": hung_for,
                    "shutdown_lines": shutdown_lines}
    if pid not in s.P.running_pids():
        return {"signals": signals, "seconds_after_shutdown": hung_for,
                "shutdown_lines": shutdown_lines}
    raise LifecycleError(
        "force_stop_failed",
        f"Fusion (pid {pid}) shut down cleanly but hung in its exit, and it survived "
        f"{' and '.join(signals)}.",
        "Tell the user: the process is stuck where even a force-stop cannot end it. Nothing is open "
        "in it.",
        pid=pid, signals=signals, shutdown_lines=shutdown_lines)


def _await_crash_dumps(s: _Session, crashes: fs.CrashWatch, pid: int) -> tuple[list, bool]:
    """Wait until every crash dump of `pid` that has started is finished, or
    CRASH_REPORT_WAIT passes. Returns (dumps, whether one is unfinished)."""
    dumps = crashes.dumps_for(pid)
    if all(d.finished for d in dumps):
        return dumps, False
    until = time.monotonic() + CRASH_REPORT_WAIT
    s.deadline = max(s.deadline, until)
    s.watch(crashes.dump_log_path, "crash_dump")
    while not all(d.finished for d in dumps):
        if s.next_event(until=until) is None:
            return dumps, True
        dumps = crashes.dumps_for(pid)
    return dumps, False


def _wait_for_uploads(s: _Session, pid: int, upload_timeout: float, queue_path: Optional[Path]) -> None:
    """Wait until Fusion reports no active jobs, re-checking on each upload log event."""
    deadline = time.monotonic() + upload_timeout
    last_status = None
    while True:
        if not _run_in_fusion(_JOBS_CODE, 30.0)["has_active_jobs"]:
            return
        while True:
            remaining = deadline - time.monotonic()
            ev = None
            if remaining > 0:
                try:
                    ev = s.events.get(timeout=remaining)
                except queue.Empty:
                    ev = None
            if ev is None:
                pending = fs.read_upload_queue(queue_path) if queue_path else []
                raise LifecycleError(
                    "uploads_pending",
                    f"Fusion still had upload jobs after {upload_timeout:.0f}s, so it was not quit "
                    "and no document was closed.",
                    "Run quit without --wait-uploads: Fusion pauses the jobs and resumes them on "
                    "its next launch.",
                    pid=pid, queue=[q.to_dict() for q in pending], last_upload_log_line=last_status)
            if ev.source == "proc_exit":
                raise LifecycleError("fusion_exited", "Fusion exited while waiting for uploads.", pid=pid)
            upload_evs = [e for e in s.new_log_events() if e.kind.startswith("upload_")]
            reasons = [e for e in upload_evs if e.kind in UPLOAD_REASON_KINDS]
            if reasons:
                last_status = reasons[-1].line[:300]
            if upload_evs:
                break
