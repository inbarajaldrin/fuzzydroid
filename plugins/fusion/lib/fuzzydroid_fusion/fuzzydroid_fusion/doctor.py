"""Health check for the fusion doctor workflow command.

Verifies every component from fusion setup workflow is still healthy and prints a
markdown table. Exit 0 on all-pass, 1 otherwise.

The bridge check reuses core.bridge's endpoint resolution (env overrides,
JSON discovery file, default Unix socket or named pipe; on Windows then the
fixed pipes of the other accounts running Fusion) with a short probe
timeout, so a hung or unreachable bridge fails fast (well under the 300s
command timeout) instead of letting the caller block.
"""
from __future__ import annotations

import json
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from urllib.request import url2pathname

from fuzzydroid_fusion import _common
from fuzzydroid_fusion._logbook import Logger, utf8_output
from fuzzydroid_fusion.core import addin_install as _install
from fuzzydroid_fusion.core import addins as _addins
from fuzzydroid_fusion.core import bridge as _bridge

__all__ = [
    "CheckResult",
    "PLUGIN_NAME",
    "check_state_file",
    "check_venv",
    "check_addin",
    "check_pyproject_drift",
    "check_editable_install_target",
    "check_addin_list",
    "check_bridge_ping",
    "run_doctor",
    "main",
]

PLUGIN_NAME = "fusion"


@dataclass
class CheckResult:
    name: str
    ok: bool
    message: str


def _safe_load_state() -> tuple[Optional[dict], Optional[str]]:
    """Load state with TOMLDecodeError handling.

    Returns (state, error_message). On success: (dict, None). On missing
    file: (None, None). On corrupt file: (None, message).
    """
    try:
        state = _common.load_state(PLUGIN_NAME)
    except tomllib.TOMLDecodeError as e:
        return None, f"corrupt state file: {e}"
    return state, None


def check_state_file() -> CheckResult:
    state, err = _safe_load_state()
    if err:
        return CheckResult(name="state file", ok=False, message=err)
    if state is None:
        return CheckResult(
            name="state file",
            ok=False,
            message="not found - run fusion setup workflow",
        )
    return CheckResult(
        name="state file",
        ok=True,
        message=f"version {state.get('plugin_version', '?')}",
    )


def check_venv(state: dict) -> CheckResult:
    venv_path_str = state.get("venv_path")
    if not venv_path_str:
        return CheckResult("venv", False, "state file missing venv_path")
    venv_path = Path(venv_path_str)
    python_bin = _common.venv_python(venv_path)
    if not python_bin.exists():
        return CheckResult("venv", False, f"python not found at {python_bin}")
    return CheckResult("venv", True, str(venv_path))


def check_addin(state: dict) -> CheckResult:
    """The add-in is installed at `addin_path` the way the state file records:
    a copy holding what setup put there (mode `copy`), or a link to a
    checkout's add-in (mode `dev-link`)."""
    path_str, mode = state.get("addin_path"), state.get("addin_mode")
    if not path_str:
        return CheckResult("add-in", False,
                           "the state file names no installed add-in (addin_path) - re-run fusion "
                           "setup workflow")
    path = Path(path_str)
    actual = _install.mode(path)
    if actual is None:
        return CheckResult("add-in", False, f"missing: {path} - re-run fusion setup workflow")
    if not (path / _install.ADDIN_SCRIPT).is_file():
        return CheckResult("add-in", False,
                           f"{path} holds no {_install.ADDIN_SCRIPT} - re-run fusion setup workflow")
    if mode == _install.DEV_LINK:
        source = state.get("addin_dev_source") or ""
        if actual != _install.DEV_LINK or not _addins.same_folder(path, source):
            return CheckResult("add-in", False,
                               f"dev link recorded to {source}, but {path} is "
                               + (f"a link to {_addins.real_folder(path)}" if actual == _install.DEV_LINK
                                  else "a copy") + " - re-run fusion setup workflow")
        return CheckResult("add-in", True, f"dev link: {path} -> {source} (development mode)")
    if actual != _install.COPY:
        return CheckResult("add-in", False,
                           f"copy recorded, but {path} links to {_addins.real_folder(path)} - "
                           "re-run fusion setup workflow")
    if state.get("addin_digest") != _install.digest(path):
        return CheckResult("add-in", False,
                           f"the files in {path} differ from the copy setup installed - re-run "
                           "fusion setup workflow (it keeps the changed folder in "
                           f"{_install.backup_dir()})")
    return CheckResult("add-in", True, f"copy in {path}")


def check_pyproject_drift(state: dict, pyproject_path: Path) -> CheckResult:
    stored = state.get("pyproject_hash")
    if not stored:
        return CheckResult("pyproject.toml", False, "state file missing pyproject_hash")
    if not pyproject_path.exists():
        return CheckResult(
            "pyproject.toml",
            False,
            f"plugin's pyproject.toml not found at {pyproject_path}",
        )
    current = _common.hash_file(pyproject_path)
    if current != stored:
        return CheckResult(
            "pyproject.toml",
            False,
            "dependencies changed since last setup - re-run fusion setup workflow",
        )
    return CheckResult("pyproject.toml", True, "no drift")


def _venv_site_packages(venv_path: Path) -> list[Path]:
    """site-packages folders of a venv in either layout.

    POSIX venvs use lib/python3.X/site-packages; Windows venvs use Lib\\site-packages
    with no python3.X level.
    """
    windows = venv_path / "Lib" / "site-packages"
    found = [windows] if windows.is_dir() else []
    found += [p for p in venv_path.glob("lib/python*/site-packages") if p not in found]
    return found


def _file_url_to_path(url: str) -> Path:
    """Filesystem path of a file:// URL, decoding percent-escapes (e.g. %20).

    On Windows the URL is file:///C:/..., whose URL path /C:/... is not a valid
    Windows path; url2pathname turns it into C:\\... (and is a plain unquote on POSIX).
    """
    return Path(url2pathname(urlparse(url).path))


def check_editable_install_target(state: dict, plugin_root: Path) -> CheckResult:
    """Verify the venv's editable install of fuzzydroid-fusion points at the current plugin_root.

    Catches the stale-link bug: after `claude plugin marketplace remove + add`,
    the venv's editable install can still point at the old cache directory while
    pyproject.toml content is identical. The drift check passes but the running
    install is bound to a directory whose lifetime is no longer guaranteed
    (a future `claude plugin prune` would break the CLI).

    Reads pip's direct_url.json — the canonical record of every editable install's
    source path.
    """
    venv_path_str = state.get("venv_path")
    if not venv_path_str:
        return CheckResult("editable install", False, "state file missing venv_path")
    venv_path = Path(venv_path_str)

    site_packages_candidates = _venv_site_packages(venv_path)
    if not site_packages_candidates:
        return CheckResult(
            "editable install", False, f"no site-packages under {venv_path}"
        )
    site_packages = site_packages_candidates[0]

    dist_info_candidates = list(site_packages.glob("fuzzydroid_fusion-*.dist-info"))
    if not dist_info_candidates:
        return CheckResult(
            "editable install",
            False,
            "fuzzydroid-fusion not installed in venv - run fusion setup workflow",
        )

    direct_url = dist_info_candidates[0] / "direct_url.json"
    if not direct_url.exists():
        return CheckResult(
            "editable install",
            False,
            "no direct_url.json in dist-info - run fusion setup workflow",
        )

    try:
        data = json.loads(direct_url.read_text())
    except Exception as e:
        return CheckResult("editable install", False, f"direct_url.json unreadable: {e}")

    url = data.get("url", "")
    if not url.startswith("file://"):
        return CheckResult(
            "editable install", False, f"unsupported url scheme: {url}"
        )
    try:
        # direct_url.json percent-encodes the path (e.g. spaces as %20) and on
        # Windows writes file:///C:/... — convert it to a filesystem path first.
        target = _file_url_to_path(url).resolve()
        expected = (plugin_root / "lib" / "fuzzydroid_fusion").resolve()
    except OSError as e:
        return CheckResult("editable install", False, f"path resolution failed: {e}")

    if target != expected:
        return CheckResult(
            "editable install",
            False,
            f"venv bound to {target} but plugin_root expects {expected} - run fusion setup workflow",
        )
    return CheckResult("editable install", True, "bound to current plugin cache")


def check_bridge_ping(state: Optional[dict] = None) -> CheckResult:
    """Probe for a live bridge endpoint with short-timeout verification pings,
    and check the copy of the add-in that answers is the installed one and
    runs the installed files' code (`addin_fingerprint`).

    Resolution (env overrides -> discovery file -> default socket or pipe ->
    on Windows, the fixed pipe of the other account running Fusion) and
    verification both live in core.bridge, so doctor reports exactly what
    the CLI would use, and every address it refused.
    """
    try:
        endpoint, refused = _bridge.resolve()
    except _bridge.Ambiguous as e:
        error = e.error()
        return CheckResult("bridge", False, f"bridge_ambiguous: {error['message']} "
                                            f"{error['remedy']}")
    if endpoint is None:
        legacy = _bridge.legacy_tcp_error()
        if legacy:
            return CheckResult("bridge", False, f"bridge_serves_tcp: {legacy['message']} "
                                                f"{legacy['remedy']}")
        if refused:
            return CheckResult("bridge", False, "no live endpoint; refused: " + "; ".join(refused))
        return CheckResult(
            "bridge",
            False,
            f"no live endpoint (checked {_bridge.checked()}) - is Fusion running with the "
            "bridge loaded?",
        )
    where = _bridge.describe_endpoint(endpoint)
    if state is None:
        return CheckResult("bridge", True, f"responding at {where}")
    pong = _bridge.ping()
    mismatch = _addins.serving_mismatch(pong, _addins.installed_folder(state))
    if mismatch:
        return CheckResult("bridge", False, f"{mismatch['error']}: {mismatch['message']} "
                                            f"{mismatch['remedy']}")
    return CheckResult("bridge", True, f"responding at {where} from {pong.get('addin_path')}, "
                                       f"add-in fingerprint {pong.get('addin_fingerprint')}")


def check_addin_list(state: dict, list_files: Optional[list[Path]] = None) -> CheckResult:
    """List the fusion_bridge entries in Fusion's add-in lists whose folder is
    not the installed copy. They never serve, but each loads an idle copy."""
    installed = _addins.installed_folder(state)
    if installed is None:
        return CheckResult("add-in list", False,
                           "the state file names no existing installed add-in - run fusion setup "
                           "workflow")
    files = _addins.list_files() if list_files is None else list_files
    if not files:
        return CheckResult("add-in list", True, "Fusion has no add-in list yet")
    stale, unreadable = [], []
    for path in files:
        try:
            stale += _addins.stale_entries(path, installed)
        except (OSError, ValueError) as e:
            unreadable.append(f"{path}: {e}")
    if unreadable:
        return CheckResult("add-in list", False, "unreadable: " + "; ".join(unreadable))
    if stale:
        listed = "; ".join(f"{e['folder']}{'' if e['exists'] else ' (missing)'} in {e['list']}"
                           for e in stale)
        return CheckResult("add-in list", False,
                           f"stale fusion_bridge entries (they stay idle): {listed} - quit Fusion "
                           "and re-run fusion setup workflow, which removes them and keeps a backup")
    return CheckResult("add-in list", True, f"no stale fusion_bridge entry; installed copy {installed}")


def run_doctor(plugin_root: Optional[Path] = None) -> int:
    """Run all checks, print a markdown table, return exit code.

    plugin_root is the directory of the plugin (CLAUDE_PLUGIN_ROOT). The bundled
    pyproject.toml lives at plugin_root/lib/fuzzydroid_fusion/pyproject.toml.
    """
    log = Logger(PLUGIN_NAME)

    state_check = check_state_file()
    checks = [state_check]

    state, _ = _safe_load_state()
    state = state or {}

    if state_check.ok:
        checks.append(check_venv(state))
        checks.append(check_addin(state))
        if plugin_root:
            pyproject = plugin_root / "lib" / "fuzzydroid_fusion" / "pyproject.toml"
            checks.append(check_pyproject_drift(state, pyproject))
            checks.append(check_editable_install_target(state, plugin_root))
        checks.append(check_addin_list(state))
        checks.append(check_bridge_ping(state))

    print("| Check | Status | Detail |")
    print("|---|---|---|")
    for c in checks:
        icon = "✅" if c.ok else "❌"
        print(f"| {c.name} | {icon} | {c.message} |")

    all_ok = all(c.ok for c in checks)
    if not all_ok:
        log.error("One or more checks failed")
    return 0 if all_ok else 1


def main() -> int:
    import os
    utf8_output()
    plugin_root_str = (os.environ.get("CLAUDE_PLUGIN_ROOT") or os.environ.get("PLUGIN_ROOT"))
    plugin_root = Path(plugin_root_str) if plugin_root_str else None
    return run_doctor(plugin_root=plugin_root)


if __name__ == "__main__":
    sys.exit(main())
