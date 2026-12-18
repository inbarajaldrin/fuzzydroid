"""The folders and files of a handoff (core.winfs), in the caller's own
temporary folder, and the user's state file it reads: the access list rules
and the parsing of SIDs and ACLs run on every OS; making, holding, checking,
reading and deleting folders and files, reading a file beneath folders
another account controls, and core.handoff's own handoff folder, run
against Windows itself, with junctions and hard links, which need no
privilege."""
import ctypes
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path, PureWindowsPath

import pytest

from fuzzydroid_fusion import _symlink
from fuzzydroid_fusion.core import handoff, winfs

ALICE = "S-1-5-21-1111111111-2222222222-3333333333-1001"
MALLORY = "S-1-5-21-1111111111-2222222222-3333333333-1666"
EVERYONE, USERS = "S-1-1-0", "S-1-5-32-545"
TRUSTED = {winfs.SYSTEM, winfs.ADMINISTRATORS, ALICE}
FULL, READ = 0x1F01FF, 0x1200A9

windows_only = pytest.mark.skipif(os.name != "nt", reason="real folders and ACLs are Windows only")


def sid_bytes(sid: str) -> bytes:
    _, revision, authority, *subs = sid.split("-")
    return (bytes([int(revision), len(subs)]) + int(authority).to_bytes(6, "big")
            + b"".join(int(s).to_bytes(4, "little") for s in subs))


def ace_bytes(kind: int, flags: int, mask: int, sid: str) -> bytes:
    body = struct.pack("<I", mask) + sid_bytes(sid)
    return struct.pack("<BBH", kind, flags, 4 + len(body)) + body


def acl_bytes(*aces: bytes) -> bytes:
    body = b"".join(aces)
    return struct.pack("<BBHHH", 2, 0, 8 + len(body), len(aces), 0) + body


class TestParsing:
    @pytest.mark.parametrize("sid", [ALICE, winfs.SYSTEM, winfs.ADMINISTRATORS, EVERYONE,
                                     "S-1-12-1-1111111111-2222222222-3333333333-4111111111"])
    def test_a_sid_reads_back_as_written(self, sid):
        assert winfs.sid_string(sid_bytes(sid)) == sid

    def test_an_acl_reads_back_entry_by_entry(self):
        raw = acl_bytes(ace_bytes(0, 0x3, FULL, ALICE), ace_bytes(1, 0, 0x2, MALLORY),
                        ace_bytes(0, 0x0B, FULL, "S-1-3-0"))
        assert winfs.parse_acl(raw) == [winfs.Ace(0, 0x3, FULL, ALICE),
                                        winfs.Ace(1, 0, 0x2, MALLORY),
                                        winfs.Ace(0, 0x0B, FULL, "S-1-3-0")]


class TestRules:
    def test_the_profile_default_is_safe(self):
        aces = [winfs.Ace(0, 3, FULL, s) for s in (winfs.SYSTEM, winfs.ADMINISTRATORS, ALICE)]
        assert winfs.problems(ALICE, aces, TRUSTED) == []

    def test_another_owner_is_refused(self):
        """An owner may always rewrite the access list, so it must be trusted."""
        found = winfs.problems(MALLORY, [winfs.Ace(0, 3, FULL, ALICE)], TRUSTED)
        assert found == [f"it is owned by {MALLORY}"]

    @pytest.mark.parametrize("mask", [0x2, 0x4, 0x40, 0x10000, 0x40000, 0x80000, 0x10000000,
                                      0x40000000], ids=["add file", "add folder", "delete child",
                                                        "delete", "write dac", "write owner",
                                                        "generic all", "generic write"])
    def test_any_write_right_of_another_account_is_refused(self, mask):
        aces = [winfs.Ace(0, 3, FULL, ALICE), winfs.Ace(0, 3, mask, USERS)]
        assert winfs.problems(ALICE, aces, TRUSTED) == [f"{USERS} may write it"]

    def test_reading_denying_and_inherit_only_entries_are_no_problem(self):
        aces = [winfs.Ace(0, 3, FULL, ALICE), winfs.Ace(0, 3, READ, EVERYONE),
                winfs.Ace(1, 0, FULL, MALLORY), winfs.Ace(0, 0x0B, FULL, "S-1-3-0")]
        assert winfs.problems(ALICE, aces, TRUSTED) == []

    def test_no_access_list_admits_everyone(self):
        assert "every account may write it" in winfs.problems(ALICE, None, TRUSTED)[0]

    def test_an_entry_of_an_unknown_type_is_refused(self):
        assert winfs.problems(ALICE, [winfs.Ace(5, 0, FULL, None)], TRUSTED) == [
            "its access list holds an entry of type 5"]

    def test_the_private_access_list_is_protected_and_names_only_its_accounts(self):
        assert winfs.private_sddl([winfs.SYSTEM, ALICE, ALICE]) == \
            f"D:P(A;OICI;FA;;;{winfs.SYSTEM})(A;OICI;FA;;;{ALICE})"
        with pytest.raises(ValueError):
            winfs.private_sddl(["S-1-5-21-1)(A;;FA;;;WD"])
        with pytest.raises(ValueError):
            winfs.private_sddl([ALICE], [("S-1-5-21-1)(A;;FA;;;WD", winfs.READ)])

    def test_a_grant_is_its_mask_alone_inherited_by_nothing(self):
        assert winfs.private_sddl([winfs.SYSTEM, ALICE], [(MALLORY, winfs.TRAVERSE)]) == \
            f"D:P(A;OICI;FA;;;{winfs.SYSTEM})(A;OICI;FA;;;{ALICE})(A;;0x100020;;;{MALLORY})"
        assert winfs.private_sddl([ALICE], [(MALLORY, winfs.WRITE_DATA)], inherit=False) == \
            f"D:P(A;;FA;;;{ALICE})(A;;0x100086;;;{MALLORY})"

    def test_a_grant_to_an_account_with_full_access_adds_nothing(self):
        """A user handing off to themselves."""
        assert winfs.private_sddl([ALICE], [(ALICE, winfs.READ)]) == f"D:P(A;OICI;FA;;;{ALICE})"

    @pytest.mark.parametrize("grant", ["TRAVERSE", "READ", "WRITE_DATA"])
    def test_no_grant_lets_the_target_change_or_relink_anything(self, grant):
        """Neither delete, nor change attributes, extended attributes, the
        access list or the owner, nor add to a folder or delete in it."""
        forbidden = (0x10000 | 0x40000 | 0x80000 | 0x100 | 0x10 | 0x40 | 0x10000000 | 0x40000000
                     | 0x02000000)
        assert getattr(winfs, grant) & forbidden == 0
        if grant != "WRITE_DATA":
            assert getattr(winfs, grant) & (0x2 | 0x4) == 0  # adds no file nor folder

    @pytest.mark.parametrize("path, local", [("C:\\Users\\alice", True), ("d:\\x", True),
                                             ("\\\\server\\share\\x", False),
                                             ("\\\\?\\C:\\x", False), ("\\\\.\\C:\\x", False),
                                             ("C:relative", False), ("relative", False)])
    def test_only_a_drive_of_this_computer_is_local(self, path, local):
        assert winfs.is_local(path) is local


class TestTheStallLimit:
    """An open, a delete or a read another process's oplock holds up is
    given up within STALL_LIMIT in all: the wait after its I/O is cancelled
    comes out of the same limit, never on top of it. Run on every OS, with
    a hook in place of CancelSynchronousIo."""

    LIMIT = 1.0

    def stalled(self, release):
        """A call that waits until `release` is set, whatever cancels it."""
        def call():
            release.wait(30)
            return "late"
        return call

    def test_a_cancel_the_call_ignores_still_gives_up_within_the_limit(self):
        release, cancelled = threading.Event(), []
        start = time.monotonic()
        try:
            with pytest.raises(TimeoutError, match="given up after 1s"):
                winfs._bounded("opening x", self.stalled(release), seconds=self.LIMIT,
                               cancel=cancelled.append)
            elapsed = time.monotonic() - start
        finally:
            release.set()
        assert self.LIMIT * (1 - winfs.CANCEL_SHARE) - 0.05 <= elapsed < self.LIMIT + 0.25
        assert len(cancelled) == 1 and isinstance(cancelled[0], int)

    def test_the_default_limit_is_stall_limit(self, monkeypatch):
        monkeypatch.setattr(winfs, "STALL_LIMIT", 0.5)
        release = threading.Event()
        start = time.monotonic()
        try:
            with pytest.raises(TimeoutError):
                winfs._bounded("opening x", self.stalled(release), cancel=lambda _: None)
            assert time.monotonic() - start < 0.5 + 0.25
        finally:
            release.set()

    def test_a_result_that_comes_in_once_given_up_is_let_go(self):
        release, late = threading.Event(), []
        with pytest.raises(TimeoutError):
            winfs._bounded("opening x", self.stalled(release), late=late.append,
                           seconds=0.3, cancel=lambda _: release.set())
        deadline = time.monotonic() + 5
        while not late and time.monotonic() < deadline:
            time.sleep(0.01)
        assert late == ["late"]

    def test_a_call_in_time_returns_or_raises_as_itself(self):
        assert winfs._bounded("x", lambda: 7, seconds=self.LIMIT, cancel=None) == 7
        with pytest.raises(PermissionError):
            winfs._bounded("x", lambda: (_ for _ in ()).throw(PermissionError(13, "denied")),
                           seconds=self.LIMIT, cancel=None)


# ── Against Windows itself ──────────────────────────────────────────────────


def _me():
    return handoff.process_sid(os.getpid())


def _admin():
    return handoff.WindowsSystem.is_admin(None)


def _junction(link, target):
    _symlink.make_directory_link(target, link)


def _icacls(*args):
    subprocess.run([str(handoff.system_folder() / "icacls.exe"), *map(str, args)], check=True,
                   capture_output=True)


@pytest.fixture
def sentinel(tmp_path):
    """A folder outside the one being deleted, with a file that must survive."""
    folder = tmp_path / "sentinel"
    folder.mkdir()
    (folder / "keep.txt").write_text("keep")
    return folder


@windows_only
class TestOnWindows:
    def test_a_private_folder_is_made_with_its_final_access_list(self, tmp_path):
        me = _me()
        path = tmp_path / "private"
        winfs.make_private_folder(path, [winfs.SYSTEM, me, ALICE])
        with winfs.Pinned(path) as folder:
            owner, aces = folder.security()
        assert owner in (me, winfs.ADMINISTRATORS)
        assert [(a.type, a.sid, a.mask) for a in aces] == [
            (0, winfs.SYSTEM, FULL), (0, me, FULL), (0, ALICE, FULL)]
        assert all(not a.flags & 0x10 for a in aces)  # none inherited
        out = subprocess.run(["icacls", str(path)], capture_output=True, text=True).stdout
        assert "(I)" not in out
        with pytest.raises(FileExistsError):
            winfs.make_private_folder(path, [winfs.SYSTEM, me])

    def test_a_junction_is_refused_as_a_folder(self, tmp_path, sentinel):
        _junction(tmp_path / "link", sentinel)
        with pytest.raises(winfs.UnsafeFolder, match="is a link"):
            winfs.Pinned(tmp_path / "link")

    def test_a_path_through_a_junction_is_refused(self, tmp_path, sentinel):
        (sentinel / "inside").mkdir()
        _junction(tmp_path / "link", sentinel)
        with pytest.raises(winfs.UnsafeFolder, match="leads through a link"):
            winfs.Pinned(tmp_path / "link" / "inside")

    def test_a_held_folder_and_the_folders_above_it_cannot_be_swapped(self, tmp_path):
        held = tmp_path / "a" / "b"
        held.mkdir(parents=True)
        with winfs.Pinned(held):
            for folder in (held, tmp_path / "a"):
                with pytest.raises(PermissionError):
                    os.rename(folder, folder.with_name(folder.name + "-moved"))
        os.rename(tmp_path / "a", tmp_path / "a-moved")  # free once let go

    def test_deleting_never_follows_a_junction_inside(self, tmp_path, sentinel):
        folder = tmp_path / "call"
        (folder / "sub").mkdir(parents=True)
        (folder / "result.json").write_text("{}")
        (folder / "sub" / "x.txt").write_text("x")
        _junction(folder / "into-sentinel", sentinel)
        _junction(folder / "sub" / "deeper", sentinel)
        with winfs.Pinned(folder, delete=True) as pinned:
            assert pinned.remove() == []
        assert not folder.exists()
        assert (sentinel / "keep.txt").read_text() == "keep"

    def test_deleting_a_junction_deletes_it_alone(self, tmp_path, sentinel):
        _junction(tmp_path / "link", sentinel)
        assert winfs.remove(tmp_path / "link") == []
        assert not os.path.lexists(tmp_path / "link") and (sentinel / "keep.txt").exists()

    def test_a_folder_everyone_may_write_is_refused(self, tmp_path):
        folder = tmp_path / "open"
        folder.mkdir()
        subprocess.run(["icacls", str(folder), "/grant", "*S-1-1-0:(OI)(CI)M"], check=True,
                       capture_output=True)
        with winfs.Pinned(folder) as pinned, pytest.raises(winfs.UnsafeFolder,
                                                          match="S-1-1-0 may write it"):
            pinned.check({winfs.SYSTEM, winfs.ADMINISTRATORS, _me()})


def _file_security(path):
    return winfs.security_of(path)


@windows_only
class TestFilesOnWindows:
    def test_a_file_is_made_with_its_final_access_list_and_never_over_another(self, tmp_path):
        me = _me()
        path = tmp_path / "result.json"
        winfs.create_file(path, b"", [winfs.SYSTEM, me], [(ALICE, winfs.WRITE_DATA)])
        owner, aces = _file_security(path)
        assert [(a.type, a.flags, a.sid, a.mask) for a in aces] == [
            (0, 0, winfs.SYSTEM, FULL), (0, 0, me, FULL), (0, 0, ALICE, winfs.WRITE_DATA)]
        with pytest.raises(FileExistsError):
            winfs.create_file(path, b"x", [winfs.SYSTEM, me])
        assert path.read_bytes() == b""

    def test_a_link_where_a_file_would_be_made_is_never_followed(self, tmp_path, sentinel):
        _junction(tmp_path / "child.py", sentinel)
        with pytest.raises(OSError):  # it exists (a folder link: access is denied)
            winfs.create_file(tmp_path / "child.py", b"x", [winfs.SYSTEM, _me()])
        assert sorted(os.listdir(sentinel)) == ["keep.txt"]

    def test_a_held_file_is_read_from_its_start_and_no_further_than_the_limit(self, tmp_path):
        path = tmp_path / "big.json"
        held = winfs.create_file(path, b"x" * 5000, [winfs.SYSTEM, _me()], hold=True)
        try:
            assert held.read(100) == b"x" * 101
            assert held.read(10_000) == b"x" * 5000
            _write_in_place(path, b"{}")  # as the target does
            assert held.read(100) == b"{}"
        finally:
            held.close()

    def test_a_held_file_is_deleted_through_its_handle(self, tmp_path):
        path = tmp_path / "result.json"
        held = winfs.create_file(path, b"", [winfs.SYSTEM, _me()], hold=True)
        held.delete()
        held.close()
        assert not path.exists()

    def test_a_file_not_held_is_closed_once_made(self, tmp_path):
        path = tmp_path / "child.py"
        assert winfs.create_file(path, b"x", [winfs.SYSTEM, _me()]) is None
        path.unlink()  # no handle of this process holds it


def _write_in_place(path, data):
    """Write `data` over the file `path`, as child.py does: write data only,
    sharing read, write and delete."""
    from ctypes import wintypes as w

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    k.WriteFile.argtypes = [w.HANDLE, w.LPCVOID, w.DWORD, ctypes.POINTER(w.DWORD), w.LPVOID]
    k.SetEndOfFile.argtypes = [w.HANDLE]
    k.CloseHandle.argtypes = [w.HANDLE]
    handle = k.CreateFileW(str(path), winfs.WRITE_DATA, 0x7, None, 3, 0, None)
    assert handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
    try:
        written = w.DWORD()
        assert k.WriteFile(handle, data, len(data), ctypes.byref(written), None)
        assert k.SetEndOfFile(handle)
    finally:
        k.CloseHandle(handle)


# Oplocks the target could take on a file of the handoff, to stall the caller.
_EXCLUSIVE = ("level 1", "batch", "filter", "RW", "RWH")
_LEGACY = {"level 1": 0x00090000, "batch": 0x00090008, "filter": 0x0009005C}
_LEVELS = {"R": 1, "RH": 3, "RW": 5, "RWH": 7}  # read, handle and write caching
_ERROR_OPLOCK_NOT_GRANTED = 300
# How long a stall these tests let through, with STALL_LIMIT at 1s: the limit, and a thread's start.
_BOUND = 1.6


class _Oplock:
    """A handle on `path` opened as the target opens it, asking for `kind`
    of oplock and never acknowledging its break."""

    def __init__(self, path, kind, access=winfs.WRITE_DATA, share=0x7):
        from ctypes import wintypes as w

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = w.HANDLE
        k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD,
                                  w.HANDLE]
        k.DeviceIoControl.argtypes = [w.HANDLE, w.DWORD, w.LPVOID, w.DWORD, w.LPVOID, w.DWORD,
                                      w.LPVOID, w.LPVOID]
        k.CreateEventW.restype = w.HANDLE
        k.CloseHandle.argtypes = [w.HANDLE]
        self.k = k
        self.handle = k.CreateFileW(str(path), access, share, None, 3, 0x40000000, None)
        assert self.handle not in (None, ctypes.c_void_p(-1).value), ctypes.get_last_error()
        self.overlapped = winfs._win().OVERLAPPED()
        self.overlapped.hEvent = k.CreateEventW(None, True, False, None)
        self.request = (ctypes.c_uint16 * 2)(1, 12), (ctypes.c_uint32 * 2)(_LEVELS.get(kind, 0), 1)
        self.response = ctypes.create_string_buffer(64)
        if kind in _LEGACY:
            ok = k.DeviceIoControl(self.handle, _LEGACY[kind], None, 0, None, 0, None,
                                   ctypes.byref(self.overlapped))
        else:
            buffer = ctypes.create_string_buffer(bytes(self.request[0]) + bytes(self.request[1]))
            self.buffer = buffer
            ok = k.DeviceIoControl(self.handle, 0x00090240, buffer, 12, self.response, 64, None,
                                   ctypes.byref(self.overlapped))
        self.error = 0 if ok else ctypes.get_last_error()
        self.granted = not ok and self.error == 997  # pending: held until broken

    def close(self):
        self.k.CloseHandle(self.handle)
        self.k.CloseHandle(self.overlapped.hEvent)


def _within(seconds, call):
    """call()'s outcome, or "stalled" if it takes longer than `seconds`."""
    box = {}

    def run():
        try:
            box["value"] = call()
        except OSError as e:
            box["value"] = e
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds)
    return "stalled" if worker.is_alive() else box["value"]


@windows_only
class TestATargetsOplockOnWindows:
    """The target may open started.json and result.json to write their data,
    and read child.py; with an oplock on one it could hold any
    other open of it until it let go. The caller holds the files it reads
    and deletes them through that handle: no oplock it could take then
    stalls a read, and a delete it holds up is given up within
    STALL_LIMIT."""

    @pytest.fixture(autouse=True)
    def short_limit(self, monkeypatch):
        monkeypatch.setattr(winfs, "STALL_LIMIT", 1.0)

    @pytest.fixture
    def held(self, tmp_path):
        held = winfs.create_file(tmp_path / "result.json", b"{}", [winfs.SYSTEM, _me()],
                                 [(ALICE, winfs.WRITE_DATA)], hold=True)
        yield held
        held.close()

    @pytest.mark.parametrize("kind", _EXCLUSIVE)
    def test_no_exclusive_oplock_is_granted_on_a_held_file(self, held, kind):
        oplock = _Oplock(held.path, kind)
        try:
            assert not oplock.granted and oplock.error == _ERROR_OPLOCK_NOT_GRANTED
        finally:
            oplock.close()

    @pytest.mark.parametrize("kind", ["R", "RH"])
    def test_a_shared_oplock_never_stalls_reading_a_held_file(self, held, kind):
        oplock = _Oplock(held.path, kind)
        try:
            assert oplock.granted
            assert _within(5, lambda: held.read(100)) == b"{}"
        finally:
            oplock.close()

    def test_deleting_a_held_file_a_handle_oplock_holds_up_is_given_up(self, held):
        """Deleting breaks a handle-caching (RH) oplock, and waits for the
        target to acknowledge, which it need never do: the delete is
        cancelled after STALL_LIMIT, and the file stays."""
        oplock = _Oplock(held.path, "RH")
        try:
            assert oplock.granted
            start = time.monotonic()
            outcome = _within(10, held.delete)
            assert isinstance(outcome, TimeoutError) and time.monotonic() - start < _BOUND
            assert os.path.exists(held.path)
        finally:
            oplock.close()
        held.delete()  # once the target lets go
        held.close()
        assert not os.path.exists(held.path)

    @pytest.mark.parametrize("kind", ["batch", "RWH", "RH"])
    def test_deleting_a_script_the_target_holds_an_oplock_on_is_given_up(self, tmp_path, kind):
        """child.py is not held (Python opens it sharing no delete): deleting
        it by path is given up the same way, whatever oplock the target took
        on it."""
        path = tmp_path / "child.py"
        winfs.create_file(path, b"x", [winfs.SYSTEM, _me()], [(ALICE, winfs.READ)])
        oplock = _Oplock(path, kind, access=winfs.READ, share=0x1)
        try:
            assert oplock.granted
            start = time.monotonic()
            left = _within(10, lambda: winfs.remove(path))
            assert left != "stalled" and len(left) == 1
            assert time.monotonic() - start < _BOUND
        finally:
            oplock.close()
        assert winfs.remove(path) == [] and not path.exists()


@windows_only
class TestReadingAFileBeneathAnotherAccountsFoldersOnWindows:
    """The user's state file, which the caller reads as itself (an
    administrator), in folders the user controls: through no link, never a
    file under another name, and never stalled past STALL_LIMIT."""

    NAMES = ("AppData", "Roaming", "fuzzydroid", "fusion.toml")

    @pytest.fixture
    def profile(self, tmp_path):
        profile = tmp_path / "alice"
        state = profile.joinpath(*self.NAMES)
        state.parent.mkdir(parents=True)
        state.write_bytes(b'venv_path = "C:\\\\v"\n')
        return profile

    def test_it_reads_the_file_no_further_than_the_limit(self, profile):
        assert winfs.read_beneath(profile, self.NAMES, 1 << 16) == b'venv_path = "C:\\\\v"\n'
        assert winfs.read_beneath(profile, self.NAMES, 4) == b"venv_"

    @pytest.mark.parametrize("missing", [1, 2, 3, 4])
    def test_a_missing_file_or_folder_is_not_found(self, profile, missing):
        target = profile.joinpath(*self.NAMES[:missing])
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
        with pytest.raises(FileNotFoundError):
            winfs.read_beneath(profile, self.NAMES, 100)

    @pytest.mark.parametrize("link", [1, 2, 3], ids=["AppData", "Roaming", "fuzzydroid"])
    def test_a_junction_on_the_way_is_refused_and_never_followed(self, profile, tmp_path, link):
        elsewhere = tmp_path / "elsewhere"
        shutil.copytree(profile.joinpath(*self.NAMES[:link]), elsewhere)
        shutil.rmtree(profile.joinpath(*self.NAMES[:link]))
        _junction(profile.joinpath(*self.NAMES[:link]), elsewhere)
        with pytest.raises(winfs.UnsafeFolder) as e:
            winfs.read_beneath(profile, self.NAMES, 100)
        assert "link" in str(e.value)

    def test_a_profile_reached_through_a_junction_is_refused(self, profile, tmp_path):
        _junction(tmp_path / "via", profile.parent)
        with pytest.raises(winfs.UnsafeFolder):
            winfs.read_beneath(tmp_path / "via" / profile.name, self.NAMES, 100)

    def test_a_hard_link_to_another_file_is_refused(self, profile, tmp_path):
        """A hard link gives the file another name: it may be a file the
        user may not read, which the caller would read for them."""
        secret = tmp_path / "secret.toml"
        secret.write_bytes(b'venv_path = "C:\\\\secret"\n')
        state = profile.joinpath(*self.NAMES)
        state.unlink()
        os.link(secret, state)
        with pytest.raises(winfs.UnsafeFolder) as e:
            winfs.read_beneath(profile, self.NAMES, 100)
        assert "hard link" in str(e.value)

    def test_a_folder_in_the_files_place_is_refused(self, profile):
        state = profile.joinpath(*self.NAMES)
        state.unlink()
        state.mkdir()
        with pytest.raises(OSError):
            winfs.read_beneath(profile, self.NAMES, 100)

    @pytest.mark.parametrize("names", [(), ("..", "x"), ("a\\b",), ("a/b",), ("C:x",), ("",)])
    def test_only_plain_names_are_taken(self, profile, names):
        with pytest.raises(ValueError):
            winfs.read_beneath(profile, names, 100)

    def test_a_file_is_read_beneath_a_drives_root(self, profile):
        """AppData redirected out of the profile is read from its drive's root."""
        parts = PureWindowsPath(profile).parts
        data = winfs.read_beneath(parts[0], (*parts[1:], *self.NAMES), 100)
        assert data == b'venv_path = "C:\\\\v"\n'

    def test_the_users_appdata_is_where_their_registry_says_and_their_session_agrees(self):
        """This account's own: what the caller finds in its registry, expanded
        against its profile folder, is the %APPDATA% its session has."""
        me = _me()
        system = handoff.WindowsSystem.__new__(handoff.WindowsSystem)
        system._me = None
        target = handoff.Target(session=0, user=handoff.account_name(me) or "me", sid=me)
        appdata, folder, names = handoff.user_appdata(system, target)
        assert os.path.normcase(appdata) == os.path.normcase(os.environ["APPDATA"])
        assert os.path.normcase(os.path.join(folder, *names)) == os.path.normcase(appdata)
        with pytest.raises(FileNotFoundError, match="is not loaded"):
            handoff.appdata_setting("S-1-5-21-1111111111-2222222222-3333333333-99999")

    def test_the_profile_folder_is_the_one_windows_records_for_the_account(self):
        assert (os.path.normcase(handoff.profile_folder(_me()))
                == os.path.normcase(os.environ["USERPROFILE"]))
        with pytest.raises(FileNotFoundError) as e:
            handoff.profile_folder("S-1-5-21-1111111111-2222222222-3333333333-99999")
        assert "records no profile folder" in str(e.value)

    @pytest.mark.parametrize("kind", ["batch", "RWH"])
    def test_an_oplock_the_user_holds_is_given_up_within_the_limit(self, profile, monkeypatch,
                                                                   kind):
        monkeypatch.setattr(winfs, "STALL_LIMIT", 1.0)
        oplock = _Oplock(profile.joinpath(*self.NAMES), kind, access=winfs.READ, share=0x1)
        try:
            assert oplock.granted
            start = time.monotonic()
            outcome = _within(10, lambda: winfs.read_beneath(profile, self.NAMES, 100))
            assert isinstance(outcome, TimeoutError) and time.monotonic() - start < _BOUND
        finally:
            oplock.close()
        assert winfs.read_beneath(profile, self.NAMES, 100).startswith(b"venv_path")


@windows_only
class TestTheHandoffFoldersOnWindows:
    """core.handoff's folders, in a temporary folder of the test's own."""

    @pytest.fixture
    def system(self, tmp_path, monkeypatch):
        temp = tmp_path / "Temp"
        temp.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp))
        system = handoff.WindowsSystem.__new__(handoff.WindowsSystem)
        system._me = None
        return system

    def base(self):
        return Path(tempfile.gettempdir()) / handoff.FOLDER

    def test_the_handoff_folder_is_open_only_to_this_account_system_and_administrators(self,
                                                                                      system):
        folder = system.call_folder(handoff.task_name(2 ** 40), ALICE)
        try:
            owner, aces = winfs.security_of(self.base())
            assert owner in (_me(), winfs.ADMINISTRATORS)
            assert [a.sid for a in aces] == [winfs.SYSTEM, winfs.ADMINISTRATORS, _me()]
        finally:
            system.discard(folder)

    def test_the_call_folder_lets_the_target_only_pass_through(self, system):
        folder = system.call_folder(handoff.task_name(2 ** 40), ALICE)
        try:
            assert folder.path.parent == self.base()
            assert "~" not in str(folder.path)  # no short name the target must expand
            _, aces = winfs.security_of(folder.path)
            assert [(a.sid, a.mask, a.flags) for a in aces] == [
                (winfs.SYSTEM, FULL, 0x3), (_me(), FULL, 0x3), (ALICE, winfs.TRAVERSE, 0)]
        finally:
            system.discard(folder)

    def test_the_target_may_read_the_scripts_and_write_only_the_data_of_the_results(self,
                                                                                    system):
        folder = system.call_folder(handoff.task_name(2 ** 40), ALICE)
        try:
            system.write(folder, handoff.CHILD, b"child", "read")
            system.write(folder, handoff.RESULT, b"", "write data")
            for name, mask in ((handoff.CHILD, winfs.READ), (handoff.RESULT, winfs.WRITE_DATA)):
                _, aces = winfs.security_of(folder.path / name)
                assert [(a.sid, a.mask) for a in aces] == [
                    (winfs.SYSTEM, FULL), (_me(), FULL), (ALICE, mask)]
            _write_in_place(folder.path / handoff.RESULT, b"{}")
            assert system.read(folder, handoff.RESULT, 100) == b"{}"
        finally:
            system.discard(folder)
        assert not folder.path.exists()

    @pytest.mark.skipif(os.name == "nt" and not _admin(),
                        reason="setting another owner takes an administrator")
    def test_one_made_beforehand_by_another_account_is_refused(self, system):
        self.base().mkdir()
        _icacls(self.base(), "/setowner", f"*{USERS}")
        with pytest.raises(handoff.PlatformError) as e:
            system.call_folder(handoff.task_name(2 ** 40), ALICE)
        assert e.value.code == "handoff_unsafe_folder" and f"owned by {USERS}" in e.value.message

    def test_one_another_account_may_write_is_refused(self, system):
        self.base().mkdir()
        _icacls(self.base(), "/grant", f"*{USERS}:(OI)(CI)M")
        with pytest.raises(handoff.PlatformError) as e:
            system.call_folder(handoff.task_name(2 ** 40), ALICE)
        assert e.value.code == "handoff_unsafe_folder" and f"{USERS} may write it" in e.value.message

    def test_a_junction_in_its_place_is_refused_and_nothing_is_made_through_it(self, system,
                                                                               sentinel):
        _junction(self.base(), sentinel)
        with pytest.raises(handoff.PlatformError) as e:
            system.call_folder(handoff.task_name(2 ** 40), ALICE)
        assert e.value.code == "handoff_unsafe_folder"
        assert sorted(os.listdir(sentinel)) == ["keep.txt"]

    def test_cleanup_deletes_what_it_made_and_never_follows_a_link(self, system, sentinel):
        """Were a link in the call folder (the target cannot make one), the
        files made are still deleted, the folder holding the link stays, and
        the link is never followed; the sweep then deletes the link itself."""
        name = handoff.task_name(1)
        folder = system.call_folder(name, ALICE)
        system.write(folder, handoff.CHILD, b"child", "read")
        _junction(folder.path / "planted", sentinel)
        system.discard(folder)
        assert sorted(os.listdir(folder.path)) == ["planted"]
        assert (sentinel / "keep.txt").read_text() == "keep"
        assert system.leftovers() == [name]
        assert system.remove_leftover(name) is True
        assert not folder.path.exists() and (sentinel / "keep.txt").read_text() == "keep"

    def test_a_leftover_link_is_deleted_itself(self, system, sentinel):
        system.discard(system.call_folder(handoff.task_name(2 ** 40), ALICE))
        name = handoff.task_name(1)
        _junction(self.base() / name, sentinel)
        assert system.remove_leftover(name) is True
        assert not os.path.lexists(self.base() / name)
        assert (sentinel / "keep.txt").read_text() == "keep"
