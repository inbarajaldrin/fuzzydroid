"""The installed add-in: a copy or a dev link at AddIns/fusion_bridge, swapped
in whole, never half-written, and never deleting a folder that holds changes."""
import os
import shutil
from pathlib import Path

import pytest

from fuzzydroid_fusion.core import addin_install

ADDIN = Path(__file__).resolve().parents[3] / "addin/fusion_bridge"


def _addin(root: Path, marker: str) -> Path:
    """An add-in folder as a plugin ships it, plus what a checkout gathers."""
    folder = root / "fusion_bridge"
    (folder / "commands" / "bridgeServer" / "__pycache__").mkdir(parents=True)
    (folder / "fusion_bridge.py").write_text(f"# {marker}\n")
    (folder / "fusion_bridge.manifest").write_text("{}")
    (folder / "commands" / "bridgeServer" / "entry.py").write_text(f"VERSION = {marker!r}\n")
    (folder / "commands" / "bridgeServer" / "__pycache__" / "entry.cpython-311.pyc").write_bytes(b"pyc")
    (folder / "commands" / "stray.pyc").write_bytes(b"pyc")
    (folder / ".DS_Store").write_bytes(b"finder")
    return folder


def _files(folder: Path) -> set[str]:
    return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}


def _siblings(path: Path) -> list[str]:
    return sorted(p.name for p in path.parent.iterdir())


def _version(path: Path) -> str:
    return (path / "commands/bridgeServer/entry.py").read_text()


@pytest.fixture
def plugin(tmp_path):
    return {"v1": _addin(tmp_path / "1.0.0", "v1"), "v2": _addin(tmp_path / "1.1.0", "v2"),
            "path": tmp_path / "Fusion" / "API" / "AddIns" / "fusion_bridge",
            "backups": tmp_path / "share" / "fusion" / "addin-backups"}


def install(plugin, which, recorded=None):
    return addin_install.install_copy(plugin[which], plugin["path"], recorded, plugin["backups"])


class TestCopy:
    def test_copies_only_what_the_addin_needs(self, plugin):
        done = install(plugin, "v1")
        assert done.path == plugin["path"] and addin_install.mode(done.path) == addin_install.COPY
        assert _files(done.path) == {"fusion_bridge.py", "fusion_bridge.manifest",
                                     "commands/bridgeServer/entry.py"}
        assert _siblings(done.path) == ["fusion_bridge"]
        assert done.digest == addin_install.digest(done.path) and done.notes == []

    def test_an_update_replaces_an_unchanged_copy_whole(self, plugin):
        first = install(plugin, "v1")
        (plugin["path"] / "commands" / "bridgeServer" / "__pycache__").mkdir()  # Fusion ran it
        (plugin["v2"] / "fusion_bridge.manifest").unlink()  # a file the new version dropped
        done = install(plugin, "v2", first.digest)
        assert _files(plugin["path"]) == {"fusion_bridge.py", "commands/bridgeServer/entry.py"}
        assert "v2" in _version(plugin["path"])
        assert _siblings(plugin["path"]) == ["fusion_bridge"] and done.notes == []
        assert not plugin["backups"].exists()

    @pytest.mark.parametrize("recorded", ["edited", None])
    def test_a_copy_with_changes_of_its_own_is_kept_not_deleted(self, plugin, recorded):
        """A folder at AddIns/fusion_bridge that setup did not leave as it is
        (edited by hand, or not put there by setup at all) is backed up."""
        first = install(plugin, "v1")
        (plugin["path"] / "fusion_bridge.py").write_text("# the user's edit\n")
        done = install(plugin, "v2", first.digest if recorded else None)
        [kept] = list(plugin["backups"].iterdir())
        assert (kept / "fusion_bridge.py").read_text() == "# the user's edit\n"
        assert str(kept) in done.notes[0]
        assert "v2" in _version(plugin["path"]) and _siblings(plugin["path"]) == ["fusion_bridge"]

    def test_hidden_files_added_to_the_copy_are_kept_not_deleted(self, plugin):
        """A .git folder or a .env file in the installed add-in is not setup's:
        the folder holding them is backed up whole."""
        first = install(plugin, "v1")
        (plugin["path"] / ".git").mkdir()
        (plugin["path"] / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
        (plugin["path"] / ".env").write_text("TOKEN=secret\n")
        done = install(plugin, "v2", first.digest)
        [kept] = list(plugin["backups"].iterdir())
        assert (kept / ".git" / "HEAD").read_text() == "ref: refs/heads/main\n"
        assert (kept / ".env").read_text() == "TOKEN=secret\n"
        assert str(kept) in done.notes[0] and "v2" in _version(plugin["path"])

    def test_bytecode_fusion_wrote_is_no_change(self, plugin):
        first = install(plugin, "v1")
        (plugin["path"] / "__pycache__").mkdir()
        (plugin["path"] / "__pycache__" / "fusion_bridge.cpython-312.pyc").write_bytes(b"pyc")
        install(plugin, "v2", first.digest)
        assert not plugin["backups"].exists()

    def test_a_source_without_the_addin_is_refused(self, plugin, tmp_path):
        (tmp_path / "empty").mkdir()
        with pytest.raises(addin_install.AddinInstallError, match="holds no fusion_bridge.py") as e:
            addin_install.install_copy(tmp_path / "empty", plugin["path"], None, plugin["backups"])
        assert e.value.remedy
        assert not plugin["path"].exists()


class TestFingerprint:
    def test_it_covers_the_python_files_only(self, plugin):
        before = addin_install.fingerprint(plugin["v1"])
        (plugin["v1"] / "fusion_bridge.manifest").write_text('{"changed": 1}')
        (plugin["v1"] / "commands" / "bridgeServer" / "__pycache__" / "x.pyc").write_bytes(b"other")
        assert addin_install.fingerprint(plugin["v1"]) == before
        (plugin["v1"] / "commands" / "bridgeServer" / "entry.py").write_text("VERSION = 'edited'\n")
        assert addin_install.fingerprint(plugin["v1"]) != before

    def test_a_copy_and_a_link_have_the_source_fingerprint(self, plugin):
        install(plugin, "v1")
        assert addin_install.fingerprint(plugin["path"]) == addin_install.fingerprint(plugin["v1"])
        addin_install.install_link(plugin["v2"], plugin["path"], None, plugin["backups"])
        assert addin_install.fingerprint(plugin["path"]) == addin_install.fingerprint(plugin["v2"])

    def test_the_addins_own_algorithm_matches(self, monkeypatch):
        """The add-in hashes its own folder with its own copy of the algorithm."""
        from tests.test_addin_lifecycle import load_addin

        addin = load_addin(monkeypatch)
        assert addin._FINGERPRINT == addin_install.fingerprint(ADDIN)
        assert addin._pong()["addin_fingerprint"] == addin._FINGERPRINT


class TestInterrupted:
    def test_a_copy_interrupted_midway_leaves_the_previous_install_whole(self, plugin, monkeypatch):
        first = install(plugin, "v1")
        before = {f: (plugin["path"] / f).read_bytes() for f in _files(plugin["path"])}
        real_copy2 = shutil.copy2
        copied = []

        def copy_then_die(src, dst, **kw):
            if copied:
                raise KeyboardInterrupt  # setup killed after one file
            copied.append(dst)
            return real_copy2(src, dst, **kw)

        monkeypatch.setattr(shutil, "copy2", copy_then_die)
        with pytest.raises(KeyboardInterrupt):
            install(plugin, "v2", first.digest)
        assert {f: (plugin["path"] / f).read_bytes() for f in _files(plugin["path"])} == before
        assert any(n.startswith(".fusion_bridge.new-") for n in _siblings(plugin["path"]))
        monkeypatch.setattr(shutil, "copy2", real_copy2)
        install(plugin, "v2", first.digest)  # the next setup
        assert "v2" in _version(plugin["path"])
        assert _siblings(plugin["path"]) == ["fusion_bridge"]

    def test_a_failed_copy_raises_and_keeps_the_previous_install(self, plugin, monkeypatch):
        first = install(plugin, "v1")

        def disk_full(*a, **k):
            raise OSError(28, "No space left on device")

        monkeypatch.setattr(shutil, "copy2", disk_full)
        with pytest.raises(addin_install.AddinInstallError, match="No space left"):
            install(plugin, "v2", first.digest)
        assert "v1" in _version(plugin["path"]) and _siblings(plugin["path"]) == ["fusion_bridge"]

    def test_stopped_between_the_two_renames_the_next_setup_restores_first(self, plugin):
        install(plugin, "v1")
        old = plugin["path"].with_name(".fusion_bridge.old-20260101T000000000000-1")
        os.rename(plugin["path"], old)  # the previous install set aside, the new one not yet in
        shutil.copytree(plugin["v2"], plugin["path"].with_name(".fusion_bridge.new-20260101T000000000000-1"))
        assert addin_install.recover(plugin["path"], plugin["backups"]) == []
        assert "v1" in _version(plugin["path"])
        assert _siblings(plugin["path"]) == ["fusion_bridge"]

    def test_if_the_new_copy_cannot_take_its_place_the_previous_one_goes_back(self, plugin, monkeypatch):
        """On Windows a running Fusion can hold files of the installed add-in open."""
        first = install(plugin, "v1")
        real_rename = os.rename

        def refuse_staging(src, dst):
            if Path(src).name.startswith(".fusion_bridge.new-"):
                raise PermissionError(13, "in use")
            return real_rename(src, dst)

        monkeypatch.setattr(os, "rename", refuse_staging)
        with pytest.raises(addin_install.AddinInstallError, match="in use") as e:
            install(plugin, "v2", first.digest)
        assert "previous install is back" in e.value.message and "Quit Fusion" in e.value.remedy
        assert "v1" in _version(plugin["path"]) and _siblings(plugin["path"]) == ["fusion_bridge"]

    def test_a_held_install_that_cannot_be_moved_aside_changes_nothing(self, plugin, monkeypatch):
        first = install(plugin, "v1")
        real_rename = os.rename

        def refuse_installed(src, dst):
            if Path(src) == plugin["path"]:
                raise PermissionError(13, "The process cannot access the file")
            return real_rename(src, dst)

        monkeypatch.setattr(os, "rename", refuse_installed)
        with pytest.raises(addin_install.AddinInstallError, match="Nothing was changed") as e:
            install(plugin, "v2", first.digest)
        assert "`fzd-fusion quit`" in e.value.remedy
        assert "v1" in _version(plugin["path"]) and _siblings(plugin["path"]) == ["fusion_bridge"]

    def test_a_double_rename_failure_names_where_the_previous_install_is(self, plugin, monkeypatch):
        """The new copy cannot take the place, and the previous one cannot go
        back either: the error says where it is, and the next setup puts it back."""
        first = install(plugin, "v1")
        real_rename = os.rename

        def refuse_both(src, dst):
            if Path(dst) == plugin["path"]:
                raise PermissionError(13, "in use")
            return real_rename(src, dst)

        monkeypatch.setattr(os, "rename", refuse_both)
        with pytest.raises(addin_install.AddinInstallError) as e:
            install(plugin, "v2", first.digest)
        [old] = [n for n in _siblings(plugin["path"]) if n.startswith(".fusion_bridge.old-")]
        assert old in e.value.message and "finds no add-in" in e.value.message
        assert "Run setup again" in e.value.remedy and old in e.value.remedy
        assert "v1" in _version(plugin["path"].with_name(old))  # nothing was deleted
        monkeypatch.setattr(os, "rename", real_rename)
        install(plugin, "v2", first.digest)  # the next setup: puts v1 back, then replaces it
        assert "v2" in _version(plugin["path"])
        assert _siblings(plugin["path"]) == ["fusion_bridge"]

    def test_an_undeletable_old_install_never_blocks_a_later_setup(self, plugin, monkeypatch):
        """A replaced install Fusion still holds (Windows) stays beside the new
        one under a name of its own; every later setup still works."""
        first = install(plugin, "v1")
        real_rmtree = shutil.rmtree

        def held(path, *a, **k):
            if Path(path).name.startswith(".fusion_bridge.old-"):
                raise PermissionError(13, "in use")
            return real_rmtree(path, *a, **k)

        def cannot_move(*a, **k):
            raise PermissionError(13, "in use")

        monkeypatch.setattr(shutil, "rmtree", held)
        second = install(plugin, "v2", first.digest)
        assert "could not be removed" in second.notes[0] and "Quit Fusion" in second.notes[0]
        monkeypatch.setattr(shutil, "move", cannot_move)
        for _ in range(2):
            again = install(plugin, "v1", second.digest)
            assert "v1" in _version(plugin["path"]) and again.notes
            second = install(plugin, "v2", again.digest)
            assert "v2" in _version(plugin["path"])
        monkeypatch.undo()
        install(plugin, "v2", second.digest)  # once Fusion lets go
        assert _siblings(plugin["path"]) == ["fusion_bridge"]


class TestDevLink:
    def test_links_to_the_checkout(self, plugin):
        done = addin_install.install_link(plugin["v1"], plugin["path"], None, plugin["backups"])
        assert addin_install.mode(done.path) == addin_install.DEV_LINK and done.digest is None
        assert os.path.realpath(done.path) == os.path.realpath(plugin["v1"])
        (plugin["v1"] / "fusion_bridge.py").write_text("# edited\n")  # an edit shows at once
        assert (done.path / "fusion_bridge.py").read_text() == "# edited\n"

    def test_on_and_off_never_touch_the_checkout(self, plugin):
        first = install(plugin, "v2")
        addin_install.install_link(plugin["v1"], plugin["path"], first.digest, plugin["backups"])  # on
        assert _siblings(plugin["path"]) == ["fusion_bridge"]
        install(plugin, "v2")  # off
        assert addin_install.mode(plugin["path"]) == addin_install.COPY
        assert "v2" in _version(plugin["path"])
        assert (plugin["v1"] / "commands/bridgeServer/entry.py").is_file()  # the checkout is whole
        assert (plugin["v1"] / ".DS_Store").is_file()
        assert _siblings(plugin["path"]) == ["fusion_bridge"] and not plugin["backups"].exists()

    def test_mode_of_a_missing_install_is_none(self, plugin):
        assert addin_install.mode(plugin["path"]) is None
