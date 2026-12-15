"""Cross-platform directory symlink / junction helper.

On macOS / Linux: uses `os.symlink` directly.
On Windows: creates a directory junction through the Windows API (no admin required).

If the target path already exists as a real directory (not a symlink or junction),
it is backed up to `<target>.bak-<timestamp>` before the symlink is created.
"""
from __future__ import annotations

import os
import stat
from datetime import datetime
from pathlib import Path
from typing import Optional

from fuzzydroid_fusion._common import detect_os

__all__ = [
    "SymlinkError",
    "create_directory_symlink",
    "is_directory_link",
    "make_directory_link",
    "remove_directory_link",
]

# Reparse tag of a directory junction; `stat` defines it on every platform since 3.8.
_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


class SymlinkError(RuntimeError):
    """Raised when symlink / junction creation fails."""


def is_directory_link(path) -> bool:
    """True if `path` is a symlink or a Windows directory junction (without following it).

    `os.path.islink` and `Path.is_symlink` return False for a junction, and
    `os.path.isjunction` only exists from Python 3.12, while this package supports
    3.11. On 3.11 a junction is recognised by its reparse tag from `os.lstat`.
    """
    p = os.fspath(path)
    if os.path.islink(p):
        return True
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        return isjunction(p)
    try:
        st = os.lstat(p)
    except OSError:
        return False
    return getattr(st, "st_reparse_tag", None) == _IO_REPARSE_TAG_MOUNT_POINT


def remove_directory_link(path) -> None:
    """Remove a symlink or junction itself, never the directory it points at.

    On Windows a junction or directory symlink is removed with rmdir, which deletes
    only the link; os.unlink refuses it. On POSIX a symlink is removed with unlink.
    """
    if os.name == "nt":
        os.rmdir(os.fspath(path))
    else:
        os.unlink(os.fspath(path))


def create_directory_symlink(source: Path, target: Path) -> Optional[Path]:
    """Create `target` as a symlink (or junction on Windows) pointing at `source`.

    If `target` already exists as a real directory, it is renamed to
    `<target>.bak-<YYYYMMDD-HHMMSS>` before the symlink is created. The backup
    path is returned so callers can report it or offer recovery.

    Recovery: if a crash occurs between the backup rename and the symlink
    creation, the original directory is intact under the backup name. Rename
    it back manually or re-run setup.

    Returns the backup path if an existing non-symlink target was backed up,
    otherwise None.

    Raises:
        FileNotFoundError: if `source` does not exist
        NotADirectoryError: if `source` is not a directory
        SymlinkError: if creation fails or the post-creation check fails
    """
    source = Path(source)
    target = Path(target)

    if not source.exists():
        raise FileNotFoundError(f"Source does not exist: {source}")
    if not source.is_dir():
        raise NotADirectoryError(f"Source is not a directory: {source}")

    backup: Optional[Path] = None

    # Use os.path.lexists so we detect symlinks (even broken ones) without
    # following them, and without touching Path.exists (which tests may patch).
    target_str = os.fspath(target)
    if os.path.lexists(target_str):
        if is_directory_link(target_str):
            # Existing symlink/junction — safe to remove and replace
            remove_directory_link(target_str)
        else:
            # Real directory — back it up
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup = target.with_name(f"{target.name}.bak-{timestamp}")
            target.rename(backup)

    target.parent.mkdir(parents=True, exist_ok=True)
    make_directory_link(source, target)

    if not (target.exists() and is_directory_link(target)):
        raise SymlinkError(
            "Symlink creation appeared to succeed but target is not a symlink or "
            f"junction: {target}"
        )

    return backup


def make_directory_link(source: Path, target: Path) -> None:
    """Create `target` as a symlink to the folder `source` (a junction on Windows).
    `target` must not exist."""
    if detect_os() == "windows":
        _create_windows_junction(source, target)
    else:
        # target_is_directory is a no-op on POSIX; kept for clarity
        os.symlink(source, target, target_is_directory=True)


def _create_windows_junction(source: Path, target: Path) -> None:
    """Create the junction `target` to the folder `source` (no admin needed),
    through the Windows API, so no shell reads either path."""
    import _winapi

    try:
        _winapi.CreateJunction(os.path.abspath(source), os.path.abspath(target))
    except OSError as e:
        raise SymlinkError(f"the junction {target} -> {source} could not be made: {e}") from e
