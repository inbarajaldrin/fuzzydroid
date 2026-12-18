"""Orchestrator for the fusion setup workflow command.

Steps:
  1. Detect platform (abort on Linux).
  2. Check for uv (abort with instructions if missing).
  3. Resolve Fusion's AddIns directory, and refuse, changing nothing, to
     replace a linked add-in while Fusion runs.
  4. Ensure the fusion plugin venv exists (one venv per plugin).
  5. Editable-install lib/fuzzydroid_fusion into the venv.
  6. Install the add-in at AddIns/fusion_bridge (a copy, or with --dev-link a
     link to this checkout's add-in; see core.addin_install), and record the
     install in the state file at once.
  7. Remove the stale fusion_bridge entries in Fusion's add-in list while
     Fusion is closed.

Setup exits 0 when done, FUSION_RUNNING_EXIT when it stopped only because
Fusion is running (the add-in cannot change until Fusion quits), and 1 on any
other failure.

Fusion starts the installed add-in by itself whenever it starts: its manifest
asks to run on startup.
"""
from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from fuzzydroid_fusion import __version__, _common
from fuzzydroid_fusion.core import addin_install, addins
from fuzzydroid_fusion._logbook import Logger, utf8_output

__all__ = [
    "SetupResult",
    "PLUGIN_NAME",
    "PLUGIN_VERSION",
    "PYTHON_VERSION",
    "FUSION_RUNNING_EXIT",
    "fusion_addins_dir",
    "run_setup",
    "prune_addin_lists",
    "main",
]


@dataclass
class SetupResult:
    ok: bool
    message: str
    state_path: Optional[Path] = None
    # Stale fusion_bridge entries removed from Fusion's add-in lists ("pruned"),
    # or left because Fusion was running ("stale_kept"); see core.addins.
    pruned: list = field(default_factory=list)
    stale_kept: list = field(default_factory=list)
    # Setup stopped only because Fusion is running: quitting Fusion and running
    # setup again completes it.
    fusion_running: bool = False


PLUGIN_NAME = "fusion"
PLUGIN_VERSION = __version__
PYTHON_VERSION = "3.11"
FUSION_RUNNING_EXIT = 3


def fusion_addins_dir() -> Path:
    """Return the absolute path to Fusion 360's Add-Ins directory.

    macOS: ~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns
    Windows: %APPDATA%\\Autodesk\\Autodesk Fusion 360\\API\\AddIns
    """
    os_name = _common.detect_os()
    if os_name == "windows":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            raise RuntimeError("APPDATA environment variable is not set")
        return (
            Path(appdata)
            / "Autodesk"
            / "Autodesk Fusion 360"
            / "API"
            / "AddIns"
        )
    if os_name == "macos":
        return (
            Path.home()
            / "Library"
            / "Application Support"
            / "Autodesk"
            / "Autodesk Fusion 360"
            / "API"
            / "AddIns"
        )
    raise _common.UnsupportedPlatformError(
        "Fusion 360 is not supported on Linux — no Add-Ins directory convention"
    )


def run_setup(
    plugin_root: Path,
    log: Optional[Logger] = None,
    mode: Optional[str] = None,
) -> SetupResult:
    """Run the full setup flow. Returns a SetupResult with ok=True on success.

    plugin_root is the directory of the plugin (CLAUDE_PLUGIN_ROOT). The bundled
    Python package is at plugin_root/lib/fuzzydroid_fusion, identical for dev and
    marketplace installs.

    mode is how AddIns/fusion_bridge holds the add-in: "copy" (a copy of
    plugin_root's add-in, the normal mode) or "dev-link" (a link to
    plugin_root's add-in, while it is being edited). None keeps the mode the
    state file records, and the checkout a dev link points at; a first setup
    copies.
    """
    log = log or Logger(PLUGIN_NAME)
    plugin_root = Path(plugin_root)

    # Step 1: Detect platform
    try:
        os_name = _common.detect_os()
    except _common.UnsupportedPlatformError as e:
        msg = f"Unsupported platform: {e}"
        log.error(msg)
        return SetupResult(ok=False, message=msg)

    if os_name == "linux":
        msg = (
            "Linux is not supported: Fusion 360 has no Linux build. "
            "Please open an issue at https://github.com/inbarajaldrin/fuzzydroid/issues"
        )
        log.error(msg)
        return SetupResult(ok=False, message=msg)

    log.info(f"Platform: {os_name}")

    # Step 2: Check for uv
    if not _common.is_uv_available():
        msg = (
            "uv is not installed. Install it first:\n"
            "  macOS: curl -LsSf https://astral.sh/uv/install.sh | sh\n"
            "  Windows: winget install --id=astral-sh.uv -e\n"
            "Then re-run fusion setup workflow."
        )
        log.error("uv not found")
        print(msg)
        return SetupResult(ok=False, message="uv not installed")

    log.success("uv is available")

    # Step 3: Resolve Fusion's AddIns dir, and whether the install may change now
    try:
        addins_dir = fusion_addins_dir()
    except _common.UnsupportedPlatformError as e:
        log.error(str(e))
        return SetupResult(ok=False, message=str(e))

    if not addins_dir.parent.exists():
        msg = (
            f"Fusion 360 Add-Ins directory parent does not exist: {addins_dir.parent}\n"
            "Is Autodesk Fusion 360 installed? Install it first, then re-run fusion setup workflow."
        )
        log.error("Fusion 360 not detected")
        print(msg)
        return SetupResult(ok=False, message="Fusion 360 not installed")

    addins_dir.mkdir(parents=True, exist_ok=True)

    try:
        previous = _common.load_state(PLUGIN_NAME) or {}
    except ValueError:  # tomllib.TOMLDecodeError: setup rewrites it below
        previous = {}
    try:
        mode, source = _addin_source(plugin_root, mode, previous)
    except ValueError as e:
        log.error(str(e))
        return SetupResult(ok=False, message=str(e))
    target = addins_dir / addin_install.ADDIN_NAME
    refusal = _dev_link_leaving_while_fusion_runs(target, mode, source)
    if refusal:
        log.error(refusal)
        return SetupResult(ok=False, message=refusal, fusion_running=True)

    # Step 4: Ensure the plugin venv exists (one venv per plugin)
    venv_path = _common.plugin_venv_path(PLUGIN_NAME)
    try:
        _common.ensure_venv(venv_path, python_version=PYTHON_VERSION)
    except _common.VenvError as e:
        log.error(f"Failed to create plugin venv: {e}")
        return SetupResult(ok=False, message=str(e))
    log.success(f"Plugin venv at {venv_path}")

    # Step 5: Editable install
    package_dir = plugin_root / "lib" / "fuzzydroid_fusion"
    try:
        _common.install_editable(venv_path, package_dir)
    except _common.VenvError as e:
        log.error(f"Editable install failed: {e}")
        return SetupResult(ok=False, message=str(e))
    log.success(f"Installed {package_dir.name} editable into venv")

    # Step 6: Install the add-in, and record the install at once
    recorded = previous.get("addin_digest") if previous.get("addin_path") == str(target) else None
    install = addin_install.install_link if mode == addin_install.DEV_LINK else addin_install.install_copy
    try:
        installed = install(source, target, recorded_digest=recorded)
    except addin_install.AddinInstallError as e:
        log.error(e.message)
        log.info(f"Remedy: {e.remedy}")
        return SetupResult(ok=False, message=f"{e.message} {e.remedy}",
                           fusion_running=e.remedy == addin_install.QUIT_FUSION_REMEDY
                           and bool(_fusion_pids()))
    log.success(f"{target} links to {source} (dev link)" if mode == addin_install.DEV_LINK
                else f"Copied the add-in from {source} into {target}")

    pyproject_path = package_dir / "pyproject.toml"
    state = {
        "venv_path": str(venv_path),
        "addin_path": str(target),
        "addin_mode": mode,
        **({"addin_dev_source": str(source)} if mode == addin_install.DEV_LINK
           else {"addin_digest": installed.digest}),
        "plugin_version": PLUGIN_VERSION,
        "pyproject_hash": _common.hash_file(pyproject_path),
        "install_timestamp": _common.now_iso(),
        "python_version": PYTHON_VERSION,
    }
    _common.save_state(PLUGIN_NAME, state)
    state_path = _common.state_file(PLUGIN_NAME)
    log.success(f"State file written: {state_path}")

    # Step 7: Tidy what earlier installs left
    for note in installed.notes:
        log.warning(note)
    pruned, stale_kept = prune_addin_lists(addins.real_folder(target), log)
    log.success("Setup complete: Fusion starts the add-in whenever it starts. Run the doctor "
                "workflow to check the install.")
    _report_running_addin(addins.real_folder(target), log)

    return SetupResult(ok=True, message="Setup complete", state_path=state_path,
                       pruned=pruned, stale_kept=stale_kept)


def _addin_source(plugin_root: Path, mode: Optional[str], previous: dict) -> tuple[str, Path]:
    """The install's mode and the add-in folder it copies or links to. Raises
    ValueError for an unknown mode, or a recorded dev link whose checkout is gone."""
    if mode is None:
        mode = previous.get("addin_mode") or addin_install.COPY
        if mode == addin_install.DEV_LINK and previous.get("addin_dev_source"):
            source = Path(previous["addin_dev_source"])
            if not (source / addin_install.ADDIN_SCRIPT).is_file():
                raise ValueError(
                    f"The add-in is a dev link to {source}, which holds no "
                    f"{addin_install.ADDIN_SCRIPT} any more. Run setup with --copy, or with "
                    "--dev-link from the checkout to link.")
            return mode, source
    if mode not in addin_install.MODES:
        raise ValueError(f"Unknown add-in mode {mode!r}: use {' or '.join(addin_install.MODES)}")
    source = plugin_root / "addin" / "fusion_bridge"
    return mode, source.resolve() if mode == addin_install.DEV_LINK else source


def _fusion_pids() -> list:
    from fuzzydroid_fusion.core import lifecycle
    return lifecycle.fusion_pids()


def _dev_link_leaving_while_fusion_runs(target: Path, mode: str, source: Path) -> Optional[str]:
    """Why the install must not change now, or None. The folder a link at
    AddIns/fusion_bridge leads to (a dev link's checkout, or the plugin folder
    an earlier install linked to) is in Fusion's add-in list, and only a list
    pruned while Fusion is closed loses it, so the link is replaced only while
    Fusion is closed."""
    if addin_install.mode(target) != addin_install.DEV_LINK:
        return None
    linked = addins.real_folder(target)
    if mode == addin_install.DEV_LINK and addins.same_folder(linked, source):
        return None
    running = _fusion_pids()
    if not running:
        return None
    return (f"{target} links to {linked}, and Fusion is running (pid "
            f"{', '.join(map(str, running))}). Fusion's add-in list holds that folder and only "
            "loses it while Fusion is closed, so the link is replaced only then. Quit Fusion "
            "(`fzd-fusion quit`) and run setup again.")


def _report_running_addin(installed: str, log: Logger) -> None:
    """Say whether a running Fusion runs the add-in just installed: Fusion
    loads an add-in's code only when it starts."""
    running = _fusion_pids()
    if not running:
        return
    from fuzzydroid_fusion.core import bridge

    pong = bridge.ping()
    mismatch = addins.serving_mismatch(pong, installed) if pong.get("status") == "ok" else {
        "message": f"Fusion is running (pid {', '.join(map(str, running))}) and its bridge does not "
                   "answer.", "remedy": addins.RESTART_REMEDY}
    if mismatch:
        log.warning(f"{mismatch['message']} {mismatch['remedy']}")
    else:
        log.success("The running Fusion runs the installed add-in.")


def prune_addin_lists(installed: str, log: Logger,
                      list_files: Optional[list[Path]] = None) -> tuple[list, list]:
    """Remove the fusion_bridge entries whose folder is not `installed` from
    Fusion's add-in lists, only while Fusion is closed (a running Fusion writes
    its in-memory list back over the file), keeping Run on Startup (see
    core.addins.prune). Returns (pruned, stale_kept): one result per list
    changed, and the stale entries left because Fusion runs. The add-in never
    serves from a stale folder, so a kept entry costs an idle copy until setup
    runs again with Fusion closed."""
    files = addins.list_files() if list_files is None else list_files
    pruned, stale_kept = [], []
    running = _fusion_pids() if files else []
    for path in files:
        try:
            if running:
                stale_kept += addins.stale_entries(path, installed)
                continue
            result = addins.prune(path, installed)
        except (OSError, ValueError) as e:
            log.warning(f"Fusion's add-in list {path} was left as it is: {e}")
            continue
        if result["removed"]:
            pruned.append(result)
            for entry in result["removed"]:
                log.success(f"Removed stale fusion_bridge entry {entry['folder']} from {path} "
                            f"(backup: {result['backup']})")
            if result["run_on_startup_kept"]:
                log.success(f"The installed add-in keeps Run on Startup in {path}")
    if stale_kept:
        log.warning(
            f"Fusion is running (pid {', '.join(map(str, running))}), so its add-in list keeps "
            f"{len(stale_kept)} stale fusion_bridge "
            f"entr{'y' if len(stale_kept) == 1 else 'ies'}: "
            + "; ".join(e["folder"] for e in stale_kept)
            + ". They stay idle. Quit Fusion and run setup again to remove them.")
    return pruned, stale_kept


def main(argv: Optional[list[str]] = None) -> int:
    """Entry point for `python -m fuzzydroid_fusion.setup [--dev-link | --copy]`."""
    utf8_output()
    parser = argparse.ArgumentParser(prog="python -m fuzzydroid_fusion.setup")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--dev-link", dest="mode", action="store_const", const=addin_install.DEV_LINK,
                     help="link Fusion's add-in folder to this checkout's add-in instead of copying "
                          "it, so edits load at Fusion's next start (only while editing the add-in)")
    how.add_argument("--copy", dest="mode", action="store_const", const=addin_install.COPY,
                     help="copy the add-in into Fusion's add-in folder (normal mode; turns a dev "
                          "link off)")
    args = parser.parse_args(argv)
    plugin_root_str = (os.environ.get("CLAUDE_PLUGIN_ROOT") or os.environ.get("PLUGIN_ROOT"))
    if not plugin_root_str:
        print("CLAUDE_PLUGIN_ROOT is not set - run this via fusion setup workflow, not directly.")
        return 1
    plugin_root = Path(plugin_root_str)
    result = run_setup(plugin_root=plugin_root, mode=args.mode)
    if result.ok:
        return 0
    return FUSION_RUNNING_EXIT if result.fusion_running else 1


if __name__ == "__main__":
    sys.exit(main())
