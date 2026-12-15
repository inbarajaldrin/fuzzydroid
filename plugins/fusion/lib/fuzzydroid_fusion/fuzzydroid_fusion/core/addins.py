"""The installed copy of the fusion_bridge add-in, and the copies Fusion's add-in list holds.

Setup installs the add-in at ``<AddIns>/fusion_bridge`` (see
core.addin_install) and records that path in the fusion plugin's state file
(`addin_path`); its real folder is the installed copy. Fusion keeps a list of
the scripts and add-ins it knows, ``<Fusion folder>/<user>/JSLoadedScriptsinfo``
(JSON, one entry per script with its ``path``). It lists the add-in folder,
and for a folder reached through a link (a dev link) also its real path; it
keeps an entry after the folder moves or the link changes, and loads every
listed add-in at its start.

An entry for fusion_bridge whose folder is not the installed one is stale.
The add-in never serves from such a folder, so a stale entry costs only an
idle copy, but `doctor` lists them and setup removes them while Fusion is
closed (Fusion holds the list in memory while it runs and writes it back).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fuzzydroid_fusion import _common

PLUGIN_NAME = "fusion"
ADDIN_SCRIPT = "fusion_bridge.py"
LIST_NAME = "JSLoadedScriptsinfo"


def real_folder(path) -> str:
    """`path` with every link and junction resolved."""
    return os.path.realpath(os.fspath(path))


def same_folder(a, b) -> bool:
    """True if `a` and `b` resolve to one folder (case-insensitively on Windows)."""
    return os.path.normcase(real_folder(a)) == os.path.normcase(real_folder(b))


def installed_folder(state: Optional[dict] = None) -> Optional[str]:
    """The real folder of the add-in the state file names (`addin_path`): the
    folder the add-in serves from. None if it names no existing folder."""
    if state is None:
        try:
            state = _common.load_state(PLUGIN_NAME)
        except ValueError:  # tomllib.TOMLDecodeError
            return None
    state = state or {}
    folder = state.get("addin_path")
    if not folder or not os.path.isdir(folder):
        return None
    return real_folder(folder)


def fusion_folders(platform: str = sys.platform) -> list[Path]:
    """The folders holding Fusion's per-user folders, and so its add-in lists."""
    if platform == "win32":
        bases = [os.environ.get("APPDATA"), os.environ.get("LOCALAPPDATA")]
        return [Path(b) / "Autodesk" / "Autodesk Fusion 360" for b in bases if b]
    return [Path.home() / "Library" / "Application Support" / "Autodesk" / "Autodesk Fusion 360"]


def list_files(folders: Optional[list[Path]] = None) -> list[Path]:
    """Every add-in list Fusion keeps, one per user who signed in on this computer."""
    found: list[Path] = []
    for folder in fusion_folders() if folders is None else folders:
        found += sorted(p for p in Path(folder).glob(f"*/{LIST_NAME}") if p.is_file())
    return found


def _decode(raw: bytes) -> tuple[Any, str]:
    for bom, encoding in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if raw.startswith(bom):
            return json.loads(raw.decode(encoding)), encoding
    return json.loads(raw.decode("utf-8")), "utf-8"


def read_list(path: Path) -> tuple[dict, str]:
    """The list's JSON and its encoding. Raises ValueError if it is not a list Fusion wrote."""
    data, encoding = _decode(Path(path).read_bytes())
    if not isinstance(data, dict) or not isinstance(data.get("loadedScripts"), list):
        raise ValueError(f"{path} holds no loadedScripts list")
    return data, encoding


def is_bridge_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and isinstance(entry.get("path"), str) \
        and Path(entry["path"].replace("\\", "/")).name == ADDIN_SCRIPT


def entry_folder(entry: dict) -> str:
    return os.path.dirname(entry["path"])


def stale_entries(path: Path, installed: str) -> list[dict]:
    """The list's fusion_bridge entries whose folder is not the installed copy."""
    data, _ = read_list(path)
    return [_describe(path, e) for e in data["loadedScripts"]
            if is_bridge_entry(e) and not same_folder(entry_folder(e), installed)]


def _describe(path: Path, entry: dict) -> dict:
    folder = entry_folder(entry)
    return {"list": str(path), "folder": folder, "exists": os.path.isdir(folder),
            "run_on_startup": bool(entry.get("runOnStartup"))}


def prune(path: Path, installed: str, now: Optional[datetime] = None) -> dict:
    """Remove the list's stale fusion_bridge entries, keeping every other entry
    as it is and a copy of the list as it was beside it. Run only while Fusion
    is closed: a running Fusion writes its own copy of the list back.

    Run on Startup is kept: if a removed entry had it and no entry left for
    the installed folder does, the installed folder's entries get it, or, with
    none listed, the first such removed entry is kept, moved to the installed
    folder.

    Returns {"list", "removed", "backup", "run_on_startup_kept"}; backup is
    None when nothing was stale.
    """
    path = Path(path)
    data, encoding = read_list(path)
    keep, removed = [], []
    for e in data["loadedScripts"]:
        stale = is_bridge_entry(e) and not same_folder(entry_folder(e), installed)
        (removed if stale else keep).append(e)
    if not removed:
        return {"list": str(path), "removed": [], "backup": None, "run_on_startup_kept": False}
    carried = _keep_run_on_startup(keep, removed, installed)
    stamp = (now or datetime.now()).strftime("%Y%m%dT%H%M%S")
    backup = path.with_name(f"{path.name}.bak-{stamp}")
    shutil.copy2(path, backup)
    data["loadedScripts"] = keep
    tmp = path.with_name(f"{path.name}.tmp")
    tmp.write_bytes(json.dumps(data, indent="\t", ensure_ascii=False).encode(encoding))
    os.replace(tmp, path)
    return {"list": str(path), "removed": [_describe(path, e) for e in removed], "backup": str(backup),
            "run_on_startup_kept": carried}


def _keep_run_on_startup(keep: list, removed: list, installed: str) -> bool:
    """Give the installed folder's entries the Run on Startup a removed entry
    had (see `prune`); True if an entry changed."""
    starting = [e for e in removed if e.get("runOnStartup")]
    ours = [e for e in keep if is_bridge_entry(e)]
    if not starting or any(e.get("runOnStartup") for e in ours):
        return False
    if ours:
        for e in ours:
            e["runOnStartup"] = True
        return True
    keep.append(dict(starting[0], path=f"{Path(installed).as_posix()}/{ADDIN_SCRIPT}"))
    return True


# What to do when the wrong copy serves: `quit` works through any copy, and
# setup run while Fusion is closed leaves only the installed copy listed.
NOT_INSTALLED_REMEDY = (
    "Run `fzd-fusion quit`, re-run the setup workflow while Fusion is closed (it removes the "
    "stale entries from Fusion's add-in list, keeping a backup), then run `fzd-fusion launch`.")
# What to do when the installed copy serves older code: Fusion loads an
# add-in's code only when it starts.
RESTART_REMEDY = ("Run `fzd-fusion quit`, then `fzd-fusion launch`: Fusion loads the installed "
                  "add-in's code when it starts.")


def serving_mismatch(pong: dict, installed: Optional[str]) -> Optional[dict]:
    """None if the copy of the add-in that answered `ping` is the installed one
    and runs the installed files' code; otherwise the typed error saying which
    is not so."""
    if installed is None:
        return {"error": "setup_required",
                "message": "No fusion state file names an existing installed add-in, so the "
                           "installed copy of fusion_bridge is unknown.",
                "remedy": "Run the setup workflow.", "installed_path": None,
                "addin_path": pong.get("addin_path")}
    serving = pong.get("addin_path")
    if not (serving and same_folder(serving, installed)):
        which = (f"the copy in {serving}" if serving else
                 "a copy whose `ping` reports no `addin_path` (an older add-in)")
        return {"error": "bridge_not_installed_copy",
                "message": f"Fusion serves the bridge from {which}, not from the installed add-in "
                           f"in {installed}, so commands would run that copy's code.",
                "remedy": NOT_INSTALLED_REMEDY, "installed_path": installed, "addin_path": serving}
    from fuzzydroid_fusion.core.addin_install import fingerprint

    running, on_disk = pong.get("addin_fingerprint"), fingerprint(installed)
    if running == on_disk:
        return None
    return {"error": "bridge_restart_required",
            "message": "Fusion runs add-in code "
                       + (f"with fingerprint {running}" if running else "that reports no fingerprint")
                       + f", but the installed files in {installed} have fingerprint {on_disk}: "
                       "the add-in changed after Fusion loaded it.",
            "remedy": RESTART_REMEDY, "installed_path": installed, "addin_path": serving,
            "running_fingerprint": running, "installed_fingerprint": on_disk}
