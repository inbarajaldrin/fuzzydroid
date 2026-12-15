"""The bridge's other clients, the robot jog panel and a scaffolded palette
panel, open the named pipe the way the CLI does: through the add-in's winpipe
(at identification level, only a bridge pipe of this computer, only when the
account its name carries owns it, with the bridge's access list) and only for
as long as their timeout. Neither connects to an older add-in's TCP endpoint.
Against in-memory pipes (tests/fake_pipes.py), on every OS."""
import importlib.util
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.fake_pipes import ALICE, FakePipes

PLUGIN = Path(__file__).resolve().parents[3]
ADDIN_WINPIPE = PLUGIN / "addin/fusion_bridge/lib/winpipe.py"
SCAFFOLD = PLUGIN / "skills/fusion/references/workflows/create-palette/scripts/scaffold_palette.py"
BOB = "S-1-5-21-1111111111-2222222222-3333333333-1002"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def jog(monkeypatch, tmp_path):
    client = _load("test_jog_bridge_client", PLUGIN / "jog/bridge_client.py")
    monkeypatch.setattr(client, "_config_dir", lambda: tmp_path)
    return client


@pytest.fixture
def panel(tmp_path, monkeypatch):
    subprocess.run([sys.executable, str(SCAFFOLD), "demo_panel", "--dest", str(tmp_path)],
                   check=True, capture_output=True)
    folder = tmp_path / "demo_panel"
    monkeypatch.syspath_prepend(str(folder))
    monkeypatch.delitem(sys.modules, "winpipe", raising=False)
    module = _load("test_demo_panel", folder / "panel.py")
    config = tmp_path / "config"
    monkeypatch.setattr(module.Path, "home", lambda: config)
    monkeypatch.setenv("APPDATA", str(config / "AppData" / "Roaming"))
    yield module, folder, config / ("AppData/Roaming" if sys.platform == "win32" else ".config")
    sys.modules.pop("winpipe", None)


def _pipes(winpipe, monkeypatch):
    fake = FakePipes(stopped=winpipe.Stopped)
    monkeypatch.setattr(winpipe, "default_api", lambda: fake)
    return fake


def _serve(fake, winpipe, name, reply):
    server = winpipe.Server(name, winpipe.sddl(ALICE), reply, api=fake)
    server.bind()
    threading.Thread(target=server.serve, daemon=True).start()
    return server


def _answer(conn):
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            return  # the client left without asking
        buf += chunk
    conn.sendall(json.dumps({"status": "ok", "output": "hi\n"}).encode() + b"\n")
    conn.recv(1)


def _silent(conn):
    try:
        conn.recv(4096)
        conn.recv(4096)
    except OSError:
        pass


def _discovery(folder, pipe):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fusion_bridge.json").write_text(json.dumps({"transport": "pipe", "pipe": pipe}))


@pytest.fixture(params=["jog", "panel"])
def client(request, monkeypatch, tmp_path):
    """(the request function, its winpipe module, the folder of its discovery file)."""
    if request.param == "jog":
        jog = request.getfixturevalue("jog")
        return jog.request, jog.winpipe(), tmp_path
    module, folder, config = request.getfixturevalue("panel")
    import winpipe  # the copy beside the panel
    return module.bridge_request, winpipe, config / "fuzzydroid"


def test_the_panel_carries_the_add_ins_winpipe(panel):
    _, folder, _ = panel
    assert (folder / "winpipe.py").read_bytes() == ADDIN_WINPIPE.read_bytes()


def test_a_request_over_the_pipe_gets_its_reply(client, monkeypatch):
    request, winpipe, config = client
    fake = _pipes(winpipe, monkeypatch)
    name = winpipe.pipe_name(ALICE)
    _discovery(config, name)
    server = _serve(fake, winpipe, name, _answer)
    try:
        assert request({"cmd": "exec_python", "code": "print('hi')"}, timeout=5)["output"] == "hi\n"
    finally:
        server.stop()


def test_the_timeout_bounds_the_wait_for_a_reply(client, monkeypatch):
    request, winpipe, config = client
    fake = _pipes(winpipe, monkeypatch)
    name = winpipe.pipe_name(ALICE)
    _discovery(config, name)
    server = _serve(fake, winpipe, name, _silent)
    try:
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            request({"cmd": "exec_python", "code": "1"}, timeout=0.3)
        assert time.monotonic() - start < 3
    finally:
        server.stop()


def test_a_pipe_another_account_made_is_refused(client, monkeypatch):
    request, winpipe, config = client
    fake = _pipes(winpipe, monkeypatch)
    name = winpipe.pipe_name(ALICE)
    _discovery(config, name)
    fake.server_process = winpipe.Holder(666, BOB, "C:\\squat.exe")
    server = _serve(fake, winpipe, name, _answer)
    try:
        with pytest.raises(winpipe.UntrustedServer):
            request({"cmd": "exec_python", "code": "1"}, timeout=5)
    finally:
        server.stop()


@pytest.mark.parametrize("pipe", ["\\\\attacker.example\\pipe\\x", "C:\\Users\\alice\\notes.txt"],
                         ids=["UNC", "file"])
def test_a_discovery_entry_that_is_no_bridge_pipe_is_never_opened(client, monkeypatch, pipe):
    request, winpipe, config = client
    monkeypatch.setattr(winpipe, "default_api", lambda: pytest.fail("opened " + pipe))
    _discovery(config, pipe)
    with pytest.raises(winpipe.NotABridgePipe):
        request({"cmd": "ping"}, timeout=1)


def test_an_older_add_ins_tcp_endpoint_is_never_connected_to(client, monkeypatch):
    request, winpipe, config = client
    config.mkdir(parents=True, exist_ok=True)
    (config / "fusion_bridge.json").write_text(json.dumps(
        {"transport": "tcp", "host": "127.0.0.1", "port": 8766, "pid": 7}))

    def no_socket(*a, **kw):
        raise AssertionError("opened a socket")
    monkeypatch.setattr("socket.socket", no_socket)
    monkeypatch.setattr("socket.create_connection", no_socket)
    with pytest.raises(ConnectionError, match="File > Exit"):
        request({"cmd": "ping"}, timeout=1)
