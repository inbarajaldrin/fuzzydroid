import os
from pathlib import Path

import pytest

from fuzzydroid_kicad import paths

APPIMAGE_HEADER = b"\x7fELF\x02\x01\x01\x00AI\x02" + bytes(53)


@pytest.fixture
def nothing_on_path(monkeypatch, tmp_path):
    monkeypatch.delenv("KICAD_CLI", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path / "empty-path"))
    monkeypatch.setattr(paths, "read_state", lambda: {})
    monkeypatch.setattr(paths, "default_locations", lambda platform: [])


def executable(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)
    return path


def cli_name() -> str:
    return "kicad-cli.exe" if os.name == "nt" else "kicad-cli"


def install(root: Path, version: str) -> Path:
    executable = root / version / "bin/kicad-cli.exe"
    executable.parent.mkdir(parents=True)
    executable.touch()
    return executable


def windows_installs(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "detect_os", lambda: "windows")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    return tmp_path / "Program Files/KiCad", tmp_path / "Local/Programs/KiCad"


def test_windows_prefers_the_newest_side_by_side_install(tmp_path, monkeypatch):
    machine, _ = windows_installs(tmp_path, monkeypatch)
    install(machine, "9.0")
    newest = install(machine, "10.0")
    assert paths.default_locations("windows")[0] == newest


def test_windows_finds_a_per_user_install(tmp_path, monkeypatch):
    """KiCad's installer, run for the current user only, installs under %LOCALAPPDATA%\\Programs."""
    _, user = windows_installs(tmp_path, monkeypatch)
    per_user = install(user, "10.0")
    assert paths.default_locations("windows") == [per_user]


def test_windows_prefers_kicad_10_to_a_newer_major_beside_it(tmp_path, monkeypatch):
    """The embedded backend runs on KiCad 10 alone; 11 beside it comes after."""
    machine, _ = windows_installs(tmp_path, monkeypatch)
    newer = install(machine, "11.0")
    ten = install(machine, "10.0")
    assert paths.default_locations("windows") == [ten, newer]


def test_an_appimage_is_known_by_its_signature_not_its_name(tmp_path):
    appimage = tmp_path / "KiCad"  # renamed, no .AppImage suffix
    appimage.write_bytes(APPIMAGE_HEADER)
    assert paths.cli_command(appimage) == [str(appimage), "kicad-cli"]
    named_only = tmp_path / "kicad-10.0.9-x86_64.AppImage"
    named_only.write_bytes(b"#!/bin/sh\n")
    assert paths.cli_command(named_only) == [str(named_only)]
    plain = executable(tmp_path / "kicad-cli")
    assert paths.cli_command(plain) == [str(plain)]


def test_a_flatpak_only_kicad_is_refused_by_name(tmp_path, monkeypatch, nothing_on_path):
    monkeypatch.setattr(paths, "detect_os", lambda: "linux")
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(paths, "SYSTEM_FLATPAK_EXPORTS", tmp_path / "var/lib/flatpak/exports/bin")
    exported = tmp_path / ".local/share/flatpak/exports/bin/org.kicad.KiCad"
    exported.parent.mkdir(parents=True)
    exported.touch()
    with pytest.raises(paths.UnsupportedKiCadError, match="Flatpak"):
        paths.cli_path()


def test_without_kicad_the_error_names_the_remedy(tmp_path, monkeypatch, nothing_on_path):
    monkeypatch.setattr(paths, "detect_os", lambda: "linux")
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(paths, "SYSTEM_FLATPAK_EXPORTS", tmp_path / "var/lib/flatpak/exports/bin")
    with pytest.raises(FileNotFoundError, match="--kicad-cli .*AppImage"):
        paths.cli_path()


def test_a_kicad_cli_in_the_current_folder_is_never_used(tmp_path, monkeypatch, nothing_on_path):
    """Windows runs a program in the current folder before PATH's, .bat and .cmd included;
    a relative or empty PATH entry does the same anywhere."""
    folder = tmp_path / "project"
    for name in ["kicad-cli", "kicad-cli.exe", "kicad-cli.bat", "kicad-cli.cmd", "kicad-cli.com"]:
        executable(folder / name, "decoy")
    monkeypatch.chdir(folder)
    monkeypatch.setenv("PATH", os.pathsep.join([".", "", "project", str(tmp_path / "empty")]))
    monkeypatch.setattr(paths, "detect_os", lambda: "linux")
    with pytest.raises(FileNotFoundError, match="No kicad-cli found"):
        paths.cli_path()
    real = executable(tmp_path / "bin" / cli_name())
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(real.parent)]))
    assert paths.cli_path() == real.resolve()


def test_the_kicad_cli_setup_recorded_wins_over_path(tmp_path, monkeypatch, nothing_on_path):
    recorded = executable(tmp_path / "recorded" / cli_name())
    on_path = executable(tmp_path / "bin" / cli_name())
    monkeypatch.setenv("PATH", str(on_path.parent))
    monkeypatch.setattr(paths, "read_state", lambda: {"kicad_cli": str(recorded)})
    assert paths.cli_path() == recorded


def test_a_stale_recorded_kicad_cli_is_skipped(tmp_path, monkeypatch, nothing_on_path):
    """An AppImage update renames the file setup recorded; the search goes on without it."""
    stale = tmp_path / "kicad-10.0.8-x86_64.AppImage"
    monkeypatch.setattr(paths, "read_state", lambda: {"kicad_cli": str(stale)})
    found = executable(tmp_path / "usr/bin/kicad-cli")
    monkeypatch.setattr(paths, "default_locations", lambda platform: [found])
    assert paths.cli_path() == found.resolve()


def test_a_stale_recorded_kicad_cli_with_nothing_else_names_both(
    tmp_path, monkeypatch, nothing_on_path
):
    stale = tmp_path / "kicad-10.0.8-x86_64.AppImage"
    monkeypatch.setattr(paths, "read_state", lambda: {"kicad_cli": str(stale)})
    monkeypatch.setattr(paths, "detect_os", lambda: "linux")
    monkeypatch.setattr(paths.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(paths, "SYSTEM_FLATPAK_EXPORTS", tmp_path / "var/lib/flatpak/exports/bin")
    with pytest.raises(FileNotFoundError) as error:
        paths.cli_path()
    assert str(stale) in str(error.value)
    assert "rerun setup with --kicad-cli" in str(error.value)


def test_an_explicit_kicad_cli_that_is_missing_is_an_error(tmp_path, monkeypatch, nothing_on_path):
    found = executable(tmp_path / "bin" / cli_name())
    monkeypatch.setenv("PATH", str(found.parent))
    with pytest.raises(FileNotFoundError, match="kicad-cli not found at"):
        paths.cli_path(str(tmp_path / "missing"))
