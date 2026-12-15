"""The Windows platform module: its pure parts and its error paths on any OS,
its system calls on Windows.

The flow tests (test_lifecycle_flows) run `launch` and `quit` against this
module with its functions replaced. These test those functions themselves:
against fakes of kernel32 and user32 (the `_api()` object the module calls
through ctypes) and of UI Automation (the comtypes client), and, on Windows,
against the real system.
"""
import ctypes
import os
import queue
import subprocess
import sys
import threading
import time
import types
from ctypes import wintypes

import pytest

from fuzzydroid_fusion.core import windows
from fuzzydroid_fusion.core.desktop import PlatformError, kind_of


def _install(root, version, launcher_folder="0123456789abcdef0123456789abcdef", ini=True, mtime=None):
    """A webdeploy install: Fusion360.exe in its version folder, and a stream
    launcher whose FusionLauncher.exe.ini names it, as Fusion's installer writes it."""
    exe = root / version / "Fusion360.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"")
    if mtime is not None:
        os.utime(exe, (mtime, mtime))
    launcher = root / launcher_folder / "FusionLauncher.exe"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_bytes(b"")
    if ini:
        launcher.with_name("FusionLauncher.exe.ini").write_text(
            f'[Launcher]\nstream = production\nauid = AutodeskInc.Fusion360\ncmd = ""{exe}""\nglobal = False\n')
    return launcher, exe


class TestResolveApp:
    def test_finds_the_launcher_in_its_stream_folder(self, tmp_path):
        root = tmp_path / "Autodesk" / "webdeploy" / "production"
        launcher, _ = _install(root, "0123456789abcdef0123456789abcdef01234567")
        assert windows.resolve_app([root]) == windows.FusionApp(str(launcher))

    def test_no_launcher_is_not_installed(self, tmp_path):
        assert windows.resolve_app([tmp_path / "missing", tmp_path]) is None
        assert windows.not_installed_message([tmp_path]).startswith("Autodesk Fusion is not installed")

    def test_a_launcher_whose_fusion_is_gone_is_skipped(self, tmp_path):
        """An update can leave an earlier stream folder whose launcher names a removed Fusion360.exe."""
        root = tmp_path / "production"
        stale, gone = _install(root, "1111", launcher_folder="0000")
        gone.unlink()
        good, _ = _install(root, "2222", launcher_folder="ffff")
        assert windows.resolve_app([root]) == windows.FusionApp(str(good))

    def test_only_stale_launchers_name_what_was_found(self, tmp_path):
        root = tmp_path / "production"
        stale, gone = _install(root, "1111", launcher_folder="0000")
        gone.unlink()
        assert windows.resolve_app([root]) is None
        msg = windows.not_installed_message([root])
        assert "No complete Autodesk Fusion install" in msg and str(stale) in msg and str(gone) in msg

    def test_the_newest_fusion_wins(self, tmp_path):
        root = tmp_path / "production"
        _install(root, "1111", launcher_folder="0000", mtime=1e9)
        newer, _ = _install(root, "2222", launcher_folder="ffff", mtime=2e9)
        assert windows.resolve_app([root]) == windows.FusionApp(str(newer))

    def test_the_stream_launcher_wins_over_the_copy_beside_fusion(self, tmp_path):
        """Fusion's version folder holds a launcher too; the Start Menu runs the stream one."""
        root = tmp_path / "production"
        stream, exe = _install(root, "dad4", launcher_folder="6a0c")
        (exe.parent / "FusionLauncher.exe").write_bytes(b"")
        assert windows.resolve_app([root]) == windows.FusionApp(str(stream))

    def test_a_launcher_without_an_ini_starts_the_fusion_beside_it(self, tmp_path):
        root = tmp_path / "production"
        _, exe = _install(root, "dad4", launcher_folder="dad4", ini=False)
        assert windows.resolve_app([root]) == windows.FusionApp(str(exe.parent / "FusionLauncher.exe"))

    def test_a_utf16_ini_is_read(self, tmp_path):
        root = tmp_path / "production"
        launcher, exe = _install(root, "dad4", launcher_folder="6a0c")
        ini = launcher.with_name("FusionLauncher.exe.ini")
        ini.write_bytes(ini.read_text().encode("utf-16"))
        assert windows.launcher_target(launcher) == (exe, True)

    def test_roots_cover_per_user_and_all_users_installs(self, monkeypatch):
        monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\u\AppData\Local")
        monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
        roots = [str(r).replace("/", "\\") for r in windows.webdeploy_roots()]
        assert roots == [r"C:\Users\u\AppData\Local\Autodesk\webdeploy\production",
                         r"C:\Program Files\Autodesk\webdeploy\production"]

    @pytest.mark.parametrize("value", ["AppData\\Local", ".", "\\\\server\\share"],
                             ids=["relative", "the current folder", "another computer"])
    def test_a_root_that_is_not_a_folder_on_a_drive_is_ignored(self, monkeypatch, value):
        """The launcher found is run by its path, read against the current
        folder were it relative."""
        monkeypatch.setenv("LOCALAPPDATA", value)
        monkeypatch.setenv("ProgramFiles", r"C:\Program Files")
        assert [str(r).replace("/", "\\") for r in windows.webdeploy_roots()] == [
            r"C:\Program Files\Autodesk\webdeploy\production"]


class TestProcesses:
    def test_only_fusion360_exe(self):
        entries = [(4, 0, "System"), (9000, 8000, "FusionLauncher.exe"), (9100, 9000, "Fusion360.exe"),
                   (9200, 9100, "CefSharp.BrowserSubprocess.exe"), (77, 1, "fusion360.EXE")]
        assert windows.parse_processes(entries) == [77, 9100]

    def test_filetime(self):
        assert windows.filetime_to_epoch(116444736000000000) == 0.0
        assert windows.filetime_to_epoch(116444736000000000 + 15 * 10**7) == 15.0


def notify_record(name: str, action: int = 3, last: bool = True) -> bytes:
    raw = name.encode("utf-16-le")
    size = 12 + len(raw)
    size += -size % 4
    nxt = 0 if last else size
    return (nxt.to_bytes(4, "little") + action.to_bytes(4, "little") + len(raw).to_bytes(4, "little")
            + raw).ljust(size, b"\0")


class TestChangeNotifications:
    def test_names_of_every_record(self):
        buf = notify_record("AppLogFile20260101T120000.log", last=False) + notify_record("newlog")
        assert windows.changed_names(buf) == {"applogfile20260101t120000.log", "newlog"}

    def test_names_in_subfolders_keep_their_file_name(self):
        assert windows.changed_names(notify_record(r"USER\logs\AppLogFile1.log")) == {"applogfile1.log"}

    def test_an_empty_buffer_names_nothing(self):
        assert windows.changed_names(b"") == set()


class TestDialogFromElements:
    def test_recovered_documents(self):
        d = windows.dialog_from_elements([
            (windows._CT_WINDOW, "QTApplication.QTFileRecovery", "Recovered Documents"),
            (windows._CT_TEXT, "", "  Recovered Documents  "),
            (windows._CT_DATA_ITEM, "", "plate v1"),
            (windows._CT_DATA_ITEM, "", "Hub"),
            (windows._CT_DATA_ITEM, "", "20260101T120000"),
            (windows._CT_BUTTON, "QTApplication.QTFileRecovery.Content.Footer.CloseButton2", "Close"),
            (windows._CT_BUTTON, "", "unnamed"),
            (windows._CT_TEXT, "", "   "),
        ])
        assert d.kind == "QTFileRecovery"
        assert d.texts == ["Recovered Documents"]
        assert d.buttons == {"QTApplication.QTFileRecovery.Content.Footer.CloseButton2": "Close"}
        assert d.cells == ["plate v1", "Hub", "20260101T120000"]
        assert d.to_dict()["buttons"] == ["Close"]

    def test_active_sessions_exceeded(self):
        # The element list UI Automation gives for Fusion 2707.1.23's dialog.
        base = "QTApplication.QTSessionBlockedStartup"
        body, table = f"{base}.SessionDialogBody", f"{base}.SessionDialogBody.SystemTable"
        d = windows.dialog_from_elements([
            (windows._CT_WINDOW, base, "Fusion360"),
            (windows._CT_TEXT, f"{base}.SessionDialogHeader.TitleLabel", "Active Sessions Exceeded"),
            (windows._CT_RADIO_BUTTON, f"{body}.RadioButton0",
             "Suspend Fusion on the computer selected below and continue on this computer."),
            (windows._CT_RADIO_BUTTON, f"{body}.RadioButton3", "Exit Fusion now and cancel this session."),
            (50036, table, ""), (50033, table, ""),
            (windows._CT_HEADER_ITEM, table, "System Name"),
            (windows._CT_HEADER_ITEM, table, "Open since"),
            (windows._CT_HEADER_ITEM, table, "Last activity"),
            (windows._CT_DATA_ITEM, table, "DESKTOP-THIS"),
            (windows._CT_DATA_ITEM, table, "1/1/2026 1:07 PM"),
            (windows._CT_DATA_ITEM, table, "1/1/2026 5:49 PM"),
            (windows._CT_BUTTON, f"{base}.SessionDialogFooter.PrimaryButton", "Continue"),
        ])
        assert d.kind == "QTSessionBlockedStartup"
        assert d.options[f"{body}.RadioButton0"].startswith("Suspend Fusion on the computer selected below")
        assert d.rows(3) == [["DESKTOP-THIS", "1/1/2026 1:07 PM", "1/1/2026 5:49 PM"]]
        assert d.to_dict()["options"][1] == "Exit Fusion now and cancel this session."

    def test_kinds_match_macos_identifiers(self):
        assert kind_of("QTApplication.uploadShutdownDialog.standardActions.pauseJobsButton") == \
            "uploadShutdownDialog"
        assert kind_of("QTApplication.QTToolFrame:Browser.QTMaskedFrame") == "QTToolFrame:Browser"


class TestWhichWindowsAreDialogs:
    # (owned, tool window, Win32 dialog, modal), as Fusion 2707.1.23's windows read.
    @pytest.mark.parametrize("name,flags,dialog", [
        ("Recovered Documents", (True, False, False, True), True),
        ("Active Sessions Exceeded", (True, False, False, True), True),
        ("Fusion is already open", (False, False, True, False), True),
        ("main window", (False, False, False, False), False),
        ("Autodesk Assistant panel", (True, True, False, False), False),
        ("notification tray", (True, True, False, False), False),
    ])
    def test_fusion_windows(self, name, flags, dialog):
        assert windows.is_dialog_window(*flags) is dialog, name

    @pytest.mark.parametrize("owned,win32,needed", [
        (False, False, True), (True, False, False), (False, True, False), (True, True, False)])
    def test_only_an_unowned_ordinary_window_needs_its_modality(self, owned, win32, needed):
        assert windows.needs_modal_check(owned, win32) is needed


def test_platform_constants():
    assert windows.STOP_STEPS == ("TerminateProcess",)
    assert windows.LAUNCH_NEEDS_DESKTOP is True
    assert windows.HOME_TAB_IS_READY is True


# ── Fakes at the ctypes boundary ────────────────────────────────────────────


class FakeKernel32:
    def __init__(self, api):
        self.api = api
        self.opened = []         # (pid, access) per OpenProcess
        self.closed = []
        self.terminated = []
        self.exited = {}         # handle -> threading.Event, set when the process ends
        self.deny_terminate = False
        self.next_handle = 100
        self.sessions = {}       # pid -> session id
        self.my_pid = 1

    def OpenProcess(self, access, inherit, pid):
        self.opened.append((pid, access))
        if self.deny_terminate and access & windows._PROCESS_TERMINATE:
            self.api.error = 5
            return 0
        self.next_handle += 1
        self.exited[self.next_handle] = threading.Event()
        return self.next_handle

    def WaitForSingleObject(self, h, ms):
        if ms == 0:
            return windows._WAIT_OBJECT_0 if self.exited[h].is_set() else 0x102  # WAIT_TIMEOUT
        self.exited[h].wait()
        return windows._WAIT_OBJECT_0

    def TerminateProcess(self, h, code):
        assert h not in self.closed, "TerminateProcess on a closed handle"
        self.terminated.append(h)
        self.exited[h].set()
        return True

    def CloseHandle(self, h):
        self.closed.append(h)
        return True

    def CreateFileW(self, path, *args):
        return ctypes.c_void_p(windows._INVALID_HANDLE).value

    def ProcessIdToSessionId(self, pid, ref):
        if pid not in self.sessions:
            return False
        ref._obj.value = self.sessions[pid]
        return True

    def GetCurrentProcessId(self):
        return self.my_pid


class FakeUser32:
    """Top-level windows as (pid, owned, exstyle, class, title), by hwnd."""

    def __init__(self, api):
        self.api = api
        self.windows = {}
        self.station = "WinSta0"
        self.hook_error = None

    def EnumWindows(self, callback, lparam):
        for hwnd in self.windows:
            callback(hwnd, lparam)
        return True

    def GetWindowThreadProcessId(self, hwnd, ref):
        ref._obj.value = self.windows[hwnd][0]
        return 1

    def IsWindowVisible(self, hwnd):
        return True

    def GetWindow(self, hwnd, cmd):
        assert cmd == windows._GW_OWNER
        return 1 if self.windows[hwnd][1] else 0

    def GetWindowLongW(self, hwnd, index):
        assert index == windows._GWL_EXSTYLE
        return self.windows[hwnd][2]

    def GetClassNameW(self, hwnd, buf, size):
        buf.value = self.windows[hwnd][3]
        return len(buf.value)

    def GetWindowTextLengthW(self, hwnd):
        return len(self.windows[hwnd][4])

    def GetWindowTextW(self, hwnd, buf, size):
        buf.value = self.windows[hwnd][4]
        return len(buf.value)

    def GetProcessWindowStation(self):
        return 7

    def GetUserObjectInformationW(self, handle, index, buf, size, needed):
        buf.value = self.station
        return True

    def SetWinEventHook(self, *args):
        if self.hook_error:
            raise self.hook_error
        return 0


class FakeWin32:
    def __init__(self):
        self.error = 0
        self.ctypes = types.SimpleNamespace(
            byref=ctypes.byref, sizeof=ctypes.sizeof, c_void_p=ctypes.c_void_p,
            create_unicode_buffer=ctypes.create_unicode_buffer,
            create_string_buffer=ctypes.create_string_buffer, get_last_error=lambda: self.error)
        self.w = wintypes
        self.k = FakeKernel32(self)
        self.u = FakeUser32(self)
        self.WNDENUMPROC = self.WINEVENTPROC = lambda fn: fn

    def last_error(self, what):
        return OSError(self.error, f"{what} failed")


@pytest.fixture
def win32(monkeypatch):
    api = FakeWin32()
    monkeypatch.setattr(windows, "_api", lambda: api)
    return api


PID = 4242
OWNED_TOOL = 0x80  # WS_EX_TOOLWINDOW


class TestHeldProcessHandle:
    def test_stop_terminates_the_handle_the_exit_watch_holds(self, win32):
        q = queue.Queue()
        w = windows.Watcher(q)
        assert w.watch_exit(PID)
        (pid, access), = win32.k.opened
        assert pid == PID and access == windows._SYNCHRONIZE | windows._PROCESS_TERMINATE
        handle = win32.k.next_handle
        w.stop(PID, "TerminateProcess")
        assert win32.k.terminated == [handle] and len(win32.k.opened) == 1  # no second OpenProcess
        assert q.get(timeout=5) == windows.Event("proc_exit", tag=str(PID))
        assert win32.k.closed == [handle]

    def test_after_the_exit_the_pid_is_never_terminated(self, win32):
        q = queue.Queue()
        w = windows.Watcher(q)
        w.watch_exit(PID)
        win32.k.exited[win32.k.next_handle].set()  # the process ends by itself
        q.get(timeout=5)
        with pytest.raises(ProcessLookupError):
            w.stop(PID, "TerminateProcess")  # its pid may already be another process's
        assert win32.k.terminated == []

    def test_a_process_this_user_may_not_terminate_is_watched_and_refused(self, win32):
        win32.k.deny_terminate = True
        w = windows.Watcher(queue.Queue())
        assert w.watch_exit(PID)
        assert [a for _, a in win32.k.opened] == [windows._SYNCHRONIZE | windows._PROCESS_TERMINATE,
                                                   windows._SYNCHRONIZE]
        with pytest.raises(PermissionError):
            w.stop(PID, "TerminateProcess")
        assert win32.k.terminated == []

    def test_an_unwatched_pid_is_never_terminated(self, win32):
        with pytest.raises(ProcessLookupError):
            windows.Watcher(queue.Queue()).stop(PID, "TerminateProcess")


class TestFolderWatchErrors:
    @pytest.mark.parametrize("code,error,words", [
        (2, FileNotFoundError, "does not exist"), (3, FileNotFoundError, "does not exist"),
        (5, PermissionError, "access is denied"), (32, OSError, "holds it open without sharing"),
        (1450, OSError, "Windows error 1450")])
    def test_each_failure_keeps_its_cause(self, win32, tmp_path, code, error, words):
        win32.error = code
        with pytest.raises(error) as exc:
            windows.Watcher(queue.Queue()).watch_tree(tmp_path, "support")
        assert type(exc.value) is error and words in str(exc.value)


class TestWindowHook:
    def test_a_hook_that_raises_is_typed_instead_of_hanging(self, win32):
        win32.u.hook_error = OSError("no desktop to hook")
        result = []

        def call():
            try:
                windows.watch_new_windows(PID, queue.Queue())
            except PlatformError as e:
                result.append(e)
        caller = threading.Thread(target=call, daemon=True)
        caller.start()
        caller.join(timeout=5)
        assert result and result[0].code == "window_events_unavailable" and "no desktop" in result[0].message

    def test_a_hook_that_fails_answers_false(self, win32):
        assert windows.watch_new_windows(PID, queue.Queue()) is False


class TestUiAccess:
    def test_the_interactive_desktop_of_fusions_session(self, win32):
        win32.k.sessions = {win32.k.my_pid: 1, PID: 1}
        assert windows.ui_access(PID) and windows.ui_access(None)

    def test_a_service_window_station(self, win32):
        win32.u.station = "Service-0x0-3e7$"
        win32.k.sessions = {win32.k.my_pid: 1, PID: 1}
        assert not windows.ui_access(PID) and not windows.ui_access(None)

    def test_another_session(self, win32):
        win32.k.sessions = {win32.k.my_pid: 0, PID: 1}  # an ssh session runs in session 0
        assert not windows.ui_access(PID)
        code, reason, _ = windows.ui_access_error(PID)
        assert code == "desktop_session_required" and "session 0" in reason and "session 1" in reason


# ── Fakes at the COM boundary (UI Automation through comtypes) ──────────────


class COMError(Exception):
    """comtypes.COMError, as the fake comtypes module raises it."""


class FakePattern:
    def __init__(self, selected=None, toggle=None, fails=False):
        self.selected, self.toggle, self.fails = selected, toggle, fails
        self.invoked = 0

    def QueryInterface(self, interface):
        return self

    def Invoke(self):
        if self.fails:
            raise COMError("element not enabled")
        self.invoked += 1

    def Select(self):
        self.selected = True

    @property
    def CurrentIsSelected(self):
        return self.selected

    @property
    def CurrentToggleState(self):
        return self.toggle


class FakeElement:
    def __init__(self, aid="", name="", control=windows._CT_WINDOW, patterns=None, children=(), modal=False):
        self.aid, self.name, self.control = aid, name, control
        self.patterns = patterns or {}
        self.children = list(children)
        self.modal = modal
        self.modal_reads = 0

    @property
    def CurrentControlType(self):
        return self.control

    def all(self):
        yield self
        for c in self.children:
            yield from c.all()

    def FindFirst(self, scope, condition):
        prop, value = condition
        for e in self.all():
            if (prop == windows._UIA_AUTOMATION_ID and e.aid == value) or \
                    (prop == windows._UIA_NAME and e.name == value):
                return e
        return None

    def GetCurrentPattern(self, pattern):
        return self.patterns.get(pattern)

    def GetCurrentPropertyValue(self, prop):
        assert prop == windows._UIA_WINDOW_IS_MODAL
        self.modal_reads += 1
        return self.modal

    def FindAllBuildCache(self, scope, condition, request):
        found = list(self.all())
        return types.SimpleNamespace(Length=len(found), GetElement=lambda i: types.SimpleNamespace(
            CachedControlType=found[i].control, CachedAutomationId=found[i].aid, CachedName=found[i].name))


class FakeUIA:
    def __init__(self):
        self.by_hwnd = {}  # hwnd -> FakeElement, or the COMError reading it raises
        self.read = []

    def ElementFromHandle(self, hwnd):
        self.read.append(hwnd)
        e = self.by_hwnd[hwnd]
        if isinstance(e, Exception):
            raise e
        return e

    def CreatePropertyCondition(self, prop, value):
        return (prop, value)

    def CreateCacheRequest(self):
        return types.SimpleNamespace(AddProperty=lambda prop: None)

    def CreateTrueCondition(self):
        return None


@pytest.fixture
def uia(monkeypatch, win32):
    """A fake UI Automation client, and a fake comtypes whose COMError it raises."""
    client = FakeUIA()
    fake_comtypes = types.ModuleType("comtypes")
    fake_comtypes.COMError = COMError
    monkeypatch.setitem(sys.modules, "comtypes", fake_comtypes)
    mod = types.SimpleNamespace(IUIAutomationInvokePattern="invoke", IUIAutomationSelectionItemPattern="item",
                                IUIAutomationTogglePattern="toggle")
    monkeypatch.setattr(windows, "_uia", lambda: (client, mod))
    return client


def window(api, client, hwnd, element, owned=False, exstyle=0, cls="Qt5QWindowIcon", title="w"):
    api.u.windows[hwnd] = (PID, owned, exstyle, cls, title)
    client.by_hwnd[hwnd] = element


BUTTON = "QTApplication.QTFileRecovery.Content.Footer.CloseButton2"


class TestPress:
    def test_a_window_that_fails_to_answer_does_not_hide_the_button(self, win32, uia):
        invoke = FakePattern()
        window(win32, uia, 1, COMError("window closed"))
        window(win32, uia, 2, FakeElement(children=[FakeElement(BUTTON, patterns={windows._UIA_INVOKE_PATTERN: invoke})]))
        assert windows.press(PID, BUTTON) is True and invoke.invoked == 1

    def test_a_failing_invoke_of_the_button_is_false(self, win32, uia):
        window(win32, uia, 1, FakeElement(children=[
            FakeElement(BUTTON, patterns={windows._UIA_INVOKE_PATTERN: FakePattern(fails=True)})]))
        assert windows.press(PID, BUTTON) is False

    def test_a_button_without_invoke_or_none_at_all_is_false(self, win32, uia):
        window(win32, uia, 1, FakeElement(children=[FakeElement(BUTTON)]))
        assert windows.press(PID, BUTTON) is False
        assert windows.press(PID, "QTApplication.missing") is False


TABLE = "QTApplication.QTSessionBlockedStartup.SessionDialogBody.SystemTable"
OPTION = "QTApplication.QTSessionBlockedStartup.SessionDialogBody.RadioButton0"


class TestSelectRowAndOption:
    def test_a_window_that_fails_to_answer_does_not_hide_the_table(self, win32, uia):
        cell = FakePattern(selected=False)
        window(win32, uia, 1, COMError("window busy"))
        window(win32, uia, 2, FakeElement(children=[FakeElement(TABLE, children=[
            FakeElement(name="DESKTOP-THIS", patterns={windows._UIA_SELECTION_ITEM_PATTERN: cell})])]))
        assert windows.select_row(PID, TABLE, "DESKTOP-THIS") is True and cell.selected is True

    def test_a_row_that_is_not_shown_is_false(self, win32, uia):
        window(win32, uia, 1, FakeElement(children=[FakeElement(TABLE, children=[FakeElement(name="LAB-PC")])]))
        assert windows.select_row(PID, TABLE, "DESKTOP-THIS") is False

    @pytest.mark.parametrize("patterns,chosen", [
        ({windows._UIA_SELECTION_ITEM_PATTERN: FakePattern(selected=True)}, True),
        ({windows._UIA_SELECTION_ITEM_PATTERN: FakePattern(selected=False)}, False),
        ({windows._UIA_TOGGLE_PATTERN: FakePattern(toggle=1)}, True),
        ({windows._UIA_TOGGLE_PATTERN: FakePattern(toggle=0)}, False),
        ({}, False),
    ])
    def test_a_radio_button_reads_back_its_state(self, win32, uia, patterns, chosen):
        window(win32, uia, 1, COMError("window closed"))
        window(win32, uia, 2, FakeElement(children=[FakeElement(OPTION, patterns=patterns)]))
        assert windows.is_selected(PID, OPTION) is chosen

    def test_a_missing_radio_button_is_not_chosen(self, win32, uia):
        window(win32, uia, 1, FakeElement())
        assert windows.is_selected(PID, OPTION) is False


class TestDialogs:
    def test_panels_cost_no_ui_automation_call_and_modality_is_read_only_when_needed(self, win32, uia):
        main = FakeElement("QTApplication.MainWindow", modal=False)
        dialog = FakeElement("QTApplication.QTFileRecovery", modal=True, children=[
            FakeElement(BUTTON, control=windows._CT_BUTTON, name="Close")])
        window(win32, uia, 1, main)
        window(win32, uia, 2, FakeElement("QTApplication.QTToolFrame:Browser"), owned=True, exstyle=OWNED_TOOL)
        window(win32, uia, 3, dialog, owned=True)
        window(win32, uia, 4, FakeElement(children=[FakeElement("2", control=windows._CT_BUTTON, name="Cancel")]),
               cls="#32770", title="Fusion is already open")
        found = windows.dialogs(PID)
        assert [d.kind for d in found] == ["QTFileRecovery", "Win32:Fusion is already open"]
        assert 2 not in uia.read  # the panel was never read through UI Automation
        assert (main.modal_reads, dialog.modal_reads) == (1, 0)

    def test_a_window_that_fails_while_read_is_skipped(self, win32, uia):
        window(win32, uia, 1, COMError("window closed"), owned=True)
        window(win32, uia, 2, FakeElement("QTApplication.QTFileRecovery"), owned=True)
        assert [d.kind for d in windows.dialogs(PID)] == ["QTFileRecovery"]

    def test_an_unowned_modal_window_is_a_dialog(self, win32, uia):
        window(win32, uia, 1, FakeElement("QTApplication.QTSignIn", modal=True))
        assert [d.kind for d in windows.dialogs(PID)] == ["QTSignIn"]


class TestUiAutomationStart:
    def test_a_failed_code_generation_is_typed(self, monkeypatch):
        fake_comtypes = types.ModuleType("comtypes")
        fake_client = types.ModuleType("comtypes.client")

        def get_module(name):
            raise OSError("comtypes.gen is not writable")
        fake_client.GetModule = get_module
        fake_comtypes.client = fake_client
        fake_comtypes.CoInitialize = lambda: None
        monkeypatch.setitem(sys.modules, "comtypes", fake_comtypes)
        monkeypatch.setitem(sys.modules, "comtypes.client", fake_client)
        monkeypatch.setattr(windows, "_uia_local", threading.local())
        with pytest.raises(PlatformError) as exc:
            windows._uia()
        assert exc.value.code == "ui_automation_unavailable" and "not writable" in exc.value.message


class TestLauncherHandOff:
    """open_in_background with the launcher process and Fusion's process list faked."""

    @pytest.fixture
    def launcher(self, monkeypatch, tmp_path):
        state = types.SimpleNamespace(code=None, fusion=[], events=None)

        class Launcher:
            pid = 9000

            def poll(self):
                return state.code

            @property
            def returncode(self):
                return state.code

        class Watcher:
            def __init__(self, events):
                state.events = events

            def watch_exit(self, pid):
                return True

            def watch_tree(self, path, tag):
                pass

        for name, value in (("STARTUPINFO", lambda: types.SimpleNamespace(dwFlags=0, wShowWindow=0)),
                            ("STARTF_USESHOWWINDOW", 1), ("DETACHED_PROCESS", 8), ("CREATE_NEW_PROCESS_GROUP", 512)):
            monkeypatch.setattr(subprocess, name, value, raising=False)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: Launcher())
        monkeypatch.setattr(windows, "Watcher", Watcher)
        monkeypatch.setattr(windows, "running_pids", lambda: state.fusion)
        return state

    def test_a_launcher_that_hands_the_start_on_is_waited_for(self, launcher):
        def hand_off():
            launcher.code = 0  # the launcher exits; a process it started goes on to start Fusion
            launcher.events.put(windows.Event("proc_exit", tag="9000"))
            time.sleep(0.2)
            launcher.fusion = [PID]
            launcher.events.put(windows.Event("path", tag="support"))
        threading.Timer(0.1, hand_off).start()
        assert windows.open_in_background(windows.FusionApp("FusionLauncher.exe"), timeout=10) == PID

    def test_a_failing_launcher_fails_at_once(self, launcher):
        launcher.code = 1
        t0 = time.monotonic()
        with pytest.raises(OSError, match="exited with code 1"):
            windows.open_in_background(windows.FusionApp("FusionLauncher.exe"), timeout=10)
        assert time.monotonic() - t0 < 2

    def test_no_fusion_by_the_deadline_is_a_timeout(self, launcher):
        launcher.code = 0
        with pytest.raises(TimeoutError, match="exited with code 0"):
            windows.open_in_background(windows.FusionApp("FusionLauncher.exe"), timeout=0.3)


@pytest.mark.skipif(sys.platform != "win32", reason="Win32 process and file events")
class TestWin32Events:
    def test_process_exit_and_file_growth_are_events(self, tmp_path):
        q = queue.Queue()
        w = windows.Watcher(q)
        log = tmp_path / "AppLogFile.log"
        log.write_text("")
        w.watch_path(log, "log")
        with open(log, "a") as fh:  # held open, as Fusion holds its log
            fh.write("line\n")
            fh.flush()
            assert q.get(timeout=5).tag == "log"
        proc = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                                stdin=subprocess.PIPE)
        assert w.watch_exit(proc.pid)
        proc.stdin.close()
        proc.wait()
        while (ev := q.get(timeout=5)).source != "proc_exit":
            pass
        assert ev.tag == str(proc.pid)
        assert w.watch_exit(proc.pid) is False

    def test_a_new_file_in_a_watched_folder_is_an_event(self, tmp_path):
        q = queue.Queue()
        windows.Watcher(q).watch_path(tmp_path, "logs_dir")
        (tmp_path / "AppLogFile2.log").write_text("x")
        assert q.get(timeout=5).tag == "logs_dir"

    def test_a_missing_path_raises(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            windows.Watcher(queue.Queue()).watch_path(tmp_path / "gone", "x")

    def test_stop_terminates_a_watched_process(self):
        q = queue.Queue()
        w = windows.Watcher(q)
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        assert w.watch_exit(proc.pid)
        w.stop(proc.pid, "TerminateProcess")
        assert q.get(timeout=10).source == "proc_exit" and proc.wait(timeout=10) == 1
        with pytest.raises(ProcessLookupError):
            w.stop(proc.pid, "TerminateProcess")

    def test_process_list_and_times(self):
        assert isinstance(windows.running_pids(), list)
        import os
        started = windows.launch_date(os.getpid())
        assert started is not None and started <= time.time()
