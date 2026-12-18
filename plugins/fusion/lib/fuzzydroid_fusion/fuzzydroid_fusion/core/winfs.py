r"""Windows: the folders and files of a handoff (core.handoff), made so that
the account the handoff runs as can use them but never redirect this
process; and the one file of that account's the handoff reads.

The handoff works in a folder of the caller's own temporary folder, which
the target account may not change. So this module:

- creates a folder or a file with its final, protected access list from the
  start (CreateDirectoryW or CreateFileW with its security descriptor), never
  one that inherits first and is narrowed after; a file is only ever created
  where nothing is (CREATE_NEW);
- holds every folder it uses open (`Pinned`): Windows refuses to rename or
  delete a folder while a handle is open inside it, and the handle shares no
  delete, so neither the folder nor any folder above it can be swapped for
  a link while it is held. A folder is opened without following a reparse
  point (a junction or symlink), refused if it is one, and refused if the
  path reached it through one (its final path differs from the path given);
- reads a folder's owner and access list by its handle, to refuse a folder
  that an account other than the trusted ones owns or may write;
- holds a file the target writes open from the moment it makes it until it
  deletes it (`HeldFile`), and reads and deletes it through that handle,
  never by path. While it is held, Windows grants no other handle an
  exclusive oplock on it, with which the target could stall any other open
  of the file for as long as it liked;
- deletes by handle: each entry is opened without following reparse points,
  and a link is deleted itself, never what it points at;
- gives up an open or a delete that another process's oplock holds up,
  within STALL_LIMIT seconds in all, its cancelling included
  (`TimeoutError`; what was not deleted stays);
- reads a file in a folder the target controls (`read_beneath`) without
  following any link: each folder on the way is held open and refused if it
  is a link, and the file is refused if it is a link, not a file on a disk,
  or a hard link (it has another name, so could be another's file); the
  whole read is given up within STALL_LIMIT.

The access list rules (`problems`) and the SID, ACL and SDDL handling are
plain Python; everything else touches Windows only when called.
"""
from __future__ import annotations

import os
import re
import threading
import time
from collections import namedtuple
from typing import Iterable, Optional

SYSTEM, ADMINISTRATORS = "S-1-5-18", "S-1-5-32-544"

# An access control entry: its type (0 allow, 1 deny), flags, access mask and SID.
Ace = namedtuple("Ace", "type flags mask sid")

ACCESS_ALLOWED, ACCESS_DENIED = 0, 1
INHERIT_ONLY = 0x08
# The rights that let an account change a folder or what is in it: add files or
# folders, write attributes, delete children or the folder, change its access
# list or owner; and the generic rights that include them.
WRITE_RIGHTS = (0x2 | 0x4 | 0x10 | 0x40 | 0x100 | 0x10000 | 0x40000 | 0x80000
                | 0x10000000 | 0x40000000 | 0x02000000)

_SID = re.compile(r"S-1-\d+(-\d+)+")
# The longest an open, a delete or a read beneath may wait on another process's oplock, in
# all; of it, the last CANCEL_SHARE is kept for cancelling the wait and letting it go.
STALL_LIMIT = 10.0
CANCEL_SHARE = 0.1


class UnsafeFolder(OSError):
    """A folder this process must not use (`path`); the message says why."""

    def __init__(self, message: str, path=None):
        super().__init__(message)
        self.path = path


def sid_string(raw: bytes) -> str:
    """The string form (S-1-...) of a binary SID."""
    count = raw[1]
    authority = int.from_bytes(raw[2:8], "big")
    subs = [int.from_bytes(raw[8 + 4 * i:12 + 4 * i], "little") for i in range(count)]
    return "-".join(["S", str(raw[0]), str(authority), *map(str, subs)])


def parse_acl(raw: bytes) -> list[Ace]:
    """The entries of a binary ACL. An entry of a type other than allow or
    deny comes back with its SID as None, so the rules treat it as unknown."""
    count = int.from_bytes(raw[4:6], "little")
    aces, at = [], 8
    for _ in range(count):
        kind, flags, size = raw[at], raw[at + 1], int.from_bytes(raw[at + 2:at + 4], "little")
        mask = int.from_bytes(raw[at + 4:at + 8], "little")
        sid = sid_string(raw[at + 8:at + size]) if kind in (ACCESS_ALLOWED, ACCESS_DENIED) else None
        aces.append(Ace(kind, flags, mask, sid))
        at += size
    return aces


def problems(owner: Optional[str], aces: Optional[list[Ace]], trusted: Iterable[str]) -> list[str]:
    """Why a folder with this `owner` and access list (`aces`; None for no
    access list, which admits everyone) is not safe: owned by, or writable
    by, an account outside `trusted`. Empty when it is safe."""
    trusted = set(trusted)
    found = []
    if owner not in trusted:
        found.append(f"it is owned by {owner or 'an unknown account'}")
    if aces is None:
        return found + ["it has no access list, so every account may write it"]
    for ace in aces:
        if ace.type == ACCESS_DENIED or ace.flags & INHERIT_ONLY:
            continue  # takes rights away, or applies only to what is created inside
        if ace.type != ACCESS_ALLOWED:
            found.append(f"its access list holds an entry of type {ace.type}")
        elif ace.mask & WRITE_RIGHTS and ace.sid not in trusted:
            found.append(f"{ace.sid} may write it")
    return found


# What a handoff grants the account it runs as (`grants` of private_sddl):
# on its folder, to pass through it to a file inside; on a file, to read it,
# or to write its data in place, never to delete it, rename it, change its
# attributes, access list or owner, or make it a link.
TRAVERSE = 0x20 | 0x100000                    # FILE_TRAVERSE, SYNCHRONIZE
READ = 0x120089                               # FILE_GENERIC_READ
WRITE_DATA = 0x2 | 0x4 | 0x80 | 0x100000      # write and append data, read attributes, SYNCHRONIZE


def private_sddl(sids: Iterable[str], grants: Iterable[tuple[str, int]] = (),
                 inherit: bool = True) -> str:
    """A protected access list (inheriting nothing) granting full access to
    each of `sids` (with `inherit`, inherited by what is made inside), and to
    each (SID, access mask) of `grants` that mask alone, inherited by
    nothing; no one else has any access."""
    sids, grants = list(dict.fromkeys(sids)), list(grants)
    for sid in [*sids, *(sid for sid, _ in grants)]:
        if not isinstance(sid, str) or not _SID.fullmatch(sid):
            raise ValueError(f"not a SID: {sid!r}")
    flags = "OICI" if inherit else ""
    return ("D:P" + "".join(f"(A;{flags};FA;;;{sid})" for sid in sids)
            + "".join(f"(A;;0x{int(mask):x};;;{sid})" for sid, mask in grants if sid not in sids))


def is_local(path) -> bool:
    r"""True for an absolute path on a drive of this computer (C:\...), never
    a share on another computer (\\server\share) or a device path. (Off
    Windows, where only tests call it, an absolute POSIX path.)"""
    path = os.fspath(path)
    if re.fullmatch(r"[A-Za-z]:\\.*", path):
        return True
    return os.name != "nt" and path.startswith("/") and not path.startswith("//")


# ── Win32 ───────────────────────────────────────────────────────────────────

_FILE_LIST_DIRECTORY = 0x1
_GENERIC_READ, _GENERIC_WRITE = 0x80000000, 0x40000000
_CREATE_NEW = 1
_FILE_ATTRIBUTE_NORMAL = 0x80
_FILE_READ_ATTRIBUTES = 0x80
_DELETE = 0x10000
_READ_CONTROL = 0x20000
_SYNCHRONIZE = 0x100000
_SHARE_READ_WRITE = 0x1 | 0x2
_SHARE_ALL = 0x1 | 0x2 | 0x4
_OPEN_EXISTING = 3
_BACKUP_SEMANTICS = 0x02000000
_OPEN_REPARSE_POINT = 0x00200000
_ATTRIBUTE_TAG_INFO, _DISPOSITION_INFO = 9, 4
_FILE_ATTRIBUTE_DIRECTORY, _FILE_ATTRIBUTE_REPARSE_POINT = 0x10, 0x400
_STANDARD_INFO = 1
_FILE_TYPE_DISK = 1
_SE_FILE_OBJECT = 1
_OWNER_SECURITY_INFORMATION, _DACL_SECURITY_INFORMATION = 0x1, 0x4
_THREAD_TERMINATE = 0x1  # what CancelSynchronousIo needs of a thread
_ERROR_HANDLE_EOF = 38


class _Api:
    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        self.c, self.w = ctypes, w
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        a = ctypes.WinDLL("advapi32", use_last_error=True)
        self.k, self.a = k, a

        class SECURITY_ATTRIBUTES(ctypes.Structure):
            _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", w.LPVOID),
                        ("bInheritHandle", w.BOOL)]

        class ATTRIBUTE_TAG(ctypes.Structure):
            _fields_ = [("FileAttributes", w.DWORD), ("ReparseTag", w.DWORD)]

        class DISPOSITION(ctypes.Structure):
            _fields_ = [("DeleteFile", w.BOOLEAN)]

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                        ("Offset", w.DWORD), ("OffsetHigh", w.DWORD), ("hEvent", w.HANDLE)]

        class STANDARD(ctypes.Structure):
            _fields_ = [("AllocationSize", ctypes.c_int64), ("EndOfFile", ctypes.c_int64),
                        ("NumberOfLinks", w.DWORD), ("DeletePending", w.BOOLEAN),
                        ("Directory", w.BOOLEAN)]

        self.SECURITY_ATTRIBUTES, self.ATTRIBUTE_TAG = SECURITY_ATTRIBUTES, ATTRIBUTE_TAG
        self.DISPOSITION, self.OVERLAPPED, self.STANDARD = DISPOSITION, OVERLAPPED, STANDARD
        P = ctypes.POINTER

        def sig(fn, restype, *argtypes):
            fn.restype, fn.argtypes = restype, list(argtypes)

        sig(k.CreateFileW, w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD,
            w.HANDLE)
        sig(k.CreateDirectoryW, w.BOOL, w.LPCWSTR, P(SECURITY_ATTRIBUTES))
        sig(k.WriteFile, w.BOOL, w.HANDLE, w.LPCVOID, w.DWORD, P(w.DWORD), w.LPVOID)
        sig(k.ReadFile, w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, P(w.DWORD), w.LPVOID)
        sig(k.CloseHandle, w.BOOL, w.HANDLE)
        sig(k.GetFileType, w.DWORD, w.HANDLE)
        sig(k.LocalFree, w.HLOCAL, w.HLOCAL)
        sig(k.GetFileInformationByHandleEx, w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
        sig(k.SetFileInformationByHandle, w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
        sig(k.GetFinalPathNameByHandleW, w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD)
        sig(k.GetLongPathNameW, w.DWORD, w.LPCWSTR, w.LPWSTR, w.DWORD)
        sig(k.OpenThread, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        sig(k.CancelSynchronousIo, w.BOOL, w.HANDLE)
        sig(k.GetDriveTypeW, w.UINT, w.LPCWSTR)
        sig(a.ConvertStringSecurityDescriptorToSecurityDescriptorW, w.BOOL, w.LPCWSTR, w.DWORD,
            P(w.LPVOID), P(w.ULONG))
        sig(a.GetSecurityInfo, w.DWORD, w.HANDLE, ctypes.c_int, w.DWORD, P(w.LPVOID),
            P(w.LPVOID), P(w.LPVOID), P(w.LPVOID), P(w.LPVOID))
        self.invalid = (None, ctypes.c_void_p(-1).value)

    def error(self, what, code=None):
        code = self.c.get_last_error() if code is None else code
        return self.c.WinError(code, f"{what}: {self.c.FormatError(code).strip()}")

    def long_path(self, path: str) -> str:
        """`path` with each 8.3 short name spelled out (the path must exist)."""
        buf = self.c.create_unicode_buffer(32768)
        n = self.k.GetLongPathNameW(path, buf, len(buf))
        return buf.value if 0 < n < len(buf) else path


_api: Optional[_Api] = None


def _win() -> _Api:
    global _api
    if _api is None:
        _api = _Api()
    return _api


def _normal(path: str) -> str:
    r"""`path` as compared: absolute, without its \\?\ prefix, in Windows' case."""
    path = os.fspath(path)
    if path.startswith("\\\\?\\") and not path.startswith("\\\\?\\UNC\\"):
        path = path[4:]
    return os.path.normcase(os.path.abspath(path))


def _with_descriptor(sddl: str, make):
    """`make(SECURITY_ATTRIBUTES)` with the security descriptor `sddl`."""
    api = _win()
    c, w = api.c, api.w
    descriptor = w.LPVOID()
    if not api.a.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, c.byref(descriptor),
                                                                      None):
        raise api.error("ConvertStringSecurityDescriptorToSecurityDescriptorW")
    try:
        return make(api.SECURITY_ATTRIBUTES(c.sizeof(api.SECURITY_ATTRIBUTES), descriptor, False))
    finally:
        api.k.LocalFree(descriptor)


def drive_type(root: str) -> int:
    r"""GetDriveTypeW of the drive root `root` (C:\), as this process's
    session sees its drive letters."""
    return _win().k.GetDriveTypeW(root)


def make_private_folder(path, sids: Iterable[str], grants: Iterable[tuple[str, int]] = ()) -> None:
    """Create the folder `path` with the access list private_sddl(`sids`,
    `grants`), in one call: FileExistsError if anything is there."""
    api = _win()

    def make(attributes):
        if not api.k.CreateDirectoryW(os.fspath(path), api.c.byref(attributes)):
            raise api.error(f"creating {path}")
    _with_descriptor(private_sddl(sids, grants), make)


def create_file(path, data: bytes, sids: Iterable[str], grants: Iterable[tuple[str, int]] = (),
                hold: bool = False) -> Optional["HeldFile"]:
    """Create the file `path` holding `data`, with the access list
    private_sddl(`sids`, `grants`), in one call: FileExistsError if anything
    is there, even a link. With `hold`, the handle stays open and comes back
    as a HeldFile, sharing the file with others to read, write and delete;
    without, the file is closed, shared with no one while being written."""
    api = _win()
    c, w = api.c, api.w
    access, share = ((_GENERIC_READ | _GENERIC_WRITE | _DELETE, _SHARE_ALL) if hold
                     else (_GENERIC_WRITE, 0))

    def make(attributes):
        return api.k.CreateFileW(os.fspath(path), access, share, c.byref(attributes),
                                 _CREATE_NEW, _FILE_ATTRIBUTE_NORMAL | _OPEN_REPARSE_POINT, None)
    handle = _with_descriptor(private_sddl(sids, grants, inherit=False), make)
    if handle in api.invalid:
        raise api.error(f"creating {path}")
    try:
        view, written = memoryview(bytes(data)), w.DWORD()
        while view:
            if not api.k.WriteFile(handle, bytes(view[:1 << 20]), min(len(view), 1 << 20),
                                   c.byref(written), None):
                raise api.error(f"writing {path}")
            view = view[written.value:]
    except BaseException:
        api.k.CloseHandle(handle)
        raise
    if hold:
        return HeldFile(handle, os.fspath(path))
    api.k.CloseHandle(handle)
    return None


class HeldFile:
    """A file create_file made and holds open: read and deleted through its
    handle alone, never opened again by path. Others may write it meanwhile."""

    def __init__(self, handle, path: str):
        self.handle, self.path = handle, path

    def read(self, limit: int) -> bytes:
        """The first `limit` + 1 bytes at most of the file, from its start."""
        api = _win()
        c, w = api.c, api.w
        chunks, at, got = [], 0, w.DWORD()
        while at <= limit:
            buf = c.create_string_buffer(min(limit + 1 - at, 1 << 16))
            where = api.OVERLAPPED()
            where.Offset, where.OffsetHigh = at & 0xFFFFFFFF, at >> 32
            if not api.k.ReadFile(self.handle, buf, len(buf), c.byref(got), c.byref(where)):
                if c.get_last_error() == _ERROR_HANDLE_EOF:
                    break
                raise api.error(f"reading {self.path}")
            if not got.value:
                break
            chunks.append(buf.raw[:got.value])
            at += got.value
        return b"".join(chunks)

    def delete(self) -> None:
        """Delete the file; it goes once every handle on it is closed.
        TimeoutError, within STALL_LIMIT seconds, if another process's oplock
        holds the delete up: the file stays."""
        _dispose(self.handle, self.path)

    def close(self) -> None:
        handle, self.handle = self.handle, None
        if handle is not None:
            _win().k.CloseHandle(handle)


class Pinned:
    """The folder `path`, held open so that it and every folder above it stay
    where they are until close(). UnsafeFolder if it is a link, or the path
    reached it through one; OSError if it cannot be opened. With `delete`,
    remove() may delete it."""

    def __init__(self, path, delete: bool = False):
        api = _win()
        self.path = os.fspath(path)
        access = _FILE_LIST_DIRECTORY | _FILE_READ_ATTRIBUTES | _READ_CONTROL | _SYNCHRONIZE
        if delete:
            access |= _DELETE
        handle = api.k.CreateFileW(self.path, access, _SHARE_READ_WRITE, None, _OPEN_EXISTING,
                                   _BACKUP_SEMANTICS | _OPEN_REPARSE_POINT, None)
        if handle in api.invalid:
            raise api.error(f"opening {self.path}")
        self.handle = handle
        try:
            attributes = _attributes(handle)
            if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise UnsafeFolder(f"{self.path} is a link (a junction or symlink), not a folder",
                                   self.path)
            if not attributes & _FILE_ATTRIBUTE_DIRECTORY:
                raise UnsafeFolder(f"{self.path} is a file, not a folder", self.path)
            final = _final_path(handle)
            if _normal(final) != _normal(api.long_path(self.path)):
                raise UnsafeFolder(f"{self.path} leads through a link to {final}", self.path)
        except BaseException:
            self.close()
            raise

    def security(self) -> tuple[Optional[str], Optional[list[Ace]]]:
        """The folder's owner SID and access list (None: no list, open to all)."""
        return _security(self.handle, self.path)

    def check(self, trusted: Iterable[str]) -> None:
        """UnsafeFolder unless only `trusted` accounts own or may write it."""
        found = problems(*self.security(), trusted)
        if found:
            raise UnsafeFolder(f"{self.path} is not safe to use: " + "; ".join(found), self.path)

    def remove(self) -> list[str]:
        """Delete what is in the folder, then the folder (opened with `delete`),
        never following a link: a link is deleted itself. Returns what could
        not be deleted, which stays."""
        left = []
        for entry in os.listdir(self.path):
            child = os.path.join(self.path, entry)
            try:
                _remove_entry(child)
            except OSError as e:
                left.append(f"{child}: {e}")
        if not left:
            try:
                _dispose(self.handle, self.path)
            except OSError as e:
                left.append(f"{self.path}: {e}")
        return left

    def final_path(self) -> str:
        """The folder's path as Windows resolves it, links and short names undone."""
        return _final_path(self.handle)

    def delete(self) -> None:
        """Delete the folder (opened with `delete`), which must be empty."""
        _dispose(self.handle, self.path)

    def close(self) -> None:
        handle, self.handle = self.handle, None
        if handle is not None:
            _win().k.CloseHandle(handle)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _security(handle, path) -> tuple[Optional[str], Optional[list[Ace]]]:
    api = _win()
    c, w = api.c, api.w
    owner, dacl, descriptor = w.LPVOID(), w.LPVOID(), w.LPVOID()
    code = api.a.GetSecurityInfo(handle, _SE_FILE_OBJECT,
                                 _OWNER_SECURITY_INFORMATION | _DACL_SECURITY_INFORMATION,
                                 c.byref(owner), None, c.byref(dacl), None, c.byref(descriptor))
    if code:
        raise api.error(f"reading who may use {path}", code)
    try:
        owner_sid = None
        if owner.value:
            head = c.string_at(owner.value, 8)
            owner_sid = sid_string(c.string_at(owner.value, 8 + 4 * head[1]))
        aces = None
        if dacl.value:
            size = int.from_bytes(c.string_at(dacl.value, 4)[2:4], "little")
            aces = parse_acl(c.string_at(dacl.value, size))
        return owner_sid, aces
    finally:
        api.k.LocalFree(descriptor)


def security_of(path) -> tuple[Optional[str], Optional[list[Ace]]]:
    """The owner SID and access list of the file or folder `path` itself,
    never of what a link there points at."""
    api = _win()
    handle = api.k.CreateFileW(os.fspath(path), _READ_CONTROL | _FILE_READ_ATTRIBUTES, _SHARE_ALL,
                               None, _OPEN_EXISTING, _BACKUP_SEMANTICS | _OPEN_REPARSE_POINT, None)
    if handle in api.invalid:
        raise api.error(f"opening {path}")
    try:
        return _security(handle, path)
    finally:
        api.k.CloseHandle(handle)


def read_beneath(folder, names: Iterable[str], limit: int) -> bytes:
    r"""The first `limit` + 1 bytes at most of the file folder\names...,
    a path whose folders another account may control, read without following
    any link. `folder` and each folder below it are held open on the way
    (Pinned), each refused if it is a link or the path reached it through
    one; the file is opened without following a reparse point and refused if
    it is one, a folder, not a file on a disk, or has more than one name.
    FileNotFoundError if any of them is missing; UnsafeFolder if refused;
    TimeoutError, within STALL_LIMIT seconds in all, if another process's
    oplock holds it up."""
    names = list(names)
    if not names or any(n in ("", ".", "..") or re.search(r'[\\/:]', n) for n in names):
        raise ValueError(f"not plain names: {names!r}")
    path = os.path.join(os.fspath(folder), *names)
    return _bounded(f"reading {path}", lambda: _read_beneath(os.fspath(folder), names, limit))


def _read_beneath(folder: str, names: list[str], limit: int) -> bytes:
    api = _win()
    pins = []
    try:
        path = folder
        pins.append(Pinned(path))
        for name in names[:-1]:
            path = os.path.join(path, name)
            pins.append(Pinned(path))
        path = os.path.join(path, names[-1])
        handle = api.k.CreateFileW(path, _GENERIC_READ, _SHARE_ALL, None, _OPEN_EXISTING,
                                   _OPEN_REPARSE_POINT, None)
        if handle in api.invalid:
            raise api.error(f"opening {path}")
        try:
            attributes = _attributes(handle)
            if attributes & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise UnsafeFolder(f"{path} is a link (a junction or symlink), not a file", path)
            if attributes & _FILE_ATTRIBUTE_DIRECTORY:
                raise UnsafeFolder(f"{path} is a folder, not a file", path)
            if api.k.GetFileType(handle) != _FILE_TYPE_DISK:
                raise UnsafeFolder(f"{path} is not a file on a disk", path)
            info = api.STANDARD()
            if not api.k.GetFileInformationByHandleEx(handle, _STANDARD_INFO, api.c.byref(info),
                                                      api.c.sizeof(info)):
                raise api.error(f"reading what {path} is")
            if info.NumberOfLinks != 1:
                raise UnsafeFolder(f"{path} has {info.NumberOfLinks} names (a hard link), so it "
                                   "may be another account's file", path)
            return HeldFile(handle, path).read(limit)
        finally:
            api.k.CloseHandle(handle)
    finally:
        for pin in reversed(pins):
            pin.close()


def remove(path) -> list[str]:
    """Delete `path` without following any link in or at it: a link is
    deleted itself; a folder's entries are deleted first, each by handle.
    Returns what could not be deleted."""
    try:
        _remove_entry(os.fspath(path))
    except OSError as e:
        return [f"{path}: {e}"]
    return []


def _remove_entry(path: str, depth: int = 0) -> None:
    api = _win()

    def open_it():
        return api.k.CreateFileW(path, _DELETE | _FILE_READ_ATTRIBUTES | _SYNCHRONIZE, _SHARE_ALL,
                                 None, _OPEN_EXISTING, _BACKUP_SEMANTICS | _OPEN_REPARSE_POINT,
                                 None), api.c.get_last_error()
    handle, code = _bounded(f"opening {path}", open_it,
                            late=lambda opened: opened[0] in api.invalid or api.k.CloseHandle(opened[0]))
    if handle in api.invalid:
        raise api.error(f"opening {path}", code)
    try:
        attributes = _attributes(handle)
        real_folder = (attributes & _FILE_ATTRIBUTE_DIRECTORY
                       and not attributes & _FILE_ATTRIBUTE_REPARSE_POINT)
        if not real_folder:
            _dispose(handle, path)  # a file, or a link itself
            return
    finally:
        api.k.CloseHandle(handle)
    if depth >= 16:
        raise UnsafeFolder(f"{path} nests too deep to delete", path)
    with Pinned(path, delete=True) as folder:
        for entry in os.listdir(path):
            _remove_entry(os.path.join(path, entry), depth + 1)
        _dispose(folder.handle, path)


def _attributes(handle) -> int:
    api = _win()
    info = api.ATTRIBUTE_TAG()
    if not api.k.GetFileInformationByHandleEx(handle, _ATTRIBUTE_TAG_INFO, api.c.byref(info),
                                              api.c.sizeof(info)):
        raise api.error("reading attributes")
    return info.FileAttributes


def _final_path(handle) -> str:
    api = _win()
    buf = api.c.create_unicode_buffer(32768)
    n = api.k.GetFinalPathNameByHandleW(handle, buf, len(buf), 0)
    if not 0 < n < len(buf):
        raise api.error("reading the final path")
    return buf.value


def _dispose(handle, path) -> None:
    """Delete what `handle` is open on, within STALL_LIMIT seconds."""
    api = _win()
    info = api.DISPOSITION(True)

    def delete():
        return api.k.SetFileInformationByHandle(handle, _DISPOSITION_INFO, api.c.byref(info),
                                                api.c.sizeof(info)), api.c.get_last_error()
    done, code = _bounded(f"deleting {path}", delete)
    if not done:
        raise api.error(f"deleting {path}", code)


def _bounded(what: str, call, late=None, seconds: Optional[float] = None, cancel=None):
    """call() on a thread of its own, given up within `seconds` (STALL_LIMIT)
    in all. Should it still wait after all but CANCEL_SHARE of them, as an
    open or a delete does while another process holds an oplock on the file
    and lets nothing break it, its I/O is cancelled (`cancel(thread id)`,
    CancelSynchronousIo by default), its thread given the rest of `seconds`
    to let go, and TimeoutError raised. A result that comes in once it is
    given up, however late, is handed to `late`, to let it go."""
    seconds = STALL_LIMIT if seconds is None else seconds
    deadline = time.monotonic() + seconds
    lock = threading.Lock()
    box: dict = {}

    def run():
        box["thread"] = threading.get_native_id()
        try:
            outcome = ("value", call())
        except BaseException as e:  # noqa: BLE001 - raised again by the caller's thread
            outcome = ("error", e)
        with lock:
            given_up = box.get("given up", False)
            if not given_up:
                box[outcome[0]] = outcome[1]
        if given_up and outcome[0] == "value" and late is not None:
            late(outcome[1])
    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(seconds * (1 - CANCEL_SHARE))
    with lock:
        done = "value" in box or "error" in box
        box["given up"] = not done
    if not done:
        (cancel or _cancel_io)(box.get("thread"))
        worker.join(max(deadline - time.monotonic(), 0))
        raise TimeoutError(f"{what} was given up after {seconds:g}s: another process holds it "
                           "(an oplock) and lets nothing through")
    if "error" in box:
        raise box["error"]
    return box["value"]


def _cancel_io(thread_id) -> None:
    """Cancel the synchronous I/O the thread `thread_id` waits on."""
    if not thread_id:
        return
    api = _win()
    thread = api.k.OpenThread(_THREAD_TERMINATE, False, thread_id)
    if thread:
        try:
            api.k.CancelSynchronousIo(thread)
        finally:
            api.k.CloseHandle(thread)
