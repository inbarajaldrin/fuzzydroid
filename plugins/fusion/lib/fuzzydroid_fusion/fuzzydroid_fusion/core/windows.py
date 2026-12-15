"""Windows glue for `launch` and `quit`: find, start and watch Fusion360.exe.

Implements the platform interface `desktop` describes:

- processes (kernel32 through ctypes): the process list, launch times, an
  exit event per process (a thread waiting on its handle), TerminateProcess;
- file changes (kernel32 ``ReadDirectoryChangesW``): one thread per watched
  folder;
- windows (user32 through ctypes): window titles, and ``SetWinEventHook``,
  which reports each window Fusion shows;
- dialogs (UI Automation through comtypes): texts and buttons of Fusion's Qt
  dialogs, pressed through their Invoke pattern by automation id. Qt builds
  that id from the widget object names exactly as it builds the macOS
  accessibility identifier, so both platforms answer the same buttons.

ctypes is enough for the flat kernel32 and user32 calls. UI Automation is a
COM API, which ctypes cannot call without hand-written vtables; comtypes is
the pure-Python COM layer that pywinauto and uiautomation themselves build on,
so using it directly adds one small dependency and no wrapper on top of it.

UI Automation and the window hook see only the windows of the desktop this
process runs on: an ssh session or a service sees none of Fusion's. `ui_access`
says whether this process shares Fusion's desktop; when it does not,
core.handoff runs `launch` and `quit` in the session that does. Every Win32
and COM import is lazy, so this module imports (and its pure parts test) on
any platform.
"""
from __future__ import annotations

import os
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from fuzzydroid_fusion.core.desktop import Dialog, Event, PlatformError, computer_names_from, kind_of

FUSION_EXE = "Fusion360.exe"
LAUNCHER_EXE = "FusionLauncher.exe"
# Start Menu and Desktop shortcuts run FusionLauncher.exe from its own
# webdeploy stream folder; it starts the installed Fusion360.exe (named in
# FusionLauncher.exe.ini) and keeps it up to date.
WEBDEPLOY = ("Autodesk", "webdeploy", "production")

# Force-stop: TerminateProcess ends a process at once and cannot be ignored,
# so there is no gentler first step as with SIGTERM.
STOP_STEPS = ("TerminateProcess",)
QUIT_BY_HAND = "File > Exit in Fusion"
# Launching from outside the user's desktop would start Fusion where nobody
# can see or answer it.
LAUNCH_NEEDS_DESKTOP = True
# Fusion on Windows ends a fresh start at its Home tab and opens no document.
HOME_TAB_IS_READY = True
# NetBIOS keeps the first 15 characters of a longer host name, so that name
# may be shared by other computers.
NETBIOS_NAME_MAX = 15

# NTFS reports a write to a file that another process holds open only once
# the write reaches the disk, so Fusion's log, appended through an open
# handle, can grow without any change notification. A watched file is also
# checked for growth this often; folders rely on notifications alone.
FILE_GROWTH_CHECK = 0.25

# UI Automation: property, pattern and control type ids (UIAutomationClient.h).
_TREE_SCOPE_DESCENDANTS = 4
_TREE_SCOPE_SUBTREE = 7
_UIA_CONTROL_TYPE = 30003
_UIA_NAME = 30005
_UIA_AUTOMATION_ID = 30011
_UIA_WINDOW_IS_MODAL = 30077
_UIA_INVOKE_PATTERN = 10000
_UIA_SELECTION_ITEM_PATTERN = 10010
_UIA_TOGGLE_PATTERN = 10015
_TOGGLE_ON = 1
_CT_BUTTON = 50000
_CT_LIST_ITEM = 50007
_CT_RADIO_BUTTON = 50013
_CT_TEXT = 50020
_CT_TREE_ITEM = 50024
_CT_DATA_ITEM = 50029
_CT_HEADER_ITEM = 50034
_CT_WINDOW = 50032
_CELL_TYPES = (_CT_DATA_ITEM, _CT_LIST_ITEM, _CT_TREE_ITEM)
# Win32 dialogs (message boxes, task dialogs) have this window class; their buttons'
# automation ids are the control ids, e.g. "2" for IDCANCEL, the same in every
# UI language (their titles and labels are translated).
_WIN32_DIALOG_CLASS = "#32770"
WIN32_DIALOG_KIND_PREFIX = "Win32:"
# A cross-process UI Automation call to a busy Fusion fails after this long
# instead of the system's 20 s.
_UIA_TIMEOUT_MS = 5000


# ── Win32 bindings (lazy) ───────────────────────────────────────────────────


class _Win32:
    """kernel32 and user32 functions with their argument types declared."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        self.ctypes = ctypes
        self.w = w
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        u = ctypes.WinDLL("user32", use_last_error=True)
        self.k, self.u = k, u

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", w.DWORD),
                        ("cntThreads", w.DWORD), ("th32ParentProcessID", w.DWORD),
                        ("pcPriClassBase", w.LONG), ("dwFlags", w.DWORD),
                        ("szExeFile", w.WCHAR * 260)]
        self.PROCESSENTRY32W = PROCESSENTRY32W
        self.WNDENUMPROC = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
        self.WINEVENTPROC = ctypes.WINFUNCTYPE(None, w.HANDLE, w.DWORD, w.HWND, w.LONG, w.LONG,
                                               w.DWORD, w.DWORD)

        def sig(fn, restype, *argtypes):
            fn.restype = restype
            fn.argtypes = list(argtypes)

        sig(k.OpenProcess, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        sig(k.CloseHandle, w.BOOL, w.HANDLE)
        sig(k.WaitForSingleObject, w.DWORD, w.HANDLE, w.DWORD)
        sig(k.TerminateProcess, w.BOOL, w.HANDLE, w.UINT)
        sig(k.GetProcessTimes, w.BOOL, w.HANDLE, ctypes.POINTER(w.FILETIME), ctypes.POINTER(w.FILETIME),
            ctypes.POINTER(w.FILETIME), ctypes.POINTER(w.FILETIME))
        sig(k.CreateToolhelp32Snapshot, w.HANDLE, w.DWORD, w.DWORD)
        sig(k.Process32FirstW, w.BOOL, w.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        sig(k.Process32NextW, w.BOOL, w.HANDLE, ctypes.POINTER(PROCESSENTRY32W))
        sig(k.ProcessIdToSessionId, w.BOOL, w.DWORD, ctypes.POINTER(w.DWORD))
        sig(k.GetCurrentProcessId, w.DWORD)
        sig(k.CreateFileW, w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE)
        sig(k.ReadDirectoryChangesW, w.BOOL, w.HANDLE, w.LPVOID, w.DWORD, w.BOOL, w.DWORD,
            ctypes.POINTER(w.DWORD), w.LPVOID, w.LPVOID)
        sig(u.EnumWindows, w.BOOL, self.WNDENUMPROC, w.LPARAM)
        sig(u.GetWindowThreadProcessId, w.DWORD, w.HWND, ctypes.POINTER(w.DWORD))
        sig(u.IsWindowVisible, w.BOOL, w.HWND)
        sig(u.IsIconic, w.BOOL, w.HWND)
        sig(u.GetWindowTextLengthW, ctypes.c_int, w.HWND)
        sig(u.GetWindowTextW, ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
        sig(u.GetWindow, w.HWND, w.HWND, w.UINT)
        sig(u.GetWindowLongW, w.LONG, w.HWND, ctypes.c_int)
        sig(u.GetClassNameW, ctypes.c_int, w.HWND, w.LPWSTR, ctypes.c_int)
        sig(u.GetAncestor, w.HWND, w.HWND, w.UINT)
        sig(u.ShowWindow, w.BOOL, w.HWND, ctypes.c_int)
        sig(u.SetForegroundWindow, w.BOOL, w.HWND)
        sig(u.GetForegroundWindow, w.HWND)
        sig(u.IsWindow, w.BOOL, w.HWND)
        self.LASTINPUTINFO = _lastinputinfo()
        sig(u.GetLastInputInfo, w.BOOL, ctypes.POINTER(self.LASTINPUTINFO))
        sig(u.SetWinEventHook, w.HANDLE, w.DWORD, w.DWORD, w.HMODULE, self.WINEVENTPROC, w.DWORD,
            w.DWORD, w.DWORD)
        sig(u.GetMessageW, w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT)
        sig(u.GetProcessWindowStation, w.HANDLE)
        sig(u.GetUserObjectInformationW, w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD,
            ctypes.POINTER(w.DWORD))

    def last_error(self, what: str) -> OSError:
        code = self.ctypes.get_last_error()
        return OSError(code, f"{what} failed: {self.ctypes.FormatError(code).strip()}")


_win32: Optional[_Win32] = None


def _lastinputinfo():
    import ctypes
    from ctypes import wintypes as w

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", w.UINT), ("dwTime", w.DWORD)]
    return LASTINPUTINFO


def _api() -> _Win32:
    global _win32
    if _win32 is None:
        _win32 = _Win32()
    return _win32


# Access rights and constants (winnt.h, tlhelp32.h, winuser.h).
_SYNCHRONIZE = 0x00100000
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_OBJECT_0 = 0
_INFINITE = 0xFFFFFFFF
_TH32CS_SNAPPROCESS = 0x2
_INVALID_HANDLE = -1
_GW_OWNER = 4
_GWL_EXSTYLE = -20
_WS_EX_TOOLWINDOW = 0x00000080
_GA_ROOT = 2
_SW_RESTORE = 9
_SW_SHOWNOACTIVATE = 4
_UOI_NAME = 2
_EVENT_OBJECT_SHOW = 0x8002
_OBJID_WINDOW = 0
_WINEVENT_OUTOFCONTEXT = 0x0000
_FILE_LIST_DIRECTORY = 0x0001
_FILE_SHARE_ALL = 0x7
_OPEN_EXISTING = 3
_FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
# CreateFileW failures that say more than "not found" (winerror.h).
_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3
_ERROR_ACCESS_DENIED = 5
_ERROR_SHARING_VIOLATION = 32
_NOTIFY_FILTER = 0x1 | 0x2 | 0x8 | 0x10  # file name, folder name, size, last write
# FILETIME counts 100 ns ticks from 1601-01-01; the Unix epoch is this many ticks later.
_EPOCH_AS_FILETIME = 116444736000000000


def _invalid(handle) -> bool:
    """NULL or INVALID_HANDLE_VALUE, as a c_void_p restype returns them."""
    return handle is None or handle == _api().ctypes.c_void_p(_INVALID_HANDLE).value


def _open_process(pid: int, access: int):
    return _api().k.OpenProcess(access, False, pid)


# ── App discovery and launch ────────────────────────────────────────────────


@dataclass(frozen=True)
class FusionApp:
    path: str  # FusionLauncher.exe


def webdeploy_roots() -> list[Path]:
    """Folders Fusion installs into: per user (the default), or for all users.
    Only a folder on a drive, never a relative path: the launcher found there
    is run by its path, which Windows would read against the current folder."""
    import re

    roots = []
    for var in ("LOCALAPPDATA", "ProgramFiles"):
        base = os.environ.get(var)
        if base and re.match(r"[A-Za-z]:[\\/]", base):
            roots.append(Path(base).joinpath(*WEBDEPLOY))
    return roots


def launcher_target(launcher: Path) -> tuple[Optional[Path], bool]:
    """The Fusion360.exe a launcher starts, and whether its ini names it.

    The Start Menu's launcher names it as `cmd` in FusionLauncher.exe.ini; a
    launcher without one starts the Fusion360.exe beside it, if any.
    """
    import re

    try:
        raw = launcher.with_name(launcher.name + ".ini").read_bytes()
    except OSError:
        raw = b""
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "replace")
    m = re.search(r'^\s*cmd\s*=\s*"*([^"\r\n]+?\.exe)', text, re.IGNORECASE | re.MULTILINE)
    if m:
        return Path(m.group(1).strip()), True
    beside = launcher.with_name(FUSION_EXE)
    return (beside if beside.is_file() else None), False


def _survey(roots: Optional[list[Path]] = None) -> tuple[Optional[FusionApp], list[tuple[str, str]]]:
    """The launcher to run, and every launcher rejected with why.

    A Fusion update leaves earlier version folders behind, and a launcher
    whose Fusion360.exe is gone starts nothing. Of the launchers whose
    Fusion360.exe exists, the one with the newest Fusion360.exe wins, and
    of two that start the same one, the one whose ini names it.
    """
    usable: list[tuple[float, bool, str]] = []
    rejected: list[tuple[str, str]] = []
    for root in webdeploy_roots() if roots is None else roots:
        for launcher in sorted(root.glob(f"*/{LAUNCHER_EXE}")):
            target, via_ini = launcher_target(launcher)
            if target is None:
                rejected.append((str(launcher), f"names no {FUSION_EXE}"))
            elif not target.is_file():
                rejected.append((str(launcher), f"its {FUSION_EXE} is gone: {target}"))
            else:
                usable.append((target.stat().st_mtime, via_ini, str(launcher)))
    if not usable:
        return None, rejected
    return FusionApp(path=max(usable)[2]), rejected


def resolve_app(roots: Optional[list[Path]] = None) -> Optional[FusionApp]:
    """The installed Fusion launcher, or None if none starts an existing Fusion360.exe."""
    return _survey(roots)[0]


def not_installed_message(roots: Optional[list[Path]] = None) -> str:
    _, rejected = _survey(roots)
    if rejected:
        found = "; ".join(f"{path} ({why})" for path, why in rejected)
        return f"No complete Autodesk Fusion install was found. Found only: {found}."
    searched = roots if roots is not None else webdeploy_roots()
    where = " or ".join(str(r) for r in searched) or "%LOCALAPPDATA%"
    return f"Autodesk Fusion is not installed: there is no {LAUNCHER_EXE} under {where}."


def parse_processes(entries: list[tuple[int, int, str]]) -> list[int]:
    """Pids of Fusion360.exe among (pid, parent pid, exe name) entries."""
    return sorted(pid for pid, _, exe in entries if exe.lower() == FUSION_EXE.lower())


def _processes() -> list[tuple[int, int, str]]:
    a = _api()
    snap = a.k.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if _invalid(snap):
        raise a.last_error("CreateToolhelp32Snapshot")
    try:
        entry = a.PROCESSENTRY32W()
        entry.dwSize = a.ctypes.sizeof(entry)
        out = []
        ok = a.k.Process32FirstW(snap, a.ctypes.byref(entry))
        while ok:
            out.append((int(entry.th32ProcessID), int(entry.th32ParentProcessID), entry.szExeFile))
            ok = a.k.Process32NextW(snap, a.ctypes.byref(entry))
        return out
    finally:
        a.k.CloseHandle(snap)


def running_pids() -> list[int]:
    """Pids of running Fusion360.exe processes."""
    return parse_processes(_processes())


def parent_pid(pid: int) -> Optional[int]:
    return next((parent for p, parent, _ in _processes() if p == pid), None)


def filetime_to_epoch(ticks: int) -> float:
    return (ticks - _EPOCH_AS_FILETIME) / 1e7


def launch_date(pid: int) -> Optional[float]:
    a = _api()
    h = _open_process(pid, _PROCESS_QUERY_LIMITED_INFORMATION)
    if not h:
        return None
    try:
        created, exited, kernel, user = (a.w.FILETIME() for _ in range(4))
        if not a.k.GetProcessTimes(h, a.ctypes.byref(created), a.ctypes.byref(exited),
                                   a.ctypes.byref(kernel), a.ctypes.byref(user)):
            return None
        return filetime_to_epoch((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        a.k.CloseHandle(h)


def open_in_background(app: FusionApp, timeout: float) -> int:
    """Run the launcher without activating its window; return Fusion360.exe's pid.

    The launcher starts Fusion360.exe as a separate process and normally
    stays running beside it. This waits for whichever comes first: the
    launcher exiting, or Fusion writing into its support folder (it opens
    its log within a second of starting); after each, it looks for the
    Fusion360.exe process. A launcher that fails (a non-zero exit code)
    fails the launch at once; one that exits with 0 may have handed the
    start on (e.g. to an updated copy of itself), so the wait goes on until
    the deadline.
    """
    import subprocess

    from fuzzydroid_fusion.core import fusion_state as fs

    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = _SW_SHOWNOACTIVATE
    proc = subprocess.Popen(
        [app.path], cwd=str(Path(app.path).parent), startupinfo=si,
        creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    events: "queue.Queue[Event]" = queue.Queue()
    watcher = Watcher(events)
    watcher.watch_exit(proc.pid)
    if fs.FUSION_SUPPORT.is_dir():
        watcher.watch_tree(fs.FUSION_SUPPORT, "support")
    deadline = time.monotonic() + timeout
    while True:
        pids = running_pids()
        if pids:
            return pids[-1]
        code = proc.poll()
        if code not in (None, 0):
            raise OSError(f"{app.path} exited with code {code} and started no {FUSION_EXE}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            handed_on = " (it exited with code 0)" if code == 0 else ""
            raise TimeoutError(f"{app.path} started no {FUSION_EXE} within {timeout:.0f}s{handed_on}")
        try:
            events.get(timeout=remaining)
        except queue.Empty:
            pass


# ── Windows (user32) ────────────────────────────────────────────────────────


def _top_windows(pid: int) -> list[int]:
    """Visible top-level windows of the process, owned ones (dialogs, panels) included."""
    a = _api()
    found: list[int] = []

    def visit(hwnd, _):
        owner = a.w.DWORD()
        a.u.GetWindowThreadProcessId(hwnd, a.ctypes.byref(owner))
        if owner.value == pid and a.u.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    a.u.EnumWindows(a.WNDENUMPROC(visit), 0)
    return found


def _title(hwnd: int) -> str:
    a = _api()
    n = a.u.GetWindowTextLengthW(hwnd)
    buf = a.ctypes.create_unicode_buffer(n + 1)
    a.u.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def _class(hwnd: int) -> str:
    a = _api()
    buf = a.ctypes.create_unicode_buffer(256)
    a.u.GetClassNameW(hwnd, buf, 256)
    return buf.value


def _tool_window(hwnd: int) -> bool:
    return bool(_api().u.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW)


def _owned(hwnd: int) -> bool:
    return bool(_api().u.GetWindow(hwnd, _GW_OWNER))


def window_titles(pid: int) -> list[str]:
    """Titles of the process's visible windows. Untitled windows are skipped."""
    titles = []
    for hwnd in _top_windows(pid):
        t = _title(hwnd)
        if t and t not in titles:
            titles.append(t)
    return titles


def activate(pid: int) -> None:
    """Bring Fusion's main window (its unowned top-level window) forward."""
    a = _api()
    for hwnd in _top_windows(pid):
        if not _owned(hwnd):
            if a.u.IsIconic(hwnd):
                a.u.ShowWindow(hwnd, _SW_RESTORE)
            a.u.SetForegroundWindow(hwnd)
            return


@dataclass(frozen=True)
class FocusMark:
    """The foreground window when `launch` began, and the input clock then."""
    hwnd: Optional[int]
    input_tick: int


def _last_input_tick() -> int:
    a = _api()
    info = a.LASTINPUTINFO()
    info.cbSize = a.ctypes.sizeof(info)
    return int(info.dwTime) if a.u.GetLastInputInfo(a.ctypes.byref(info)) else 0


def focus_mark() -> FocusMark:
    return FocusMark(_api().u.GetForegroundWindow() or None, _last_input_tick())


def focus_restore(mark: FocusMark, pid: int) -> bool:
    """Give the foreground back to the window that had it when `launch` began.

    Fusion activates its own main window when it shows it, and Windows lets
    it whenever no one has typed or clicked for a while, whatever the
    launcher asked. Only that case is undone: Fusion holds the foreground,
    the earlier window still exists, and there was no keyboard or mouse input
    since (input means the user may have switched to Fusion themselves).
    True if the foreground went back.
    """
    a = _api()
    now = a.u.GetForegroundWindow()
    if not now or not mark.hwnd or now == mark.hwnd or not a.u.IsWindow(mark.hwnd):
        return False
    owner = a.w.DWORD()
    a.u.GetWindowThreadProcessId(now, a.ctypes.byref(owner))
    if owner.value != pid or _last_input_tick() != mark.input_tick:
        return False
    a.u.SetForegroundWindow(mark.hwnd)
    return a.u.GetForegroundWindow() == mark.hwnd


# ── Desktop session ─────────────────────────────────────────────────────────


def _session_of(pid: int) -> Optional[int]:
    a = _api()
    sid = a.w.DWORD()
    return int(sid.value) if a.k.ProcessIdToSessionId(pid, a.ctypes.byref(sid)) else None


def _window_station() -> str:
    a = _api()
    buf = a.ctypes.create_unicode_buffer(256)
    needed = a.w.DWORD()
    ok = a.u.GetUserObjectInformationW(a.u.GetProcessWindowStation(), _UOI_NAME, buf,
                                       a.ctypes.sizeof(buf), a.ctypes.byref(needed))
    return buf.value if ok else ""


def ui_access(pid: Optional[int] = None) -> bool:
    """Whether this process runs on the interactive desktop (window station
    WinSta0) of Fusion's session, where UI Automation reaches its windows."""
    if _window_station().lower() != "winsta0":
        return False
    return pid is None or _session_of(pid) == _session_of(_api().k.GetCurrentProcessId())


def ui_access_error(pid: Optional[int] = None) -> tuple[str, str, str]:
    """(code, reason, remedy) for a command that needs Fusion's desktop and lacks it."""
    mine = _session_of(_api().k.GetCurrentProcessId())
    where = f"window station {_window_station() or 'unknown'}, session {mine}"
    if pid is not None:
        where += f"; Fusion runs in session {_session_of(pid)}"
    return ("desktop_session_required",
            f"this CLI runs outside the signed-in user's desktop ({where}), where UI Automation "
            "cannot reach Fusion's windows",
            "Run the command again. If it fails the same way, ask the user to run it from a "
            "terminal on the desktop where Fusion runs.")


# ── UI Automation (dialogs) ─────────────────────────────────────────────────

_uia_local = threading.local()
# comtypes writes the generated UIAutomationCore module to disk the first
# time; two threads generating it at once could read a half-written file.
_uia_generate = threading.Lock()


def _uia():
    """This thread's UI Automation client and its generated interface module.

    Raises PlatformError `ui_automation_unavailable` if comtypes cannot
    generate or create them.
    """
    if getattr(_uia_local, "client", None) is None:
        import comtypes
        import comtypes.client

        try:
            if threading.current_thread() is not threading.main_thread():
                comtypes.CoInitialize()  # importing comtypes initialised COM on the main thread only
            with _uia_generate:
                mod = comtypes.client.GetModule("UIAutomationCore.dll")
            client = comtypes.client.CreateObject(mod.CUIAutomation8, interface=mod.IUIAutomation2)
            client.ConnectionTimeout = _UIA_TIMEOUT_MS
            client.TransactionTimeout = _UIA_TIMEOUT_MS
        except Exception as e:  # comtypes raises COMError, OSError or ImportError here
            raise PlatformError(
                "ui_automation_unavailable",
                f"UI Automation could not be started through comtypes: {type(e).__name__}: {e}",
                "Run the command again; if it fails the same way, re-run the setup workflow, "
                "which reinstalls comtypes.") from e
        _uia_local.client, _uia_local.mod = client, mod
    return _uia_local.client, _uia_local.mod


def dialog_from_elements(elements: list[tuple[int, str, str]]) -> Dialog:
    """A Dialog from a window's UI Automation subtree as (control type, automation id, name)."""
    d = Dialog(kind="")
    for control_type, aid, name in elements:
        if aid and not d.kind:
            d.kind = kind_of(aid)
        if control_type == _CT_TEXT:
            if name and name.strip():
                d.texts.append(name.strip())
        elif control_type == _CT_BUTTON and aid:
            d.buttons[aid] = name or ""
        elif control_type == _CT_RADIO_BUTTON and aid:
            d.options[aid] = name or ""
        elif control_type in _CELL_TYPES and name is not None:
            d.cells.append(name)
        elif control_type == _CT_HEADER_ITEM and name:
            d.headers.append(name)
    return d


def _subtree(client, element) -> list[tuple[int, str, str]]:
    request = client.CreateCacheRequest()
    for prop in (_UIA_CONTROL_TYPE, _UIA_AUTOMATION_ID, _UIA_NAME):
        request.AddProperty(prop)
    found = element.FindAllBuildCache(_TREE_SCOPE_SUBTREE, client.CreateTrueCondition(), request)
    out = []
    for i in range(found.Length):
        e = found.GetElement(i)
        out.append((int(e.CachedControlType), e.CachedAutomationId or "", e.CachedName or ""))
    return out


def _is_modal(element) -> bool:
    return element.GetCurrentPropertyValue(_UIA_WINDOW_IS_MODAL) is True


def is_dialog_window(owned: bool, tool_window: bool, win32_dialog: bool, modal: bool) -> bool:
    """Whether a top-level UI Automation window of Fusion is a dialog.

    Win32 dialogs (window class #32770, e.g. a task dialog) are; so is a
    window with an owner (Qt gives every dialog with a parent widget one)
    unless it is a tool window: floating panels (Browser, Autodesk
    Assistant) and the notification tray are owned tool windows that block
    nothing. A window without an owner is a dialog only if it is modal;
    Fusion's main window is not.
    """
    if win32_dialog:
        return True
    if owned:
        return not tool_window
    return modal


def needs_modal_check(owned: bool, win32_dialog: bool) -> bool:
    """Whether `is_dialog_window` needs the window's modality, a cross-process
    UI Automation call; the cheap user32 facts decide every other window."""
    return not owned and not win32_dialog


def dialogs(pid: int) -> list[Dialog]:
    """Fusion's dialog windows, with their texts and buttons (see `is_dialog_window`).

    A Win32 dialog's kind is "Win32:" and its title. Menus and tooltips, also
    top-level windows, are not UI Automation windows and are skipped. Each
    window is classified from user32 first, so panels cost no UI Automation
    call; a window that closes while it is read is skipped.
    """
    from comtypes import COMError

    client, _ = _uia()
    out = []
    for hwnd in _top_windows(pid):
        owned, win32_dialog = _owned(hwnd), _class(hwnd) == _WIN32_DIALOG_CLASS
        tool_window = _tool_window(hwnd)
        if not needs_modal_check(owned, win32_dialog) and \
                not is_dialog_window(owned, tool_window, win32_dialog, modal=False):
            continue
        try:
            element = client.ElementFromHandle(hwnd)
            if element.CurrentControlType != _CT_WINDOW:
                continue
            modal = _is_modal(element) if needs_modal_check(owned, win32_dialog) else False
            if not is_dialog_window(owned, tool_window, win32_dialog, modal):
                continue
            d = dialog_from_elements(_subtree(client, element))
        except COMError:
            continue
        if win32_dialog:
            d.kind = WIN32_DIALOG_KIND_PREFIX + _title(hwnd)
        out.append(d)
    return out


def _find(client, pid: int, condition):
    """The first element matching `condition` in any of the process's windows, or None.

    A window that fails to answer (it closed, or is busy) is skipped: only
    the element that is found decides what the caller does.
    """
    from comtypes import COMError

    for hwnd in _top_windows(pid):
        try:
            found = client.ElementFromHandle(hwnd).FindFirst(_TREE_SCOPE_SUBTREE, condition)
        except COMError:
            continue
        if found:
            return found
    return None


def press(pid: int, identifier: str) -> bool:
    """Invoke the element with this automation id. False if absent, not
    invokable, or the Invoke fails."""
    from comtypes import COMError

    client, mod = _uia()
    found = _find(client, pid, client.CreatePropertyCondition(_UIA_AUTOMATION_ID, identifier))
    if found is None:
        return False
    try:
        pattern = found.GetCurrentPattern(_UIA_INVOKE_PATTERN)
        if not pattern:
            return False
        pattern.QueryInterface(mod.IUIAutomationInvokePattern).Invoke()
        return True
    except COMError:
        return False


def is_selected(pid: int, identifier: str) -> bool:
    """Whether the radio button with this automation id is chosen.

    Qt reports a radio button's checked state through the Selection Item
    pattern (IsSelected); the Toggle pattern is read if that is absent.
    False if the element is absent or reports neither.
    """
    from comtypes import COMError

    client, mod = _uia()
    found = _find(client, pid, client.CreatePropertyCondition(_UIA_AUTOMATION_ID, identifier))
    if found is None:
        return False
    try:
        pattern = found.GetCurrentPattern(_UIA_SELECTION_ITEM_PATTERN)
        if pattern:
            return bool(pattern.QueryInterface(mod.IUIAutomationSelectionItemPattern).CurrentIsSelected)
        pattern = found.GetCurrentPattern(_UIA_TOGGLE_PATTERN)
        if pattern:
            return pattern.QueryInterface(mod.IUIAutomationTogglePattern).CurrentToggleState == _TOGGLE_ON
        return False
    except COMError:
        return False


def select_row(pid: int, identifier: str, text: str) -> bool:
    """Select the table row showing `text` inside the element with this automation id.

    Qt exposes each table cell as a UI Automation item with the Selection
    Item pattern; selecting a cell of a row-selecting table selects its row.
    True only once UI Automation reports the cell selected.
    """
    from comtypes import COMError

    client, mod = _uia()
    table = _find(client, pid, client.CreatePropertyCondition(_UIA_AUTOMATION_ID, identifier))
    if table is None:
        return False
    try:
        found = table.FindFirst(_TREE_SCOPE_DESCENDANTS, client.CreatePropertyCondition(_UIA_NAME, text))
        pattern = found.GetCurrentPattern(_UIA_SELECTION_ITEM_PATTERN) if found else None
        if not pattern:
            return False
        item = pattern.QueryInterface(mod.IUIAutomationSelectionItemPattern)
        item.Select()
        return bool(item.CurrentIsSelected)
    except COMError:
        return False


def computer_names() -> set[str]:
    """This computer's names: its host name (in full and without its domain)
    and its NetBIOS name, which Fusion lists.

    A NetBIOS name cut from a longer host name may be another computer's too,
    so it counts only when the host name fits in it whole.
    """
    import socket

    host = socket.gethostname()
    netbios = os.environ.get("COMPUTERNAME", "")
    label = host.split(".")[0]
    truncated = len(label) > NETBIOS_NAME_MAX and label[:NETBIOS_NAME_MAX].casefold() == netbios.casefold()
    return computer_names_from(display=[] if truncated else [netbios], hosts=[host])


# ── Event sources ───────────────────────────────────────────────────────────


class Watcher:
    """Turns process exit and file-system changes into Events on a queue.

    Each watch is one daemon thread blocked in a Windows wait: on the
    process handle, or in ReadDirectoryChangesW on a folder. Folders are
    opened with full sharing, so a watch never blocks a rename or delete.

    A watched process's handle is held until it exits and is the one `stop`
    terminates, so a force-stop can never reach a later process that reuses
    the pid.
    """

    def __init__(self, events: "queue.Queue[Event]"):
        self._q = events
        self._lock = threading.Lock()
        self._procs: dict[int, tuple[object, bool]] = {}  # pid -> (handle, may terminate)

    def watch_exit(self, pid: int) -> bool:
        """False if the process is already gone."""
        a = _api()
        h = _open_process(pid, _SYNCHRONIZE | _PROCESS_TERMINATE)
        may_terminate = bool(h)
        if not h:  # e.g. an elevated Fusion: it can still be watched, not stopped
            h = _open_process(pid, _SYNCHRONIZE)
        if not h:
            return False
        if a.k.WaitForSingleObject(h, 0) == _WAIT_OBJECT_0:
            a.k.CloseHandle(h)
            return False
        entry = (h, may_terminate)
        with self._lock:
            self._procs[pid] = entry

        def wait():
            a.k.WaitForSingleObject(h, _INFINITE)
            with self._lock:
                if self._procs.get(pid) is entry:
                    del self._procs[pid]
                a.k.CloseHandle(h)
            self._q.put(Event("proc_exit", tag=str(pid)))

        threading.Thread(target=wait, name="fzd-proc-exit", daemon=True).start()
        return True

    def stop(self, pid: int, step: str) -> None:
        """TerminateProcess on the handle `watch_exit` holds: the process ends at
        once, with exit code 1.

        ProcessLookupError if it has exited (or was never watched),
        PermissionError if this process may not terminate it, OSError if
        TerminateProcess fails.
        """
        assert step == "TerminateProcess", step
        a = _api()
        with self._lock:  # the exit thread closes the handle under this lock
            entry = self._procs.get(pid)
            if entry is None:
                raise ProcessLookupError(f"process {pid} is not running (or not watched)")
            h, may_terminate = entry
            if not may_terminate:
                raise PermissionError(_ERROR_ACCESS_DENIED, f"this process may not terminate process {pid}")
            if not a.k.TerminateProcess(h, 1):
                raise a.last_error(f"TerminateProcess({pid})")

    def watch_path(self, path: Path, tag: str) -> None:
        """An Event for each change of a folder's entries, or of one file.

        A missing path raises FileNotFoundError, as on macOS.
        """
        path = Path(path)
        if path.is_dir():
            self._watch_folder(path, tag, name=None, recursive=False)
        elif path.is_file():
            self._watch_folder(path.parent, tag, name=path.name, recursive=False)
            self._watch_growth(path, tag)
        else:
            raise FileNotFoundError(str(path))

    def watch_tree(self, path: Path, tag: str) -> None:
        """An Event for each change anywhere under a folder."""
        self._watch_folder(Path(path), tag, name=None, recursive=True)

    def _watch_folder(self, folder: Path, tag: str, name: Optional[str], recursive: bool) -> None:
        a = _api()
        h = a.k.CreateFileW(str(folder), _FILE_LIST_DIRECTORY, _FILE_SHARE_ALL, None, _OPEN_EXISTING,
                            _FILE_FLAG_BACKUP_SEMANTICS, None)
        if _invalid(h):
            raise open_error(a.ctypes.get_last_error(), folder)
        wanted = name.lower() if name else None

        def run():
            buf = a.ctypes.create_string_buffer(64 * 1024)
            got = a.w.DWORD()
            while a.k.ReadDirectoryChangesW(h, buf, len(buf), recursive, _NOTIFY_FILTER,
                                            a.ctypes.byref(got), None, None):
                if wanted is None or got.value == 0 or wanted in changed_names(buf.raw[:got.value]):
                    self._q.put(Event("path", tag=tag))  # got == 0: too many changes to list

        threading.Thread(target=run, name=f"fzd-watch-{tag}", daemon=True).start()

    def _watch_growth(self, path: Path, tag: str) -> None:
        def run():
            last = _size(path)
            while True:
                time.sleep(FILE_GROWTH_CHECK)
                size = _size(path)
                if size != last:
                    last = size
                    self._q.put(Event("path", tag=tag))
                if size is None:
                    return  # deleted; the folder watch reported it

        threading.Thread(target=run, name=f"fzd-grow-{tag}", daemon=True).start()


def open_error(code: int, path: Path) -> OSError:
    """The OSError for a folder CreateFileW could not open, by its Windows error code."""
    if code in (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND):
        return FileNotFoundError(code, "it does not exist", str(path))
    if code == _ERROR_ACCESS_DENIED:
        return PermissionError(code, "access is denied", str(path))
    # Built from the message alone: OSError(code, ...) would map a Windows code
    # that equals an errno (32 is EPIPE) to an unrelated subclass.
    if code == _ERROR_SHARING_VIOLATION:
        return OSError(f"{path}: another process holds it open without sharing (Windows error {code})")
    return OSError(f"{path}: CreateFileW failed with Windows error {code}")


def _size(path: Path) -> Optional[int]:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return None


def changed_names(raw: bytes) -> set[str]:
    """Lower-cased file names in a buffer of FILE_NOTIFY_INFORMATION records."""
    names, offset = set(), 0
    while offset + 12 <= len(raw):
        nxt = int.from_bytes(raw[offset:offset + 4], "little")
        length = int.from_bytes(raw[offset + 8:offset + 12], "little")
        name = raw[offset + 12:offset + 12 + length].decode("utf-16-le", errors="replace")
        names.add(name.rsplit("\\", 1)[-1].lower())
        if not nxt:
            break
        offset += nxt
    return names


def watch_new_windows(pid: int, events: "queue.Queue[Event]") -> bool:
    """Post an Event whenever the process shows a top-level window. False if
    the hook cannot be set (no desktop to hook); PlatformError if setting it
    raised."""
    ready: "queue.Queue[object]" = queue.Queue()

    def run():
        try:
            a = _api()

            def on_show(hook, event, hwnd, id_object, id_child, thread, ms):
                if id_object == _OBJID_WINDOW and id_child == 0 and hwnd \
                        and a.u.GetAncestor(hwnd, _GA_ROOT) == hwnd:
                    events.put(Event("window", tag="EVENT_OBJECT_SHOW"))

            callback = a.WINEVENTPROC(on_show)  # referenced for the life of the hook
            hook = a.u.SetWinEventHook(_EVENT_OBJECT_SHOW, _EVENT_OBJECT_SHOW, None, callback, pid, 0,
                                       _WINEVENT_OUTOFCONTEXT)
        except BaseException as e:
            ready.put(e)  # the caller waits for an answer, and raises this one
            return
        ready.put(bool(hook))
        if not hook:
            return
        msg = a.w.MSG()
        while a.u.GetMessageW(a.ctypes.byref(msg), None, 0, 0) > 0:
            pass  # out-of-context hooks are delivered while this thread pumps messages

    threading.Thread(target=run, name="fzd-win-events", daemon=True).start()
    answer = ready.get()
    if isinstance(answer, BaseException):
        raise PlatformError("window_events_unavailable",
                            f"Fusion's window events could not be watched: {type(answer).__name__}: {answer}",
                            "Run the command again; if it fails the same way, tell the user.") from answer
    return bool(answer)
