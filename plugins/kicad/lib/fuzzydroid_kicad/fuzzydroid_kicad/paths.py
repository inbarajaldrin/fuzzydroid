"""Resolve install facts; never store an author's machine paths in the plugin."""

from __future__ import annotations

import os
from pathlib import Path

from fuzzydroid_kicad._common import find_program
from fuzzydroid_kicad.platform import config_dir, default_venv_path, detect_os, venv_python


def runtime_dir() -> Path:
    """Private per-user endpoint directory, shared with the embedded bridge."""
    return config_dir() / "kicad-runtime"


def state_path() -> Path:
    return config_dir() / "kicad.toml"


LINUX_CLI = Path("/usr/bin/kicad-cli")
SYSTEM_FLATPAK_EXPORTS = Path("/var/lib/flatpak/exports/bin")
FLATPAK_APP = "org.kicad.KiCad"
# The major the embedded backend runs on; among side-by-side installs it is picked first.
NATIVE_MAJOR = 10
# An AppImage (type 2) carries this signature at byte 8, whatever the file is called.
APPIMAGE_MAGIC = b"AI\x02"
REMEDY = "rerun setup with --kicad-cli <path to kicad-cli, or to KiCad's .AppImage on Linux>"


class UnsupportedKiCadError(RuntimeError):
    """The only KiCad found is a kind of install the plugin cannot work with."""


def cli_path(explicit: str | None = None) -> Path:
    """kicad-cli from --kicad-cli, KICAD_CLI, setup's record, PATH, then the platform's defaults.

    PATH is searched only through its absolute folders, never the current folder, where
    Windows would otherwise look first for a kicad-cli.exe, .bat or .cmd.
    """
    requested = explicit or os.getenv("KICAD_CLI")
    if requested:
        path = Path(requested).expanduser().resolve()
        if path.is_file():
            return path
        raise FileNotFoundError(f"kicad-cli not found at {path}")
    try:
        recorded = read_state().get("kicad_cli")
    except (OSError, ValueError):
        recorded = None
    if recorded and Path(recorded).is_file():
        return Path(recorded)
    found = find_program("kicad-cli")
    if found:
        return Path(found).resolve()
    platform = detect_os()
    for path in default_locations(platform):
        if path.is_file():
            return path.resolve()
    moved = f"The kicad-cli setup recorded, {recorded}, no longer exists. " if recorded else ""
    if platform == "linux":
        flatpaks = [SYSTEM_FLATPAK_EXPORTS, Path.home() / ".local/share/flatpak/exports/bin"]
        if any((folder / FLATPAK_APP).exists() for folder in flatpaks):
            raise UnsupportedKiCadError(
                moved + "KiCad is installed only as a Flatpak, which the plugin doesn't support: "
                "setup can't run its kicad-cli or load the bridge from its sandboxed settings. "
                "Install KiCad's distribution package or AppImage."
            )
    raise FileNotFoundError(moved + "No kicad-cli found. Install KiCad 10, or " + REMEDY + ".")


def default_locations(platform: str) -> list[Path]:
    if platform == "macos":
        return [Path("/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli")]
    if platform == "linux":
        return [LINUX_CLI]
    # KiCad's installer puts each version in its own folder (9.0, 10.0), for all users
    # under Program Files or for one user under %LOCALAPPDATA%\Programs.
    bases = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "KiCad"]
    if os.environ.get("LOCALAPPDATA"):
        bases.append(Path(os.environ["LOCALAPPDATA"]) / "Programs/KiCad")
    found = [path for base in bases for path in base.glob("*/bin/kicad-cli.exe")]
    return sorted(found, key=_install_rank, reverse=True)


def _install_rank(executable: Path) -> tuple:
    """The newest NATIVE_MAJOR install first, then the newest of the others."""
    name = executable.parent.parent.name
    version = tuple(int(part) for part in name.split(".") if part.isdigit())
    return version[:1] == (NATIVE_MAJOR,), version, name


def is_appimage(executable: Path) -> bool:
    try:
        with open(executable, "rb") as stream:
            header = stream.read(11)
    except OSError:
        return False
    return header[8:11] == APPIMAGE_MAGIC


def cli_command(executable: Path) -> list[str]:
    """Command prefix that runs kicad-cli; KiCad's AppImage runs the tool its first argument names."""
    if is_appimage(executable):
        return [str(executable), "kicad-cli"]
    return [str(executable)]


def plugin_dir(major: int) -> Path:
    platform = detect_os()
    if platform == "macos":
        base = Path.home() / "Library/Preferences/kicad"
    elif platform == "windows":
        base = Path(os.environ["APPDATA"]) / "kicad"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))) / "kicad"
    return base / f"{major}.0/scripting/plugins"


def python_path() -> Path:
    return venv_python(default_venv_path())


def read_state() -> dict:
    import tomllib

    return tomllib.loads(state_path().read_text(encoding="utf-8"))
