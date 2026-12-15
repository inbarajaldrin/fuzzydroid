"""The installed fusion_bridge add-in: the folder in Fusion's add-ins folder
that Fusion loads it from.

Setup installs the add-in straight into Fusion's add-ins folder, as
``<AddIns>/fusion_bridge``, in one of two modes:

- ``copy`` (normal): a copy of the plugin's add-in, replaced as a whole by
  each setup. Fusion's add-in list holds this one folder.
- ``dev-link``: a link to a checkout's add-in folder, for editing the add-in;
  Fusion loads the checkout's code at its next start. Fusion's add-in list
  holds the link and the checkout behind it.

A new install is built beside the installed one in a hidden folder and
swapped in by two renames, so an interrupted setup leaves the previous
install whole: at worst it sits renamed beside it, and the next setup puts it
back first. The previous install is deleted only when that loses nothing: a
link, or a copy whose files are still those setup put there (its `digest` of
every file but bytecode, hidden ones too, recorded in the state file). Any
other folder is moved to the backup folder instead.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from fuzzydroid_fusion import _common, _symlink

PLUGIN_NAME = "fusion"
ADDIN_NAME = "fusion_bridge"
ADDIN_SCRIPT = "fusion_bridge.py"
COPY, DEV_LINK = "copy", "dev-link"
MODES = (COPY, DEV_LINK)

# Not part of the add-in: bytecode Python writes beside the sources.
BYTECODE = ("__pycache__", "*.pyc", "*.pyo")
# Never copied from the plugin, nor part of the fingerprint: bytecode, and
# hidden files (editor, Finder and VCS leftovers).
IGNORED = BYTECODE + (".*",)
_IGNORE = shutil.ignore_patterns(*IGNORED)

QUIT_FUSION_REMEDY = ("Quit Fusion (`fzd-fusion quit`) and close any other program that has files "
                      "of the add-in open; then run setup again.")


class AddinInstallError(RuntimeError):
    """The add-in could not be installed; `remedy` says what to do."""

    def __init__(self, message: str, remedy: str):
        super().__init__(message)
        self.message = message
        self.remedy = remedy


@dataclass
class Installed:
    """An install that took place: where, its digest (a copy's), and what the
    caller must tell the user about leftovers it could not tidy."""
    path: Path
    digest: Optional[str] = None
    notes: list = field(default_factory=list)


def backup_dir() -> Path:
    """Where a replaced add-in folder that holds changes of its own is kept."""
    return _common.plugin_venv_path(PLUGIN_NAME).parent / "addin-backups"


# ── What is installed ────────────────────────────────────────────────────────


def _files(folder, wanted: Callable[[str], bool],
           ignored: tuple = IGNORED) -> list[tuple[str, str]]:
    """(path relative to `folder` with "/" separators, full path) of each file
    `wanted` accepts, sorted, leaving out the names `ignored` matches."""
    def left_out(name: str) -> bool:
        return any(fnmatch.fnmatch(name, pattern) for pattern in ignored)

    root = os.path.realpath(os.fspath(folder))
    found = []
    for here, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not left_out(d)]
        for name in names:
            if not left_out(name) and wanted(name):
                full = os.path.join(here, name)
                found.append((os.path.relpath(full, root).replace(os.sep, "/"), full))
    return sorted(found)


def _hash(files: list[tuple[str, str]]) -> str:
    h = hashlib.sha256()
    for rel, full in files:
        with open(full, "rb") as f:
            h.update(rel.encode("utf-8") + b"\0" + f.read() + b"\0")
    return h.hexdigest()[:16]


def fingerprint(folder) -> str:
    """A hash of the add-in's Python files: their paths and bytes, in a stable
    order. The add-in computes the same of its own folder when Fusion loads
    it and reports it in `ping`, so a difference means Fusion runs other code
    than the installed files."""
    return _hash(_files(folder, lambda name: name.endswith(".py")))


def digest(folder) -> str:
    """A hash of every file of the add-in folder but bytecode, hidden ones
    too: anything added (a .git folder, a .env file) changes it."""
    return _hash(_files(folder, lambda name: True, BYTECODE))


def mode(path) -> Optional[str]:
    """`dev-link` if `path` is a link, `copy` if it is a folder, None if absent."""
    if _symlink.is_directory_link(path):
        return DEV_LINK
    if os.path.isdir(path):
        return COPY
    return None


# ── Swapping an install in ───────────────────────────────────────────────────


def _stamp() -> str:
    return f"{datetime.now().strftime('%Y%m%dT%H%M%S%f')}-{os.getpid()}"


def _beside(path: Path, kind: str) -> Path:
    """A hidden sibling of `path` for a new (`new`) or replaced (`old`) install.
    Each gets a name of its own, so a leftover never blocks a later setup.
    Fusion never loads it: an add-in folder must be named like its script."""
    return path.with_name(f".{path.name}.{kind}-{_stamp()}")


def _leftovers(path: Path, kind: str) -> list[Path]:
    """The hidden siblings of `path` of one kind, oldest first."""
    return sorted(path.parent.glob(f".{path.name}.{kind}-*"))


def _remove(path: Path) -> None:
    """Remove a link (never what it points at) or a folder, if present."""
    p = os.fspath(path)
    if _symlink.is_directory_link(p):
        _symlink.remove_directory_link(p)
    elif os.path.isdir(p):
        shutil.rmtree(p)
    elif os.path.lexists(p):
        os.unlink(p)


def _back_up(folder: Path, backups: Path) -> Path:
    backups.mkdir(parents=True, exist_ok=True)
    target = backups / f"{ADDIN_NAME}-{_stamp()}"
    shutil.move(os.fspath(folder), os.fspath(target))
    return target


def set_aside(previous: Path, recorded_digest: Optional[str], backups: Path) -> list[str]:
    """Dispose of a replaced install: a link or an unchanged copy is removed;
    a folder holding anything else is moved to `backups`. Returns notes for
    the user; nothing is ever deleted that setup did not put there."""
    try:
        if _symlink.is_directory_link(previous) or (
                recorded_digest is not None and digest(previous) == recorded_digest):
            _remove(previous)
            return []
        kept = _back_up(previous, backups)
        return [f"The replaced add-in folder held files setup had not put there, so it was kept "
                f"at {kept}."]
    except OSError as e:
        return [f"The replaced add-in folder {previous} could not be removed or backed up ({e}); "
                f"it stays there, where Fusion never loads it. {QUIT_FUSION_REMEDY}"]


def recover(path: Path, backups: Path) -> list[str]:
    """Finish what an interrupted setup left beside `path`: put the newest
    replaced install back if the swap stopped between its two renames, drop
    half-built new ones, and set every other replaced install aside (to
    `backups`: whether it held changes is no longer known). Returns notes for
    the user; raises AddinInstallError if no install can be put back."""
    notes = []
    olds = _leftovers(path, "old")
    if olds and not os.path.lexists(path):
        newest = olds.pop()
        try:
            os.rename(newest, path)
        except OSError as e:
            raise AddinInstallError(
                f"No add-in is installed at {path}, and the previous install, set aside at "
                f"{newest}, could not be put back: {e}.",
                f"{QUIT_FUSION_REMEDY} If it fails the same way, rename {newest} to {path}.")
    for half_built in _leftovers(path, "new"):
        try:
            _remove(half_built)
        except OSError as e:
            notes.append(f"A half-built add-in folder {half_built} could not be removed ({e}); "
                         f"Fusion never loads it. {QUIT_FUSION_REMEDY}")
    for old in olds:
        notes += set_aside(old, None, backups)
    return notes


def _swap_in(staging: Path, path: Path) -> Optional[Path]:
    """Make `staging` the install at `path`; return where the previous install
    was set aside (None if there was none). If the new install cannot take
    its place, the previous one goes back; if that fails too, the error names
    where it is, and the next setup puts it back first."""
    previous = None
    if os.path.lexists(path):
        previous = _beside(path, "old")
        try:
            os.rename(path, previous)
        except OSError as e:
            raise AddinInstallError(f"The installed add-in {path} could not be replaced: {e}. "
                                    "Nothing was changed.", QUIT_FUSION_REMEDY)
    try:
        os.rename(staging, path)
    except OSError as e:
        if previous is None:
            raise AddinInstallError(f"The add-in could not be moved into {path}: {e}.",
                                    QUIT_FUSION_REMEDY)
        try:
            os.rename(previous, path)
        except OSError as back:
            raise AddinInstallError(
                f"The add-in could not be moved into {path} ({e}), and the previous install could "
                f"not be put back from {previous} ({back}): Fusion finds no add-in until it is.",
                f"Run setup again: it first puts {previous} back. {QUIT_FUSION_REMEDY}")
        raise AddinInstallError(f"The add-in could not be moved into {path}: {e}. The previous "
                                "install is back in place.", QUIT_FUSION_REMEDY)
    return previous


def _install(build: Callable[[Path, Path], None], source: Path, path: Path,
             recorded_digest: Optional[str], backups: Path) -> Installed:
    """Build the new install beside `path` with `build(source, staging)`, swap
    it in, and set the previous one aside."""
    if not (source / ADDIN_SCRIPT).is_file():
        raise AddinInstallError(f"{source} holds no {ADDIN_SCRIPT}.",
                                "Run setup from a complete copy of the plugin.")
    path.parent.mkdir(parents=True, exist_ok=True)
    notes = recover(path, backups)
    staging = _beside(path, "new")
    try:
        build(source, staging)
        previous = _swap_in(staging, path)
    except (OSError, shutil.Error, _symlink.SymlinkError, AddinInstallError) as e:
        try:
            if os.path.lexists(staging):
                _remove(staging)
        except OSError:
            pass  # a half-built folder Fusion never loads; the next setup removes it
        if isinstance(e, AddinInstallError):
            raise
        raise AddinInstallError(f"The add-in could not be built at {staging}: {e}. Nothing was "
                                "changed.", "Fix what the error names, then run setup again.") from e
    if previous is not None:
        notes += set_aside(previous, recorded_digest, backups)
    return Installed(path=path, digest=digest(path) if mode(path) == COPY else None, notes=notes)


def _copy_addin(source: Path, staging: Path) -> None:
    shutil.copytree(source, staging, ignore=_IGNORE, copy_function=shutil.copy2)


def install_copy(source, path, recorded_digest: Optional[str] = None,
                 backups: Optional[Path] = None) -> Installed:
    """Install a copy of the add-in folder `source` at `path`. `recorded_digest`
    is the digest setup recorded for the copy it replaces."""
    return _install(_copy_addin, Path(source), Path(path), recorded_digest,
                    Path(backups or backup_dir()))


def install_link(source, path, recorded_digest: Optional[str] = None,
                 backups: Optional[Path] = None) -> Installed:
    """Install `path` as a link to the add-in folder `source` (a checkout's)."""
    return _install(_symlink.make_directory_link, Path(source).resolve(), Path(path),
                    recorded_digest, Path(backups or backup_dir()))
