"""Tests for fuzzydroid_fusion.core.bridge endpoint resolution and verification."""
import json
import socket
import threading
import time
from unittest.mock import patch

import pytest

from fuzzydroid_fusion.core import bridge, winpipe
from tests.fake_pipes import ALICE, FakePipes

BOB = "S-1-5-21-1111111111-2222222222-3333333333-1002"  # EXAMPLE\bob
CAROL = "S-1-5-21-1111111111-2222222222-3333333333-1003"  # EXAMPLE\carol


class TestIsBridgeResponse:
    @pytest.mark.parametrize("data", [b"[]", b"null", b"42", b'"hello"'])
    def test_other_json_types_are_rejected(self, data):
        assert bridge._is_bridge_response(data) is False

    def test_new_bridge_signature_accepted(self):
        data = json.dumps({"status": "ok", "bridge": "fusion_bridge", "pid": 1}).encode()
        assert bridge._is_bridge_response(data) is True

    def test_unsigned_pong_rejected(self):
        """Only responses carrying the bridge signature are trusted."""
        data = json.dumps({"status": "ok", "message": "pong", "pid": 1}).encode()
        assert bridge._is_bridge_response(data) is False

    def test_foreign_service_rejected(self):
        data = b'{"jsonrpc": "2.0", "result": "something else"}\n'
        assert bridge._is_bridge_response(data) is False

    def test_non_json_rejected(self):
        assert bridge._is_bridge_response(b"HTTP/1.1 400 Bad Request\r\n") is False

    def test_empty_rejected(self):
        assert bridge._is_bridge_response(b"") is False


@pytest.fixture
def config(tmp_path, monkeypatch):
    """This account's fuzzydroid config folder, with no env override set, on
    macOS or Linux (`on_windows` makes it Windows)."""
    for key in ("FUSION_BRIDGE_SOCKET", "FUSION_BRIDGE_PIPE", "FUSION_BRIDGE_PORT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("fuzzydroid_fusion._common.config_dir", lambda: tmp_path)
    monkeypatch.setattr(bridge, "_on_windows", lambda: False)
    return tmp_path


def _discovery(folder, endpoint):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fusion_bridge.json").write_text(json.dumps(endpoint))


OWN_PIPE = winpipe.pipe_name(ALICE)
BOB_PIPE = winpipe.pipe_name(BOB)
OLD_TCP = {"transport": "tcp", "host": "127.0.0.1", "port": 8766, "pid": 7}


@pytest.fixture
def on_windows(config, monkeypatch):
    """The CLI on Windows, run by EXAMPLE\\alice."""
    monkeypatch.setattr(bridge, "_on_windows", lambda: True)
    monkeypatch.setattr(bridge, "_own_pipe", lambda: OWN_PIPE)


class TestCandidates:
    def test_env_socket_is_first_priority(self, config, monkeypatch):
        monkeypatch.setenv("FUSION_BRIDGE_SOCKET", "/tmp/custom.sock")
        assert next(bridge._candidates()) == {"transport": "uds", "path": "/tmp/custom.sock"}

    def test_discovery_json_parsed(self, config):
        _discovery(config, {"transport": "uds", "path": str(config / "b.sock"), "pid": 42})
        first = next(bridge._candidates())
        assert first["transport"] == "uds" and first["pid"] == 42

    def test_no_tcp_port_is_scanned(self, config):
        assert [c for c in bridge._candidates() if c["transport"] == "tcp"] == []

    def test_macos_and_linux_never_try_a_pipe(self, config, monkeypatch):
        monkeypatch.setenv("FUSION_BRIDGE_PIPE", "anything")
        (config / "fusion_bridge.sock").touch()
        assert list(bridge._candidates()) == [
            {"transport": "uds", "path": str(config / "fusion_bridge.sock")}]

    @pytest.mark.parametrize("content", ["{not json!!!", "[]", '{"transport": "carrier pigeon"}',
                                         '{"transport": "pipe"}'])
    def test_an_unusable_discovery_file_is_skipped(self, config, content):
        (config / "fusion_bridge.json").write_text(content)
        assert list(bridge._candidates()) == []  # must not raise


class TestCandidatesOnWindows:
    def test_the_order_is_env_then_discovery_then_own_pipe_then_other_accounts(
            self, config, on_windows, monkeypatch):
        monkeypatch.setenv("FUSION_BRIDGE_PIPE", r"\\.\pipe\custom")
        _discovery(config, {"transport": "pipe", "pipe": OWN_PIPE, "pid": 5})
        monkeypatch.setattr(bridge, "_fusion_users", lambda: [BOB])
        assert [(c["transport"], c.get("pipe"), c.get("pid")) for c in bridge._candidates()] == [
            ("pipe", r"\\.\pipe\custom", None),
            ("pipe", OWN_PIPE, 5),         # the discovery file
            ("pipe", OWN_PIPE, None),      # the fixed name
            ("pipe", BOB_PIPE, None),      # bob's fixed name
        ]

    @pytest.mark.parametrize("entry", [
        {"transport": "pipe", "pipe": "\\\\attacker.example\\pipe\\x"},
        {"transport": "pipe", "pipe": "C:\\Windows\\win.ini"},
        {"transport": "tcp", "host": "203.0.113.9", "port": 8766},
        {"transport": "uds", "path": "C:\\x.sock"},
    ], ids=["UNC pipe", "file", "remote TCP", "socket"])
    def test_another_accounts_discovery_file_is_never_read(self, config, on_windows, monkeypatch,
                                                           tmp_path, entry):
        """Bob writes his own discovery file: an administrator's CLI reaches
        his bridge only at his fixed pipe, whatever the file says."""
        bob = tmp_path / "bob" / "AppData" / "Roaming"
        _discovery(bob / "fuzzydroid", entry)
        monkeypatch.setattr(bridge, "_fusion_users", lambda: [BOB])
        assert list(bridge._candidates()) == [{"transport": "pipe", "pipe": OWN_PIPE},
                                              {"transport": "pipe", "pipe": BOB_PIPE}]

    def test_a_bare_pipe_name_in_the_env_is_a_local_pipe(self, config, on_windows, monkeypatch):
        monkeypatch.setenv("FUSION_BRIDGE_PIPE", "fuzzydroid-fusion-test")
        assert next(bridge._candidates()) == {"transport": "pipe",
                                              "pipe": r"\\.\pipe\fuzzydroid-fusion-test"}

    def test_without_a_discovery_file_the_own_pipe_is_tried(self, config, on_windows):
        assert list(bridge._candidates()) == [{"transport": "pipe", "pipe": OWN_PIPE}]

    def test_other_accounts_are_looked_up_only_when_the_own_bridge_is_silent(
            self, config, on_windows, monkeypatch):
        def no_lookup():
            raise AssertionError("looked up other accounts")

        monkeypatch.setattr(bridge, "_fusion_users", no_lookup)
        with patch.object(bridge, "_probe", side_effect=lambda ep: ep.get("pipe") == OWN_PIPE):
            assert bridge.resolve_endpoint() == {"transport": "pipe", "pipe": OWN_PIPE}

    def test_an_administrator_finds_the_pipe_of_the_account_running_fusion(
            self, config, on_windows, monkeypatch):
        monkeypatch.setattr(bridge, "_fusion_users", lambda: [BOB])
        with patch.object(bridge, "_probe", side_effect=lambda ep: ep.get("pipe") == BOB_PIPE):
            assert bridge.resolve_endpoint() == {"transport": "pipe", "pipe": BOB_PIPE}

    def test_of_several_other_accounts_the_console_users_pipe_alone_is_tried(
            self, config, on_windows, monkeypatch):
        monkeypatch.setattr(bridge, "_fusion_users", lambda: [BOB, CAROL])
        monkeypatch.setattr(bridge, "_console_user", lambda: CAROL)
        assert list(bridge._candidates()) == [{"transport": "pipe", "pipe": OWN_PIPE},
                                              {"transport": "pipe", "pipe": winpipe.pipe_name(CAROL)}]

    @pytest.mark.parametrize("console", [None, ALICE, "S-1-5-21-9-9-9-1009"],
                             ids=["no one", "this account", "an account without Fusion"])
    def test_several_other_accounts_none_the_console_users_are_refused_naming_them(
            self, config, on_windows, monkeypatch, console):
        """No other account's pipe is tried: there is no telling whose bridge
        the command is for."""
        monkeypatch.setattr(bridge, "_fusion_users", lambda: [BOB, CAROL])
        monkeypatch.setattr(bridge, "_console_user", lambda: console)
        monkeypatch.setattr(bridge, "_named", lambda sid: f"{sid} (EXAMPLE\\someone)")
        probed = []
        monkeypatch.setattr(bridge, "_probe", lambda ep: probed.append(ep["pipe"]) or False)
        r = bridge.send_command({"cmd": "ping"})
        assert r["error"] == "bridge_ambiguous" and r["accounts"] == [BOB, CAROL] and r["remedy"]
        assert f"{BOB} (EXAMPLE\\someone)" in r["message"] and CAROL in r["message"]
        assert probed == [OWN_PIPE]
        assert bridge.resolve_endpoint() is None

    def test_the_own_bridge_answering_needs_no_choice(self, config, on_windows, monkeypatch):
        monkeypatch.setattr(bridge, "_fusion_users", lambda: [BOB, CAROL])
        with patch.object(bridge, "_probe", side_effect=lambda ep: ep.get("pipe") == OWN_PIPE):
            assert bridge.resolve_endpoint() == {"transport": "pipe", "pipe": OWN_PIPE}

    def test_doctor_reports_several_other_accounts(self, config, on_windows, monkeypatch):
        from fuzzydroid_fusion import doctor

        monkeypatch.setattr(bridge, "_fusion_users", lambda: [BOB, CAROL])
        with patch.object(bridge, "_probe", return_value=False):
            check = doctor.check_bridge_ping()
        assert not check.ok and check.message.startswith("bridge_ambiguous:")

    def test_a_failing_lookup_of_other_accounts_is_no_endpoint(self, config, on_windows, monkeypatch):
        def denied():
            raise OSError("access denied")

        monkeypatch.setattr(bridge, "_fusion_users", denied)
        with patch.object(bridge, "_probe", return_value=False):
            assert bridge.resolve_endpoint() is None


class TestAnOlderAddInServingTcp:
    """An older add-in serves TCP on Windows, at an address any account can
    take, and says so in its discovery file: the client never connects to
    it, and while that Fusion runs, says so (bridge_serves_tcp)."""

    def test_its_discovery_entry_is_never_a_candidate(self, config, on_windows):
        _discovery(config, OLD_TCP)
        assert list(bridge._candidates()) == [{"transport": "pipe", "pipe": OWN_PIPE}]

    def test_no_port_is_ever_tried(self, config, on_windows, monkeypatch):
        _discovery(config, OLD_TCP)
        monkeypatch.setenv("FUSION_BRIDGE_PORT", "8766")  # not an override: ignored
        monkeypatch.setattr("socket.socket", lambda *a, **kw: pytest.fail("opened a socket"))
        probed = []
        with patch.object(bridge, "_probe", side_effect=lambda ep: probed.append(ep) or False):
            assert bridge.resolve_endpoint() is None
        assert probed == [{"transport": "pipe", "pipe": OWN_PIPE}]

    def test_while_that_fusion_runs_every_command_says_so(self, config, on_windows, monkeypatch):
        _discovery(config, OLD_TCP)
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: [7])
        with patch.object(bridge, "_probe", return_value=False):
            r = bridge.send_command({"cmd": "ping"})
        assert r["error"] == "bridge_serves_tcp" and r["pid"] == 7
        assert "File > Exit" in r["remedy"] and "setup" in r["remedy"]

    @pytest.mark.parametrize("pids", [[], [8]], ids=["no Fusion", "another Fusion"])
    def test_a_stale_entry_is_no_such_error(self, config, on_windows, monkeypatch, pids):
        _discovery(config, OLD_TCP)
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: pids)
        with patch.object(bridge, "_probe", return_value=False):
            r = bridge.send_command({"cmd": "ping"})
        assert r["error"] in ("fusion_not_running", "bridge_not_loaded")


class TestRefusedAddresses:
    """An address that is not a bridge pipe of this computer is never opened."""

    @pytest.mark.parametrize("pipe", ["\\\\attacker.example\\pipe\\fuzzydroid-fusion-" + ALICE,
                                      "C:\\Users\\alice\\notes.txt",
                                      "\\\\.\\pipe\\other-program"],
                             ids=["UNC", "file", "other pipe"])
    def test_a_discovery_entry_that_is_no_bridge_pipe_is_refused_typed(
            self, config, on_windows, monkeypatch, pipe):
        _discovery(config, {"transport": "pipe", "pipe": pipe, "pid": 5})
        monkeypatch.setattr(winpipe, "default_api", lambda: pytest.fail("opened a pipe"))
        monkeypatch.setattr(bridge, "_own_pipe", lambda: None)
        r = bridge.send_command({"cmd": "ping"})
        assert r["error"] == "bridge_untrusted" and pipe in r["message"] and r["remedy"]

    def test_a_unix_socket_where_python_has_none_is_no_endpoint_not_a_crash(
            self, config, monkeypatch):
        monkeypatch.delattr(socket, "AF_UNIX", raising=False)  # as on Windows
        assert bridge._probe({"transport": "uds", "path": str(config / "x.sock")}) is False


class TestResolveEndpoint:
    def test_returns_first_verified_candidate(self, config):
        good = {"transport": "uds", "path": str(config / "fusion_bridge.sock")}
        _discovery(config, {"transport": "uds", "path": "/stale.sock"})
        (config / "fusion_bridge.sock").touch()
        with patch.object(bridge, "_probe", side_effect=lambda ep: ep == good):
            assert bridge.resolve_endpoint() == good

    def test_nothing_alive_returns_none(self, config):
        with patch.object(bridge, "_probe", return_value=False):
            assert bridge.resolve_endpoint() is None


class TestOverAPipe:
    """send_command over the named pipe, against in-memory pipes."""

    @pytest.fixture
    def pipes(self, config, on_windows, monkeypatch):
        fake = FakePipes(stopped=winpipe.Stopped)
        monkeypatch.setattr(winpipe, "default_api", lambda: fake)
        return fake

    def serve(self, pipes, reply):
        server = winpipe.Server(OWN_PIPE, winpipe.sddl(ALICE), reply, api=pipes)
        server.bind()
        threading.Thread(target=server.serve, daemon=True).start()
        return server

    def test_a_command_gets_its_reply(self, pipes):
        def pong(conn):
            buf = b""
            while b"\n" not in buf:
                buf += conn.recv(4096)
            request = json.loads(buf)
            conn.sendall(json.dumps({"status": "ok", "bridge": "fusion_bridge",
                                     "echo": request["cmd"]}).encode() + b"\n")
            conn.recv(1)  # until the client closes

        server = self.serve(pipes, pong)
        try:
            assert bridge.send_command({"cmd": "list_bodies"})["echo"] == "list_bodies"
        finally:
            server.stop()

    def test_a_reply_that_never_comes_is_a_timeout_at_the_deadline(self, pipes, monkeypatch):
        def ping_only(conn):
            buf = b""
            while b"\n" not in buf:
                buf += conn.recv(4096)
            if b'"ping"' in buf:
                conn.sendall(b'{"status": "ok", "bridge": "fusion_bridge"}\n')
            conn.recv(1)  # never answers anything else

        monkeypatch.setattr(bridge, "REPLY_GRACE", 0.2)
        server = self.serve(pipes, ping_only)
        try:
            start = time.monotonic()
            r = bridge.send_command({"cmd": "list_bodies"}, timeout=0.3)
            assert r["error"] == "bridge_timeout" and r["cancelled"] is None
            assert 0.4 < time.monotonic() - start < 3
        finally:
            server.stop()

    def test_a_pipe_squatted_by_another_account_is_refused_naming_its_holder(self, pipes,
                                                                            monkeypatch):
        """Another account created this account's pipe name before the bridge
        could, so owns it: the client refuses it, and says who serves it."""
        pipes.server_process = winpipe.Holder(666, BOB, "C:\\Users\\bob\\squat.exe")
        def bridge_like(conn):
            try:
                conn.sendall(b'{"status": "ok", "bridge": "fusion_bridge"}\n')
            except OSError:
                pass  # the client refused it, and left

        server = self.serve(pipes, bridge_like)
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: [4272])
        try:
            r = bridge.send_command({"cmd": "exec_python", "code": "1"})
        finally:
            server.stop()
        assert r["error"] == "bridge_untrusted"
        assert "squat.exe (pid 666, account " + BOB in r["message"] and OWN_PIPE in r["message"]

    def test_a_pipe_that_is_not_the_bridge_is_not_trusted(self, pipes):
        def foreign(conn):
            conn.recv(4096)
            conn.sendall(b'{"status": "ok", "message": "pong"}\n')

        server = self.serve(pipes, foreign)
        try:
            assert bridge.resolve_endpoint() is None
        finally:
            server.stop()


class TestSendCommand:
    def test_no_endpoint_returns_error_dict(self, config, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: [])
        with patch.object(bridge, "resolve", return_value=(None, [])):
            result = bridge.send_command({"cmd": "ping"})
        assert result["status"] == "error"
        assert result["error"] == "fusion_not_running"

    def test_on_windows_no_endpoint_names_the_pipe_not_ports(self, config, on_windows, monkeypatch):
        monkeypatch.setattr("fuzzydroid_fusion.core.lifecycle.fusion_pids", lambda: [4321])
        with patch.object(bridge, "resolve", return_value=(None, [])):
            result = bridge.send_command({"cmd": "ping"})
        assert result["error"] == "bridge_not_loaded" and "named pipe" in result["message"]
        assert "port" not in result["message"]


class TestDescribeEndpoint:
    def test_uds(self):
        assert bridge.describe_endpoint(
            {"transport": "uds", "path": "/tmp/x.sock"}
        ) == "uds:/tmp/x.sock"

    def test_pipe(self):
        assert bridge.describe_endpoint({"transport": "pipe", "pipe": OWN_PIPE}) == "pipe:" + OWN_PIPE

    def test_none(self):
        assert bridge.describe_endpoint(None) == "no live endpoint"
