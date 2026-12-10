#!/usr/bin/env python3
"""Privacy: what counts as a path of the build machine, and what is a safe relative reference.

A viewer output is shared, so nothing in it may name where its sources lived. One rule decides
that everywhere: `machine_path_in`. The emitted spec and capture receipts are checked with
`assert_no_source_paths`, a fact sheet and its resources with `assert_private`, and converted
GLBs are scrubbed with `scrub_glb_strings`. A reference the output itself resolves (an asset
URI, a spec target, a drawing resource) must pass `is_safe_relative`.
"""

from __future__ import annotations

import re
from pathlib import Path, PureWindowsPath
from typing import Any, Iterator

from errors import RenderRefusal, refuse

STAGE = "privacy-check"
# Keys of the source form that name files; none may survive into an output.
SOURCE_ONLY_KEYS = frozenset({"path", "packageRoots", "spec", "sourcePath", "source"})

# First segments that make "/a/b" a filesystem path on common systems rather than a name.
_PATH_ROOTS = {
    "applications", "cygdrive", "data", "etc", "home", "library", "media", "mnt", "net", "nix",
    "opt", "private", "root", "run", "scratch", "srv", "system", "tmp", "users", "usr", "var",
    "volumes", "workspace", "workspaces",
}
_SEGMENT = r"[^\s\"'<>|*?/\\]+"
# Two or more segments, starting where a path can start (not inside a word, URL or relative path).
_POSIX_PATH_RE = re.compile(rf"(?<![\w.~\-/\\:])/({_SEGMENT})/({_SEGMENT})")
_OTHER_PATH_RES = (
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\\/]"),   # C:\Users or C:/Users
    re.compile(r"\\\\[^\s\\]+\\[^\s\\]"),                    # \\server\share
    re.compile(r"(?i)(?<![\w])file:/"),                      # file:// URIs
    re.compile(r"(?<![\w~/])~[\w.-]*[/\\][^\s/\\]"),         # ~/x, ~\x or ~user/x
)
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def machine_path_in(text: str) -> bool:
    """True when text holds a path of this machine or one shaped like a real OS path.

    A lone leading slash is not enough: ROS frames and topics ("/tf frame tool0", "/base_link
    clearance", "/robot1/base_link") are names. A path needs two segments AND either a common
    OS root (/Users/..., /home/..., /private/var/..., /tmp/...) or a first two segments that
    exist on this machine. The home directory is refused wherever it appears; so are drive
    letters, UNC shares, file: URIs and ~-relative paths.
    """
    home = str(Path.home())
    for spelling in {home, str(Path(home).resolve())}:
        if len(spelling) > 1 and spelling in text:
            return True
    if any(pattern.search(text) for pattern in _OTHER_PATH_RES):
        return True
    for match in _POSIX_PATH_RE.finditer(text):
        first, second = match.group(1), match.group(2)
        if first.lower() in _PATH_ROOTS:
            return True
        try:
            if Path(f"/{first}/{second}").exists():
                return True
        except ValueError:
            continue    # a NUL byte: no path of any machine
        except OSError:
            return True  # exists() answers absent itself; this is a path it could not rule out (EACCES)
    return False


def _strings(value: Any, where: str) -> Iterator[tuple[str, str]]:
    """Every string in a JSON value, keys included, with where it sits."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _strings(key, f"{where}.{key}")
            yield from _strings(item, f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _strings(item, f"{where}[{index}]")
    elif isinstance(value, str):
        yield where, value


def assert_private(value: Any, *, where: str, remedy: str = "") -> None:
    """Refuse any string (key or value) in `value` that is a machine path."""
    for at, text in _strings(value, where):
        if machine_path_in(text):
            refuse("SPEC_INVALID", STAGE, f"Absolute path leaked at {at}.", remedy)


def assert_no_source_paths(value: Any, *, where: str = "root") -> None:
    """An output document is private: no source-only key and no machine path, in keys or values."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key in SOURCE_ONLY_KEYS:
                raise RenderRefusal("SPEC_INVALID", STAGE, f"Source-only key {key!r} leaked at {where}.")
            if isinstance(key, str) and machine_path_in(key):
                raise RenderRefusal("SPEC_INVALID", STAGE, f"Absolute path leaked in a key at {where}.")
            assert_no_source_paths(item, where=f"{where}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            assert_no_source_paths(item, where=f"{where}[{index}]")
    elif isinstance(value, str) and machine_path_in(value):
        raise RenderRefusal("SPEC_INVALID", STAGE, f"Absolute path leaked at {where}.")


def scrub_glb_strings(document: dict[str, Any]) -> None:
    """Make a glTF JSON document private in place.

    Drops every `extras` object (free-form exporter data; the viewer never reads it) and reduces
    any string holding a machine path to its last path component. Numbers, structure and
    extensions such as TM_brep_faces are kept.
    """

    def scrub(value: Any) -> Any:
        if isinstance(value, dict):
            value.pop("extras", None)
            for key, item in list(value.items()):
                value[key] = scrub(item)
            return value
        if isinstance(value, list):
            return [scrub(item) for item in value]
        if isinstance(value, str) and machine_path_in(value):
            return PureWindowsPath(re.sub(r"(?i)^file:/*", "", value)).name or "unnamed"
        return value

    scrub(document)


def is_safe_relative(value: Any) -> bool:
    """A non-empty, forward-slash reference that stays inside the folder it is resolved from.

    Refused: absolute paths, `~`, drive letters and URI schemes, backslashes, NUL, and `..`
    segments.
    """
    if not isinstance(value, str) or not value or "\\" in value or "\0" in value:
        return False
    if value.startswith(("/", "~")) or _SCHEME_RE.match(value):
        return False
    return ".." not in value.split("/")


def contained(base: Path, relative: str) -> Path | None:
    """`relative` resolved under `base` (links followed), or None when it is unsafe or leaves `base`."""
    if not is_safe_relative(relative):
        return None
    root = Path(base).resolve()
    target = (root / relative).resolve()
    return target if target == root or root in target.parents else None
