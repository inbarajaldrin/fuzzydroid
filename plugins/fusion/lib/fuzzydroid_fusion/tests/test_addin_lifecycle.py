"""The bridge add-in's lifecycle, without the proprietary Autodesk runtime.

Covers endpoint ownership (also between two copies of the add-in loaded in
one Fusion), which copy may serve (only the installed one, in any load
order), job cancellation when a caller's timeout passes,
the startup state that `ping` and the discovery file report, and the
model-baseline commands `quit` relies on.
"""

import importlib.util
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from tests.fake_design import FakeDesign, FakeDoc
from tests.fake_pipes import ALICE, FakePipes

ADDIN = Path(__file__).resolve().parents[3] / "addin/fusion_bridge"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_addin(monkeypatch):
    """The add-in's entry module, loaded with a stand-in for Fusion's `adsk`."""
    adsk = ModuleType("adsk")
    adsk.core = ModuleType("adsk.core")
    adsk.core.CustomEventHandler = object
    adsk.core.ApplicationEventHandler = object
    adsk.core.DocumentEventHandler = object
    adsk.fusion = ModuleType("adsk.fusion")
    adsk.fusion.Design = SimpleNamespace(cast=lambda p: p)
    for name, module in {
        "adsk": adsk,
        "adsk.core": adsk.core,
        "adsk.fusion": adsk.fusion,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    lib = ModuleType("test_addin.lib")
    lib.fusionAddInUtils = SimpleNamespace(log=lambda *a, **k: None)
    lib.model_baseline = _load("test_addin.lib.model_baseline", ADDIN / "lib/model_baseline.py")
    lib.winpipe = _load("test_addin.lib.winpipe", ADDIN / "lib/winpipe.py")
    monkeypatch.setitem(sys.modules, "test_addin", ModuleType("test_addin"))
    monkeypatch.setitem(sys.modules, "test_addin.lib", lib)
    monkeypatch.setitem(sys.modules, "test_addin.lib.fusionAddInUtils", lib.fusionAddInUtils)
    monkeypatch.setitem(sys.modules, "test_addin.lib.model_baseline", lib.model_baseline)
    monkeypatch.setitem(sys.modules, "test_addin.lib.winpipe", lib.winpipe)
    # On Windows the bridge serves a pipe named for the account: a test's own
    # name (that of an account that does not exist) keeps it apart from a real
    # bridge of the account running the tests.
    test_pipe = lib.winpipe.PREFIX + "S-1-5-21-" + "-".join(
        str(int(uuid.uuid4().hex[:7], 16)) for _ in range(4))
    monkeypatch.setattr(lib.winpipe, "pipe_name", lambda sid: test_pipe)
    monkeypatch.setitem(sys.modules, "test_addin.config", ModuleType("test_addin.config"))
    return _load("test_addin.commands.bridgeServer.entry", ADDIN / "commands/bridgeServer/entry.py")


@pytest.fixture
def addin(monkeypatch):
    return load_addin(monkeypatch)


@pytest.mark.parametrize("owner", ["this copy", "another Fusion", "another copy in this Fusion", "corrupt"])
def test_cleanup_preserves_another_instances_endpoint(
    tmp_path, monkeypatch, addin, owner
):
    monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path)
    discovery = tmp_path / "fusion_bridge.json"
    sock = tmp_path / "fusion_bridge.sock"
    sock.touch()
    discovery.write_text("corrupt" if owner == "corrupt" else json.dumps({
        "this copy": {"pid": os.getpid(), "owner": addin._TOKEN},
        "another Fusion": {"pid": -1, "owner": addin._TOKEN},
        "another copy in this Fusion": {"pid": os.getpid(), "owner": "another token"},
    }[owner]))
    addin._cleanup_discovery_files()
    assert discovery.exists() is (owner != "this copy")
    assert sock.exists() is (owner != "this copy")


class _FakeEvent:
    def __init__(self):
        self.handlers = []

    def add(self, handler):
        self.handlers.append(handler)
        return True

    def remove(self, handler):
        self.handlers.remove(handler)
        return True


class _FakeApp:
    isStartupComplete = True

    def __init__(self):
        self.startupCompleted, self.documentSaved = _FakeEvent(), _FakeEvent()
        self.custom = {}

    def registerCustomEvent(self, event_id):
        self.custom[event_id] = _FakeEvent()
        return self.custom[event_id]

    def unregisterCustomEvent(self, event_id):
        return self.custom.pop(event_id, None) is not None

    def fireCustomEvent(self, event_id, data):
        return True


def _ping(endpoint, pipes=None):
    """Ping the bridge at a discovery file's endpoint (`pipes`: the pipe calls to use)."""
    if endpoint["transport"] == "pipe":
        winpipe = sys.modules["test_addin.lib.winpipe"]
        # A real pipe here carries a test's name, not the account serving it.
        account = None if pipes else winpipe.current_user_sid()
        conn = winpipe.connect(endpoint["pipe"], 5, api=pipes, account=account)
    elif endpoint["transport"] == "uds":
        conn = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        conn.connect(endpoint["path"])
    else:
        conn = socket.create_connection((endpoint["host"], endpoint["port"]))
    with conn:
        conn.settimeout(5)
        conn.sendall(b'{"cmd": "ping"}\n')
        buf = b""
        while b"\n" not in buf:
            chunk = conn.recv(4096)
            assert chunk, "the bridge closed the connection"
            buf += chunk
        return json.loads(buf)


def _write_state(config, installed):
    """The fusion plugin's state file naming `installed` as the installed add-in
    (AddIns/fusion_bridge: a copy, or a link to a checkout)."""
    (config / "fusion.toml").write_text(f"addin_path = {json.dumps(str(installed))}\n")


def _wait(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


class TestTwoCopiesInOneFusion:
    """Fusion lists the add-in under its AddIns link and under its real path,
    and loads both copies into one process: one serves, the other stays idle."""

    @pytest.fixture
    def copies(self, addin, monkeypatch):
        second = _load("test_addin.commands.bridgeServer.entry_second", ADDIN / "commands/bridgeServer/entry.py")
        app = _FakeApp()
        monkeypatch.setattr(sys.modules["adsk.core"], "Application", SimpleNamespace(get=lambda: app),
                            raising=False)
        config = sys.modules["test_addin.config"]
        monkeypatch.setattr(config, "DEBUG", False, raising=False)
        monkeypatch.delenv(addin._BRIDGE_ENV_KEY, raising=False)
        folder = Path(tempfile.mkdtemp(prefix="fzd", dir=None if os.name == "nt" else "/tmp"))  # short: socket paths
        for copy in (addin, second):
            monkeypatch.setattr(copy, "_config_dir", lambda: folder)
        # Both copies are of the installed folder: the AddIns link and its real path.
        _write_state(folder, ADDIN)
        yield addin, second, app, folder
        for copy in (addin, second):
            if os.environ.get(copy._BRIDGE_ENV_KEY) == copy._TOKEN:
                copy.stop()
        shutil.rmtree(folder)

    @staticmethod
    def ping(folder):
        return _ping(json.loads((folder / "fusion_bridge.json").read_text()))

    @staticmethod
    def serving(folder):
        return (folder / "fusion_bridge.json").exists()

    def test_stopping_the_idle_copy_leaves_the_bridge_serving(self, copies):
        first, second, app, folder = copies
        first.start()
        _wait(lambda: self.serving(folder))
        second.start()  # Fusion runs the second copy too
        assert second._server_threads == [] and second._custom_event is None  # it owns nothing
        second.stop()
        assert os.environ[first._BRIDGE_ENV_KEY] == first._TOKEN
        assert json.loads((folder / "fusion_bridge.json").read_text())["owner"] == first._TOKEN
        assert self.ping(folder)["status"] == "ok"
        assert list(app.custom) == [first.CUSTOM_EVENT_ID]  # the serving copy's event is still registered

    def test_stopping_the_serving_copy_shuts_the_bridge_down(self, copies):
        first, second, app, folder = copies
        first.start()
        _wait(lambda: self.serving(folder))
        second.start()
        threads = list(first._server_threads)
        first.stop()
        assert not self.serving(folder) and first._BRIDGE_ENV_KEY not in os.environ
        assert app.custom == {} and app.startupCompleted.handlers == app.documentSaved.handlers == []
        _wait(lambda: not any(t.is_alive() for t in threads))  # the listener has closed
        # The idle copy does not take over: it never served, and stopping it touches nothing.
        assert second._server_threads == [] and second._custom_event is None
        second.stop()
        assert not self.serving(folder)

    def test_after_the_serving_copy_stopped_either_copy_can_be_started_again(self, copies):
        first, second, app, folder = copies
        first.start()
        _wait(lambda: self.serving(folder))
        second.start()
        first.stop()
        second.start()  # e.g. Run in Shift+S > Add-Ins
        _wait(lambda: self.serving(folder))
        assert json.loads((folder / "fusion_bridge.json").read_text())["owner"] == second._TOKEN
        assert self.ping(folder)["status"] == "ok"


class TestPipeTransport:
    """On Windows the bridge serves the named pipe of the account Fusion runs
    as, and nothing else: here against in-memory pipes (tests/fake_pipes.py)."""

    @pytest.fixture
    def bridge(self, addin, monkeypatch):
        app = _FakeApp()
        monkeypatch.setattr(sys.modules["adsk.core"], "Application", SimpleNamespace(get=lambda: app),
                            raising=False)
        monkeypatch.setattr(sys.modules["test_addin.config"], "DEBUG", False, raising=False)
        monkeypatch.delenv(addin._BRIDGE_ENV_KEY, raising=False)
        winpipe = sys.modules["test_addin.lib.winpipe"]
        pipes = FakePipes(stopped=winpipe.Stopped)
        monkeypatch.setattr(winpipe, "default_api", lambda: pipes)
        monkeypatch.setattr(winpipe, "pipe_name", lambda sid: winpipe.PREFIX + sid)
        monkeypatch.setattr(addin, "_transport", lambda: "pipe")
        monkeypatch.setattr(addin, "BIND_RETRY_INTERVAL", 0.05)
        folder = Path(tempfile.mkdtemp(prefix="fzd"))
        monkeypatch.setattr(addin, "_config_dir", lambda: folder)
        _write_state(folder, ADDIN)
        world = SimpleNamespace(addin=addin, pipes=pipes, folder=folder,
                                name=winpipe.PREFIX + ALICE, winpipe=winpipe)
        yield world
        if os.environ.get(addin._BRIDGE_ENV_KEY) == addin._TOKEN:
            addin.stop()
        shutil.rmtree(folder)

    @staticmethod
    def discovery(world):
        path = world.folder / "fusion_bridge.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_it_serves_the_accounts_pipe_and_advertises_it(self, bridge):
        bridge.addin.start()
        _wait(lambda: self.discovery(bridge))
        info = self.discovery(bridge)
        assert info["transport"] == "pipe" and info["pipe"] == bridge.name
        assert "tcp" not in info and "port" not in info  # no TCP at all
        [instance] = bridge.pipes.live(bridge.name)
        assert instance.security == f"D:P(A;;GA;;;{ALICE})(A;;GA;;;SY)(A;;GA;;;BA)"
        pong = _ping(info, bridge.pipes)
        assert pong["bridge"] == "fusion_bridge" and pong["pid"] == os.getpid()

    def test_stop_unblocks_the_pending_connect_and_frees_the_name(self, bridge):
        bridge.addin.start()
        _wait(lambda: self.discovery(bridge))
        threads = list(bridge.addin._server_threads)
        client = bridge.winpipe.connect(bridge.name, 5, api=bridge.pipes)  # connected, silent
        started = time.monotonic()
        bridge.addin.stop()
        assert time.monotonic() - started < bridge.addin.STOP_WAIT  # stop() waited for no timeout
        assert not any(t.is_alive() for t in threads)
        assert self.discovery(bridge) is None
        bridge.pipes.wait_until(lambda: bridge.pipes.live(bridge.name) == [])  # the client's too
        assert client.recv(10) == b""
        client.close()

    def test_a_start_right_after_a_stop_serves_again(self, bridge):
        bridge.addin.start()
        _wait(lambda: self.discovery(bridge))
        bridge.addin.stop()
        bridge.addin.start()  # e.g. Stop then Run in Shift+S > Add-Ins
        _wait(lambda: self.discovery(bridge))
        assert _ping(self.discovery(bridge), bridge.pipes)["status"] == "ok"

    def test_while_another_bridge_holds_the_name_it_waits_and_then_serves(self, bridge):
        other = bridge.pipes.create(bridge.name, "D:P(A;;GA;;;SY)", True)  # another Fusion's bridge
        bridge.addin.start()
        time.sleep(0.3)  # several bind attempts
        assert self.discovery(bridge) is None
        assert [i.security for i in bridge.pipes.live(bridge.name)] == ["D:P(A;;GA;;;SY)"]
        bridge.pipes.close(other)  # that Fusion quits
        _wait(lambda: self.discovery(bridge))
        assert _ping(self.discovery(bridge), bridge.pipes)["status"] == "ok"

    def test_a_program_holding_the_name_is_named_once_in_a_notice(self, bridge, monkeypatch):
        """Another account's program took the pipe's name before Fusion
        started: the add-in says which, once, and serves when it lets go."""
        notices = []
        monkeypatch.setattr(bridge.addin, "_notice", notices.append)
        bridge.pipes.server_process = bridge.winpipe.Holder(666, "S-1-5-21-9-9-9-1003",
                                                            "C:\\Users\\mallory\\squat.exe")
        squatter = bridge.pipes.create(bridge.name, "D:(A;;GA;;;WD)", True)
        bridge.pipes.server_process = bridge.winpipe.Holder(os.getpid(), ALICE, "Fusion360.exe")
        bridge.addin.start()
        time.sleep(0.3)  # several bind attempts
        held = [n for n in notices if "holds the named pipe" in n]
        assert len(held) == 1 and "squat.exe (pid 666, account S-1-5-21-9-9-9-1003)" in held[0]
        assert self.discovery(bridge) is None
        bridge.pipes.close(squatter)
        _wait(lambda: self.discovery(bridge))
        assert _ping(self.discovery(bridge), bridge.pipes)["status"] == "ok"

    def test_each_retry_closes_its_stop_event(self, bridge):
        bridge.pipes.create(bridge.name, "D:P(A;;GA;;;SY)", True)  # another Fusion's bridge
        bridge.addin.start()
        time.sleep(0.3)  # several bind attempts, each a server of its own
        bridge.addin.stop()
        assert len(bridge.pipes.events) > 2 and all(e.closed for e in bridge.pipes.events)

    def test_a_refused_bridge_still_stops_at_once(self, bridge):
        bridge.pipes.create(bridge.name, "D:P(A;;GA;;;SY)", True)
        bridge.addin.BIND_RETRY_INTERVAL = 30  # a stop must not wait for the next retry
        bridge.addin.start()
        threads = list(bridge.addin._server_threads)
        time.sleep(0.1)
        bridge.addin.stop()
        assert not any(t.is_alive() for t in threads)


def _copy_of_addin(root):
    """A copy of the add-in's code in its own fusion_bridge folder under `root`."""
    folder = root / "fusion_bridge"
    (folder / "commands" / "bridgeServer").mkdir(parents=True)
    shutil.copy(ADDIN / "commands/bridgeServer/entry.py", folder / "commands/bridgeServer/entry.py")
    return folder


def _is_link(path):
    from fuzzydroid_fusion._symlink import is_directory_link
    return is_directory_link(path)


def _unlink(link):
    os.rmdir(link) if os.name == "nt" else os.unlink(link)


def _link(link, target):
    """Point the AddIns link at `target`, as setup does (a junction on Windows)."""
    if os.path.lexists(link):
        _unlink(link)
    if os.name == "nt":
        import subprocess

        from fuzzydroid_fusion.core import handoff
        subprocess.run([str(handoff.system_folder() / "cmd.exe"), "/c", "mklink", "/J", str(link),
                        str(target)], check=True, capture_output=True)
    else:
        os.symlink(target, link, target_is_directory=True)


class TestOnlyTheInstalledCopyServes:
    """Fusion's add-in list keeps a folder the AddIns link pointed at before
    (an earlier plugin version, another checkout) and loads it, in an order of
    its own (on macOS sorted by path, so an earlier version can start first).
    Only the copy in the folder the link currently names may serve."""

    @pytest.fixture
    def fusion(self, addin, monkeypatch):
        """Two folders holding the add-in (`old`, `new`), the AddIns link setup
        made (to `new`), and a loader that runs a copy as Fusion would."""
        app = _FakeApp()
        monkeypatch.setattr(sys.modules["adsk.core"], "Application", SimpleNamespace(get=lambda: app),
                            raising=False)
        monkeypatch.delenv(addin._BRIDGE_ENV_KEY, raising=False)
        root = Path(tempfile.mkdtemp(prefix="fzd", dir=None if os.name == "nt" else "/tmp"))  # short: socket paths
        cfg = root / "cfg"
        cfg.mkdir()
        old, new = _copy_of_addin(root / "1.0.0"), _copy_of_addin(root / "1.1.0")
        (root / "AddIns").mkdir()
        link = root / "AddIns" / "fusion_bridge"
        _link(link, new)
        _write_state(cfg, link)
        loaded, notices = [], []

        def load(folder):
            copy = _load(f"test_addin.commands.bridgeServer.entry_{len(loaded)}",
                         folder / "commands/bridgeServer/entry.py")
            monkeypatch.setattr(copy, "_config_dir", lambda: cfg)
            monkeypatch.setattr(copy, "_notice", notices.append)
            loaded.append(copy)
            return copy

        world = SimpleNamespace(old=old, new=new, link=link, cfg=cfg, load=load, notices=notices)
        yield world
        for copy in loaded:
            if os.environ.get(copy._BRIDGE_ENV_KEY) == copy._TOKEN:
                copy.stop()
        if _is_link(link):
            _unlink(link)  # a junction first: rmtree would follow it on Windows
        shutil.rmtree(root)

    @staticmethod
    def serving(world):
        return TestTwoCopiesInOneFusion.ping(world.cfg)

    @staticmethod
    def idle(copy):
        return copy._server_threads == [] and copy._custom_event is None

    def test_a_stale_copy_loaded_first_stays_idle_and_the_installed_one_serves(self, fusion):
        stale, through_link, installed = (fusion.load(fusion.old), fusion.load(fusion.link),
                                          fusion.load(fusion.new))
        stale.start()
        assert self.idle(stale) and stale._BRIDGE_ENV_KEY not in os.environ
        assert not (fusion.cfg / "fusion_bridge.json").exists()
        through_link.start()
        installed.start()  # Fusion also lists the link's real path
        _wait(lambda: (fusion.cfg / "fusion_bridge.json").exists())
        assert self.idle(installed)  # one copy of the installed folder serves
        assert addins_folder(self.serving(fusion)["addin_path"]) == addins_folder(fusion.new)
        [why] = fusion.notices
        assert str(stale._OWN_FOLDER) in why and str(os.path.realpath(fusion.new)) in why
        assert "is not the installed add-in" in why

    def test_a_stale_copy_loaded_after_the_installed_one_stays_idle(self, fusion):
        installed, stale = fusion.load(fusion.link), fusion.load(fusion.old)
        installed.start()
        _wait(lambda: (fusion.cfg / "fusion_bridge.json").exists())
        stale.start()
        assert self.idle(stale) and "is not the installed add-in" in fusion.notices[0]
        installed.stop()
        stale.start()  # e.g. Run in Shift+S > Add-Ins: still not the installed copy
        assert self.idle(stale) and stale._BRIDGE_ENV_KEY not in os.environ
        assert not (fusion.cfg / "fusion_bridge.json").exists()

    def test_with_no_state_file_no_copy_serves(self, fusion):
        (fusion.cfg / "fusion.toml").unlink()
        copies = [fusion.load(fusion.link), fusion.load(fusion.new)]
        for copy in copies:
            copy.start()
        assert all(self.idle(c) for c in copies) and copies[0]._BRIDGE_ENV_KEY not in os.environ
        assert len(fusion.notices) == 2
        assert all("has no state file" in n and "Run the fusion setup workflow" in n
                   for n in fusion.notices)

    @pytest.mark.parametrize("state", ["corrupt = [", "venv_path = \"x\"\n", "addin_path = \"/nowhere\"\n"])
    def test_an_unusable_state_file_leaves_every_copy_idle(self, fusion, state):
        (fusion.cfg / "fusion.toml").write_text(state)
        copy = fusion.load(fusion.link)
        copy.start()
        assert self.idle(copy) and fusion.notices[0].startswith("Fusion Bridge: idle: ")
        assert "cannot tell whether it is the installed add-in" in fusion.notices[0]

    def test_a_python_without_tomllib_leaves_every_copy_idle(self, fusion, monkeypatch):
        """tomllib is Python 3.11+: a Python without it cannot read the state file."""
        monkeypatch.setitem(sys.modules, "tomllib", None)  # import tomllib raises ImportError
        copy = fusion.load(fusion.link)
        copy.start()
        assert self.idle(copy) and copy._BRIDGE_ENV_KEY not in os.environ
        assert "cannot be read" in fusion.notices[0]
        assert "cannot tell whether it is the installed add-in" in fusion.notices[0]

    def test_after_the_plugin_folder_moves_only_the_new_folder_serves(self, fusion):
        """Setup relinks AddIns to the new folder; Fusion's list still holds the old one."""
        _link(fusion.link, fusion.old)
        first = fusion.load(fusion.link)
        first.start()
        _wait(lambda: (fusion.cfg / "fusion_bridge.json").exists())
        assert addins_folder(self.serving(fusion)["addin_path"]) == addins_folder(fusion.old)
        first.stop()  # Fusion quits
        _link(fusion.link, fusion.new)  # setup run again after the plugin folder moved
        old_listed, through_link, new_listed = (fusion.load(fusion.old), fusion.load(fusion.link),
                                                fusion.load(fusion.new))
        for copy in (old_listed, through_link, new_listed):  # Fusion's next start, old folder first
            copy.start()
        _wait(lambda: (fusion.cfg / "fusion_bridge.json").exists())
        assert self.idle(old_listed) and self.idle(new_listed)
        assert os.environ[through_link._BRIDGE_ENV_KEY] == through_link._TOKEN
        assert addins_folder(self.serving(fusion)["addin_path"]) == addins_folder(fusion.new)


    def test_a_copy_in_addins_is_the_installed_copy(self, fusion):
        """Setup copies the add-in into AddIns/fusion_bridge; a checkout or
        version folder an earlier install linked stays listed until pruned."""
        _unlink(fusion.link)
        copy = _copy_of_addin(fusion.link.parent)
        _write_state(fusion.cfg, copy)
        old_listed, new_listed, installed = (fusion.load(fusion.old), fusion.load(fusion.new),
                                             fusion.load(copy))
        for c in (old_listed, new_listed, installed):
            c.start()
        _wait(lambda: (fusion.cfg / "fusion_bridge.json").exists())
        assert self.idle(old_listed) and self.idle(new_listed)
        assert os.environ[installed._BRIDGE_ENV_KEY] == installed._TOKEN
        assert addins_folder(self.serving(fusion)["addin_path"]) == addins_folder(copy)
        assert len(fusion.notices) == 2 and all(str(os.path.realpath(copy)) in n for n in fusion.notices)

    def test_the_folder_named_in_the_state_file_wins_over_where_addins_links(self, fusion):
        """The state file names the installed folder; a copy found through a link elsewhere stays idle."""
        other = _copy_of_addin(fusion.new.parents[1] / "other")
        _write_state(fusion.cfg, other)  # the AddIns link still names `new`
        through_link, other_listed = fusion.load(fusion.link), fusion.load(other)
        through_link.start()
        assert self.idle(through_link) and "is not the installed add-in" in fusion.notices[0]
        other_listed.start()
        _wait(lambda: (fusion.cfg / "fusion_bridge.json").exists())
        assert addins_folder(self.serving(fusion)["addin_path"]) == addins_folder(other)

    def test_in_dev_mode_the_checkout_behind_the_link_serves(self, fusion):
        """With --dev-link AddIns/fusion_bridge links to a checkout, so Fusion
        lists the checkout as the real folder: that copy is the installed one."""
        old_listed, checkout_listed = fusion.load(fusion.old), fusion.load(fusion.new)
        old_listed.start()
        checkout_listed.start()
        _wait(lambda: (fusion.cfg / "fusion_bridge.json").exists())
        assert self.idle(old_listed)
        assert addins_folder(self.serving(fusion)["addin_path"]) == addins_folder(fusion.new)

    def test_a_missing_installed_folder_leaves_every_copy_idle(self, fusion):
        _write_state(fusion.cfg, fusion.new.parents[1] / "gone" / "fusion_bridge")
        copy = fusion.load(fusion.link)
        copy.start()
        assert self.idle(copy) and "the installed add-in the state file names" in fusion.notices[0]


def addins_folder(path):
    return os.path.normcase(os.path.realpath(path))


class TestJobCancellation:
    def test_a_job_not_started_in_time_is_cancelled_and_never_runs(self, addin, monkeypatch):
        ran = []
        monkeypatch.setattr(addin, "_handle_command", lambda data: ran.append(data) or {"status": "ok"})
        reply = addin._dispatch_to_main_thread({"cmd": "close_documents", "timeout": 0.05})
        assert reply["error"] == "bridge_timeout" and reply["cancelled"] is True
        addin._drain_queue()  # the main thread frees up later
        assert ran == []

    def test_a_job_that_started_runs_to_completion(self, addin, monkeypatch):
        started, release = threading.Event(), threading.Event()

        def slow(data):
            started.set()
            release.wait(5)
            return {"status": "ok", "done": True}

        monkeypatch.setattr(addin, "_handle_command", slow)
        out = {}
        t = threading.Thread(target=lambda: out.update(addin._dispatch_to_main_thread(
            {"cmd": "exec_python", "timeout": 0.2})))
        t.start()
        while addin._work_queue.empty():
            pass
        main = threading.Thread(target=addin._drain_queue)
        main.start()
        started.wait(5)
        t.join(5)
        assert out["error"] == "bridge_timeout" and out["cancelled"] is False
        release.set()
        main.join(5)

    def test_a_prompt_job_returns_its_result(self, addin, monkeypatch):
        monkeypatch.setattr(addin, "_handle_command", lambda data: {"status": "ok", "x": 1})
        out = {}
        runner = threading.Thread(target=lambda: out.update(
            addin._dispatch_to_main_thread({"cmd": "get_document", "timeout": 5})))
        runner.start()
        while addin._work_queue.empty():
            pass
        addin._drain_queue()
        runner.join(5)
        assert out == {"status": "ok", "x": 1}

    @pytest.mark.parametrize("bad", [0, -1, "10", True, None])
    def test_a_bad_timeout_is_refused(self, addin, bad):
        reply = addin._dispatch_to_main_thread({"cmd": "get_document", "timeout": bad})
        assert reply["error"] == "bad_request"


class TestStartupState:
    def test_ping_reports_protocol_startup_and_the_copys_folder(self, addin):
        assert addin._pong()["protocol"] == addin.PROTOCOL == 2
        assert addin._pong()["addin_path"] == os.path.realpath(ADDIN)
        assert addin._pong()["startup_complete"] is False
        addin._startup_complete.set()
        assert addin._pong()["startup_complete"] is True

    def test_startup_rewrites_discovery_atomically(self, addin, monkeypatch, tmp_path):
        monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path)
        addin._write_discovery({"transport": "uds", "path": str(tmp_path / "s.sock")})
        first = json.loads((tmp_path / "fusion_bridge.json").read_text())
        assert first["startup_complete"] is False and first["pid"] == os.getpid()
        addin.StartupCompletedHandler().notify(None)
        info = json.loads((tmp_path / "fusion_bridge.json").read_text())
        assert info["startup_complete"] is True and info["transport"] == "uds"
        assert [p.name for p in tmp_path.iterdir()] == ["fusion_bridge.json"]  # no temp file left


class TestModelCommands:
    @pytest.fixture
    def fusion(self, addin, monkeypatch, tmp_path):
        monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path)
        docs = [FakeDoc("plate", FakeDesign()), FakeDoc("bracket", FakeDesign())]
        docs[0].isActive = True
        app = SimpleNamespace(documents=docs, activeDocument=docs[0], hasActiveJobs=False)
        sys.modules["adsk.core"].Application = SimpleNamespace(get=lambda: app)
        return docs

    def test_launch_records_then_a_pan_closes_silently(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        for d in fusion:
            d.pan()
        r = addin._cmd_close_documents({"discard_unsaved": False})
        assert r["refused"] == [] and [d["name"] for d in r["closed"]] == ["plate", "bracket"]
        assert all(d.closed for d in fusion)

    def test_a_geometry_change_refuses_and_closes_nothing(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch"})
        fusion[1].design.add_body("rib", volume=2.0)
        r = addin._cmd_close_documents({"discard_unsaved": False})
        assert [d["name"] for d in r["refused"]] == ["bracket"]
        assert r["refused"][0]["changed"] == ["timeline", "geometry"]
        assert not any(d.closed for d in fusion)

    def test_discard_unsaved_closes_a_changed_document(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch"})
        fusion[0].design.set_parameter("width", "30 mm", 3.0)
        r = addin._cmd_close_documents({"discard_unsaved": True})
        assert r["refused"] == [] and all(d.closed for d in fusion)
        assert [d["name"] for d in r["closed"] if d["would_lose_changes"]] == ["plate"]

    def test_launch_again_keeps_the_first_baseline(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        fusion[0].design.add_body("boss", volume=1.0)
        again = addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        assert [d["recorded"] for d in again["documents"]] == [False, False]
        changes = addin._cmd_model_changes()["documents"]
        assert [c["verdict"] for c in changes] == ["changed", "unchanged"]

    def test_a_cloud_save_resets_the_baseline(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch"})
        fusion[0].design.add_body("boss", volume=1.0)
        addin.DocumentSavedHandler().notify(SimpleNamespace(document=fusion[0]))
        assert [c["verdict"] for c in addin._cmd_model_changes()["documents"]] == ["unchanged"] * 2

    def test_a_document_modified_when_first_seen_is_refused_until_saved(self, addin, fusion):
        fusion[1].isModified = True  # the user's unsaved work, open before launch
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        r = addin._cmd_close_documents({"discard_unsaved": False})
        assert [(d["name"], d["verdict"]) for d in r["refused"]] == [("bracket", "unsaved_when_first_seen")]
        assert not any(d.closed for d in fusion)
        addin.DocumentSavedHandler().notify(SimpleNamespace(document=fusion[1]))
        assert addin._cmd_close_documents({"discard_unsaved": False})["refused"] == []

    @pytest.mark.parametrize("fmt", ["stl", "step"])
    def test_an_stl_or_step_export_leaves_unsaved_user_work_refused(self, addin, fusion, fmt, tmp_path):
        fusion[0].isModified = True  # the user's unsaved work, open before launch
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        _give_export_manager(addin, fusion[0])
        r = addin._cmd_export({"path": str(tmp_path / f"plate.{fmt}")}, fmt)
        assert r["status"] == "ok" and r["baseline"]["recorded"] is True
        refused = addin._cmd_close_documents({"discard_unsaved": False})["refused"]
        assert [(d["name"], d["verdict"]) for d in refused] == [("plate", "unsaved_when_first_seen")]
        assert not any(d.closed for d in fusion)

    def test_an_f3d_export_saves_unsaved_user_work(self, addin, fusion, tmp_path):
        fusion[0].isModified = True
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        _give_export_manager(addin, fusion[0])
        assert addin._cmd_export({"path": str(tmp_path / "plate.f3d")}, "f3d")["status"] == "ok"
        assert addin._cmd_close_documents({"discard_unsaved": False})["refused"] == []

    def test_an_export_without_a_path_goes_to_the_temp_folder(self, addin, fusion, tmp_path, monkeypatch):
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
        _give_export_manager(addin, fusion[0])
        r = addin._cmd_export({}, "stl")
        assert r["status"] == "ok" and r["path"] == str(tmp_path / "plate.stl")

    def test_close_needs_an_explicit_choice(self, addin, fusion):
        assert addin._cmd_close_documents({})["error"] == "bad_request"


class TestSaveToTheCloud:
    """`fzd-fusion save`, run through a fake bridge into the add-in's own handlers."""

    @pytest.fixture
    def fusion(self, addin, monkeypatch, tmp_path):
        monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path)
        docs = [FakeDoc("plate v4", FakeDesign()), FakeDoc("Untitled", FakeDesign(), saved=False)]
        docs[0].isActive = True
        hardware = SimpleNamespace(name="hardware", dataFolders=[], dataFiles=[])
        robots = SimpleNamespace(name="Robots", rootFolder=SimpleNamespace(
            name="Robots", dataFolders=[hardware], dataFiles=[]))
        app = SimpleNamespace(documents=docs, activeDocument=docs[0], hasActiveJobs=True,
                              data=SimpleNamespace(dataProjects=[robots]))
        sys.modules["adsk.core"].Application = SimpleNamespace(get=lambda: app)
        from fuzzydroid_fusion.core import bridge
        monkeypatch.setattr(bridge, "send_command", lambda cmd, timeout=None: addin._handle_command(cmd))
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        return app

    @staticmethod
    def fzd(*args):
        from click.testing import CliRunner

        from fuzzydroid_fusion.cli import cli
        r = CliRunner().invoke(cli, ["--json", *args])
        return r.exit_code, json.loads(r.output)

    def test_a_saved_document_gets_a_new_version_and_quit_closes_it(self, addin, fusion):
        plate = fusion.documents[0]
        plate.design.add_body("boss", volume=1.0)
        plate.edit()
        assert [d["name"] for d in addin._cmd_close_documents({"discard_unsaved": False})["refused"]] \
            == ["plate v4"]
        code, r = self.fzd("save", "--description", "boss added")
        assert code == 0 and r["saved"] == "new_version" and r["baseline"]["recorded"] is True
        assert plate.saves == [("save", "boss added")]
        assert addin._cmd_close_documents({"discard_unsaved": False})["refused"] == []

    def test_a_save_clears_work_that_was_unsaved_when_first_seen(self, addin, fusion):
        late = FakeDoc("bracket", FakeDesign(), modified=True)  # the user's unsaved work
        fusion.documents.append(late)
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        code, r = self.fzd("save", "--document", "bracket")
        assert code == 0 and late.saves == [("save", "")]
        assert addin._cmd_model_changes()["documents"][2]["verdict"] == "unchanged"

    def test_a_never_saved_document_needs_a_project(self, addin, fusion):
        code, r = self.fzd("save", "--document", "Untitled")
        assert code == 1 and r["error"] == "save_location_required"
        assert fusion.documents[1].saves == []

    def test_a_never_saved_document_is_saved_into_the_named_folder(self, addin, fusion):
        before = fusion.documents[1].creationId
        code, r = self.fzd("save", "--document", "Untitled", "--project", "Robots",
                           "--folder", "hardware", "--name", "gripper")
        assert code == 0 and r["saved"] == "save_as" and r["document"] == "gripper"
        assert fusion.documents[1].saves == [("saveAs", "gripper", "hardware", "")]
        # Fusion gives it a new id; the reply says so, and quit finds it unchanged.
        assert r["previous_document_id"] == before != r["document_id"] == fusion.documents[1].creationId
        assert addin._cmd_model_changes()["documents"][1]["verdict"] == "unchanged"

    def test_a_save_as_without_a_name_is_refused(self, addin, fusion):
        """Fusion would save it as "Untitled"."""
        r = addin._cmd_save_document({"document": "Untitled", "project": "Robots", "name": ""})
        assert r["error"] == "bad_request" and fusion.documents[1].saves == []
        code, _ = TestSaveToTheCloud.run_cli("save", "--document", "Untitled", "--project", "Robots")
        assert code == 2  # the CLI refuses it too, as a usage error

    def test_an_unchanged_document_gets_no_version(self, addin, fusion):
        code, r = self.fzd("save")
        assert code == 0 and r["saved"] == "unchanged"

    @pytest.mark.parametrize("args, error", [
        (["--document", "nothing open by this name"], "document_not_found"),
        (["--document-id", "no-such-id"], "document_not_found"),
        (["--project", "Robots", "--folder", "no such folder", "--name", "x"], "save_location_not_found"),
        (["--project", "No such project", "--name", "x"], "save_location_not_found"),
        (["--document", "Untitled"], "save_location_required"),
    ])
    def test_a_missing_document_or_place_is_a_typed_error_with_a_remedy(self, addin, fusion, args, error):
        code, r = self.fzd("save", *args)
        assert code == 1 and r["error"] == error and r["remedy"]
        assert all(d.saves == [] for d in fusion.documents)

    def test_a_failed_save_is_a_typed_error(self, addin, fusion, monkeypatch):
        monkeypatch.setattr(fusion.documents[0], "save", lambda description: False)
        code, r = self.fzd("save")
        assert code == 1 and r["error"] == "save_failed" and "File > Save" in r["remedy"]

    def test_an_add_in_without_save_needs_a_restart(self, addin, fusion, monkeypatch):
        from fuzzydroid_fusion.core import bridge
        monkeypatch.setattr(bridge, "send_command", lambda cmd, timeout=None: {
            "status": "error", "message": f"Unknown command: {cmd['cmd']}"})
        code, r = self.fzd("save")
        assert code == 1 and r["error"] == "bridge_restart_required"
        assert "`fzd-fusion quit`, then `fzd-fusion launch`" in r["remedy"]

    def test_two_documents_of_one_name_are_ambiguous_and_ids_tell_them_apart(self, addin, fusion):
        """Two "Untitled" designs: a name picks neither; each id picks its own."""
        twin = FakeDoc("Untitled", FakeDesign(), saved=True)
        fusion.documents.append(twin)
        code, r = self.fzd("save", "--document", "Untitled")
        assert code == 1 and r["error"] == "document_ambiguous" and "--document-id" in r["remedy"]
        assert [m["id"] for m in r["matches"]] == [fusion.documents[1].creationId, twin.creationId]
        assert all(d.saves == [] for d in fusion.documents)
        twin.edit()
        code, r = self.fzd("save", "--document-id", twin.creationId)
        assert code == 0 and r["document_id"] == twin.creationId and r["saved"] == "new_version"
        assert twin.saves == [("save", "")] and fusion.documents[1].saves == []

    def test_a_document_that_is_not_active_is_saved_not_the_active_one(self, addin, fusion):
        late = FakeDoc("bracket v2", FakeDesign())
        fusion.documents.append(late)
        late.design.add_body("rib", volume=1.0)
        late.edit()
        code, r = self.fzd("save", "--document-id", late.creationId)
        assert code == 0 and r["document"] == "bracket v2" and late.saves == [("save", "")]
        assert fusion.documents[0].saves == [] and fusion.activeDocument is fusion.documents[0]
        assert addin._cmd_model_changes()["documents"][2]["verdict"] == "unchanged"

    @staticmethod
    def run_cli(*args):
        from click.testing import CliRunner

        from fuzzydroid_fusion.cli import cli
        r = CliRunner().invoke(cli, ["--json", *args])
        return r.exit_code, r.output


class TestExportsLoseNothing:
    """`fzd-fusion export`, run through a fake bridge into the add-in's own
    handlers: an export counts as a save at quit, so it must never overwrite
    another design's file, nor count a file it did not write."""

    @pytest.fixture
    def fusion(self, addin, monkeypatch, tmp_path):
        monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path / "cfg")
        monkeypatch.chdir(tmp_path)
        docs = [FakeDoc("Untitled", FakeDesign(), saved=False), FakeDoc("Untitled", FakeDesign(), saved=False)]
        app = SimpleNamespace(documents=docs, activeDocument=docs[0], hasActiveJobs=False)
        sys.modules["adsk.core"].Application = SimpleNamespace(get=lambda: app)
        for d in docs:
            d.design.exportManager = _FakeExportManager()
        docs[0].isActive = True
        from fuzzydroid_fusion.core import bridge
        monkeypatch.setattr(bridge, "send_command", lambda cmd, timeout=None: addin._handle_command(cmd))
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        return SimpleNamespace(app=app, docs=docs, outputs=tmp_path / "outputs")

    @staticmethod
    def fzd(*args):
        code, out = TestSaveToTheCloud.run_cli(*args)
        return code, json.loads(out)

    @staticmethod
    def change(doc, body):
        doc.design.add_body(body, volume=1.0)
        doc.edit()

    def refused(self, addin):
        return [d["id"] for d in addin._cmd_close_documents({"discard_unsaved": False})["refused"]]

    def test_two_untitled_designs_never_share_a_file_and_quit_keeps_the_second(self, addin, fusion):
        first, second = fusion.docs
        self.change(first, "rib")
        self.change(second, "boss")
        code, r = self.fzd("export", "f3d")  # the active one
        assert code == 0 and r["path"] == str(fusion.outputs / "Untitled.f3d")
        assert r["document_id"] == first.creationId
        written = (fusion.outputs / "Untitled.f3d").read_bytes()
        code, r = self.fzd("export", "f3d", "--document-id", second.creationId)
        assert code == 1 and r["error"] == "export_exists" and "--overwrite" in r["remedy"]
        assert (fusion.outputs / "Untitled.f3d").read_bytes() == written
        assert self.refused(addin) == [second.creationId]  # its design is still not kept anywhere

    def test_quits_remedy_gives_each_document_its_own_file(self, addin, fusion):
        from fuzzydroid_fusion.core import lifecycle

        for d, body in zip(fusion.docs, ("rib", "boss")):
            self.change(d, body)
        at_risk = addin._cmd_model_changes()["documents"]
        err = lifecycle._model_changed([d for d in at_risk if d["would_lose_changes"]], pid=1)
        commands = [d["export_command"] for d in err.details["documents"]]
        assert len({c.split("--path ")[1] for c in commands}) == 2
        for d, command in zip(fusion.docs, commands):
            assert f"--document-id {d.creationId}" in command
            code, r = self.fzd(*command.split()[2:])
            assert code == 0, r
        assert self.refused(addin) == [] and len(list(fusion.outputs.iterdir())) == 2
        assert all("--project <project> --name <name>" in d["save_command"]
                   for d in err.details["documents"])  # never saved: it needs a place

    def test_overwrite_replaces_the_file(self, addin, fusion):
        fusion.outputs.mkdir()
        (fusion.outputs / "part.stl").write_bytes(b"an older export")
        code, r = self.fzd("export", "stl", "--path", "outputs/part.stl", "--overwrite")
        assert code == 0 and (fusion.outputs / "part.stl").read_bytes() == b"solid"
        assert [p.name for p in fusion.outputs.iterdir()] == ["part.stl"]  # no hidden file left

    def test_a_file_fusion_did_not_write_is_no_export(self, addin, fusion):
        """Fusion's export reports success into a missing folder or onto a
        folder, writing nothing; a stale file at the path must not pass."""
        first = fusion.docs[0]
        self.change(first, "rib")
        first.design.exportManager = _FakeExportManager(writes=False)
        fusion.outputs.mkdir()
        (fusion.outputs / "part.step").write_bytes(b"stale")
        code, r = self.fzd("export", "step", "--path", "outputs/part.step", "--overwrite")
        assert code == 1 and r["error"] == "export_failed" and r["remedy"]
        assert (fusion.outputs / "part.step").read_bytes() == b"stale"
        assert [p.name for p in fusion.outputs.iterdir()] == ["part.step"]
        assert first.creationId in self.refused(addin)  # no baseline was recorded

    def test_a_file_that_appears_during_the_export_is_never_replaced(self, addin, fusion):
        fusion.outputs.mkdir()
        manager = fusion.docs[0].design.exportManager
        real = manager.execute

        def meanwhile(opts):
            (fusion.outputs / "part.stl").write_bytes(b"another program's")
            return real(opts)
        manager.execute = meanwhile
        code, r = self.fzd("export", "stl", "--path", "outputs/part.stl")
        assert code == 1 and r["error"] == "export_exists" and "--overwrite" in r["remedy"]
        assert (fusion.outputs / "part.stl").read_bytes() == b"another program's"
        assert [p.name for p in fusion.outputs.iterdir()] == ["part.stl"]  # no hidden file left

    def test_the_move_into_place_refuses_an_existing_file_in_one_step(self, addin, tmp_path):
        (tmp_path / "tmp").write_bytes(b"export")
        (tmp_path / "part.stl").write_bytes(b"there first")
        with pytest.raises(FileExistsError):
            addin._put_in_place(str(tmp_path / "tmp"), str(tmp_path / "part.stl"), False)
        assert (tmp_path / "part.stl").read_bytes() == b"there first"
        addin._put_in_place(str(tmp_path / "tmp"), str(tmp_path / "new.stl"), False)
        assert sorted(p.name for p in tmp_path.iterdir()) == ["new.stl", "part.stl"]

    @pytest.mark.parametrize("fmt, path", [("stl", "outputs/part"), ("step", "outputs/part.stl"),
                                           ("f3d", "outputs/part.f3d.txt")])
    def test_a_path_without_the_formats_ending_is_refused_before_exporting(self, addin, fusion,
                                                                          fmt, path):
        code, r = self.fzd("export", fmt, "--path", path)
        assert code == 1 and r["error"] == "export_path_unwritable" and "." + fmt[:3] in r["remedy"]
        assert fusion.docs[0].design.exportManager.written == []

    def test_a_file_fusion_writes_under_another_ending_is_cleaned_up(self, addin, fusion):
        fusion.outputs.mkdir()
        manager = fusion.docs[0].design.exportManager

        def appends(opts):
            Path(opts.filename + ".stl").write_bytes(b"solid")  # Fusion's own ending added
            return True
        manager.execute = appends
        code, r = self.fzd("export", "stl", "--path", "outputs/part.stl")
        assert code == 1 and r["error"] == "export_failed"
        assert list(fusion.outputs.iterdir()) == []

    def test_a_folder_at_the_path_is_refused(self, addin, fusion):
        (fusion.outputs / "part.f3d").mkdir(parents=True)
        code, r = self.fzd("export", "f3d", "--path", "outputs/part.f3d", "--overwrite")
        assert code == 1 and r["error"] == "export_path_unwritable"

    def test_a_folder_that_cannot_be_made_is_a_typed_error(self, addin, fusion, tmp_path):
        (tmp_path / "a_file").write_text("x")
        code, r = self.fzd("export", "f3d", "--path", "a_file/part.f3d")
        assert code == 1 and r["error"] == "export_path_unwritable" and r["remedy"]

    def test_a_document_that_is_not_active_is_exported_and_stays_inactive(self, addin, fusion):
        second = fusion.docs[1]
        code, r = self.fzd("export", "stl", "--document-id", second.creationId, "--path", "outputs/b.stl")
        assert code == 0 and second.design.exportManager.written and not fusion.docs[0].design.exportManager.written
        assert fusion.app.activeDocument is fusion.docs[0] and not second.isActive

    def test_a_document_without_a_design_is_a_typed_error(self, addin, fusion):
        drawing = FakeDoc("drawing", None)
        fusion.docs.append(drawing)
        code, r = self.fzd("export", "f3d", "--document-id", drawing.creationId)
        assert code == 1 and r["error"] == "no_design" and "--document-id" in r["remedy"]

    @pytest.mark.parametrize("command", ["bodies", "components", "bbox", "timeline"])
    def test_a_design_command_without_an_active_design_says_to_activate_one(self, addin, fusion,
                                                                              command):
        """The design commands read the active design and take no --document-id;
        an error exits 1, like export and save."""
        fusion.app.activeProduct = None  # Fusion's Home tab
        code, r = self.fzd("design", command)
        assert code == 1 and r["error"] == "no_design"
        assert r["remedy"].startswith("Activate a design") and "--document-id" not in r["remedy"]

    @pytest.mark.parametrize("command", ["info", "bodies", "components", "bbox", "timeline"])
    def test_a_design_command_exits_0_on_success_and_1_on_an_error(self, fusion, monkeypatch,
                                                                     command):
        from fuzzydroid_fusion.core import bridge
        monkeypatch.setattr(bridge, "send_command", lambda cmd, timeout=None: {"status": "ok"})
        assert self.fzd("design", command)[0] == 0
        down = {"status": "error", "error": "fusion_not_running", "message": "m", "remedy": "r"}
        monkeypatch.setattr(bridge, "send_command", lambda cmd, timeout=None: down)
        code, r = self.fzd("design", command)
        assert code == 1 and r["error"] == "fusion_not_running"

    def test_an_older_addin_that_ignores_the_document_is_refused_before_exporting(self, addin, fusion,
                                                                                  monkeypatch):
        from fuzzydroid_fusion.core import bridge
        sent = []

        def older(cmd, timeout=None):
            sent.append(cmd["cmd"])
            return {"status": "ok", "name": "Untitled", "bodies": 1, "components": 0}

        monkeypatch.setattr(bridge, "send_command", older)
        code, r = self.fzd("export", "f3d", "--document-id", fusion.docs[1].creationId)
        assert code == 1 and r["error"] == "bridge_restart_required" and sent == ["get_document"]


class _FakeExportManager:
    """Writes a stand-in file where Fusion's export manager would write the
    export, or, like Fusion's into a missing folder, reports success and
    writes nothing (`writes=False`)."""

    def __init__(self, writes=True):
        self.writes = writes
        self.written = []

    def _options(self, path):
        return SimpleNamespace(filename=path)

    def createSTEPExportOptions(self, path, root):
        return self._options(path)

    def createSTLExportOptions(self, root):
        return self._options(None)

    def createFusionArchiveExportOptions(self, path):
        return self._options(path)

    def execute(self, opts):
        if self.writes:
            Path(opts.filename).write_bytes(b"solid")
            self.written.append(opts.filename)
        return True


def _give_export_manager(addin, doc, writes=True):
    doc.design.exportManager = _FakeExportManager(writes)
    app = sys.modules["adsk.core"].Application.get()
    for d in app.documents:
        d.isActive = d is doc
    app.activeDocument, app.activeProduct = doc, doc.design
    return doc.design.exportManager
