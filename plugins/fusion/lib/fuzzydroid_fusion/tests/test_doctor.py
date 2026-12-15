"""Tests for fuzzydroid_fusion.doctor."""
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from fuzzydroid_fusion import _common
from fuzzydroid_fusion import doctor as fd_doctor
from tests.conftest import dir_link


class TestCheckStateFile:
    def test_missing_returns_fail(self, tmp_path, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
        check = fd_doctor.check_state_file()
        assert check.ok is False
        assert "setup" in check.message.lower()

    def test_present_returns_pass(self, tmp_path, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
        _common.save_state("fusion", {"plugin_version": "0.2.0"})
        check = fd_doctor.check_state_file()
        assert check.ok is True

    def test_corrupt_state_file_returns_fail(self, tmp_path, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
        (tmp_path / "fusion.toml").write_text("this is = not = valid toml [[[\n")
        check = fd_doctor.check_state_file()
        assert check.ok is False
        assert "corrupt" in check.message.lower() or "invalid" in check.message.lower()


class TestCheckPyprojectDrift:
    def test_same_hash_passes(self, tmp_path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[project]\nname='x'\n")
        state = {"pyproject_hash": _common.hash_file(pyproject)}
        check = fd_doctor.check_pyproject_drift(state, pyproject)
        assert check.ok is True

    def test_different_hash_fails(self, tmp_path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[project]\nname='x'\n")
        state = {"pyproject_hash": "stale123"}
        check = fd_doctor.check_pyproject_drift(state, pyproject)
        assert check.ok is False
        assert "setup" in check.message.lower()

    def test_missing_hash_in_state_fails(self, tmp_path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[project]\nname='x'\n")
        check = fd_doctor.check_pyproject_drift({}, pyproject)
        assert check.ok is False
        assert "pyproject_hash" in check.message

    def test_missing_pyproject_file_fails(self, tmp_path):
        state = {"pyproject_hash": "abc"}
        check = fd_doctor.check_pyproject_drift(state, tmp_path / "nope.toml")
        assert check.ok is False
        assert "not found" in check.message.lower()


class TestWindowsVenvLayout:
    def test_windows_lib_site_packages_is_found(self, tmp_path):
        venv = tmp_path / "venv"
        site = venv / "Lib" / "site-packages"
        site.mkdir(parents=True)
        assert fd_doctor._venv_site_packages(venv) == [site]

    def test_posix_lib_python_site_packages_is_found(self, tmp_path):
        venv = tmp_path / "venv"
        site = venv / "lib" / "python3.11" / "site-packages"
        site.mkdir(parents=True)
        assert site in fd_doctor._venv_site_packages(venv)

    def test_no_site_packages_is_empty(self, tmp_path):
        assert fd_doctor._venv_site_packages(tmp_path / "venv") == []

    def test_windows_file_url_becomes_drive_path(self, monkeypatch):
        """pip writes file:///C:/... on Windows; the drive must not keep a leading slash."""
        import nturl2path
        monkeypatch.setattr(fd_doctor, "url2pathname", nturl2path.url2pathname)
        p = fd_doctor._file_url_to_path("file:///C:/Users/a%20b/fuzzydroid_fusion")
        assert str(p).replace("/", "\\") == "C:\\Users\\a b\\fuzzydroid_fusion"

    def test_posix_file_url_is_unquoted(self):
        p = fd_doctor._file_url_to_path("file:///tmp/a%20b/pkg")
        assert p == Path("/tmp/a b/pkg")


class TestTheAddin:
    """The add-in at AddIns/fusion_bridge is installed as the state file
    records, and is what the add-in list and the bridge row compare against."""

    @pytest.fixture
    def machine(self, tmp_path):
        from fuzzydroid_fusion.core import addin_install
        installed = tmp_path / "AddIns" / "fusion_bridge"
        installed.mkdir(parents=True)
        (installed / "fusion_bridge.py").write_text("# 1.1.0\n")
        checkout = tmp_path / "checkout" / "plugins" / "fusion" / "addin" / "fusion_bridge"
        checkout.mkdir(parents=True)
        (checkout / "fusion_bridge.py").write_text("# checkout\n")
        lst = tmp_path / "Autodesk Fusion 360" / "USER" / "JSLoadedScriptsinfo"
        lst.parent.mkdir(parents=True)
        state = {"addin_path": str(installed), "addin_mode": "copy",
                 "addin_digest": addin_install.digest(installed)}
        return {"installed": installed, "checkout": checkout, "list": lst, "state": state}

    @staticmethod
    def dev_link(machine):
        import shutil
        shutil.rmtree(machine["installed"])
        dir_link(machine["checkout"], machine["installed"])
        machine["state"].update(addin_mode="dev-link", addin_dev_source=str(machine["checkout"]))
        del machine["state"]["addin_digest"]

    def test_a_copy_passes_naming_the_mode(self, machine):
        check = fd_doctor.check_addin(machine["state"])
        assert check.ok and check.message == f"copy in {machine['installed']}"

    def test_a_dev_link_passes_naming_the_checkout(self, machine):
        self.dev_link(machine)
        check = fd_doctor.check_addin(machine["state"])
        assert check.ok and check.message == (
            f"dev link: {machine['installed']} -> {machine['checkout']} (development mode)")

    def test_an_install_that_does_not_match_the_recorded_mode_fails(self, machine):
        machine["state"]["addin_mode"] = "dev-link"
        machine["state"]["addin_dev_source"] = str(machine["checkout"])
        check = fd_doctor.check_addin(machine["state"])
        assert not check.ok and "is a copy" in check.message
        self.dev_link(machine)
        machine["state"]["addin_mode"] = "copy"
        check = fd_doctor.check_addin(machine["state"])
        assert not check.ok and "copy recorded" in check.message

    def test_a_copy_whose_files_changed_fails_and_says_setup_keeps_them(self, machine):
        (machine["installed"] / "fusion_bridge.py").write_text("# edited by hand\n")
        check = fd_doctor.check_addin(machine["state"])
        assert not check.ok and "differ from the copy setup installed" in check.message
        assert "addin-backups" in check.message

    @pytest.mark.parametrize("state", [
        {}, {"addin_symlink_path": "/AddIns/fusion_bridge"}], ids=["empty", "a linked install's"])
    def test_a_state_file_naming_no_installed_addin_fails_until_setup_runs(self, state):
        check = fd_doctor.check_addin(state)
        assert not check.ok and "re-run fusion setup workflow" in check.message

    def test_a_missing_install_fails(self, machine):
        import shutil
        shutil.rmtree(machine["installed"])
        check = fd_doctor.check_addin(machine["state"])
        assert not check.ok and check.message.startswith("missing: ")

    def test_the_list_and_the_bridge_compare_against_the_installed_folder(self, machine, monkeypatch):
        """An earlier install's checkout entry is stale; only the installed folder passes."""
        from fuzzydroid_fusion.core import addin_install
        machine["list"].write_text(json.dumps({"loadedScripts": [
            _bridge_entry(machine["installed"]), _bridge_entry(machine["checkout"])]}))
        check = fd_doctor.check_addin_list(machine["state"], [machine["list"]])
        assert not check.ok and str(machine["checkout"]) in check.message
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.resolve",
                            lambda: ({"transport": "uds", "path": "/tmp/fusion_bridge.sock"}, []))
        for serving, ok in ((machine["installed"], True), (machine["checkout"], False)):
            monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda s=serving: {
                "status": "ok", "addin_path": str(s), "addin_fingerprint": addin_install.fingerprint(s)})
            assert fd_doctor.check_bridge_ping(machine["state"]).ok is ok

    def test_in_dev_mode_the_checkout_behind_the_link_is_installed(self, machine, monkeypatch):
        from fuzzydroid_fusion.core import addin_install
        self.dev_link(machine)
        machine["list"].write_text(json.dumps({"loadedScripts": [
            _bridge_entry(machine["installed"]), _bridge_entry(machine["checkout"])]}))
        assert fd_doctor.check_addin_list(machine["state"], [machine["list"]]).ok
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.resolve",
                            lambda: ({"transport": "uds", "path": "/tmp/fusion_bridge.sock"}, []))
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda: {
            "status": "ok", "addin_path": str(machine["checkout"]),
            "addin_fingerprint": addin_install.fingerprint(machine["checkout"])})
        assert fd_doctor.check_bridge_ping(machine["state"]).ok


class TestCheckVenv:
    def test_missing_key_fails(self):
        check = fd_doctor.check_venv({})
        assert check.ok is False
        assert "venv_path" in check.message

    def test_missing_python_bin_fails(self, tmp_path):
        state = {"venv_path": str(tmp_path / "venv_that_doesnt_exist")}
        check = fd_doctor.check_venv(state)
        assert check.ok is False
        assert "python" in check.message.lower()

    def test_valid_venv_passes(self, tmp_path, monkeypatch):
        venv = tmp_path / "venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "python").touch()
        monkeypatch.setattr("fuzzydroid_fusion._common.detect_os", lambda: "macos")
        check = fd_doctor.check_venv({"venv_path": str(venv)})
        assert check.ok is True


class TestCheckBridgePing:
    def test_no_live_endpoint_returns_fail(self, monkeypatch):
        monkeypatch.setattr(
            "fuzzydroid_fusion.core.bridge.resolve", lambda: (None, [])
        )
        check = fd_doctor.check_bridge_ping()
        assert check.ok is False
        assert "no live endpoint" in check.message.lower()

    def test_a_fusion_running_an_add_in_that_serves_tcp_fails_typed(self, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.resolve", lambda: (None, []))
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.legacy_tcp_pid", lambda: 4272)
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: [4272])
        check = fd_doctor.check_bridge_ping()
        assert check.ok is False and check.message.startswith("bridge_serves_tcp: ")
        assert "File > Exit" in check.message

    def test_live_uds_endpoint_returns_pass(self, monkeypatch):
        monkeypatch.setattr(
            "fuzzydroid_fusion.core.bridge.resolve",
            lambda: ({"transport": "uds", "path": "/tmp/fusion_bridge.sock"}, []),
        )
        check = fd_doctor.check_bridge_ping()
        assert check.ok is True
        assert "uds:/tmp/fusion_bridge.sock" in check.message


class TestServingCopy:
    """doctor's bridge row fails typed when a copy other than the installed one
    serves, or the installed one runs older code than its files hold."""

    @pytest.fixture
    def state(self, tmp_path, monkeypatch):
        installed = tmp_path / "AddIns" / "fusion_bridge"
        (installed / "commands").mkdir(parents=True)
        (installed / "commands" / "entry.py").write_text("VERSION = '1.1.0'\n")
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.resolve",
                            lambda: ({"transport": "uds", "path": "/tmp/fusion_bridge.sock"}, []))
        return {"addin_path": str(installed), "installed": installed}

    def pong(self, state, **extra):
        from fuzzydroid_fusion.core import addin_install
        return dict({"status": "ok", "addin_path": str(state["installed"].resolve()),
                     "addin_fingerprint": addin_install.fingerprint(state["installed"])}, **extra)

    def test_the_installed_copy_passes(self, state, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda: self.pong(state))
        check = fd_doctor.check_bridge_ping(state)
        assert check.ok is True and str(state["installed"].resolve()) in check.message
        assert "fingerprint" in check.message

    @pytest.mark.parametrize("serving", ["/plugins/fusion/1.0.0/addin/fusion_bridge", None])
    def test_another_copy_fails_naming_both(self, state, monkeypatch, serving):
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping",
                            lambda: {"status": "ok", **({"addin_path": serving} if serving else {})})
        check = fd_doctor.check_bridge_ping(state)
        assert check.ok is False and check.message.startswith("bridge_not_installed_copy: ")
        assert str(state["installed"].resolve()) in check.message
        assert (serving or "reports no `addin_path`") in check.message
        assert "setup workflow while Fusion is closed" in check.message

    def test_older_code_than_the_installed_files_needs_a_restart(self, state, monkeypatch):
        """Setup replaced the add-in's files while Fusion ran the earlier ones."""
        loaded = self.pong(state)
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda: loaded)
        (state["installed"] / "commands" / "entry.py").write_text("VERSION = '1.2.0'\n")
        check = fd_doctor.check_bridge_ping(state)
        assert not check.ok and check.message.startswith("bridge_restart_required: ")
        assert "`fzd-fusion quit`, then `fzd-fusion launch`" in check.message

    def test_an_addin_reporting_no_fingerprint_needs_a_restart(self, state, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping",
                            lambda: self.pong(state, addin_fingerprint=None))
        check = fd_doctor.check_bridge_ping(state)
        assert not check.ok and "reports no fingerprint" in check.message


def _bridge_entry(folder, **extra):
    return dict({"name": "fusion_bridge", "path": f"{folder}/fusion_bridge.py", "location": 3,
                 "isRemoved": False, "isFavorite": False, "runOnStartup": True}, **extra)


class TestCheckAddinList:
    @pytest.fixture
    def fusion(self, tmp_path):
        installed = tmp_path / "plugin" / "fusion_bridge"
        installed.mkdir(parents=True)
        old = tmp_path / "old" / "fusion_bridge"
        old.mkdir(parents=True)
        link = tmp_path / "AddIns" / "fusion_bridge"
        link.parent.mkdir()
        dir_link(installed, link)
        lst = tmp_path / "Autodesk Fusion 360" / "USER" / "JSLoadedScriptsinfo"
        lst.parent.mkdir(parents=True)
        return {"installed": installed, "old": old, "link": link, "list": lst,
                "state": {"addin_path": str(link)}}

    def write(self, fusion, *entries):
        fusion["list"].write_text(json.dumps({"loadedScripts": list(entries)}, indent="\t"))

    def test_only_the_link_and_its_real_path_pass(self, fusion):
        self.write(fusion, _bridge_entry(fusion["installed"]), _bridge_entry(fusion["link"]))
        check = fd_doctor.check_addin_list(fusion["state"], [fusion["list"]])
        assert check.ok is True, check.message

    def test_stale_entries_are_listed_with_the_remedy(self, fusion, tmp_path):
        gone = tmp_path / "deleted-worktree" / "fusion_bridge"
        self.write(fusion, _bridge_entry(gone), _bridge_entry(fusion["link"]), _bridge_entry(fusion["old"]),
                   {"name": "Other", "path": f"{fusion['old']}/Other.py"})
        check = fd_doctor.check_addin_list(fusion["state"], [fusion["list"]])
        assert check.ok is False
        assert f"{gone} (missing) in {fusion['list']}" in check.message
        assert f"{fusion['old']} in {fusion['list']}" in check.message
        assert "quit Fusion and re-run fusion setup workflow" in check.message
        assert "Other" not in check.message

    def test_no_list_yet_passes(self, fusion):
        assert fd_doctor.check_addin_list(fusion["state"], []).ok is True

    def test_an_unreadable_list_fails(self, fusion):
        fusion["list"].write_text("{not json")
        check = fd_doctor.check_addin_list(fusion["state"], [fusion["list"]])
        assert check.ok is False and "unreadable" in check.message


class TestEditableInstallTarget:
    def test_percent_encoded_direct_url_matches(self, tmp_path, monkeypatch):
        """direct_url.json percent-encodes spaces; the check must decode them."""
        import json as _json
        monkeypatch.setattr("fuzzydroid_fusion._common.detect_os", lambda: "macos")
        plugin_root = tmp_path / "untitled folder" / "plugin"
        (plugin_root / "lib" / "fuzzydroid_fusion").mkdir(parents=True)
        venv = tmp_path / "venv"
        site = venv / "lib" / "python3.11" / "site-packages"
        dist = site / "fuzzydroid_fusion-0.2.0.dist-info"
        dist.mkdir(parents=True)
        target = (plugin_root / "lib" / "fuzzydroid_fusion").resolve()
        url = target.as_uri()  # as pip writes it
        assert "untitled%20folder" in url
        (dist / "direct_url.json").write_text(_json.dumps(
            {"url": url, "dir_info": {"editable": True}}))
        check = fd_doctor.check_editable_install_target(
            {"venv_path": str(venv)}, plugin_root)
        assert check.ok is True, check.message


class TestRunDoctor:
    def test_no_state_prints_table_and_returns_1(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
        rc = fd_doctor.run_doctor()
        assert rc == 1
        out = capsys.readouterr().out
        assert "| Check | Status | Detail |" in out
        assert "state file" in out

    def test_corrupt_state_does_not_crash(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
        (tmp_path / "fusion.toml").write_text("garbage = = =\n")
        rc = fd_doctor.run_doctor()
        assert rc == 1
        out = capsys.readouterr().out
        assert "state file" in out

    def test_all_checks_pass_returns_0(self, tmp_path, monkeypatch, capsys):
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
        monkeypatch.setattr("fuzzydroid_fusion._common.detect_os", lambda: "macos")

        # Prepare a valid venv layout
        venv = tmp_path / "venv"
        (venv / "bin").mkdir(parents=True)
        (venv / "bin" / "python").touch()

        # The add-in, copied into AddIns
        from fuzzydroid_fusion.core import addin_install
        installed = tmp_path / "AddIns" / "fusion_bridge"
        installed.mkdir(parents=True)
        (installed / "fusion_bridge.py").write_text("")

        # Valid pyproject + matching hash, bundled inside plugin_root
        plugin_root = tmp_path / "plugin"
        (plugin_root / "lib" / "fuzzydroid_fusion").mkdir(parents=True)
        pyproject = plugin_root / "lib" / "fuzzydroid_fusion" / "pyproject.toml"
        pyproject.write_text("[project]\nname='fuzzydroid-fusion'\n")

        # Fake editable install pointing at the plugin_root's bundled package
        site_packages = venv / "lib" / "python3.11" / "site-packages"
        dist_info = site_packages / "fuzzydroid_fusion-0.2.0.dist-info"
        dist_info.mkdir(parents=True)
        target = (plugin_root / "lib" / "fuzzydroid_fusion").resolve()
        (dist_info / "direct_url.json").write_text(
            json.dumps({"url": target.as_uri(), "dir_info": {"editable": True}})
        )

        _common.save_state(
            "fusion",
            {
                "plugin_version": "0.2.0",
                "venv_path": str(venv),
                "addin_path": str(installed),
                "addin_mode": "copy",
                "addin_digest": addin_install.digest(installed),
                "pyproject_hash": _common.hash_file(pyproject),
            },
        )

        monkeypatch.setattr(
            "fuzzydroid_fusion.core.bridge.resolve",
            lambda: ({"transport": "uds", "path": "/tmp/fusion_bridge.sock"}, []),
        )
        monkeypatch.setattr("fuzzydroid_fusion.core.bridge.ping", lambda: {
            "status": "ok", "addin_path": str(installed),
            "addin_fingerprint": addin_install.fingerprint(installed)})
        rc = fd_doctor.run_doctor(plugin_root=plugin_root)

        assert rc == 0
        out = capsys.readouterr().out
        assert "| Check |" in out
        assert "❌" not in out


class TestMain:
    def test_main_without_env_var_still_runs_doctor(self, monkeypatch, tmp_path, capsys):
        monkeypatch.delenv("CLAUDE_PLUGIN_ROOT", raising=False)
        monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
        rc = fd_doctor.main()
        assert rc == 1  # no state file → fails
        out = capsys.readouterr().out
        assert "| Check |" in out

    def test_main_with_env_var_passes_plugin_root(self, monkeypatch, tmp_path, capsys):
        plugin_root = tmp_path / "plugins" / "fusion"
        plugin_root.mkdir(parents=True)
        monkeypatch.setenv("CLAUDE_PLUGIN_ROOT", str(plugin_root))
        monkeypatch.setattr(
            "fuzzydroid_fusion._common.config_dir", lambda: tmp_path / "cfg"
        )
        (tmp_path / "cfg").mkdir()
        rc = fd_doctor.main()
        assert rc == 1  # no state file
