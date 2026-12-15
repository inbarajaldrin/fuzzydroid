"""Windows named pipes for the Fusion bridge: the add-in serves one, the CLI
connects to it.

Each user's bridge has a fixed pipe name, \\\\.\\pipe\\fuzzydroid-fusion-<user SID>,
so two users of one PC never meet, and a security descriptor that admits that
user, SYSTEM and the Administrators group, and nobody else. The server creates
the pipe's first instance with FILE_FLAG_FIRST_PIPE_INSTANCE, so a second
server cannot take the name while one serves, and keeps an instance open for
as long as it serves. Remote clients are refused (PIPE_REJECT_REMOTE_CLIENTS).

A client opens only a bridge pipe of this computer (\\\\.\\pipe\\..., never a
pipe of another computer, nor a file), and trusts it only by the pipe's own
security, read from the handle it connected with: its owner must be the
account its name carries (or the Administrators group, which owns what an
elevated process creates), its access list exactly the bridge's, and its
integrity level at least medium. Any account may create a pipe of a name no
server holds, so the name alone proves nothing; but the owner of what an
account creates is that account, which no account other than an
administrator can change, and what a low-integrity (sandboxed) process of
the account creates carries its low integrity level, which it cannot raise.
It connects at identification level only, so the server can read who
connected but never act as them.

All I/O is overlapped, so every wait also ends on the server's stop event or
the caller's deadline: stopping the server unblocks a pending connect and
every read and write.

This file exists twice, byte for byte: in the add-in
(addin/fusion_bridge/lib/winpipe.py), which runs in Fusion's own Python, and
in the CLI (fuzzydroid_fusion/core/winpipe.py). It uses only the standard
library, and touches Windows only when a pipe is used.
"""

import re
import threading
import time
from collections import namedtuple

PREFIX = '\\\\.\\pipe\\fuzzydroid-fusion-'
SYSTEM = 'S-1-5-18'
ADMINISTRATORS = 'S-1-5-32-544'
# Integrity levels: the last part of a mandatory label's SID, S-1-16-<level>.
# An object without a label is medium.
MEDIUM = 0x2000
_LEVELS = {0: 'untrusted', 0x1000: 'low', 0x2000: 'medium', 0x2100: 'medium plus',
           0x3000: 'high', 0x4000: 'system'}
_SID = re.compile(r'S-1-\d+(-\d+)+')

# The process serving a pipe: its pid, the SID of its account and its program
# (None where this account cannot read them).
Holder = namedtuple('Holder', 'pid account exe')


def pipe_name(sid):
    """The bridge pipe of the account `sid` (a string SID such as S-1-5-21-...)."""
    if not isinstance(sid, str) or not _SID.fullmatch(sid):
        raise ValueError(f'not a SID: {sid!r}')
    return PREFIX + sid


def pipe_account(name):
    """The SID a bridge pipe name carries. NotABridgePipe for any other name:
    a pipe of another computer, a file, or another program's pipe."""
    sid = name[len(PREFIX):] if isinstance(name, str) and name.startswith(PREFIX) else None
    if sid is None or not _SID.fullmatch(sid):
        raise NotABridgePipe(f'{name} is not a bridge pipe of this computer '
                             f'({PREFIX}<account SID>)')
    return sid


def describe(holder):
    """`holder` in words, for messages."""
    return (f"{holder.exe or 'a process'} (pid {holder.pid}, account "
            f"{holder.account or 'unreadable by this account'})")


def sddl(sid):
    """The pipe's security descriptor: a protected DACL (inheriting nothing)
    granting full access to the account `sid`, to SYSTEM (SY) and to the
    Administrators group (BA), and none to anyone else."""
    if not isinstance(sid, str) or not _SID.fullmatch(sid):
        raise ValueError(f'not a SID: {sid!r}')
    return f'D:P(A;;GA;;;{sid})(A;;GA;;;SY)(A;;GA;;;BA)'


class Stopped(OSError):
    """The server stopped while a call waited."""


class PipeTaken(OSError):
    """Another server holds the pipe name (or a pipe of that name refuses this account)."""


class NotABridgePipe(ValueError):
    """A name that is not a bridge pipe of this computer."""


class UntrustedServer(PermissionError):
    """The pipe is not the bridge's: its owner or its access list is not
    what the bridge sets, so another program took the name. `reasons` says
    how; `holder` names the process serving it, where this account can read
    it (None otherwise)."""

    def __init__(self, name, reasons, holder=None):
        served = f'; it is served by {describe(holder)}' if holder else ''
        super().__init__(f"{name} is not the bridge's pipe: {'; '.join(reasons)}{served}")
        self.name, self.reasons, self.holder = name, list(reasons), holder


# ── The pipe's own security ─────────────────────────────────────────────────

# How Windows stores the generic rights of a pipe's access list (the file
# generic mapping): GENERIC_READ, GENERIC_WRITE, GENERIC_EXECUTE, GENERIC_ALL.
_GENERIC = ((0x80000000, 0x120089), (0x40000000, 0x120116), (0x20000000, 0x1200A0),
            (0x10000000, 0x1F01FF))


def _mask(mask):
    """An access mask with its generic rights spelled out."""
    for generic, specific in _GENERIC:
        if mask & generic:
            mask = (mask & ~generic) | specific
    return mask


def bridge_access(sid):
    """The access list sddl(`sid`) sets, entry by entry: (type, flags, access
    mask, SID), sorted."""
    pipe_name(sid)  # a SID, or ValueError
    return sorted((0, 0, _mask(0x10000000), who) for who in (sid, SYSTEM, ADMINISTRATORS))


def security_problems(owner, aces, account, integrity=None):
    """Why a pipe whose owner is `owner`, whose access list is `aces`
    ((type, flags, mask, SID) entries; None for none, which admits everyone)
    and whose integrity level is `integrity` (None for no label: medium) is
    not the bridge pipe of `account`. Empty when it is."""
    found = []
    if integrity is not None and integrity < MEDIUM:
        found.append(f"its integrity level is {_LEVELS.get(integrity, 'below medium')} "
                     f"(S-1-16-{integrity}), so a sandboxed process made it")
    if owner not in (account, ADMINISTRATORS):
        found.append(f"it is owned by {owner or 'an unknown account'}, not by {account}")
    if aces is None:
        found.append('it has no access list, so every account may use it')
    elif sorted((t, f, _mask(m), s) for t, f, m, s in aces) != bridge_access(account):
        found.append("its access list is not the bridge's (the account, SYSTEM and "
                     "Administrators, full access each, and no one else)")
    return found


# ── Connections ─────────────────────────────────────────────────────────────


class Connection:
    """One end of a connected pipe, with the socket calls the bridge uses:
    settimeout, recv, sendall and close. recv returns b'' once the other end
    has closed. A wait past the timeout raises TimeoutError; on a server's
    connection, a wait the server's stop ends raises Stopped."""

    def __init__(self, api, handle, stop=None, timeout=None):
        self._api, self._handle, self._stop, self._timeout = api, handle, stop, timeout

    def settimeout(self, timeout):
        self._timeout = timeout

    def recv(self, size):
        if self._handle is None:
            raise OSError('the pipe connection is closed')
        return self._api.read(self._handle, size, self._stop, self._timeout)

    def sendall(self, data):
        if self._handle is None:
            raise OSError('the pipe connection is closed')
        self._api.write(self._handle, bytes(data), self._stop, self._timeout)

    def close(self):
        handle, self._handle = self._handle, None
        if handle is not None:
            self._api.close(handle)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def connect(name, timeout, api=None, account=None):
    """Connect to the bridge pipe `name` within `timeout` seconds, waiting
    while all its instances are busy, and check the pipe is the bridge's of
    `account` (default: the account the name carries): owned by it (or by
    the Administrators group), with exactly the bridge's access list, and
    an integrity level of at least medium.

    NotABridgePipe if `name` is no bridge pipe of this computer,
    FileNotFoundError if no server serves it, PermissionError if its security
    descriptor refuses this account, UntrustedServer if it is not the
    bridge's, TimeoutError past the deadline."""
    expected = pipe_account(name) if account is None else account
    api = api or default_api()
    handle = api.open(name, timeout)
    try:
        owner, aces, integrity = api.security(handle)
        found = security_problems(owner, aces, expected, integrity)
        if found:
            try:
                holder = api.server(handle)
            except OSError:
                holder = None
            raise UntrustedServer(name, found, holder)
    except BaseException:
        api.close(handle)
        raise
    return Connection(api, handle, timeout=timeout)


def holder(name, api=None):
    """The process serving the pipe `name`, whoever it runs as: a Holder, or
    None when no server serves it. PermissionError if the pipe refuses this
    account."""
    api = api or default_api()
    try:
        handle = api.open(name, 1)
    except (FileNotFoundError, TimeoutError):
        return None
    try:
        return api.server(handle)
    finally:
        api.close(handle)


# ── Server ──────────────────────────────────────────────────────────────────


class Server:
    """Serves the pipe `name`: each client runs `handle(Connection)` on a
    thread of its own.

    bind() creates the pipe's first instance, or raises PipeTaken. serve()
    accepts clients until stop(), creating the next instance before handing
    a connected one over, so the name is held for as long as it serves.
    stop() may be called from any thread, before or during serve(). The stop
    event is closed once stopped and nothing waits on it: neither serve() nor
    a client's thread.
    """

    def __init__(self, name, security, handle, api=None):
        self.name, self.security, self.handle = name, security, handle
        self._api = api or default_api()
        self._stop = self._api.event()
        self._stopped = False
        self._users = 0  # serve() and the client threads, each waiting on _stop
        self._lock = threading.Lock()
        self._pending = None

    def bind(self):
        try:
            self._pending = self._api.create(self.name, self.security, True)
        except PermissionError as e:
            raise PipeTaken(f'another server holds {self.name}') from e

    def serve(self):
        try:
            if not self._use():
                return  # stopped before it started
            try:
                while not self._stopped:
                    if not self._api.connect(self._pending, self._stop):
                        break  # stopped
                    client = self._pending
                    self._pending = None
                    try:
                        self._pending = self._api.create(self.name, self.security, False)
                    finally:
                        self._use(client=True)
                        threading.Thread(target=self._run, args=(client,), daemon=True).start()
            finally:
                self._release()
        finally:
            pending, self._pending = self._pending, None
            if pending is not None:
                self._api.close(pending)

    def stop(self):
        with self._lock:
            self._stopped = True
            if self._stop is not None:
                self._api.set(self._stop)
        self._release(use=False)

    def _use(self, client=False):
        """Count a waiter on the stop event; False once stopped. A client's
        thread always counts: serve(), which starts it, still holds the event."""
        with self._lock:
            if self._stopped and not client:
                return False
            self._users += 1
            return True

    def _release(self, use=True):
        """End a waiter's use of the stop event, closing it when stopped and unused."""
        with self._lock:
            self._users -= 1 if use else 0
            event = self._stop if self._stopped and self._users == 0 else None
            if event is not None:
                self._stop = None
        if event is not None:
            self._api.close(event)

    def _run(self, client):
        conn = Connection(self._api, client, stop=self._stop)
        try:
            self.handle(conn)
        finally:
            conn.close()
            self._release()


def current_user_sid(api=None):
    """The string SID of the account this process runs as."""
    return (api or default_api()).user_sid()


# ── Win32 ───────────────────────────────────────────────────────────────────

_PIPE_ACCESS_DUPLEX = 0x3
_FILE_FLAG_OVERLAPPED = 0x40000000
_FILE_FLAG_FIRST_PIPE_INSTANCE = 0x00080000
_PIPE_REJECT_REMOTE_CLIENTS = 0x8  # with PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT (0)
_PIPE_UNLIMITED_INSTANCES = 255
_BUFFER = 65536
_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_OPEN_EXISTING = 3
_SECURITY_SQOS_PRESENT = 0x00100000
_SECURITY_IDENTIFICATION = 0x00010000
_SDDL_REVISION_1 = 1
_TOKEN_QUERY = 0x8
_SE_KERNEL_OBJECT = 6
_OWNER_SECURITY_INFORMATION, _DACL_SECURITY_INFORMATION = 0x1, 0x4
_LABEL_SECURITY_INFORMATION = 0x10
_MANDATORY_LABEL_ACE = 0x11
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_FILE_TYPE_PIPE = 3
_TOKEN_USER = 1
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 0x102
_INFINITE = 0xFFFFFFFF
_ERROR_BROKEN_PIPE = 109
_ERROR_SEM_TIMEOUT = 121
_ERROR_PIPE_BUSY = 231
_ERROR_NO_DATA = 232
_ERROR_PIPE_NOT_CONNECTED = 233
_ERROR_PIPE_CONNECTED = 535
_ERROR_IO_PENDING = 997
_CLOSED = (_ERROR_BROKEN_PIPE, _ERROR_NO_DATA, _ERROR_PIPE_NOT_CONNECTED)


class Win32:
    """The pipe calls, on kernel32 and advapi32 through ctypes. Handles and
    events are integers; every wait is overlapped."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        self.c, self.w = ctypes, w
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        a = ctypes.WinDLL('advapi32', use_last_error=True)
        self.k, self.a = k, a

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [('Internal', ctypes.c_void_p), ('InternalHigh', ctypes.c_void_p),
                        ('Offset', w.DWORD), ('OffsetHigh', w.DWORD), ('hEvent', w.HANDLE)]

        class SECURITY_ATTRIBUTES(ctypes.Structure):
            _fields_ = [('nLength', w.DWORD), ('lpSecurityDescriptor', w.LPVOID),
                        ('bInheritHandle', w.BOOL)]

        self.OVERLAPPED, self.SECURITY_ATTRIBUTES = OVERLAPPED, SECURITY_ATTRIBUTES
        P = ctypes.POINTER

        def sig(fn, restype, *argtypes):
            fn.restype, fn.argtypes = restype, list(argtypes)

        sig(k.CreateNamedPipeW, w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD,
            w.DWORD, P(SECURITY_ATTRIBUTES))
        sig(k.ConnectNamedPipe, w.BOOL, w.HANDLE, P(OVERLAPPED))
        sig(k.CreateFileW, w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD,
            w.HANDLE)
        sig(k.WaitNamedPipeW, w.BOOL, w.LPCWSTR, w.DWORD)
        sig(k.ReadFile, w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, P(w.DWORD), P(OVERLAPPED))
        sig(k.WriteFile, w.BOOL, w.HANDLE, w.LPCVOID, w.DWORD, P(w.DWORD), P(OVERLAPPED))
        sig(k.GetOverlappedResult, w.BOOL, w.HANDLE, P(OVERLAPPED), P(w.DWORD), w.BOOL)
        sig(k.CancelIoEx, w.BOOL, w.HANDLE, P(OVERLAPPED))
        sig(k.CreateEventW, w.HANDLE, w.LPVOID, w.BOOL, w.BOOL, w.LPCWSTR)
        sig(k.SetEvent, w.BOOL, w.HANDLE)
        sig(k.WaitForMultipleObjects, w.DWORD, w.DWORD, P(w.HANDLE), w.BOOL, w.DWORD)
        sig(k.CloseHandle, w.BOOL, w.HANDLE)
        sig(k.LocalFree, w.HLOCAL, w.HLOCAL)
        sig(k.GetCurrentProcess, w.HANDLE)
        sig(k.GetFileType, w.DWORD, w.HANDLE)
        sig(k.GetNamedPipeServerProcessId, w.BOOL, w.HANDLE, P(w.ULONG))
        sig(k.OpenProcess, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        sig(k.QueryFullProcessImageNameW, w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, P(w.DWORD))
        sig(a.ConvertStringSecurityDescriptorToSecurityDescriptorW, w.BOOL, w.LPCWSTR, w.DWORD,
            P(w.LPVOID), P(w.ULONG))
        sig(a.OpenProcessToken, w.BOOL, w.HANDLE, w.DWORD, P(w.HANDLE))
        sig(a.GetTokenInformation, w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD, P(w.DWORD))
        sig(a.ConvertSidToStringSidW, w.BOOL, w.LPVOID, P(w.LPWSTR))
        sig(a.GetSecurityInfo, w.DWORD, w.HANDLE, ctypes.c_int, w.DWORD, P(w.LPVOID),
            P(w.LPVOID), P(w.LPVOID), P(w.LPVOID), P(w.LPVOID))
        self._invalid = (None, ctypes.c_void_p(-1).value)

    def _error(self, what, code=None):
        code = self.c.get_last_error() if code is None else code
        return self.c.WinError(code, f'{what}: {self.c.FormatError(code).strip()}')

    # Accounts

    def user_sid(self):
        return self._account(self.k.GetCurrentProcess())

    def _account(self, process):
        """The string SID of the account the process handle `process` runs as."""
        c, w = self.c, self.w
        token = w.HANDLE()
        if not self.a.OpenProcessToken(process, _TOKEN_QUERY, c.byref(token)):
            raise self._error('OpenProcessToken')
        try:
            needed = w.DWORD()
            self.a.GetTokenInformation(token, _TOKEN_USER, None, 0, c.byref(needed))
            buf = c.create_string_buffer(needed.value or 256)
            if not self.a.GetTokenInformation(token, _TOKEN_USER, buf, len(buf), c.byref(needed)):
                raise self._error('GetTokenInformation')
            sid = c.cast(buf, c.POINTER(c.c_void_p))[0]  # TOKEN_USER.User.Sid
            text = w.LPWSTR()
            if not self.a.ConvertSidToStringSidW(sid, c.byref(text)):
                raise self._error('ConvertSidToStringSidW')
            try:
                return text.value
            finally:
                self.k.LocalFree(text)
        finally:
            self.k.CloseHandle(token)

    def _sid(self, pointer):
        """The string form of the binary SID at `pointer`."""
        text = self.w.LPWSTR()
        if not self.a.ConvertSidToStringSidW(pointer, self.c.byref(text)):
            raise self._error('ConvertSidToStringSidW')
        try:
            return text.value
        finally:
            self.k.LocalFree(text)

    def security(self, handle):
        """The owner SID, the access list, as (type, flags, access mask, SID)
        entries, and the integrity level of the pipe `handle` is open on; the
        list is None when the pipe has none, the level None when it has no
        mandatory label (and so is medium)."""
        c, w = self.c, self.w
        owner, dacl, sacl, descriptor = w.LPVOID(), w.LPVOID(), w.LPVOID(), w.LPVOID()
        code = self.a.GetSecurityInfo(handle, _SE_KERNEL_OBJECT,
                                      _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION
                                      | _LABEL_SECURITY_INFORMATION,
                                      c.byref(owner), None, c.byref(dacl), c.byref(sacl),
                                      c.byref(descriptor))
        if code:
            raise self._error('GetSecurityInfo', code)
        try:
            aces = None if not dacl.value else [
                (kind, flags, mask, self._sid(at + 8) if kind in (0, 1) else None)  # allow, deny
                for kind, flags, mask, at in self._entries(dacl.value)]
            integrity = None
            for kind, _, _, at in self._entries(sacl.value) if sacl.value else ():
                if kind == _MANDATORY_LABEL_ACE:
                    integrity = int(self._sid(at + 8).rsplit('-', 1)[1])  # S-1-16-<level>
            return (self._sid(owner.value) if owner.value else None), aces, integrity
        finally:
            self.k.LocalFree(descriptor)

    def _entries(self, acl):
        """(type, flags, access mask, address) of each entry of the ACL at `acl`."""
        c = self.c
        count = int.from_bytes(c.string_at(acl, 8)[4:6], 'little')
        entries, at = [], acl + 8
        for _ in range(count):
            head = c.string_at(at, 8)
            entries.append((head[0], head[1], int.from_bytes(head[4:8], 'little'), at))
            at += int.from_bytes(head[2:4], 'little')
        return entries

    def server(self, handle):
        """The Holder of the process serving the client end `handle`."""
        c, w = self.c, self.w
        pid = w.ULONG()
        if not self.k.GetNamedPipeServerProcessId(handle, c.byref(pid)):
            raise self._error('GetNamedPipeServerProcessId')
        process = self.k.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not process:
            return Holder(pid.value, None, None)  # another account's process
        try:
            try:
                account = self._account(process)
            except OSError:
                account = None
            size = w.DWORD(1024)
            buf = c.create_unicode_buffer(size.value)
            exe = buf.value if self.k.QueryFullProcessImageNameW(process, 0, buf,
                                                                 c.byref(size)) else None
            return Holder(pid.value, account, exe)
        finally:
            self.k.CloseHandle(process)

    # Events

    def event(self):
        handle = self.k.CreateEventW(None, True, False, None)  # manual reset, unset
        if not handle:
            raise self._error('CreateEventW')
        return handle

    def set(self, event):
        self.k.SetEvent(event)

    # Pipes

    def create(self, name, security, first):
        c, w = self.c, self.w
        descriptor = w.LPVOID()
        if not self.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                security, _SDDL_REVISION_1, c.byref(descriptor), None):
            raise self._error('ConvertStringSecurityDescriptorToSecurityDescriptorW')
        try:
            attributes = self.SECURITY_ATTRIBUTES(c.sizeof(self.SECURITY_ATTRIBUTES), descriptor,
                                                  False)
            mode = _PIPE_ACCESS_DUPLEX | _FILE_FLAG_OVERLAPPED
            if first:
                mode |= _FILE_FLAG_FIRST_PIPE_INSTANCE
            handle = self.k.CreateNamedPipeW(name, mode, _PIPE_REJECT_REMOTE_CLIENTS,
                                             _PIPE_UNLIMITED_INSTANCES, _BUFFER, _BUFFER, 0,
                                             c.byref(attributes))
        finally:
            self.k.LocalFree(descriptor)
        if handle in self._invalid:
            raise self._error(f'CreateNamedPipeW {name}')
        return handle

    def connect(self, handle, stop):
        c = self.c
        ov = self.OVERLAPPED()
        ov.hEvent = self.event()
        try:
            if self.k.ConnectNamedPipe(handle, c.byref(ov)):
                return True
            code = c.get_last_error()
            if code in (_ERROR_PIPE_CONNECTED, _ERROR_NO_DATA):
                return True  # connected before the call; with NO_DATA, already gone again
            if code != _ERROR_IO_PENDING:
                raise self._error('ConnectNamedPipe', code)
            try:
                self._finish(handle, ov, stop, None, 'ConnectNamedPipe')
            except Stopped:
                return False
            return True
        finally:
            self.k.CloseHandle(ov.hEvent)

    def open(self, name, timeout):
        deadline = time.monotonic() + timeout
        access = _GENERIC_READ | _GENERIC_WRITE
        flags = _FILE_FLAG_OVERLAPPED | _SECURITY_SQOS_PRESENT | _SECURITY_IDENTIFICATION
        while True:
            handle = self.k.CreateFileW(name, access, 0, None, _OPEN_EXISTING, flags, None)
            if handle not in self._invalid:
                if self.k.GetFileType(handle) != _FILE_TYPE_PIPE:
                    self.k.CloseHandle(handle)
                    raise OSError(f'{name} is not a named pipe')
                return handle
            code = self.c.get_last_error()
            if code != _ERROR_PIPE_BUSY:
                raise self._error(f'opening {name}', code)
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f'every instance of {name} stayed busy')
            if not self.k.WaitNamedPipeW(name, max(1, int(left * 1000))):
                code = self.c.get_last_error()
                if code == _ERROR_SEM_TIMEOUT:
                    raise TimeoutError(f'every instance of {name} stayed busy')
                raise self._error(f'waiting for {name}', code)

    def read(self, handle, size, stop, timeout):
        c = self.c
        buf = c.create_string_buffer(size)
        ov = self.OVERLAPPED()
        ov.hEvent = self.event()
        try:
            if not self.k.ReadFile(handle, buf, size, None, c.byref(ov)):
                code = c.get_last_error()
                if code in _CLOSED:
                    return b''
                if code != _ERROR_IO_PENDING:
                    raise self._error('ReadFile', code)
            got = self._finish(handle, ov, stop, timeout, 'ReadFile')
            return buf.raw[:got]
        finally:
            self.k.CloseHandle(ov.hEvent)

    def write(self, handle, data, stop, timeout):
        c = self.c
        view = memoryview(data)
        while view:
            chunk = bytes(view[:_BUFFER])
            ov = self.OVERLAPPED()
            ov.hEvent = self.event()
            try:
                if not self.k.WriteFile(handle, chunk, len(chunk), None, c.byref(ov)):
                    code = c.get_last_error()
                    if code != _ERROR_IO_PENDING:
                        raise self._error('WriteFile', code)
                sent = self._finish(handle, ov, stop, timeout, 'WriteFile', closed_is_error=True)
            finally:
                self.k.CloseHandle(ov.hEvent)
            if not sent:
                raise BrokenPipeError('WriteFile wrote nothing')
            view = view[sent:]

    def close(self, handle):
        self.k.CloseHandle(handle)

    def _finish(self, handle, ov, stop, timeout, what, closed_is_error=False):
        """Wait for the overlapped call `ov` to complete, for `stop` (Stopped)
        or for `timeout` seconds (TimeoutError); its transferred byte count,
        0 when the other end closed."""
        c, w = self.c, self.w
        waits = [ov.hEvent] + ([stop] if stop is not None else [])
        handles = (w.HANDLE * len(waits))(*waits)
        ms = _INFINITE if timeout is None else max(0, int(timeout * 1000))
        result = self.k.WaitForMultipleObjects(len(waits), handles, False, ms)
        count = w.DWORD()
        if result != _WAIT_OBJECT_0:
            # The buffer must outlive the call: cancel it and wait until it ends.
            self.k.CancelIoEx(handle, c.byref(ov))
            self.k.GetOverlappedResult(handle, c.byref(ov), c.byref(count), True)
            if result == _WAIT_TIMEOUT:
                raise TimeoutError(f'{what} did not finish within {timeout:g}s')
            if result == _WAIT_OBJECT_0 + 1:
                raise Stopped(f'{what}: the server stopped')
            raise self._error(f'{what}: waiting')
        if not self.k.GetOverlappedResult(handle, c.byref(ov), c.byref(count), False):
            code = c.get_last_error()
            if code in _CLOSED and not closed_is_error:
                return 0
            raise self._error(what, code)
        return count.value


_api = None


def default_api():
    """The Win32 calls, made once; OSError where there are none."""
    global _api
    if _api is None:
        try:
            _api = Win32()
        except (ImportError, AttributeError, OSError) as e:
            raise OSError(f'named pipes need Windows: {e}') from e
    return _api
