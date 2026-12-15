"""macOS glue for `launch` and `quit`: find, start and watch the Fusion app.

Implements the platform interface `desktop` describes with PyObjC (AppKit,
ApplicationServices, Quartz), imported lazily so the rest of the CLI runs on
any platform. Dialogs are read and pressed through the Accessibility API,
which needs the Accessibility permission for the app that runs this CLI.
"""
from __future__ import annotations

import os
import queue
import select
import signal
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from fuzzydroid_fusion.core.desktop import Dialog, Event, computer_names_from, kind_of

FUSION_BUNDLE_ID = "com.autodesk.fusion360"
# The small launcher Autodesk installs in ~/Applications; it `open`s the real
# app from Autodesk's webdeploy folder.
FUSION_LAUNCHER_BUNDLE_ID = "com.autodesk.dls.streamer.scriptapp.Autodesk-Fusion"


# ── App discovery and launch ────────────────────────────────────────────────


@dataclass(frozen=True)
class FusionApp:
    path: str
    bundle_id: str


def _registered(bundle_id: str) -> list[str]:
    """Paths of every app Launch Services has registered under `bundle_id`."""
    from AppKit import NSWorkspace

    ws = NSWorkspace.sharedWorkspace()
    if hasattr(ws, "URLsForApplicationsWithBundleIdentifier_"):  # macOS 12 and later
        urls = list(ws.URLsForApplicationsWithBundleIdentifier_(bundle_id) or [])
    else:
        url = ws.URLForApplicationWithBundleIdentifier_(bundle_id)
        urls = [url] if url is not None else []
    return [str(u.path()) for u in urls]


def _webdeploy() -> Path:
    """Autodesk's install folder; `production/` holds one folder per Fusion version."""
    return Path.home() / "Library/Application Support/Autodesk/webdeploy"


def app_problem(path: str, bundle_id: str) -> Optional[str]:
    """Why `path` is not a complete app with this bundle id, or None if it is.

    A Fusion update leaves earlier version folders behind, still registered
    with Launch Services but without their app's Info.plist or executable;
    opening one starts nothing.
    """
    import plistlib

    contents = Path(path) / "Contents"
    try:
        with open(contents / "Info.plist", "rb") as f:
            info = plistlib.load(f)
    except FileNotFoundError:
        return "no Contents/Info.plist"
    except (OSError, plistlib.InvalidFileException, ValueError) as e:
        return f"unreadable Contents/Info.plist ({e})"
    if info.get("CFBundleIdentifier") != bundle_id:
        return f"bundle id {info.get('CFBundleIdentifier')!r}"
    exe = info.get("CFBundleExecutable")
    if not exe or not (contents / "MacOS" / exe).is_file():
        return f"no executable Contents/MacOS/{exe or '?'}"
    return None


def launcher_target(launcher: str) -> Optional[str]:
    """The Fusion app the launcher starts: its script names it in `destfolder`
    and `realApp`. None if the launcher is no such script."""
    import re

    contents = Path(launcher) / "Contents"
    try:
        import plistlib

        with open(contents / "Info.plist", "rb") as f:
            exe = plistlib.load(f).get("CFBundleExecutable") or ""
        script = (contents / "MacOS" / exe).read_bytes()[:16384].decode("utf-8", "replace")
    except (OSError, ValueError):
        return None
    dest = re.search(r'^destfolder="([^"]+)"', script, re.MULTILINE)
    real = re.search(r'^realApp="([^"]+)"', script, re.MULTILINE)
    if not (dest and real):
        return None
    return str(Path(dest.group(1)) / f"{real.group(1)}.app")


def _survey() -> tuple[Optional[FusionApp], list[tuple[str, str]]]:
    """The Fusion app to start, and every candidate rejected with why.

    In order of preference: the app Fusion's launcher starts, the app
    Autodesk's `production/Autodesk Fusion.app` link names, the newest other
    complete app registered under Fusion's bundle id, and last the launcher
    itself.
    """
    launchers = _registered(FUSION_LAUNCHER_BUNDLE_ID)
    apps = [t for t in (launcher_target(p) for p in launchers) if t]
    current = _webdeploy() / "production" / "Autodesk Fusion.app"
    if current.is_symlink():
        apps.append(os.path.realpath(current))
    registered = _registered(FUSION_BUNDLE_ID)

    def newest_first(path: str) -> float:
        try:
            return -(Path(path) / "Contents" / "Info.plist").stat().st_mtime
        except OSError:
            return 0.0

    apps += sorted(registered, key=newest_first)
    rejected: list[tuple[str, str]] = []
    seen: set[str] = set()
    for bid, paths in ((FUSION_BUNDLE_ID, apps), (FUSION_LAUNCHER_BUNDLE_ID, launchers)):
        for path in paths:
            key = os.path.realpath(path)
            if key in seen:
                continue
            seen.add(key)
            problem = app_problem(path, bid)
            if problem is None:
                return FusionApp(path=path, bundle_id=bid), rejected
            rejected.append((path, problem))
    return None, rejected


def resolve_app() -> Optional[FusionApp]:
    """The installed Fusion app to start, or None if no complete one is found."""
    return _survey()[0]


def not_installed_message() -> str:
    _, rejected = _survey()
    if not rejected:
        return (f"Autodesk Fusion is not installed: Launch Services knows no app with bundle id "
                f"{FUSION_BUNDLE_ID} or {FUSION_LAUNCHER_BUNDLE_ID}.")
    found = "; ".join(f"{path} ({why})" for path, why in rejected)
    return f"No complete Autodesk Fusion app was found. Found only: {found}."


def running_pids() -> list[int]:
    """Pids of running Fusion app processes (the real app, not the launcher)."""
    from AppKit import NSRunningApplication

    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(FUSION_BUNDLE_ID)
    return sorted(int(a.processIdentifier()) for a in apps if not a.isTerminated())


def parent_pid(pid: int) -> Optional[int]:
    import subprocess

    out = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout
    return int(out) if out.strip().isdigit() else None


def launch_date(pid: int) -> Optional[float]:
    from AppKit import NSRunningApplication

    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None or app.launchDate() is None:
        return None
    return float(app.launchDate().timeIntervalSince1970())


def open_in_background(app: FusionApp, timeout: float) -> int:
    """Launch the app without activating it; return its pid.

    Waits on Launch Services' completion handler, which runs once the process
    exists. A launcher bundle starts the real app as a separate process, so its
    pid is looked up when the real app registers.
    """
    from AppKit import NSWorkspace, NSWorkspaceOpenConfiguration
    from CoreFoundation import CFRunLoopGetCurrent, CFRunLoopRunInMode, CFRunLoopStop, kCFRunLoopDefaultMode
    from Foundation import NSURL

    done: dict = {}
    loop = CFRunLoopGetCurrent()

    def handler(running_app, error):
        done["app"] = running_app
        done["error"] = error
        CFRunLoopStop(loop)

    cfg = NSWorkspaceOpenConfiguration.configuration()
    cfg.setActivates_(False)
    NSWorkspace.sharedWorkspace().openApplicationAtURL_configuration_completionHandler_(
        NSURL.fileURLWithPath_(app.path), cfg, handler)
    CFRunLoopRunInMode(kCFRunLoopDefaultMode, timeout, False)
    if "error" not in done:
        raise TimeoutError(f"Launch Services did not report the launch of {app.path} within {timeout:.0f}s")
    if done["error"] is not None:
        raise OSError(str(done["error"].localizedDescription()))
    if app.bundle_id == FUSION_BUNDLE_ID:
        pid = int(done["app"].processIdentifier()) if done["app"] is not None else -1
        if pid <= 0:
            raise OSError(f"Launch Services started no process from {app.path}")
        return pid
    pids = running_pids()
    if not pids:
        raise OSError(f"{app.path} ran, but no {FUSION_BUNDLE_ID} process registered")
    return pids[-1]


def focus_mark() -> None:
    """Launch Services opens Fusion with activation off, which macOS honours."""
    return None


def focus_restore(mark: None, pid: int) -> bool:
    return False


def activate(pid: int) -> None:
    from AppKit import NSApplicationActivateAllWindows, NSRunningApplication

    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is not None:
        app.activateWithOptions_(NSApplicationActivateAllWindows)


# ── Windows (Quartz window list) ────────────────────────────────────────────


def window_titles(pid: int) -> list[str]:
    """Titles of the app's windows, on any Space. Untitled windows are skipped.

    Titles need the Screen Recording permission; without it every title is
    empty and this returns [].
    """
    from Quartz import CGWindowListCopyWindowInfo, kCGWindowListOptionAll

    titles = []
    for w in CGWindowListCopyWindowInfo(kCGWindowListOptionAll, 0) or []:
        if int(w.get("kCGWindowOwnerPID", -1)) != pid:
            continue
        name = w.get("kCGWindowName") or ""
        if name and name not in titles:
            titles.append(str(name))
    return titles


# ── Accessibility (dialogs) ─────────────────────────────────────────────────


def ax_trusted() -> bool:
    from ApplicationServices import AXIsProcessTrusted

    return bool(AXIsProcessTrusted())


def ui_access(pid: Optional[int] = None) -> bool:
    """Whether this process may read and press Fusion's dialogs."""
    return ax_trusted()


def ui_access_error(pid: Optional[int] = None) -> tuple[str, str, str]:
    """(code, reason, remedy) for a command that must answer a dialog without access."""
    return ("accessibility_permission_required",
            "the app running this CLI lacks the macOS Accessibility permission",
            "Grant it in System Settings > Privacy & Security > Accessibility to the terminal or "
            "agent app, then run the command again.")


def _ax(el, name):
    from ApplicationServices import AXUIElementCopyAttributeValue

    err, val = AXUIElementCopyAttributeValue(el, name, None)
    return val if err == 0 else None


def _walk(el, depth=0, max_depth=6):
    yield el
    if depth >= max_depth:
        return
    for ch in _ax(el, "AXChildren") or []:
        yield from _walk(ch, depth + 1, max_depth)


def dialogs(pid: int) -> list[Dialog]:
    """Fusion's AXDialog windows (dialogs and floating panels), with their texts and buttons."""
    from ApplicationServices import AXUIElementCreateApplication

    app = AXUIElementCreateApplication(pid)
    out = []
    for w in _ax(app, "AXWindows") or []:
        if _ax(w, "AXSubrole") != "AXDialog":
            continue
        d = Dialog(kind="")
        for el in _walk(w):
            role = _ax(el, "AXRole")
            ident = _ax(el, "AXIdentifier") or ""
            if ident and not d.kind:
                d.kind = kind_of(ident)
            if role == "AXStaticText":
                v = _ax(el, "AXValue")
                if isinstance(v, str) and v.strip():
                    d.texts.append(v.strip())
            elif role == "AXButton" and ident:
                d.buttons[ident] = str(_ax(el, "AXTitle") or "")
            elif role == "AXRadioButton" and ident:
                d.options[ident] = str(_ax(el, "AXTitle") or "")
            elif role == "AXCell":
                t = _ax(el, "AXTitle")
                if isinstance(t, str):
                    d.cells.append(t)
        out.append(d)
    return out


def _find(pid: int, identifier: str):
    """The element with this accessibility identifier in any of the app's windows, or None."""
    from ApplicationServices import AXUIElementCreateApplication

    app = AXUIElementCreateApplication(pid)
    for w in _ax(app, "AXWindows") or []:
        for el in _walk(w):
            if _ax(el, "AXIdentifier") == identifier:
                return el
    return None


def press(pid: int, identifier: str) -> bool:
    """AXPress the element with this accessibility identifier. False if absent."""
    from ApplicationServices import AXUIElementPerformAction

    el = _find(pid, identifier)
    return el is not None and AXUIElementPerformAction(el, "AXPress") == 0


def is_selected(pid: int, identifier: str) -> bool:
    """Whether the radio button with this identifier is chosen (its AXValue is 1)."""
    el = _find(pid, identifier)
    return el is not None and _ax(el, "AXValue") == 1


def _shows(el, text: str) -> bool:
    return any(_ax(e, "AXTitle") == text or _ax(e, "AXValue") == text for e in _walk(el, max_depth=3))


def select_row(pid: int, identifier: str, text: str) -> bool:
    """Select the table row showing `text` inside the element with this identifier.
    True only once accessibility reports the row selected."""
    from ApplicationServices import AXUIElementCreateApplication, AXUIElementSetAttributeValue

    app = AXUIElementCreateApplication(pid)
    for w in _ax(app, "AXWindows") or []:
        for el in _walk(w):
            if _ax(el, "AXIdentifier") != identifier:
                continue
            for row in _walk(el, max_depth=4):
                if _ax(row, "AXRole") == "AXRow" and _shows(row, text):
                    AXUIElementSetAttributeValue(row, "AXSelected", True)
                    return bool(_ax(row, "AXSelected"))
            return False
    return False


def computer_names() -> set[str]:
    """This Mac's names: its computer name as written, and its local host
    name (also with ".local") and host name as host names."""
    import socket
    import subprocess

    def scutil(key: str) -> str:
        return subprocess.run(["scutil", "--get", key], capture_output=True, text=True).stdout.strip()

    local = scutil("LocalHostName")
    return computer_names_from(display=[scutil("ComputerName")],
                               hosts=[local, f"{local}.local" if local else "", socket.gethostname()])


# ── Event sources ───────────────────────────────────────────────────────────


class KqueueWatcher:
    """Turns process exit and file-system writes into Events on a queue.

    One kqueue, one daemon thread. Paths are watched with O_EVTONLY, so a
    watched folder or file never blocks its own deletion.
    """

    _O_EVTONLY = getattr(os, "O_EVTONLY", 0x8000)

    def __init__(self, events: "queue.Queue[Event]"):
        self._q = events
        self._kq = select.kqueue()
        self._tags: dict[int, str] = {}
        self._fds: list[int] = []
        threading.Thread(target=self._run, name="fzd-kqueue", daemon=True).start()

    def watch_exit(self, pid: int) -> bool:
        """False if the process is already gone."""
        ev = select.kevent(pid, filter=select.KQ_FILTER_PROC,
                           flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT, fflags=select.KQ_NOTE_EXIT)
        try:
            self._kq.control([ev], 0, 0)
        except ProcessLookupError:
            return False
        self._tags[pid] = "pid"
        return True

    def watch_path(self, path: Path, tag: str) -> None:
        fd = os.open(str(path), self._O_EVTONLY)
        self._fds.append(fd)
        self._tags[fd] = tag
        ev = select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                           fflags=select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_DELETE
                           | select.KQ_NOTE_RENAME)
        self._kq.control([ev], 0, 0)

    def _run(self) -> None:
        while True:
            try:
                evs = self._kq.control(None, 16, None)
            except OSError:
                return
            for ev in evs:
                if ev.filter == select.KQ_FILTER_PROC:
                    self._q.put(Event("proc_exit", tag=str(ev.ident)))
                else:
                    self._q.put(Event("path", tag=self._tags.get(ev.ident, "")))

    def stop(self, pid: int, step: str) -> None:
        """Send the signal `step` names ("SIGTERM", "SIGKILL"). ProcessLookupError if gone."""
        os.kill(pid, getattr(signal, step))


def watch_new_windows(pid: int, events: "queue.Queue[Event]") -> bool:
    """Post an Event whenever the app opens a window. False if AX refuses."""
    from ApplicationServices import (
        AXObserverAddNotification,
        AXObserverCreate,
        AXObserverGetRunLoopSource,
        AXUIElementCreateApplication,
        kAXWindowCreatedNotification,
    )
    from CoreFoundation import CFRunLoopAddSource, CFRunLoopGetCurrent, CFRunLoopRun, kCFRunLoopDefaultMode

    ready: "queue.Queue[bool]" = queue.Queue()

    import objc

    @objc.callbackFor(AXObserverCreate)
    def callback(observer, element, notification, refcon):
        events.put(Event("window", tag=str(notification)))

    def run():
        try:
            err, observer = AXObserverCreate(pid, callback, None)
            if err == 0:
                err = AXObserverAddNotification(observer, AXUIElementCreateApplication(pid),
                                                kAXWindowCreatedNotification, None)
            if err != 0:
                ready.put(False)
                return
            CFRunLoopAddSource(CFRunLoopGetCurrent(), AXObserverGetRunLoopSource(observer),
                               kCFRunLoopDefaultMode)
        except Exception:
            ready.put(False)
            raise
        ready.put(True)
        CFRunLoopRun()

    threading.Thread(target=run, name="fzd-ax-observer", daemon=True).start()
    return ready.get()


Watcher = KqueueWatcher


# ── Force stop ──────────────────────────────────────────────────────────────

# What a force-stop sends, in order; each but the last may be ignored.
STOP_STEPS = ("SIGTERM", "SIGKILL")
QUIT_BY_HAND = "Fusion > Quit Autodesk Fusion"
# Launch Services starts Fusion in the user's GUI session from any process.
LAUNCH_NEEDS_DESKTOP = False
# A fresh start on macOS ends with Fusion's default document. Its Home tab
# reports "End of Launch" a few seconds before that document exists.
HOME_TAB_IS_READY = False
