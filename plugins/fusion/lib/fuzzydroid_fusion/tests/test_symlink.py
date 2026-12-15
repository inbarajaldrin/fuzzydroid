"""Tests for fuzzydroid_fusion._symlink."""
import os
import sys
import types
from pathlib import Path
from unittest.mock import patch

import pytest

from fuzzydroid_fusion import _symlink as fd_symlink
from tests.conftest import needs_symlinks


class TestCreateDirectorySymlink:
    @needs_symlinks
    def test_macos_uses_os_symlink(self, tmp_path):
        source = tmp_path / "source"
        source.mkdir()
        (source / "marker.txt").write_text("hello")

        target = tmp_path / "link"

        with patch("platform.system", return_value="Darwin"):
            fd_symlink.create_directory_symlink(source, target)

        assert target.is_symlink()
        assert (target / "marker.txt").read_text() == "hello"

    @needs_symlinks
    def test_target_already_exists_as_symlink_is_replaced(self, tmp_path):
        source_a = tmp_path / "a"
        source_a.mkdir()
        (source_a / "a.txt").write_text("a")

        source_b = tmp_path / "b"
        source_b.mkdir()
        (source_b / "b.txt").write_text("b")

        target = tmp_path / "link"

        with patch("platform.system", return_value="Darwin"):
            fd_symlink.create_directory_symlink(source_a, target)
            fd_symlink.create_directory_symlink(source_b, target)

        assert target.is_symlink()
        assert (target / "b.txt").read_text() == "b"
        assert not (target / "a.txt").exists()

    @needs_symlinks
    def test_target_exists_as_real_directory_is_backed_up(self, tmp_path):
        source = tmp_path / "source"
        source.mkdir()
        (source / "source.txt").write_text("source")

        target = tmp_path / "link"
        target.mkdir()
        (target / "real.txt").write_text("real")

        with patch("platform.system", return_value="Darwin"):
            backup = fd_symlink.create_directory_symlink(source, target)

        assert target.is_symlink()
        assert (target / "source.txt").read_text() == "source"
        assert backup is not None
        assert backup.is_dir()
        assert (backup / "real.txt").read_text() == "real"
        assert backup.name.startswith("link.bak-")

    def test_source_must_be_directory(self, tmp_path):
        source = tmp_path / "file.txt"
        source.write_text("not a dir")
        target = tmp_path / "link"

        with patch("platform.system", return_value="Darwin"):
            with pytest.raises(NotADirectoryError):
                fd_symlink.create_directory_symlink(source, target)

    def test_source_must_exist(self, tmp_path):
        source = tmp_path / "missing"
        target = tmp_path / "link"

        with patch("platform.system", return_value="Darwin"):
            with pytest.raises(FileNotFoundError):
                fd_symlink.create_directory_symlink(source, target)

    def test_post_check_raises_if_symlink_not_created(self, tmp_path, monkeypatch):
        source = tmp_path / "source"
        source.mkdir()
        target = tmp_path / "link"

        # Stub os.symlink to a no-op so the file is never actually created.
        # The post-check should notice and raise SymlinkError.
        monkeypatch.setattr("os.symlink", lambda *a, **kw: None)

        with patch("platform.system", return_value="Darwin"):
            with pytest.raises(fd_symlink.SymlinkError, match="not a symlink"):
                fd_symlink.create_directory_symlink(source, target)


class TestWindowsJunction:
    """A junction is made through the Windows API: no shell ever reads a path,
    so a folder named with `&` or `%VAR%` is only a name."""

    @pytest.fixture
    def winapi(self, monkeypatch):
        calls = []
        fake = types.SimpleNamespace(CreateJunction=lambda src, dst: calls.append((src, dst)))
        monkeypatch.setitem(sys.modules, "_winapi", fake)
        monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("ran a command"))
        return fake, calls

    def test_windows_makes_the_junction_through_the_api(self, tmp_path, winapi):
        _, calls = winapi
        source = tmp_path / "R&D %PATH%"
        source.mkdir()
        target = tmp_path / "link & echo pwned"
        with patch("platform.system", return_value="Windows"), \
                patch.object(Path, "exists", return_value=True), \
                patch.object(fd_symlink, "is_directory_link", return_value=True):
            fd_symlink.create_directory_symlink(source, target)
        assert calls == [(os.path.abspath(source), os.path.abspath(target))]

    def test_a_failure_is_a_symlink_error(self, tmp_path, winapi):
        fake, _ = winapi

        def denied(src, dst):
            raise PermissionError(5, "Access is denied")
        fake.CreateJunction = denied
        (tmp_path / "source").mkdir()
        with patch("platform.system", return_value="Windows"):
            with pytest.raises(fd_symlink.SymlinkError, match="Access is denied"):
                fd_symlink.create_directory_symlink(tmp_path / "source", tmp_path / "link")

    @pytest.mark.skipif(os.name != "nt", reason="real junctions are Windows only")
    def test_a_real_junction_with_shell_characters_in_its_names(self, tmp_path, monkeypatch):
        monkeypatch.setattr("subprocess.run", lambda *a, **k: pytest.fail("ran a command"))
        source = tmp_path / "R&D %PATH% ^x"
        source.mkdir()
        (source / "f.txt").write_text("x")
        link = tmp_path / "link & echo pwned %USERNAME%"
        fd_symlink.make_directory_link(source, link)
        assert fd_symlink.is_directory_link(link) and (link / "f.txt").read_text() == "x"
        assert sorted(p.name for p in tmp_path.iterdir()) == sorted([source.name, link.name])


class TestIsDirectoryLink:
    @needs_symlinks
    def test_symlink_is_link(self, tmp_path):
        source = tmp_path / "source"
        source.mkdir()
        link = tmp_path / "link"
        link.symlink_to(source, target_is_directory=True)
        assert fd_symlink.is_directory_link(link) is True

    def test_real_directory_is_not_link(self, tmp_path):
        real = tmp_path / "real"
        real.mkdir()
        assert fd_symlink.is_directory_link(real) is False

    def test_missing_path_is_not_link(self, tmp_path):
        assert fd_symlink.is_directory_link(tmp_path / "missing") is False

    def test_junction_recognised_by_reparse_tag_without_isjunction(self, tmp_path, monkeypatch):
        """Python 3.11 has no os.path.isjunction and islink() is False for a junction:
        the reparse tag from os.lstat must identify it."""
        import os
        import types
        target = tmp_path / "junction"
        target.mkdir()
        monkeypatch.delattr(os.path, "isjunction", raising=False)
        monkeypatch.setattr(os.path, "islink", lambda p: False)
        monkeypatch.setattr(
            os, "lstat",
            lambda p: types.SimpleNamespace(st_reparse_tag=fd_symlink._IO_REPARSE_TAG_MOUNT_POINT),
        )
        assert fd_symlink.is_directory_link(target) is True

    def test_plain_directory_not_link_without_isjunction(self, tmp_path, monkeypatch):
        import os
        import types
        real = tmp_path / "real"
        real.mkdir()
        monkeypatch.delattr(os.path, "isjunction", raising=False)
        monkeypatch.setattr(os.path, "islink", lambda p: False)
        monkeypatch.setattr(os, "lstat", lambda p: types.SimpleNamespace(st_reparse_tag=0))
        assert fd_symlink.is_directory_link(real) is False

    @needs_symlinks
    def test_existing_junction_is_replaced_not_backed_up(self, tmp_path, monkeypatch):
        """A junction left by an earlier setup is removed and recreated, never renamed
        to .bak (`os.path.islink` does not see a junction)."""
        source = tmp_path / "source"
        source.mkdir()
        target = tmp_path / "link"
        target.symlink_to(source, target_is_directory=True)
        removed = []
        monkeypatch.setattr(fd_symlink, "remove_directory_link",
                            lambda p: (removed.append(p), __import__("os").unlink(p)))
        with patch("platform.system", return_value="Darwin"):
            backup = fd_symlink.create_directory_symlink(source, target)
        assert backup is None
        assert removed == [str(target)]
        assert not list(tmp_path.glob("link.bak-*"))


class TestSymlinkErrorType:
    def test_symlink_error_is_runtime_error(self):
        assert issubclass(fd_symlink.SymlinkError, RuntimeError)
