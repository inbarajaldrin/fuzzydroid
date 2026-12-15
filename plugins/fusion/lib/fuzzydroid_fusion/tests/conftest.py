"""Shared test guards and helpers."""
import os
import tempfile
from pathlib import Path

import pytest

from fuzzydroid_fusion import _symlink
from fuzzydroid_fusion.core import addins, bridge, handoff


@pytest.fixture(autouse=True)
def no_real_addin_lists(tmp_path_factory, monkeypatch):
    """No test reads or prunes the Fusion add-in lists of the computer running it."""
    empty = tmp_path_factory.mktemp("no_fusion_folder")
    monkeypatch.setattr(addins, "fusion_folders", lambda platform=None: [empty])


@pytest.fixture(autouse=True)
def no_handoff(monkeypatch):
    """`launch` and `quit` run in the test, even from an ssh login on Windows,
    which would hand them off to the desktop session (see test_handoff)."""
    monkeypatch.setattr(handoff, "needed", lambda: False)


@pytest.fixture(autouse=True)
def no_real_fusion_users(monkeypatch):
    """No test reaches the bridge of an account running Fusion on the computer
    running the tests (on Windows, an administrator would find it)."""
    monkeypatch.setattr(bridge, "_fusion_users", lambda: [])
    monkeypatch.setattr(bridge, "_console_user", lambda: None)
    monkeypatch.setattr(bridge, "_named", lambda sid: sid)


def dir_link(target, link) -> None:
    """Make `link` a link to the folder `target` the way setup does: a symlink,
    or on Windows a junction, which needs no privilege."""
    _symlink.make_directory_link(Path(target), Path(link))


def _can_symlink() -> bool:
    with tempfile.TemporaryDirectory() as d:
        try:
            os.symlink(d, os.path.join(d, "link"), target_is_directory=True)
        except OSError:
            return False
    return True


# Windows lets only a user with the symlink privilege (or Developer Mode)
# make a symlink; tests of symlinks themselves need it.
needs_symlinks = pytest.mark.skipif(not _can_symlink(), reason="this user may not create symlinks")
