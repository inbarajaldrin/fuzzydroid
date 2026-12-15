"""Which Fusion app the macOS platform module starts.

Launch Services keeps the registrations of Fusion versions an update left
behind, whose folders no longer hold the app. These tests build such folders
and replace the Launch Services lookup, so they run on any OS.
"""
import os
import plistlib
import sys
import types
from pathlib import Path

import pytest

from fuzzydroid_fusion.core import macos

FUSION, LAUNCHER = macos.FUSION_BUNDLE_ID, macos.FUSION_LAUNCHER_BUNDLE_ID


def make_app(path: Path, bundle_id: str = FUSION, exe: str = "Autodesk Fusion", script: str = "") -> str:
    (path / "Contents" / "MacOS").mkdir(parents=True)
    with open(path / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": bundle_id, "CFBundleExecutable": exe}, f)
    (path / "Contents" / "MacOS" / exe).write_text(script or "binary")
    return str(path)


def stale_app(path: Path) -> str:
    """What an update leaves of an earlier version: the bundle folder, without its app."""
    (path / "Contents" / "Libraries").mkdir(parents=True)
    return str(path)


def make_launcher(path: Path, dest: Path) -> str:
    script = (f'#!/bin/sh\nrealApp="Autodesk Fusion"\ndestfolder="{dest}"\n'
              f'STREAMERPATH="$destfolder/$realApp.app"\nopen "$STREAMERPATH" --args "$@"\n')
    return make_app(path, LAUNCHER, script=script)


@pytest.fixture
def lookup(monkeypatch, tmp_path):
    """Launch Services' registrations by bundle id, and Autodesk's install folder."""
    registered = {FUSION: [], LAUNCHER: []}
    monkeypatch.setattr(macos, "_registered", lambda bid: list(registered[bid]))
    monkeypatch.setattr(macos, "_webdeploy", lambda: tmp_path / "webdeploy")
    (tmp_path / "webdeploy" / "production").mkdir(parents=True)
    return registered


def version(tmp_path: Path, name: str) -> Path:
    return tmp_path / "webdeploy" / "production" / name / "Autodesk Fusion.app"


class TestResolveApp:
    def test_a_stale_registration_is_skipped(self, lookup, tmp_path):
        stale = stale_app(version(tmp_path, "aaa"))
        good = make_app(version(tmp_path, "bbb"))
        lookup[FUSION] = [stale, good]
        assert macos.resolve_app() == macos.FusionApp(good, FUSION)

    def test_the_app_the_launcher_starts_wins_over_a_newer_registration(self, lookup, tmp_path):
        current = make_app(version(tmp_path, "current"))
        newer = make_app(version(tmp_path, "newer"))
        os.utime(Path(newer) / "Contents" / "Info.plist", (2e9, 2e9))
        lookup[FUSION] = [newer, current]
        lookup[LAUNCHER] = [make_launcher(tmp_path / "Applications" / "Autodesk Fusion.app",
                                          Path(current).parent)]
        assert macos.resolve_app() == macos.FusionApp(current, FUSION)

    def test_the_production_link_names_the_current_app(self, lookup, tmp_path):
        current = make_app(version(tmp_path, "current"))
        newer = make_app(version(tmp_path, "newer"))
        os.utime(Path(newer) / "Contents" / "Info.plist", (2e9, 2e9))
        try:
            os.symlink(current, tmp_path / "webdeploy" / "production" / "Autodesk Fusion.app")
        except OSError as e:  # Windows without the symlink privilege
            pytest.skip(f"cannot make a symlink here: {e}")
        lookup[FUSION] = [newer, current]
        assert macos.resolve_app().path == os.path.realpath(current)

    def test_otherwise_the_newest_complete_app(self, lookup, tmp_path):
        old, new = make_app(version(tmp_path, "old")), make_app(version(tmp_path, "new"))
        os.utime(Path(old) / "Contents" / "Info.plist", (1e9, 1e9))
        lookup[FUSION] = [old, new]
        assert macos.resolve_app().path == new

    def test_the_launcher_itself_when_no_real_app_is_complete(self, lookup, tmp_path):
        launcher = make_launcher(tmp_path / "Applications" / "Autodesk Fusion.app", tmp_path / "gone")
        lookup[LAUNCHER] = [launcher]
        assert macos.resolve_app() == macos.FusionApp(launcher, LAUNCHER)

    def test_an_app_without_its_executable_is_skipped(self, lookup, tmp_path):
        broken = make_app(version(tmp_path, "broken"))
        os.remove(Path(broken) / "Contents" / "MacOS" / "Autodesk Fusion")
        lookup[FUSION] = [broken]
        assert macos.resolve_app() is None
        assert "no executable Contents/MacOS/Autodesk Fusion" in macos.not_installed_message()

    def test_only_stale_registrations_name_what_was_found(self, lookup, tmp_path):
        lookup[FUSION] = [stale_app(version(tmp_path, "aaa")), stale_app(version(tmp_path, "bbb"))]
        assert macos.resolve_app() is None
        msg = macos.not_installed_message()
        assert "No complete Autodesk Fusion app" in msg
        assert all(f"{p} (no Contents/Info.plist)" in msg for p in lookup[FUSION])

    def test_nothing_registered_is_not_installed(self, lookup):
        assert macos.resolve_app() is None
        assert macos.not_installed_message().startswith("Autodesk Fusion is not installed")


def test_a_launch_that_starts_no_process_fails(monkeypatch):
    """Launch Services can report a launch with no process (pid -1); that is a failed launch."""
    class App:
        def processIdentifier(self):
            return -1

    class Config:
        @staticmethod
        def configuration():
            return Config()

        def setActivates_(self, flag):
            pass

    class Workspace:
        @staticmethod
        def sharedWorkspace():
            return Workspace()

        def openApplicationAtURL_configuration_completionHandler_(self, url, cfg, handler):
            handler(App(), None)

    fakes = {
        "AppKit": dict(NSWorkspace=Workspace, NSWorkspaceOpenConfiguration=Config),
        "CoreFoundation": dict(CFRunLoopGetCurrent=lambda: None, CFRunLoopRunInMode=lambda *a: None,
                               CFRunLoopStop=lambda loop: None, kCFRunLoopDefaultMode="default"),
        "Foundation": dict(NSURL=types.SimpleNamespace(fileURLWithPath_=lambda p: p)),
    }
    for name, attrs in fakes.items():
        monkeypatch.setitem(sys.modules, name, types.SimpleNamespace(**attrs))
    with pytest.raises(OSError, match="started no process"):
        macos.open_in_background(macos.FusionApp("/stale/Autodesk Fusion.app", FUSION), timeout=1)
