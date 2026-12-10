"""macOS glue for `launch` and `quit`: find, start and watch the Fusion app.

Uses PyObjC (AppKit, ApplicationServices, Quartz), imported lazily so the
rest of the CLI runs on any platform.

Fusion's dialogs are Qt widgets with stable accessibility identifiers, e.g.
``QTApplication.QTFileRecovery.Content.Footer.CloseButton2`` for the Close
button of "Recovered Documents" and
``QTApplication.uploadShutdownDialog.standardActions.pauseJobsButton`` for
"Pause jobs". Buttons are found and pressed by those identifiers, never by
screen position. Reading and pressing them needs the Accessibility permission
for the app that runs this CLI.
"""
from __future__ import annotations

import os
import queue
import select
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

FUSION_BUNDLE_ID = "com.autodesk.fusion360"
# The small launcher Autodesk installs in ~/Applications; it `open`s the real
# app from Autodesk's webdeploy folder.
FUSION_LAUNCHER_BUNDLE_ID = "com.autodesk.dls.streamer.scriptapp.Autodesk-Fusion"


# ── App discovery and launch ────────────────────────────────────────────────


@dataclass(frozen=True)
class FusionApp:
    path: str
    bundle_id: str


def resolve_app() -> Optional[FusionApp]:
    """The installed Fusion app as Launch Services knows it, or None."""
    from AppKit import NSWorkspace

    ws = NSWorkspace.sharedWorkspace()
    for bid in (FUSION_BUNDLE_ID, FUSION_LAUNCHER_BUNDLE_ID):
        url = ws.URLForApplicationWithBundleIdentifier_(bid)
        if url is not None:
            return FusionApp(path=str(url.path()), bundle_id=bid)
    return None


def running_pids() -> list[int]:
    """Pids of running Fusion app processes (the real app, not the launcher)."""
    from AppKit import NSRunningApplication

    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(FUSION_BUNDLE_ID)
    return sorted(int(a.processIdentifier()) for a in apps if not a.isTerminated())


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
        return int(done["app"].processIdentifier())
    pids = running_pids()
    if not pids:
        raise OSError(f"{app.path} ran, but no {FUSION_BUNDLE_ID} process registered")
    return pids[-1]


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


@dataclass
class Dialog:
    """One window of the app as accessibility sees it."""
    kind: str                 # widget path prefix, e.g. "QTFileRecovery", "uploadShutdownDialog"
    texts: list[str] = field(default_factory=list)
    buttons: dict[str, str] = field(default_factory=dict)  # identifier -> title
    cells: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"kind": self.kind, "texts": self.texts,
                "buttons": [t or i.rsplit(".", 1)[-1] for i, t in self.buttons.items()]}


def _kind_of(identifier: str) -> str:
    # "QTApplication.QTFileRecovery.Content.Footer.CloseButton2" -> "QTFileRecovery"
    # "QTApplication.QTToolFrame:Browser.QTMaskedFrame..."      -> "QTToolFrame:Browser"
    parts = identifier.split(".")
    return parts[1] if len(parts) > 1 and parts[0] == "QTApplication" else identifier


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
                d.kind = _kind_of(ident)
            if role == "AXStaticText":
                v = _ax(el, "AXValue")
                if isinstance(v, str) and v.strip():
                    d.texts.append(v.strip())
            elif role == "AXButton" and ident:
                d.buttons[ident] = str(_ax(el, "AXTitle") or "")
            elif role == "AXCell":
                t = _ax(el, "AXTitle")
                if isinstance(t, str):
                    d.cells.append(t)
        out.append(d)
    return out


def press(pid: int, identifier: str) -> bool:
    """AXPress the element with this accessibility identifier. False if absent."""
    from ApplicationServices import AXUIElementCreateApplication, AXUIElementPerformAction

    app = AXUIElementCreateApplication(pid)
    for w in _ax(app, "AXWindows") or []:
        for el in _walk(w):
            if _ax(el, "AXIdentifier") == identifier:
                return AXUIElementPerformAction(el, "AXPress") == 0
    return False


# ── Event sources ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Event:
    source: str        # "proc_exit" | "path" | "ax_window" | "probe"
    tag: str = ""
    payload: object = None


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
        events.put(Event("ax_window", tag=str(notification)))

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
