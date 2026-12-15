"""The Windows named pipe the bridge serves on and the CLI connects to.

The pipe's name and security descriptor, the server's accept, stop and
first-instance rules, and the client's deadline and check of the pipe's own
security (its owner and access list) run against in-memory pipes
(tests/fake_pipes.py) on every OS; the same rules run against real pipes on
Windows only.
"""
import os
import random
import threading
import time
import types
from pathlib import Path

import pytest

from fuzzydroid_fusion.core import winpipe
from tests.fake_pipes import ALICE, FakePipes

ADDIN_COPY = Path(__file__).resolve().parents[3] / "addin/fusion_bridge/lib/winpipe.py"
BOB = "S-1-5-21-1111111111-2222222222-3333333333-1002"  # EXAMPLE\bob

windows_only = pytest.mark.skipif(os.name != "nt", reason="real named pipes are Windows only")


def _elevated():
    import ctypes
    return bool(ctypes.windll.shell32.IsUserAnAdmin())


def test_the_add_in_and_the_cli_carry_the_same_file():
    assert ADDIN_COPY.read_bytes() == Path(winpipe.__file__).read_bytes()


class TestName:
    def test_each_account_has_its_own_fixed_pipe(self):
        assert winpipe.pipe_name(ALICE) == r"\\.\pipe\fuzzydroid-fusion-" + ALICE
        assert winpipe.pipe_name(BOB) != winpipe.pipe_name(ALICE)

    @pytest.mark.parametrize("bad", ["EXAMPLE\\alice", "", "S-1-5", "S-1-5-21-1)(A;;GA;;;WD",
                                     "S-1-5-21-1\\..\\x", None])
    def test_only_a_sid_names_a_pipe(self, bad):
        with pytest.raises(ValueError):
            winpipe.pipe_name(bad)
        with pytest.raises(ValueError):
            winpipe.sddl(bad)

    def test_the_name_carries_its_account(self):
        assert winpipe.pipe_account(winpipe.pipe_name(ALICE)) == ALICE

    @pytest.mark.parametrize("bad", [
        "\\\\server\\pipe\\fuzzydroid-fusion-" + ALICE,     # another computer's pipe (NTLM)
        "\\\\?\\pipe\\fuzzydroid-fusion-" + ALICE,
        "\\\\.\\pipe\\fuzzydroid-fusion-" + ALICE + "\\x",
        "\\\\.\\pipe\\other-program",
        "C:\\Users\\alice\\AppData\\Roaming\\fuzzydroid\\fusion.toml",  # a file
        "\\\\.\\C:\\Windows\\win.ini",
        "\\\\.\\pipe\\fuzzydroid-fusion-",
        None,
    ], ids=["UNC", "?-prefix", "trailing path", "other pipe", "file", "device path", "no SID",
            "None"])
    def test_anything_but_a_local_bridge_pipe_is_refused_before_any_open(self, bad):
        fake = FakePipes(stopped=winpipe.Stopped)
        fake.open = lambda *a: pytest.fail("opened " + repr(bad))
        with pytest.raises(winpipe.NotABridgePipe):
            winpipe.pipe_account(bad)
        with pytest.raises(winpipe.NotABridgePipe):
            winpipe.connect(bad, 1, api=fake)


class TestSecurityDescriptor:
    def test_it_admits_the_account_system_and_administrators_only(self):
        assert winpipe.sddl(ALICE) == f"D:P(A;;GA;;;{ALICE})(A;;GA;;;SY)(A;;GA;;;BA)"

    def test_it_inherits_nothing_and_names_no_one_else(self):
        sddl = winpipe.sddl(ALICE)
        assert sddl.startswith("D:P")  # protected: no inherited entry adds anyone
        aces = sddl[3:].strip("()").split(")(")
        assert [ace.split(";")[-1] for ace in aces] == [ALICE, "SY", "BA"]
        assert all(ace.startswith("A;") for ace in aces)  # allow entries only, nothing for Everyone


def _echo(conn):
    """A server's client handler: answer each line with it, until the client closes."""
    buf = b""
    while True:
        chunk = conn.recv(4096)
        if not chunk:
            return
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            conn.sendall(line + b"\n")


def _ask(conn, line):
    conn.sendall(line + b"\n")
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(4096)
        assert chunk, "the server closed the connection"
        buf += chunk
    return buf.split(b"\n", 1)[0]


def _serving(server):
    t = threading.Thread(target=server.serve, daemon=True)
    t.start()
    return t


@pytest.fixture
def fake():
    return FakePipes(stopped=winpipe.Stopped)


class TestServer:
    NAME = winpipe.pipe_name(ALICE)

    def test_it_serves_each_client_and_stop_unblocks_a_pending_connect(self, fake):
        server = winpipe.Server(self.NAME, winpipe.sddl(ALICE), _echo, api=fake)
        server.bind()
        t = _serving(server)
        for word in (b"one", b"two"):
            with winpipe.connect(self.NAME, 5, api=fake) as conn:
                assert _ask(conn, word) == word
        server.stop()
        t.join(2)
        assert not t.is_alive()
        fake.wait_until(lambda: fake.live(self.NAME) == [])  # the name is free again

    def test_stop_unblocks_a_client_the_server_waits_to_hear_from(self, fake):
        handled = []

        def handler(conn):
            try:
                conn.recv(4096)  # the client never writes
            except winpipe.Stopped:
                handled.append("stopped")

        server = winpipe.Server(self.NAME, winpipe.sddl(ALICE), handler, api=fake)
        server.bind()
        t = _serving(server)
        conn = winpipe.connect(self.NAME, 5, api=fake)
        server.stop()
        t.join(2)
        fake.wait_until(lambda: handled == ["stopped"])
        assert conn.recv(10) == b""  # the server's end closed
        conn.close()

    def test_stop_before_serve_returns_at_once(self, fake):
        server = winpipe.Server(self.NAME, winpipe.sddl(ALICE), _echo, api=fake)
        server.bind()
        server.stop()
        t = _serving(server)
        t.join(2)
        assert not t.is_alive() and fake.live(self.NAME) == []

    def test_its_stop_event_is_closed_once_nothing_waits_on_it(self, fake):
        """Each server (the add-in makes one per retry) closes its stop event:
        after serve() and every client's thread are done, and not before."""
        release = threading.Event()

        def slow(conn):
            release.wait(5)
            with pytest.raises(winpipe.Stopped):
                conn.recv(10)  # waits on the event, which must still be open

        server = winpipe.Server(self.NAME, winpipe.sddl(ALICE), slow, api=fake)
        server.bind()
        t = _serving(server)
        conn = winpipe.connect(self.NAME, 5, api=fake)
        fake.wait_until(lambda: len(fake.live(self.NAME)) == 2)  # the client's thread runs
        server.stop()
        t.join(2)
        assert not fake.events[0].closed  # the client's thread still waits on it
        release.set()
        fake.wait_until(lambda: fake.events[0].closed)
        conn.close()

    @pytest.mark.parametrize("serve", [False, True], ids=["never served", "stopped first"])
    def test_a_server_that_never_serves_closes_its_event(self, fake, serve):
        server = winpipe.Server(self.NAME, winpipe.sddl(ALICE), _echo, api=fake)
        server.stop()
        if serve:
            server.serve()
        server.stop()  # twice is fine
        assert [e.closed for e in fake.events] == [True]

    def test_a_second_server_cannot_take_the_name_while_one_serves(self, fake):
        first = winpipe.Server(self.NAME, winpipe.sddl(ALICE), _echo, api=fake)
        first.bind()
        t = _serving(first)
        second = winpipe.Server(self.NAME, winpipe.sddl(ALICE), _echo, api=fake)
        with pytest.raises(winpipe.PipeTaken):
            second.bind()
        # Nor while a client holds the instance that was waiting: the next one is made first.
        conn = winpipe.connect(self.NAME, 5, api=fake)
        with pytest.raises(winpipe.PipeTaken):
            second.bind()
        fake.wait_until(lambda: len(fake.live(self.NAME)) == 2)  # the next client's instance
        assert {i.security for i in fake.live(self.NAME)} == {winpipe.sddl(ALICE)}
        conn.close()
        first.stop()
        t.join(2)
        fake.wait_until(lambda: fake.live(self.NAME) == [])
        second.bind()  # once it stopped, the name is free


class TestClient:
    NAME = winpipe.pipe_name(ALICE)

    def test_no_server_is_file_not_found(self, fake):
        with pytest.raises(FileNotFoundError):
            winpipe.connect(self.NAME, 1, api=fake)

    def test_a_pipe_that_refuses_the_account_is_permission_error(self, fake):
        fake.create(self.NAME, winpipe.sddl(BOB), True)
        fake.refuse.add(self.NAME)
        with pytest.raises(PermissionError):
            winpipe.connect(self.NAME, 1, api=fake)

    def test_a_busy_pipe_is_waited_for_until_the_deadline(self, fake):
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        winpipe.connect(self.NAME, 1, api=fake)  # the only instance, now busy
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            winpipe.connect(self.NAME, 0.3, api=fake)
        assert 0.25 < time.monotonic() - start < 2

    def test_a_reply_that_never_comes_ends_at_the_deadline(self, fake):
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        conn = winpipe.connect(self.NAME, 0.3, api=fake)
        conn.sendall(b'{"cmd": "ping"}\n')
        start = time.monotonic()
        with pytest.raises(TimeoutError):
            conn.recv(4096)
        assert 0.25 < time.monotonic() - start < 2

    def test_a_pipe_another_account_made_is_refused_naming_who_serves_it(self, fake):
        """Any account can create a pipe of a name no server holds, with any
        access list; but it owns what it creates."""
        fake.server_process = winpipe.Holder(666, BOB, "C:\\Users\\bob\\squat.exe")
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        with pytest.raises(winpipe.UntrustedServer) as e:
            winpipe.connect(self.NAME, 1, api=fake)
        assert e.value.reasons == [f"it is owned by {BOB}, not by {ALICE}"]
        assert e.value.holder.pid == 666 and "squat.exe" in str(e.value)
        assert not any(i.client_open for i in fake.live(self.NAME))  # closed at once

    @pytest.mark.parametrize("security", [
        winpipe.sddl(ALICE) + "(A;;GA;;;WD)",                     # and Everyone
        f"D:P(A;;GA;;;{ALICE})(A;;GA;;;SY)",                      # without Administrators
        f"D:P(A;;GR;;;{ALICE})(A;;GA;;;SY)(A;;GA;;;BA)",          # read only
        f"D:P(A;OICI;GA;;;{ALICE})(A;;GA;;;SY)(A;;GA;;;BA)",      # other flags
        winpipe.sddl(BOB),                                        # another account's
        "D:NO_ACCESS_CONTROL",                                    # open to all
    ], ids=["everyone too", "no administrators", "read only", "other flags", "bob's", "none"])
    def test_a_pipe_of_the_account_with_another_access_list_is_refused(self, fake, security):
        fake.create(self.NAME, security, True)
        with pytest.raises(winpipe.UntrustedServer) as e:
            winpipe.connect(self.NAME, 1, api=fake)
        assert "access list" in str(e.value)

    def test_the_bridge_access_list_matches_whatever_form_windows_stores(self):
        """Windows stores GA as FA (0x1F01FF), in any order."""
        stored = [(0, 0, 0x1F01FF, winpipe.ADMINISTRATORS), (0, 0, 0x1F01FF, ALICE),
                  (0, 0, 0x10000000, winpipe.SYSTEM)]
        assert winpipe.security_problems(ALICE, stored, ALICE) == []

    def test_a_pipe_an_elevated_process_made_is_trusted(self, fake):
        """What an elevated process creates is owned by the Administrators group."""
        fake.creator = winpipe.ADMINISTRATORS
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        winpipe.connect(self.NAME, 1, api=fake).close()

    def test_a_pipe_a_sandboxed_process_of_the_account_made_is_refused(self, fake):
        """A low-integrity process of the account owns what it creates, and
        may give it the bridge's access list; but its pipe carries its low
        integrity level, which it cannot raise."""
        fake.creator_level = 0x1000
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        with pytest.raises(winpipe.UntrustedServer) as e:
            winpipe.connect(self.NAME, 1, api=fake)
        assert e.value.reasons == ["its integrity level is low (S-1-16-4096), so a sandboxed "
                                   "process made it"]

    @pytest.mark.parametrize("label, level", [("", None), ("S:(ML;;NW;;;ME)", 0x2000),
                                              ("S:(ML;;NW;;;HI)", 0x3000)],
                             ids=["no label", "medium", "high"])
    def test_a_pipe_of_medium_integrity_or_above_is_trusted(self, fake, label, level):
        fake.create(self.NAME, winpipe.sddl(ALICE) + label, True)
        assert fake.live(self.NAME)[0].owner_and_access[2] == level
        winpipe.connect(self.NAME, 1, api=fake).close()

    @pytest.mark.parametrize("level", [0, 0x1000, 0x1fff])
    def test_any_level_below_medium_is_refused(self, level):
        found = winpipe.security_problems(ALICE, winpipe.bridge_access(ALICE), ALICE, level)
        assert len(found) == 1 and f"S-1-16-{level})" in found[0]

    def test_a_pipe_owned_by_system_is_refused(self, fake):
        fake.creator = winpipe.SYSTEM
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        with pytest.raises(winpipe.UntrustedServer, match="owned by S-1-5-18"):
            winpipe.connect(self.NAME, 1, api=fake)

    def test_the_process_serving_it_plays_no_part(self, fake):
        """A process id can be reused: the pipe's own security decides, never
        whose process serves it."""
        fake.server_process = winpipe.Holder(666, BOB, None)
        fake.creator = ALICE
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        fake.server = lambda end: pytest.fail("asked who serves a trusted pipe")
        winpipe.connect(self.NAME, 1, api=fake).close()

    def test_a_refused_pipe_whose_server_cannot_be_read_is_still_refused(self, fake):
        fake.creator = BOB
        fake.create(self.NAME, winpipe.sddl(ALICE), True)

        def unreadable(end):
            raise PermissionError(5, "Access is denied")
        fake.server = unreadable
        with pytest.raises(winpipe.UntrustedServer) as e:
            winpipe.connect(self.NAME, 1, api=fake)
        assert e.value.holder is None and "served by" not in str(e.value)

    def test_holder_names_whoever_serves_the_pipe(self, fake):
        assert winpipe.holder(self.NAME, api=fake) is None
        fake.server_process = winpipe.Holder(666, BOB, "C:\\squat.exe")
        fake.create(self.NAME, "D:(A;;GA;;;WD)", True)
        found = winpipe.holder(self.NAME, api=fake)
        assert found == (666, BOB, "C:\\squat.exe")
        assert "squat.exe (pid 666, account " + BOB in winpipe.describe(found)

    def test_a_closed_connection_refuses_calls(self, fake):
        fake.create(self.NAME, winpipe.sddl(ALICE), True)
        conn = winpipe.connect(self.NAME, 1, api=fake)
        conn.close()
        conn.close()  # twice is fine
        with pytest.raises(OSError):
            conn.recv(1)
        with pytest.raises(OSError):
            conn.sendall(b"x")


class _Kernel32:
    """The kernel32 calls Win32.open makes, failing as a test says."""

    INVALID = -1

    def __init__(self, opens, file_type=3, wait_error=None):
        self.opens, self.file_type, self.wait_error = list(opens), file_type, wait_error
        self.error, self.waits, self.closed = 0, 0, []

    def CreateFileW(self, *args):
        handle, self.error = self.opens.pop(0) if self.opens else (self.INVALID, 231)
        return handle

    def GetFileType(self, handle):
        return self.file_type

    def WaitNamedPipeW(self, name, ms):
        self.waits += 1
        self.error = self.wait_error
        return False

    def CloseHandle(self, handle):
        self.closed.append(handle)


def _win32(kernel32):
    """A Win32 whose kernel32 is `kernel32`, on any OS."""
    api = winpipe.Win32.__new__(winpipe.Win32)
    api.k, api._invalid = kernel32, (None, _Kernel32.INVALID)

    def win_error(code, text):
        return {2: FileNotFoundError, 5: PermissionError}.get(code, OSError)(code, text)
    api.c = types.SimpleNamespace(get_last_error=lambda: kernel32.error, WinError=win_error,
                                  FormatError=lambda code: f"error {code}")
    return api


class TestWin32Open:
    NAME = winpipe.pipe_name(ALICE)

    def test_an_unexpected_wait_error_fails_at_once_instead_of_spinning(self):
        k32 = _Kernel32([], wait_error=5)  # every instance busy, then the wait is refused
        start = time.monotonic()
        with pytest.raises(PermissionError):
            _win32(k32).open(self.NAME, 2)
        assert k32.waits == 1 and time.monotonic() - start < 1

    def test_a_pipe_that_went_away_while_waited_on_is_file_not_found(self):
        with pytest.raises(FileNotFoundError):
            _win32(_Kernel32([], wait_error=2)).open(self.NAME, 2)

    def test_a_handle_that_is_not_a_pipe_is_closed_and_refused(self):
        k32 = _Kernel32([(7, 0)], file_type=1)  # FILE_TYPE_DISK
        with pytest.raises(OSError, match="not a named pipe"):
            _win32(k32).open(self.NAME, 2)
        assert k32.closed == [7]

    def test_a_pipe_handle_is_returned(self):
        assert _win32(_Kernel32([(7, 0)])).open(self.NAME, 2) == 7


@windows_only
class TestRealPipes:
    """The same rules against Windows itself, on a pipe name of the test's own."""

    @pytest.fixture
    def name(self):
        """A bridge pipe name no one else uses: that of an account that does not exist."""
        return winpipe.pipe_name("S-1-5-21-" + "-".join(str(random.randrange(1 << 31))
                                                       for _ in range(4)))

    @pytest.fixture
    def me(self):
        return winpipe.current_user_sid()

    def test_the_account_is_read_from_the_process_token(self, me):
        assert winpipe.pipe_name(me).endswith(me)

    def test_the_client_reads_who_serves_the_pipe(self, name, me):
        server = winpipe.Server(name, winpipe.sddl(me), _echo)
        server.bind()
        t = _serving(server)
        try:
            found = winpipe.holder(name)
            assert found.pid == os.getpid() and found.account == me
            assert found.exe.lower().endswith(".exe")
            winpipe.connect(name, 5, account=me).close()
            with pytest.raises(winpipe.UntrustedServer) as e:
                winpipe.connect(name, 5)  # the name carries another account
            assert e.value.holder.pid == os.getpid()
        finally:
            server.stop()
            t.join(2)

    def test_the_owner_is_the_account_or_administrators_when_elevated(self, name, me):
        api = winpipe.default_api()
        handle = api.create(name, winpipe.sddl(me), True)
        try:
            client = api.open(name, 1)
            try:
                owner, aces, integrity = api.security(client)
            finally:
                api.close(client)
        finally:
            api.close(handle)
        assert owner == (winpipe.ADMINISTRATORS if _elevated() else me)
        assert integrity is None or integrity >= winpipe.MEDIUM
        assert winpipe.security_problems(me, aces, me, integrity) == []

    def test_a_pipe_of_the_name_labelled_low_integrity_is_refused(self, name, me):
        """What a sandboxed process of the account creates is labelled low;
        made here by lowering the label, which any process may do."""
        api = winpipe.default_api()
        security = winpipe.sddl(me) + "S:(ML;;NW;;;LW)"
        handles = [api.create(name, security, True), api.create(name, security, False)]
        try:
            client = api.open(name, 1)
            try:
                assert api.security(client)[2] == 0x1000
            finally:
                api.close(client)
            with pytest.raises(winpipe.UntrustedServer) as e:
                winpipe.connect(name, 2, account=me)
            assert e.value.reasons == ["its integrity level is low (S-1-16-4096), so a "
                                       "sandboxed process made it"]
        finally:
            for handle in handles:
                api.close(handle)

    def test_a_pipe_of_the_name_owned_by_another_account_is_refused(self, me):
        """A same-name pipe whose owner is not the account its name carries:
        made here with this account as its owner, named for another account."""
        other = "S-1-5-21-" + "-".join(str(random.randrange(1 << 31)) for _ in range(4))
        name = winpipe.pipe_name(other)
        api = winpipe.default_api()
        handle = api.create(name, f"O:{me}" + winpipe.sddl(other), True)
        try:
            with pytest.raises(winpipe.UntrustedServer) as e:
                winpipe.connect(name, 2)
            assert e.value.reasons == [f"it is owned by {me}, not by {other}"]
            assert e.value.holder.pid == os.getpid()
        finally:
            api.close(handle)

    def test_a_pipe_of_the_name_with_another_access_list_is_refused(self, name, me):
        api = winpipe.default_api()
        handle = api.create(name, f"O:{me}" + winpipe.sddl(me) + "(A;;GR;;;WD)", True)
        try:
            with pytest.raises(winpipe.UntrustedServer, match="access list"):
                winpipe.connect(name, 2, account=me)
        finally:
            api.close(handle)

    def test_a_file_is_never_opened_as_a_pipe(self, tmp_path):
        target = tmp_path / "victim.txt"
        target.write_text("untouched")
        for name in (str(target), "\\\\.\\" + str(target)):
            with pytest.raises(winpipe.NotABridgePipe):
                winpipe.connect(name, 1)
        assert target.read_text() == "untouched"

    def test_a_server_and_a_client_exchange_a_ping_and_stop_unblocks(self, name, me):
        server = winpipe.Server(name, winpipe.sddl(me), _echo)
        server.bind()
        t = _serving(server)
        with winpipe.connect(name, 5, account=me) as conn:
            assert _ask(conn, b'{"cmd": "ping"}') == b'{"cmd": "ping"}'
            assert _ask(conn, b"x" * 200_000) == b"x" * 200_000  # beyond one pipe buffer
        server.stop()  # unblocks the pending ConnectNamedPipe
        t.join(2)
        assert not t.is_alive()
        with pytest.raises(FileNotFoundError):
            winpipe.connect(name, 1, account=me)

    def test_stop_unblocks_a_read_the_server_waits_on(self, name, me):
        handled = []

        def handler(conn):
            try:
                conn.recv(4096)
            except winpipe.Stopped:
                handled.append("stopped")

        server = winpipe.Server(name, winpipe.sddl(me), handler)
        server.bind()
        t = _serving(server)
        conn = winpipe.connect(name, 5, account=me)
        server.stop()
        t.join(2)
        deadline = time.monotonic() + 5
        while not handled and time.monotonic() < deadline:
            time.sleep(0.02)
        assert handled == ["stopped"]
        conn.close()

    def test_a_second_server_cannot_take_the_name(self, name, me):
        first = winpipe.Server(name, winpipe.sddl(me), _echo)
        first.bind()
        t = _serving(first)
        try:
            with pytest.raises(winpipe.PipeTaken):
                winpipe.Server(name, winpipe.sddl(me), _echo).bind()
        finally:
            first.stop()
            t.join(2)

    def test_the_security_descriptor_refuses_an_account_it_does_not_name(self, name):
        api = winpipe.default_api()
        handle = api.create(name, "D:P(A;;GA;;;SY)", True)  # SYSTEM only: not this account
        try:
            with pytest.raises(PermissionError):
                winpipe.connect(name, 1, account="S-1-5-18")
        finally:
            api.close(handle)

    def test_the_client_waits_for_a_busy_pipe_only_until_its_deadline(self, name, me):
        api = winpipe.default_api()
        handle = api.create(name, winpipe.sddl(me), True)
        try:
            busy = winpipe.connect(name, 1, account=me)  # the only instance
            start = time.monotonic()
            with pytest.raises(TimeoutError):
                winpipe.connect(name, 0.5, account=me)
            assert time.monotonic() - start < 3
            busy.settimeout(0.3)
            with pytest.raises(TimeoutError):
                busy.recv(10)  # the server never writes
            busy.close()
        finally:
            api.close(handle)
