"""Tests for fuzzydroid_fusion.setup."""
import json
import os
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from fuzzydroid_fusion import setup as fd_fusion_setup
from fuzzydroid_fusion.core import addin_install, addins
from tests.conftest import dir_link


@pytest.fixture(autouse=True)
def fusion_closed(monkeypatch):
    """Fusion is not running, whatever runs on the computer running the tests."""
    monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: [])


@pytest.fixture
def mac_home(monkeypatch):
    """A macOS user's home, on any OS (Windows' Path.home() ignores HOME)."""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/Users/alice")))


def _seed_bundled_package(plugin_root: Path) -> None:
    """Create the bundled lib/fuzzydroid_fusion/pyproject.toml and the add-in under plugin_root."""
    bundle = plugin_root / "lib" / "fuzzydroid_fusion"
    bundle.mkdir(parents=True)
    (bundle / "pyproject.toml").write_text("[project]\nname='fuzzydroid-fusion'\n")
    addin = plugin_root / "addin" / "fusion_bridge"
    addin.mkdir(parents=True, exist_ok=True)
    (addin / "fusion_bridge.py").write_text(f"# {plugin_root.name}\n")


class TestRunSetup:
    def test_aborts_on_linux(self, tmp_path):
        with patch("fuzzydroid_fusion._common.detect_os", return_value="linux"):
            log = MagicMock()
            result = fd_fusion_setup.run_setup(plugin_root=tmp_path, log=log)
            assert result.ok is False
            assert "linux" in result.message.lower()

    def test_aborts_without_uv(self, tmp_path):
        with patch("fuzzydroid_fusion._common.detect_os", return_value="macos"), \
             patch("fuzzydroid_fusion._common.is_uv_available", return_value=False):
            log = MagicMock()
            result = fd_fusion_setup.run_setup(plugin_root=tmp_path, log=log)
            assert result.ok is False
            assert "uv" in result.message.lower()

    def test_happy_path_copies_into_addins_and_writes_state_file(self, tmp_path, monkeypatch):
        plugin_root, fake_addins, fake_config, _ = _make_happy_env(tmp_path, monkeypatch)

        result = fd_fusion_setup.run_setup(plugin_root=plugin_root, log=MagicMock())

        assert result.ok is True
        installed = fake_addins / "fusion_bridge"
        assert (installed / "fusion_bridge.py").is_file() and not installed.is_symlink()
        from fuzzydroid_fusion import _common
        state = _common.load_state("fusion")
        assert (state["addin_path"], state["addin_mode"]) == (str(installed), "copy")
        assert state["addin_digest"] == addin_install.digest(installed)
        assert "addin_symlink_path" not in state
        assert (fake_config / "fusion.toml").exists() and "plugin_version" in state


# ---------- raise-path coverage ----------


def _make_happy_env(tmp_path, monkeypatch):
    """Build a plugin_root + patched environment that reaches Step 5.

    Returns (plugin_root, fake_addins, fake_config, fake_venv). The bundled
    lib/fuzzydroid_fusion/pyproject.toml is seeded under plugin_root.
    """
    plugin_root = tmp_path / "plugin"
    _seed_bundled_package(plugin_root)

    fake_addins = tmp_path / "fusion_addins"
    fake_addins.mkdir()
    fake_config = tmp_path / "config"
    fake_venv = tmp_path / "venv"

    monkeypatch.setattr("fuzzydroid_fusion._common.detect_os", lambda: "macos")
    monkeypatch.setattr("fuzzydroid_fusion._common.is_uv_available", lambda: True)
    monkeypatch.setattr(
        "fuzzydroid_fusion._common.plugin_venv_path", lambda name: fake_venv
    )
    monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: fake_config)
    monkeypatch.setattr("fuzzydroid_fusion.setup.fusion_addins_dir", lambda: fake_addins)
    monkeypatch.setattr("fuzzydroid_fusion._common.ensure_venv", lambda *a, **k: None)
    monkeypatch.setattr("fuzzydroid_fusion._common.install_editable", lambda *a, **k: None)
    return plugin_root, fake_addins, fake_config, fake_venv


class TestRaisePaths:
    def test_unsupported_platform_error_returns_fail(self, tmp_path):
        from fuzzydroid_fusion import _common

        def boom():
            raise _common.UnsupportedPlatformError("FreeBSD")

        with patch("fuzzydroid_fusion._common.detect_os", side_effect=boom):
            result = fd_fusion_setup.run_setup(plugin_root=tmp_path, log=MagicMock())
        assert result.ok is False
        assert "unsupported platform" in result.message.lower()

    def test_ensure_venv_error_returns_fail(self, tmp_path, monkeypatch):
        plugin_root, *_ = _make_happy_env(tmp_path, monkeypatch)
        from fuzzydroid_fusion import _common

        def boom(*a, **k):
            raise _common.VenvError("uv venv failed: boom")

        monkeypatch.setattr("fuzzydroid_fusion._common.ensure_venv", boom)
        result = fd_fusion_setup.run_setup(plugin_root=plugin_root, log=MagicMock())
        assert result.ok is False
        assert "boom" in result.message

    def test_install_editable_error_returns_fail(self, tmp_path, monkeypatch):
        plugin_root, *_ = _make_happy_env(tmp_path, monkeypatch)
        from fuzzydroid_fusion import _common

        def boom(*a, **k):
            raise _common.VenvError("install failed: pkg missing")

        monkeypatch.setattr("fuzzydroid_fusion._common.install_editable", boom)
        result = fd_fusion_setup.run_setup(plugin_root=plugin_root, log=MagicMock())
        assert result.ok is False
        assert "pkg missing" in result.message

    def test_fusion_addins_dir_unsupported_returns_fail(self, tmp_path, monkeypatch):
        plugin_root, *_ = _make_happy_env(tmp_path, monkeypatch)
        from fuzzydroid_fusion import _common

        def boom():
            raise _common.UnsupportedPlatformError("no addins dir on linux")

        monkeypatch.setattr("fuzzydroid_fusion.setup.fusion_addins_dir", boom)
        result = fd_fusion_setup.run_setup(plugin_root=plugin_root, log=MagicMock())
        assert result.ok is False
        assert "addins" in result.message.lower()

    def test_fusion_not_installed_when_addins_parent_missing(self, tmp_path, monkeypatch):
        plugin_root, *_ = _make_happy_env(tmp_path, monkeypatch)
        bogus = tmp_path / "nowhere" / "AddIns"
        monkeypatch.setattr("fuzzydroid_fusion.setup.fusion_addins_dir", lambda: bogus)
        result = fd_fusion_setup.run_setup(plugin_root=plugin_root, log=MagicMock())
        assert result.ok is False
        assert "fusion 360 not installed" in result.message.lower()

    def test_an_install_error_fails_with_its_remedy_and_keeps_the_state(self, tmp_path, monkeypatch):
        plugin_root, *_ = _make_happy_env(tmp_path, monkeypatch)
        assert fd_fusion_setup.run_setup(plugin_root=plugin_root, log=MagicMock()).ok
        from fuzzydroid_fusion import _common
        before = _common.load_state("fusion")

        def held(*a, **k):
            raise addin_install.AddinInstallError("The installed add-in could not be replaced.",
                                                  addin_install.QUIT_FUSION_REMEDY)

        monkeypatch.setattr(addin_install, "install_copy", held)
        log = MagicMock()
        result = fd_fusion_setup.run_setup(plugin_root=plugin_root, log=log)
        assert result.ok is False and "Quit Fusion" in result.message
        assert any("Remedy: Quit Fusion" in str(c) for c in log.info.call_args_list)
        assert _common.load_state("fusion") == before
        assert result.fusion_running is False  # no Fusion runs: something else holds the files

    def test_an_install_error_while_fusion_runs_says_fusion_is_running(self, tmp_path, monkeypatch):
        plugin_root, *_ = _make_happy_env(tmp_path, monkeypatch)
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: [4242])
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda: {"status": "error"})

        def held(*a, **k):
            raise addin_install.AddinInstallError("The installed add-in could not be replaced.",
                                                  addin_install.QUIT_FUSION_REMEDY)

        monkeypatch.setattr(addin_install, "install_copy", held)
        result = fd_fusion_setup.run_setup(plugin_root=plugin_root, log=MagicMock())
        assert result.ok is False and result.fusion_running is True


class TestFusionAddinsDir:
    def test_macos_path(self, mac_home):
        with patch("platform.system", return_value="Darwin"):
            result = fd_fusion_setup.fusion_addins_dir()
            assert result == Path(
                "/Users/alice/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns"
            )

    def test_windows_path(self, monkeypatch):
        monkeypatch.setenv("APPDATA", "C:\\Users\\alice\\AppData\\Roaming")
        with patch("platform.system", return_value="Windows"):
            result = fd_fusion_setup.fusion_addins_dir()
            assert str(result).replace("\\", "/").endswith(
                "AppData/Roaming/Autodesk/Autodesk Fusion 360/API/AddIns"
            )

    def test_windows_missing_appdata_raises(self, monkeypatch):
        monkeypatch.delenv("APPDATA", raising=False)
        with patch("platform.system", return_value="Windows"):
            with pytest.raises(RuntimeError, match="APPDATA"):
                fd_fusion_setup.fusion_addins_dir()

    def test_linux_raises(self):
        from fuzzydroid_fusion import _common
        with patch("platform.system", return_value="Linux"):
            with pytest.raises(_common.UnsupportedPlatformError, match="Linux"):
                fd_fusion_setup.fusion_addins_dir()


class TestMain:
    def test_main_without_env_var_returns_1(self, monkeypatch, capsys):
        monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
        rc = fd_fusion_setup.main([])
        assert rc == 1
        out = capsys.readouterr().out
        assert "CLAUDE_PLUGIN_ROOT" in out

    def test_main_delegates_to_run_setup_and_returns_exit_code(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path))

        monkeypatch.setattr(
            fd_fusion_setup, "run_setup",
            lambda **kw: fd_fusion_setup.SetupResult(ok=False, message="fake"),
        )
        assert fd_fusion_setup.main([]) == 1

        monkeypatch.setattr(
            fd_fusion_setup, "run_setup",
            lambda **kw: fd_fusion_setup.SetupResult(ok=True, message="ok"),
        )
        assert fd_fusion_setup.main([]) == 0

        monkeypatch.setattr(
            fd_fusion_setup, "run_setup",
            lambda **kw: fd_fusion_setup.SetupResult(ok=False, message="quit", fusion_running=True),
        )
        assert fd_fusion_setup.main([]) == fd_fusion_setup.FUSION_RUNNING_EXIT == 3

    def test_the_recorded_version_is_the_package_version(self):
        from fuzzydroid_fusion import __version__
        assert fd_fusion_setup.PLUGIN_VERSION == __version__


# ---------- Fusion's add-in list ----------


def _entry(folder, name="fusion_bridge", script="fusion_bridge.py", **extra):
    return dict({"name": name, "path": f"{folder}/{script}", "location": 3, "isRemoved": False,
                 "isFavorite": False, "runOnStartup": True}, **extra)


class TestPruneAddinLists:
    """Setup removes the fusion_bridge entries whose folder is not the installed
    copy, only while Fusion is closed, keeping a backup and every other entry."""

    @pytest.fixture
    def fusion(self, tmp_path, monkeypatch):
        installed = tmp_path / "plugin" / "1.1.0" / "addin" / "fusion_bridge"
        installed.mkdir(parents=True)
        old = tmp_path / "plugin" / "1.0.0" / "addin" / "fusion_bridge"
        old.mkdir(parents=True)
        link = tmp_path / "AddIns" / "fusion_bridge"
        link.parent.mkdir()
        dir_link(installed, link)
        lst = tmp_path / "Autodesk Fusion 360" / "USER" / "JSLoadedScriptsinfo"
        lst.parent.mkdir(parents=True)
        others = [_entry("/scripts/Descriptor", name="Descriptor", script="Descriptor.py", location=6),
                  _entry("_INTERNAL_ADDINS_PATH_SystemModeler", name="SystemModeler",
                         script="SystemModeler.dylib", location=4)]
        entries = [_entry(old), others[0], _entry(link), _entry(tmp_path / "gone" / "fusion_bridge"),
                   _entry(installed), others[1]]
        lst.write_text(json.dumps({"loadedScripts": entries, "version": 7}, indent="\t"))
        self.running = []
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: self.running)
        return {"installed": installed, "old": old, "link": link, "list": lst, "others": others,
                "before": lst.read_bytes(), "tmp": tmp_path}

    def bridge_folders(self, lst):
        return [e["path"].rsplit("/", 1)[0] for e in json.loads(lst.read_text())["loadedScripts"]
                if e["name"] == "fusion_bridge"]

    def test_with_fusion_closed_stale_entries_go_and_everything_else_stays(self, fusion):
        log = MagicMock()
        pruned, kept = fd_fusion_setup.prune_addin_lists(
            os.path.realpath(fusion["link"]), log, [fusion["list"]])
        assert kept == []
        [result] = pruned
        assert [e["folder"] for e in result["removed"]] == [
            str(fusion["old"]), str(fusion["tmp"] / "gone" / "fusion_bridge")]
        data = json.loads(fusion["list"].read_text())
        assert data["version"] == 7
        assert [e["name"] for e in data["loadedScripts"]] == [
            "Descriptor", "fusion_bridge", "fusion_bridge", "SystemModeler"]
        assert [e for e in data["loadedScripts"] if e["name"] != "fusion_bridge"] == fusion["others"]
        assert self.bridge_folders(fusion["list"]) == [str(fusion["link"]), str(fusion["installed"])]
        assert Path(result["backup"]).read_bytes() == fusion["before"]
        assert log.success.call_count == 2

    def test_with_fusion_running_nothing_changes(self, fusion):
        self.running = [4242]
        log = MagicMock()
        pruned, kept = fd_fusion_setup.prune_addin_lists(
            os.path.realpath(fusion["link"]), log, [fusion["list"]])
        assert pruned == [] and len(kept) == 2
        assert fusion["list"].read_bytes() == fusion["before"]
        assert list(fusion["list"].parent.iterdir()) == [fusion["list"]]  # no backup either
        [warning] = [c.args[0] for c in log.warning.call_args_list]
        assert "Fusion is running (pid 4242)" in warning and "run setup again" in warning

    def test_nothing_stale_writes_nothing(self, fusion):
        fusion["list"].write_text(json.dumps({"loadedScripts": [_entry(fusion["link"])]}))
        before = fusion["list"].read_bytes()
        pruned, kept = fd_fusion_setup.prune_addin_lists(
            os.path.realpath(fusion["link"]), MagicMock(), [fusion["list"]])
        assert (pruned, kept) == ([], []) and fusion["list"].read_bytes() == before
        assert list(fusion["list"].parent.iterdir()) == [fusion["list"]]

    def test_an_unreadable_list_is_left_alone(self, fusion):
        fusion["list"].write_text("{half written")
        log = MagicMock()
        assert fd_fusion_setup.prune_addin_lists(
            os.path.realpath(fusion["link"]), log, [fusion["list"]]) == ([], [])
        assert fusion["list"].read_text() == "{half written"
        assert "left as it is" in log.warning.call_args.args[0]

    def test_run_on_startup_moves_to_the_installed_entry(self, fusion):
        """Only the stale entry carried Run on Startup: the installed one gets it."""
        entries = [_entry(fusion["old"]), _entry(fusion["installed"], runOnStartup=False)]
        fusion["list"].write_text(json.dumps({"loadedScripts": entries}))
        [result], _ = fd_fusion_setup.prune_addin_lists(
            str(fusion["installed"]), MagicMock(), [fusion["list"]])
        assert result["run_on_startup_kept"] is True
        assert json.loads(fusion["list"].read_text())["loadedScripts"] == [_entry(fusion["installed"])]

    def test_with_no_installed_entry_the_starting_one_moves_to_the_installed_folder(self, fusion):
        entries = [_entry(fusion["old"], isFavorite=True), fusion["others"][0]]
        fusion["list"].write_text(json.dumps({"loadedScripts": entries}))
        [result], _ = fd_fusion_setup.prune_addin_lists(
            str(fusion["installed"]), MagicMock(), [fusion["list"]])
        assert result["run_on_startup_kept"] is True
        assert json.loads(fusion["list"].read_text())["loadedScripts"] == [
            fusion["others"][0], _entry(Path(fusion["installed"]).as_posix(), isFavorite=True)]

    def test_run_on_startup_is_never_switched_on_by_setup_alone(self, fusion):
        entries = [_entry(fusion["old"], runOnStartup=False), _entry(fusion["installed"], runOnStartup=False)]
        fusion["list"].write_text(json.dumps({"loadedScripts": entries}))
        [result], _ = fd_fusion_setup.prune_addin_lists(
            str(fusion["installed"]), MagicMock(), [fusion["list"]])
        assert result["run_on_startup_kept"] is False
        assert json.loads(fusion["list"].read_text())["loadedScripts"] == entries[1:]

    @pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-16"])
    def test_the_list_keeps_its_encoding(self, fusion, encoding):
        text = json.dumps({"loadedScripts": [_entry(fusion["old"]), _entry(fusion["link"])]})
        fusion["list"].write_bytes(text.encode(encoding))
        fd_fusion_setup.prune_addin_lists(os.path.realpath(fusion["link"]), MagicMock(), [fusion["list"]])
        assert json.loads(fusion["list"].read_bytes().decode(encoding))["loadedScripts"] == [
            _entry(fusion["link"])]


class Machine:
    """One computer: a plugin folder per version or checkout, Fusion's AddIns
    folder and add-in list, and the fusion config and data folders."""

    def __init__(self, tmp_path, monkeypatch):
        self.tmp = tmp_path
        self.addins_dir = tmp_path / "Fusion" / "API" / "AddIns"
        self.addins_dir.mkdir(parents=True)
        self.installed = self.addins_dir / "fusion_bridge"
        self.list = tmp_path / "Fusion" / "USER" / "JSLoadedScriptsinfo"
        self.list.parent.mkdir(parents=True)
        self.list.write_text(json.dumps({"loadedScripts": [], "version": 7}))
        self.data = tmp_path / "share" / "fusion"
        self.backups = self.data / "addin-backups"
        self.running = []
        self.log = MagicMock()
        monkeypatch.setattr("fuzzydroid_fusion._common.detect_os", lambda: "macos")
        monkeypatch.setattr("fuzzydroid_fusion._common.is_uv_available", lambda: True)
        monkeypatch.setattr("fuzzydroid_fusion._common.plugin_venv_path",
                            lambda name: tmp_path / "share" / name / "venv")
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path / "config")
        monkeypatch.setattr("fuzzydroid_fusion.setup.fusion_addins_dir", lambda: self.addins_dir)
        monkeypatch.setattr("fuzzydroid_fusion._common.ensure_venv", lambda *a, **k: None)
        monkeypatch.setattr("fuzzydroid_fusion._common.install_editable", lambda *a, **k: None)
        monkeypatch.setattr("fuzzydroid_fusion.core.addins.fusion_folders",
                            lambda platform=None: [self.list.parent.parent])
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: self.running)
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda: {
            "status": "error", "error": "fusion_not_running"})

    def plugin(self, name):
        root = self.tmp / name
        if not root.exists():
            _seed_bundled_package(root)
        return root

    @staticmethod
    def addin(root):
        return root / "addin" / "fusion_bridge"

    def setup(self, root, mode=None):
        self.log = MagicMock()
        return fd_fusion_setup.run_setup(plugin_root=root, log=self.log, mode=mode)

    def state(self):
        from fuzzydroid_fusion import _common
        return _common.load_state("fusion")

    def listed(self):
        return [e["path"].rsplit("/", 1)[0] for e in json.loads(self.list.read_text())["loadedScripts"]]

    def fusion_starts(self):
        """Fusion lists the add-in folder, and the real folder behind it if it is a link."""
        data = json.loads(self.list.read_text())
        for folder in dict.fromkeys((str(self.installed), os.path.realpath(self.installed))):
            if os.path.normpath(folder) not in self.listed_normalized():
                data["loadedScripts"].append(_entry(folder))
        self.list.write_text(json.dumps(data))

    def said(self):
        return " ".join(str(c) for c in self.log.method_calls)

    def install_linked(self, root, listed, run_on_startup):
        """An install as the plugin's first public release made it: AddIns
        linked to `root`'s add-in folder, a state file naming the link as
        `addin_symlink_path`, and Fusion run once, listing the folders
        `listed` names ("link" and "real") with Run on Startup on those
        `run_on_startup` names."""
        from fuzzydroid_fusion import _common
        dir_link(self.addin(root), self.installed)
        _common.save_state("fusion", {
            "venv_path": str(self.tmp / "share" / "fusion" / "venv"),
            "addin_symlink_path": str(self.installed),
            "plugin_version": "0.1.0", "pyproject_hash": "0" * 64,
            "install_timestamp": "2026-01-01T00:00:00", "python_version": "3.11"})
        folders = {"link": str(self.installed), "real": os.path.realpath(self.installed)}
        data = json.loads(self.list.read_text())
        data["loadedScripts"] += [_entry(folders[k], runOnStartup=k in run_on_startup) for k in listed]
        self.list.write_text(json.dumps(data))

    def startup_entries(self):
        """The folders listed with Run on Startup, in the platform's path form."""
        return [os.path.normpath(e["path"].rsplit("/", 1)[0])
                for e in json.loads(self.list.read_text())["loadedScripts"] if e["runOnStartup"]]

    def listed_normalized(self):
        return [os.path.normpath(folder) for folder in self.listed()]


@pytest.fixture
def machine(tmp_path, monkeypatch):
    return Machine(tmp_path, monkeypatch)


class TestNormalMode:
    def test_the_list_holds_one_entry_and_updates_add_none(self, machine):
        result = machine.setup(machine.plugin("cache/fusion/1.0.0"))
        assert result.ok and addin_install.mode(machine.installed) == "copy"
        machine.fusion_starts()
        assert machine.listed() == [str(machine.installed)]
        for version in ("1.1.0", "2.0.0"):
            result = machine.setup(machine.plugin(f"cache/fusion/{version}"))
            machine.fusion_starts()
            assert result.ok and result.pruned == [] and machine.listed() == [str(machine.installed)]
            assert version in (machine.installed / "fusion_bridge.py").read_text()
        assert sorted(p.name for p in machine.addins_dir.iterdir()) == ["fusion_bridge"]
        assert not machine.backups.exists()

    def test_with_fusion_running_setup_says_fusion_runs_older_code(self, machine, monkeypatch):
        machine.setup(machine.plugin("cache/fusion/1.0.0"))
        running_code = addin_install.fingerprint(machine.installed)
        machine.running = [4242]
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda: {
            "status": "ok", "pid": 4242, "addin_path": str(machine.installed),
            "addin_fingerprint": running_code})
        assert machine.setup(machine.plugin("cache/fusion/1.1.0")).ok
        assert "the add-in changed after Fusion loaded it" in machine.said()
        assert "`fzd-fusion quit`, then `fzd-fusion launch`" in machine.said()


class TestUpgradeFromALinkedInstall:
    """The plugin's first public release linked AddIns/fusion_bridge to the
    plugin's own add-in folder and recorded the link as `addin_symlink_path`.
    Setup turns that into a copy: once Fusion is closed, its add-in list keeps
    one entry, the installed copy's, with Run on Startup."""

    LISTED = {"the link and its real path": (["link", "real"], ["link", "real"]),
              "the real path only": (["real"], ["real"]),
              "Run on Startup on the real path only": (["link", "real"], ["real"])}

    @pytest.mark.parametrize("listed", LISTED)
    def test_with_fusion_closed_it_becomes_a_copy_with_one_entry(self, machine, listed):
        old = machine.plugin("cache/fusion/0.1.0")
        machine.install_linked(old, *self.LISTED[listed])

        result = machine.setup(machine.plugin("cache/fusion/0.2.0"))

        assert result.ok and result.stale_kept == []
        assert [e["folder"] for e in result.pruned[0]["removed"]] == [
            os.path.realpath(machine.addin(old))]
        assert addin_install.mode(machine.installed) == "copy"
        assert "0.2.0" in (machine.installed / "fusion_bridge.py").read_text()
        assert machine.listed_normalized() == machine.startup_entries() == [str(machine.installed)]
        machine.fusion_starts()
        assert machine.listed_normalized() == [str(machine.installed)]
        state = machine.state()
        assert (state["addin_path"], state["addin_mode"]) == (str(machine.installed), "copy")
        assert state["addin_digest"] == addin_install.digest(machine.installed)
        assert "addin_symlink_path" not in state
        assert state["plugin_version"] == fd_fusion_setup.PLUGIN_VERSION
        assert addins.installed_folder(state) == str(machine.installed)
        assert (machine.addin(old) / "fusion_bridge.py").read_text() == "# 0.1.0\n"  # never touched
        assert not machine.backups.exists()  # a link is removed; nothing it led to is kept
        assert sorted(p.name for p in machine.addins_dir.iterdir()) == ["fusion_bridge"]

    def test_with_fusion_running_it_waits_for_fusion_to_close(self, machine):
        old = machine.plugin("cache/fusion/0.1.0")
        machine.install_linked(old, ["link", "real"], ["real"])
        before = (machine.list.read_bytes(), machine.state())
        machine.running = [4242]

        result = machine.setup(machine.plugin("cache/fusion/0.2.0"))

        assert not result.ok and "Quit Fusion (`fzd-fusion quit`)" in result.message
        assert "4242" in result.message
        assert (machine.list.read_bytes(), machine.state()) == before
        assert os.path.realpath(machine.installed) == os.path.realpath(machine.addin(old))

        machine.running = []
        result = machine.setup(machine.plugin("cache/fusion/0.2.0"))
        assert result.ok and addin_install.mode(machine.installed) == "copy"
        assert machine.listed_normalized() == machine.startup_entries() == [str(machine.installed)]
        state = machine.state()
        assert (state["addin_path"], state["addin_mode"]) == (str(machine.installed), "copy")
        assert "addin_symlink_path" not in state


class TestStaleEntries:
    def test_stale_entries_kept_while_fusion_runs_are_reported(self, machine):
        machine.setup(machine.plugin("cache/fusion/1.0.0"))
        data = json.loads(machine.list.read_text())
        data["loadedScripts"].append(_entry(str(machine.addin(machine.plugin("checkout/plugins/fusion")))))
        machine.list.write_text(json.dumps(data))
        machine.running = [4242]
        result = machine.setup(machine.plugin("cache/fusion/1.1.0"))
        assert result.ok and len(result.stale_kept) == 1
        assert "They stay idle" in machine.said() and "bridge does not answer" in machine.said()


class TestDevLink:
    def test_on_links_the_addin_to_the_checkout(self, machine):
        checkout = machine.plugin("checkout/plugins/fusion")
        machine.setup(machine.plugin("cache/fusion/1.0.0"))
        machine.fusion_starts()

        result = machine.setup(checkout, mode="dev-link")

        assert result.ok
        assert addin_install.mode(machine.installed) == "dev-link"
        assert os.path.realpath(machine.installed) == os.path.realpath(machine.addin(checkout))
        state = machine.state()
        assert state["addin_mode"] == "dev-link" and "addin_digest" not in state
        assert state["addin_dev_source"] == str(machine.addin(checkout).resolve())
        assert addins.installed_folder(state) == os.path.realpath(machine.addin(checkout))
        assert not machine.backups.exists()  # the replaced copy was setup's own

    def test_a_plain_setup_keeps_the_dev_link(self, machine):
        """An update runs setup from the new plugin version, without options."""
        checkout = machine.plugin("checkout/plugins/fusion")
        machine.setup(checkout, mode="dev-link")
        result = machine.setup(machine.plugin("cache/fusion/1.1.0"))
        assert result.ok and machine.state()["addin_mode"] == "dev-link"
        assert os.path.realpath(machine.installed) == os.path.realpath(machine.addin(checkout))

    def test_off_with_fusion_closed_leaves_no_checkout_entry(self, machine):
        checkout = machine.plugin("checkout/plugins/fusion")
        machine.setup(checkout, mode="dev-link")
        machine.fusion_starts()
        assert machine.listed() == [str(machine.installed), os.path.realpath(machine.addin(checkout))]

        result = machine.setup(machine.plugin("cache/fusion/1.1.0"), mode="copy")

        assert result.ok
        assert [e["folder"] for e in result.pruned[0]["removed"]] == [
            os.path.realpath(machine.addin(checkout))]
        assert addin_install.mode(machine.installed) == "copy" and machine.state()["addin_mode"] == "copy"
        assert "addin_dev_source" not in machine.state()
        machine.fusion_starts()
        assert machine.listed() == [str(machine.installed)]
        assert (machine.addin(checkout) / "fusion_bridge.py").is_file()

    def test_the_mode_is_recorded_as_soon_as_the_addin_is_installed(self, machine, monkeypatch):
        """A step after the install that fails cannot leave the state file
        naming the mode setup just left, for a plain setup to bring back."""
        checkout = machine.plugin("checkout/plugins/fusion")
        machine.setup(checkout, mode="dev-link")

        def broken(*a, **k):
            raise RuntimeError("a later step failed")

        prune = fd_fusion_setup.prune_addin_lists
        monkeypatch.setattr(fd_fusion_setup, "prune_addin_lists", broken)
        with pytest.raises(RuntimeError):
            machine.setup(machine.plugin("cache/fusion/1.1.0"), mode="copy")
        assert machine.state()["addin_mode"] == "copy"
        monkeypatch.setattr(fd_fusion_setup, "prune_addin_lists", prune)
        assert machine.setup(machine.plugin("cache/fusion/1.2.0")).ok
        assert addin_install.mode(machine.installed) == "copy"
        assert "1.2.0" in (machine.installed / "fusion_bridge.py").read_text()

    @pytest.mark.parametrize("change", ["copy", "another checkout"])
    def test_leaving_a_dev_link_while_fusion_runs_is_refused_and_changes_nothing(self, machine, change,
                                                                                 monkeypatch):
        checkout = machine.plugin("checkout/plugins/fusion")
        machine.setup(checkout, mode="dev-link")
        machine.fusion_starts()
        before = (machine.list.read_bytes(), machine.state())
        machine.running = [4242]
        venv_changes = []
        monkeypatch.setattr("fuzzydroid_fusion._common.install_editable",
                            lambda *a, **k: venv_changes.append(a))

        if change == "copy":
            result = machine.setup(machine.plugin("cache/fusion/1.1.0"), mode="copy")
        else:
            result = machine.setup(machine.plugin("worktree/plugins/fusion"), mode="dev-link")

        assert not result.ok and "Quit Fusion" in result.message and "4242" in result.message
        assert result.fusion_running and venv_changes == []  # refused before the venv changed
        assert (machine.list.read_bytes(), machine.state()) == before
        assert os.path.realpath(machine.installed) == os.path.realpath(machine.addin(checkout))

    def test_dev_link_again_while_fusion_runs_is_fine(self, machine):
        checkout = machine.plugin("checkout/plugins/fusion")
        machine.setup(checkout, mode="dev-link")
        machine.running = [4242]
        assert machine.setup(checkout, mode="dev-link").ok
        assert machine.setup(machine.plugin("cache/fusion/1.1.0")).ok  # an update keeps the link

    def test_a_dev_link_to_a_checkout_that_is_gone_fails_clearly(self, machine):
        checkout = machine.plugin("worktree/plugins/fusion")
        machine.setup(checkout, mode="dev-link")
        shutil.rmtree(machine.addin(checkout))
        result = machine.setup(machine.plugin("cache/fusion/1.1.0"))
        assert not result.ok and "--copy" in result.message


class TestMainOptions:
    @pytest.mark.parametrize("argv, mode", [([], None), (["--dev-link"], "dev-link"), (["--copy"], "copy")])
    def test_options_choose_the_mode(self, tmp_path, monkeypatch, argv, mode):
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(tmp_path))
        seen = []
        monkeypatch.setattr(fd_fusion_setup, "run_setup",
                            lambda **kw: seen.append(kw) or fd_fusion_setup.SetupResult(True, "ok"))
        assert fd_fusion_setup.main(argv) == 0
        assert seen == [{"plugin_root": tmp_path, "mode": mode}]

    def test_both_options_are_refused(self, monkeypatch):
        with pytest.raises(SystemExit):
            fd_fusion_setup.main(["--dev-link", "--copy"])
