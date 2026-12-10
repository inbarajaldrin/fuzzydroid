"""Start and stop Autodesk Fusion the way a person would, and prove it worked.

`launch` starts Fusion in the background (or adopts a running one) and waits
until it can take work. Its readiness signal is Fusion's own: the
fusion_bridge add-in hears Fusion's `startupCompleted` event, reports it in
`ping` and rewrites its discovery file, whose folder `launch` watches. Then
`launch` asks Fusion's main thread directly for its state. The app log is
supporting evidence only: it can tell `launch` sooner that Fusion crashed,
started without the add-in, or will show "Recovered Documents", which
`launch` closes with its Close button (that keeps every file). Finally it
records a model fingerprint of each open document it has not seen before in
this Fusion session (see the add-in's `model_baseline`).

`quit` closes every document without saving and runs Fusion's own Exit
command, but only when that loses no model change: a document whose
fingerprint differs from its baseline, which was already modified when first
seen (unsaved work from before fzd-fusion), or which has no baseline and
Fusion marks modified, stops `quit` with `model_changed` unless the caller passes
`discard_unsaved`. A camera pan changes Fusion's modified flag but not the
fingerprint. Before Exit it waits for the "Autodesk Assistant" panel's web
content to finish loading, since exiting while it loads deadlocks Fusion's
process exit. If cloud uploads are queued, Fusion asks "Cannot close until
jobs in progress complete" and offers **Pause jobs** or **Cancel**; `quit`
presses Pause jobs, which keeps the jobs queued and resumes them on the next
launch. It then waits for the process to end, checks Fusion's log closed
normally, and waits for Autodesk's crash reporter to finish any dump of this
process before reporting its crash reports.

`quit` signals Fusion in one state only: every document closed, the log
holding the normal shutdown sequence through `AppLogMgr::get()->shutdown()`,
and the process still alive EXIT_AFTER_SHUTDOWN later, hung in its own exit.
Then it sends SIGTERM, and SIGKILL if that is ignored, and reports
`force_stopped`. In every other state it never sends a signal.

Both wait on events (process exit, file writes, accessibility window events,
bridge replies) under a deadline, and fail with a `LifecycleError` whose
`code` names what blocked them. Neither brings Fusion to the front, except
`launch` once when Fusion's log says "Recovered Documents" is coming and
accessibility cannot see it (it can sit on another Space).
"""
from __future__ import annotations

import functools
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any, Optional

from fuzzydroid_fusion.core import bridge
from fuzzydroid_fusion.core import fusion_state as fs

# Accessibility identifiers of the Fusion dialogs `launch` and `quit` answer.
RECOVERY_KIND = "QTFileRecovery"
RECOVERY_CLOSE_ID = "QTApplication.QTFileRecovery.Content.Footer.CloseButton2"
UPLOAD_KIND = "uploadShutdownDialog"
UPLOAD_PAUSE_ID = "QTApplication.uploadShutdownDialog.standardActions.pauseJobsButton"
# Floating panels (Browser, Comments, Text Commands) are AXDialog windows too;
# they never block anything.
PANEL_KIND_PREFIX = "QTToolFrame"
# After startup completes Fusion opens its default document within seconds;
# past this, `launch` stops waiting for it and reports its absence.
DEFAULT_DOCUMENT_WAIT = 60.0
# Fingerprinting and closing documents scale with their size, so they get
# longer than a state probe.
BASELINE_TIMEOUT = 120.0
CLOSE_TIMEOUT = 120.0
# Once Fusion is gone, how long `quit` waits for the crash reporter to finish
# a dump of it that has started.
CRASH_REPORT_WAIT = 60.0
# Before Exit, how long `quit` waits for the Autodesk Assistant panel's web
# content to finish loading (it takes a few seconds after startup).
ASSISTANT_WAIT = 60.0
# A clean shutdown ends the process within seconds of the log closing; one
# still alive this long after is hung in its own exit.
EXIT_AFTER_SHUTDOWN = 30.0
# How long a force-stop waits for the process to end after each signal.
TERM_WAIT = 15.0
KILL_WAIT = 10.0
# Upload log lines that say why a job is not uploading.
UPLOAD_REASON_KINDS = ("upload_not_reserved", "upload_failed", "upload_on_delay")
# Bridge errors after which the Exit command may still have run: its reply is
# lost when Fusion exits at once, so the process events decide.
EXIT_REPLY_LOST = ("bridge_timeout", "bridge_error", "fusion_not_running", "bridge_not_loaded")
# What each model_baseline verdict means for an agent reading `model_changed`.
VERDICT_NOTES = {
    "changed": "The model differs from its baseline in the sections listed under `changed`.",
    "unsaved_when_first_seen": "Fusion already marked it modified when fzd-fusion first saw it, so "
                               "it holds unsaved work from before (likely the user's own). It counts "
                               "as changed until it is saved as .f3d through fzd-fusion or to the "
                               "cloud; an STL, STEP or URDF export does not save it.",
    "no_baseline": "fzd-fusion never recorded this document and Fusion marks it modified, so it "
                   "is treated as changed.",
    "not_a_design": "This document has no design to fingerprint and Fusion marks it modified, so "
                    "it is treated as changed.",
    "unreadable": "Its fingerprint could not be read (see `error`) and Fusion marks it modified, "
                  "so it is treated as changed.",
}


class LifecycleError(Exception):
    """A typed failure: `code` tells the calling agent what is blocking Fusion."""

    def __init__(self, code: str, message: str, remedy: str = "", **details: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.remedy = remedy
        self.details = details

    def to_dict(self) -> dict:
        out = {"status": "error", "error": self.code, "message": self.message}
        if self.remedy:
            out["remedy"] = self.remedy
        out.update(self.details)
        return out


def _state_files_typed(fn):
    """Turn an unreadable Fusion state file into a typed `state_file_unreadable`."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except fs.StateFileError as e:
            raise LifecycleError(
                "state_file_unreadable", f"A Fusion state file could not be read: {e.reason}.",
                "Fusion may have been writing it; run the command again. If it fails the same "
                "way, tell the user which file.", path=str(e.path))
    return wrapper


# ── Process discovery without PyObjC (used by every bridge error) ───────────

_FUSION_EXE_RE = re.compile(r"/Autodesk Fusion\.app/Contents/MacOS/Autodesk Fusion(\s|$)")


def parse_ps(output: str) -> list[int]:
    """Pids of the Fusion app in `ps -axo pid=,args=` output."""
    pids = []
    for line in output.splitlines():
        line = line.strip()
        pid, _, args = line.partition(" ")
        if pid.isdigit() and _FUSION_EXE_RE.search(args):
            pids.append(int(pid))
    return sorted(pids)


def fusion_pids() -> list[int]:
    """Pids of running Fusion processes (macOS: the app; Windows: Fusion360.exe)."""
    if sys.platform == "darwin":
        out = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True).stdout
        return parse_ps(out)
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq Fusion360.exe", "/FO", "CSV", "/NH"],
                             capture_output=True, text=True).stdout
        return sorted(int(r.split('","')[1]) for r in out.splitlines() if r.startswith('"Fusion360.exe"'))
    return []


def _require_macos() -> None:
    if sys.platform != "darwin":
        raise LifecycleError(
            "unsupported_platform",
            f"`launch` and `quit` support macOS only (this is {sys.platform}).",
            "Start and quit Fusion by hand on this platform.")
    try:
        import AppKit  # noqa: F401
        import ApplicationServices  # noqa: F401
        import Quartz  # noqa: F401
    except ImportError as e:
        raise LifecycleError(
            "runtime_outdated",
            f"The plugin venv lacks a dependency of launch/quit ({e.name}).",
            "Re-run the setup workflow: the plugin's dependencies changed since it was installed.")


def _require_protocol(pong: dict, pid: int) -> None:
    """Refuse a bridge add-in older than this CLI: it cannot cancel late jobs
    or report startup, and it has no model baselines."""
    have = pong.get("protocol", 1)
    if have < bridge.PROTOCOL:
        raise LifecycleError(
            "bridge_outdated",
            f"Fusion (pid {pid}) runs an older fusion_bridge add-in (protocol {have}) than this "
            f"CLI needs (protocol {bridge.PROTOCOL}). Fusion loads the add-in when it starts.",
            "Ask the user to save what they need and quit Fusion by hand (Fusion > Quit Autodesk "
            "Fusion); then run launch, which loads the current add-in.", pid=pid)


# ── Code run inside Fusion through the bridge ───────────────────────────────

_STATE_CODE = """
import json, os
import adsk.core
app = adsk.core.Application.get()
ui = app.userInterface
def get(fn):
    # While Fusion starts, some properties raise until its session exists.
    try:
        return fn()
    except Exception:
        return None
prod = get(lambda: app.activeProduct)
docs = [{"name": d.name, "modified": d.isModified, "saved": d.isSaved, "active": d.isActive}
        for d in app.documents]
print(json.dumps({
    "pid": os.getpid(),
    "startup_complete": app.isStartupComplete,
    "has_active_jobs": app.hasActiveJobs,
    "offline": app.isOffLine,
    "documents": docs,
    "active_product": prod.productType if prod else None,
    "viewport": get(lambda: app.activeViewport is not None),
    "workspace": get(lambda: ui.activeWorkspace.id if ui.activeWorkspace else None),
}))
"""

_EXIT_CODE = """
import json
import adsk.core
cmd = adsk.core.Application.get().userInterface.commandDefinitions.itemById("ExitApplicationCommand")
print(json.dumps({"found": cmd is not None, "executed": bool(cmd and cmd.execute())}))
"""

_JOBS_CODE = """
import json
import adsk.core
print(json.dumps({"has_active_jobs": adsk.core.Application.get().hasActiveJobs}))
"""


def _bridge_call(cmd: dict, timeout: float) -> dict:
    """Send one bridge command; a failure becomes a LifecycleError with the bridge's code."""
    r = bridge.send_command(cmd, timeout=timeout)
    if r.get("status") != "ok":
        details = {"cancelled": r["cancelled"]} if "cancelled" in r else {}
        raise LifecycleError(r.get("error", "bridge_error"), r.get("message", "bridge error"),
                             r.get("remedy", ""), **details)
    return r


def _run_in_fusion(code: str, timeout: float) -> dict:
    """Run a snippet on Fusion's main thread; return the JSON it prints."""
    r = _bridge_call({"cmd": "exec_python", "code": code}, timeout)
    out = (r.get("output") or "").strip()
    if out.startswith("ERROR:"):
        raise LifecycleError("bridge_exec_failed", f"Fusion raised: {out[:600]}")
    try:
        return json.loads(out.splitlines()[-1])
    except (IndexError, ValueError):
        raise LifecycleError("bridge_exec_failed", f"unexpected bridge output: {out[:600]!r}")


# ── Shared session: one event queue fed by kqueue, AX and bridge threads ────


class _Session:
    def __init__(self, pid: int, deadline: float):
        from fuzzydroid_fusion.core import macos

        self.macos = macos
        self.pid = pid
        self.deadline = deadline
        self.events: "queue.Queue[macos.Event]" = queue.Queue()
        self.kq = macos.KqueueWatcher(self.events)
        self.alive = self.kq.watch_exit(pid)
        self.ax_events = macos.ax_trusted() and macos.watch_new_windows(pid, self.events)
        self.log: Optional[fs.LogFollower] = None
        self.log_events: list[fs.LogEvent] = []
        self.probe_inflight = False

    def follow_log(self, path: Path, from_start: bool) -> None:
        self.log = fs.LogFollower(path, from_start=from_start)
        self.watch(path, "log")

    def watch(self, path: Path, tag: str) -> None:
        try:
            self.kq.watch_path(path, tag)
        except FileNotFoundError:
            raise fs.StateFileError(path, "it was deleted before it could be watched")

    def new_log_events(self) -> list[fs.LogEvent]:
        if self.log is None:
            return []
        evs = self.log.read_new_events()
        self.log_events.extend(evs)
        return evs

    def next_event(self, until: Optional[float] = None):
        """The next event, or None once `until` (default: the session deadline) passes."""
        remaining = min(self.deadline, until or self.deadline) - time.monotonic()
        if remaining <= 0:
            return None
        try:
            return self.events.get(timeout=remaining)
        except queue.Empty:
            return None

    def probe(self, code: str, timeout: float) -> None:
        """Run a snippet on Fusion's main thread in the background; the reply is an Event."""
        self.probe_inflight = True
        sent = time.monotonic()

        def run():
            try:
                payload: Any = _run_in_fusion(code, timeout)
            except LifecycleError as e:
                payload = e
            self.events.put(self.macos.Event("probe", tag=f"{time.monotonic() - sent:.1f}", payload=payload))

        threading.Thread(target=run, name="fzd-probe", daemon=True).start()

    def blocking_dialogs(self) -> list:
        return [d for d in self.macos.dialogs(self.pid) if not d.kind.startswith(PANEL_KIND_PREFIX)]

    def last_log_lines(self, n: int = 5) -> list[str]:
        return [e.line[:300] for e in self.log_events[-n:]]


def _recovery_summary(user_dir: Optional[Path], dialog) -> dict:
    on_disk = fs.read_recovery_list(fs.recovery_list_path(user_dir)) if user_dir else []
    kept = [d for d in on_disk if d.backup_exists]
    return {
        "dialog": "Recovered Documents",
        "answered": "Close",
        "files_kept": True,
        "reopen_via": "File > Recover Documents",
        "rows_shown": len(dialog.cells) // 3,
        "entries_listed": len(kept),
        "newest": [f"{d.name} ({d.saved_time})" for d in kept[:10]],
    }


def _answer_recovery(s: _Session, user_dir: Optional[Path], dialog) -> dict:
    summary = _recovery_summary(user_dir, dialog)
    if not s.macos.press(s.pid, RECOVERY_CLOSE_ID):
        raise LifecycleError(
            "dialog_answer_failed",
            "Fusion shows 'Recovered Documents' but its Close button could not be pressed.",
            "Ask the user to click Close in that window (it keeps every file), then run launch again.",
            recovered_documents=summary)
    return summary


def _needs_ax() -> LifecycleError:
    return LifecycleError(
        "accessibility_permission_required",
        "Fusion is showing a dialog this command must answer, but the app running this CLI "
        "lacks the macOS Accessibility permission.",
        "Grant it in System Settings > Privacy & Security > Accessibility to the terminal or "
        "agent app, then run the command again.")


# ── launch ──────────────────────────────────────────────────────────────────


@_state_files_typed
def launch(timeout: float = 300.0, probe_timeout: float = 45.0) -> dict:
    """Start Fusion (or adopt the running one) and wait until it can take work."""
    _require_macos()
    from fuzzydroid_fusion.core import macos

    t0 = time.monotonic()
    app = macos.resolve_app()
    if app is None:
        raise LifecycleError(
            "not_installed",
            f"Autodesk Fusion is not installed: Launch Services knows no app with bundle id "
            f"{macos.FUSION_BUNDLE_ID} or {macos.FUSION_LAUNCHER_BUNDLE_ID}.",
            "Install Fusion from autodesk.com and open it once by hand, then run launch again.")

    pids = macos.running_pids()
    launched = not pids
    if launched:
        started_at = time.time() - 1
        try:
            pid = macos.open_in_background(app, timeout=min(60.0, timeout))
        except (OSError, TimeoutError) as e:
            raise LifecycleError("launch_failed", f"macOS could not start {app.path}: {e}")
    else:
        pid = pids[0]
        started_at = (macos.launch_date(pid) or time.time()) - 1

    s = _Session(pid, deadline=t0 + timeout)
    if not s.alive:
        raise LifecycleError("fusion_exited", f"Fusion (pid {pid}) exited right after starting.",
                             "Open Fusion by hand once to see what it shows.")
    for d in fs.log_dirs():
        s.watch(d, "logs_dir")
    config_dir = bridge._config_dir()
    config_dir.mkdir(parents=True, exist_ok=True)
    s.watch(config_dir, "config")  # the add-in's discovery file: endpoint and startup state

    st: dict[str, Any] = {
        "bridge": False,            # the bridge of this pid answers ping
        "startup_complete": False,  # Fusion finished starting (bridge's report, or the log)
        "addins_end": False,
        "recovery_pending": False, "recovery": None,
        # A fresh start is ready once Fusion has opened its default document.
        "document": not launched, "document_deadline": None,
        "probe_due": True,          # something happened since the last main-thread probe
        "ready": None, "activated": False, "notes": [],
    }

    def find_log() -> None:
        if s.log is None:
            log = fs.newest_log(born_after=started_at)
            if log is not None:
                s.follow_log(log, from_start=True)

    def mark_startup_complete() -> None:
        if not st["startup_complete"]:
            st["startup_complete"] = True
            st["document_deadline"] = time.monotonic() + DEFAULT_DOCUMENT_WAIT

    def check_bridge() -> None:
        if st["bridge"] and st["startup_complete"]:
            return
        r = bridge.ping()
        if r.get("status") != "ok" or r.get("pid") != pid:
            return
        _require_protocol(r, pid)
        st["bridge"] = True
        if r.get("startup_complete"):
            mark_startup_complete()

    def on_log_events(evs: list[fs.LogEvent]) -> None:
        for ev in evs:
            if ev.kind == "addins_end":
                st["addins_end"] = True
            elif ev.kind == "recovery_dialog_pending" and launched:
                # Only a fresh start's log predicts the window; a running
                # Fusion may have shown and closed it long ago.
                st["recovery_pending"] = True
            elif ev.kind == "startup_complete":
                mark_startup_complete()
                if not st["bridge"]:
                    # Add-ins start before startup completes, and the bridge
                    # listens from its start; the ping just made found none.
                    raise LifecycleError(
                        "addin_not_loaded",
                        f"Fusion (pid {pid}) finished starting, and the fusion_bridge add-in "
                        f"does not answer.",
                        "Load it once by hand: in Fusion, Shift+S -> Add-Ins -> fusion_bridge -> "
                        "Run, and tick Run on Startup. If it is missing from the list, run the "
                        "setup workflow.", pid=pid, last_log_lines=s.last_log_lines())
            elif ev.kind == "default_document_ready" and st["startup_complete"]:
                st["document"] = True
            elif ev.kind == "crashed":
                raise LifecycleError("fusion_crashed", "Fusion logged a crash while starting.",
                                     "Open Fusion by hand once to see what it shows.",
                                     log_line=ev.line[:300])

    def user_dir() -> Optional[Path]:
        return fs.user_dir_of_log(s.log.path) if s.log else None

    def scan_dialogs() -> None:
        if not s.ax_events and not macos.ax_trusted():
            return
        for d in s.blocking_dialogs():
            if d.kind == RECOVERY_KIND and st["recovery"] is None:
                st["recovery"] = _answer_recovery(s, user_dir(), d)

    def advance() -> None:
        """Called after every event: move toward 'ready' as far as the facts allow."""
        find_log()
        evs = s.new_log_events()
        check_bridge()  # after reading the log, so no log line read is newer than the ping
        on_log_events(evs)
        if st["recovery_pending"] and st["recovery"] is None:
            scan_dialogs()
        # Fusion's main thread is asked only once Fusion says startup is
        # complete, and again only after something new happened.
        if st["bridge"] and st["startup_complete"] and st["ready"] is None \
                and st["probe_due"] and not s.probe_inflight:
            st["probe_due"] = False
            s.probe(_STATE_CODE, probe_timeout)

    advance()
    if not launched:
        scan_dialogs()  # a running Fusion may already be showing "Recovered Documents"
    while True:
        if st["ready"] is not None and (not st["recovery_pending"] or st["recovery"] is not None):
            break
        waiting_for_document = st["startup_complete"] and not st["document"]
        ev = s.next_event(until=st["document_deadline"] if waiting_for_document else None)
        if ev is None and waiting_for_document and time.monotonic() < s.deadline:
            st["document"] = True
            st["probe_due"] = True
            st["notes"].append(f"Fusion finished starting but opened no default document within "
                               f"{DEFAULT_DOCUMENT_WAIT:.0f}s.")
            advance()
            continue
        if ev is None:
            raise _launch_timeout(s, st, pid, timeout)
        if ev.source == "proc_exit":
            raise LifecycleError("fusion_exited", f"Fusion (pid {pid}) exited while starting.",
                                 "Open Fusion by hand once to see what it shows.",
                                 last_log_lines=s.last_log_lines())
        if ev.source == "probe":
            s.probe_inflight = False
            if isinstance(ev.payload, LifecycleError):
                if ev.payload.code != "bridge_timeout":
                    raise ev.payload
                st["probe_due"] = True  # a timed-out probe took probe_timeout already
                _main_thread_blocked(s, st, scan_dialogs, pid)
            elif not ev.payload.get("startup_complete"):
                st["startup_complete"] = False  # the log ran ahead; wait for Fusion's own word
            else:
                if ev.payload.get("documents"):
                    st["document"] = True
                if st["document"]:
                    st["ready"] = ev.payload
        else:
            st["probe_due"] = True
        if ev.source == "ax_window":
            had = st["recovery"]
            scan_dialogs()
            if st["recovery"] is not None and had is None:
                st["ready"] = None  # the state read before the window closed is stale
        advance()
        if st["ready"] is not None and st["recovery_pending"] and st["recovery"] is None:
            _reveal_recovery(s, st, scan_dialogs)
            if st["recovery"] is not None:
                st["ready"] = None
                st["probe_due"] = True
                advance()

    state = st["ready"]
    baselines = _bridge_call({"cmd": "record_baselines", "reason": "launch", "scope": "all",
                              "only_new_in_session": True}, BASELINE_TIMEOUT)["documents"]
    design_active = state.get("active_product") == "DesignProductType" and state.get("viewport")
    ud = user_dir()
    queue_entries = fs.read_upload_queue(fs.upload_queue_path(ud)) if ud else []
    result = {
        "status": "ok",
        "pid": pid,
        "endpoint": bridge.describe_endpoint(bridge.resolve_endpoint()),
        "app": app.path,
        "launched": launched,
        "seconds": round(time.monotonic() - t0, 1),
        "recovered_documents": st["recovery"],
        "windows": macos.window_titles(pid),
        "documents": state.get("documents"),
        "baselines": baselines,
        "active_product": state.get("active_product"),
        "workspace": state.get("workspace"),
        "design_active": bool(design_active),
        "has_active_jobs": state.get("has_active_jobs"),
        "upload_queue": [q.to_dict() for q in queue_entries],
        "brought_forward": st["activated"],
    }
    if st["notes"]:
        result["notes"] = st["notes"]
    if not design_active:
        result["note"] = (
            "No design is active (Fusion's Home page may be showing), so viewport and camera "
            "calls will fail. Activate one first, e.g. `app.documents.item(0).activate()`, or "
            "create one with `app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)`.")
    return result


def _reveal_recovery(s: _Session, st: dict, scan_dialogs) -> None:
    """The log says "Recovered Documents" is coming and accessibility cannot see
    it: it may sit on another Space. Bring Fusion forward, once, to answer it."""
    if st["activated"] or not s.macos.ax_trusted():
        return
    s.macos.activate(s.pid)
    st["activated"] = True
    scan_dialogs()


def _main_thread_blocked(s: _Session, st: dict, scan_dialogs, pid: int) -> None:
    """The bridge answered but Fusion's main thread did not: find the dialog."""
    if not s.macos.ax_trusted():
        raise _needs_ax()
    before = st["recovery"]
    scan_dialogs()
    if st["recovery"] is not None and before is None:
        return  # answered; the next probe goes through
    blocking = [d for d in s.blocking_dialogs() if d.kind != RECOVERY_KIND]
    if blocking:
        raise LifecycleError(
            "blocked_by_dialog",
            "A Fusion dialog is blocking its main thread, so the bridge cannot run commands.",
            "Tell the user what the dialog says and let them answer it; then run launch again.",
            pid=pid, dialogs=[d.to_dict() for d in blocking], windows=s.macos.window_titles(pid))
    if st["recovery_pending"] and st["recovery"] is None:
        _reveal_recovery(s, st, scan_dialogs)


def _launch_timeout(s: _Session, st: dict, pid: int, timeout: float) -> LifecycleError:
    if not st["bridge"]:
        phase = ("Fusion has not finished loading its add-ins" if not st["addins_end"]
                 else "the fusion_bridge add-in never answered")
        code = "bridge_not_ready"
    elif not st["startup_complete"]:
        phase, code = "the bridge answers but Fusion never reported that it finished starting", \
            "startup_incomplete"
    elif st["ready"] is None:
        phase, code = "the bridge answers but Fusion's main thread does not", "main_thread_blocked"
    else:
        phase, code = ("Fusion logged that it will show 'Recovered Documents', but the window "
                       "never appeared"), "recovery_dialog_missing"
    dialogs = []
    if s.macos.ax_trusted():
        dialogs = [d.to_dict() for d in s.blocking_dialogs()]
    return LifecycleError(
        code, f"Fusion (pid {pid}) was not ready after {timeout:.0f}s: {phase}.",
        "A login or other dialog may be waiting for the user; tell them what `windows` and "
        "`dialogs` show. Fusion is left running.",
        pid=pid, windows=s.macos.window_titles(pid), dialogs=dialogs,
        last_log_lines=s.last_log_lines())


# ── quit ────────────────────────────────────────────────────────────────────


def _model_changed(docs: list[dict], pid: int) -> LifecycleError:
    for d in docs:
        d["note"] = VERDICT_NOTES.get(d.get("verdict"), "")
    names = ", ".join(repr(d["name"]) for d in docs)
    return LifecycleError(
        "model_changed",
        f"Closing without saving would lose model changes in {names}. Nothing was closed and "
        f"Fusion was not quit.",
        "For each listed document, as the user chooses: save it as .f3d (`fzd-fusion export "
        "f3d --path ./outputs/<name>.f3d`), save it to the cloud, or discard the changes "
        "deliberately by running quit again with --discard-unsaved. `documents` shows which "
        "sections changed.",
        pid=pid, documents=docs)


def _close_documents(pid: int, discard_unsaved: bool, timeout: float) -> dict:
    """Close every document without saving, as one step on Fusion's main thread."""
    try:
        r = _bridge_call({"cmd": "close_documents", "discard_unsaved": discard_unsaved}, timeout)
    except LifecycleError as e:
        if e.code != "bridge_timeout":
            raise
        cancelled = e.details.get("cancelled")
        outcome = {True: "The close was cancelled before it started; no document was closed.",
                   False: "The close started and runs to completion inside Fusion.",
                   None: "The bridge did not answer, so whether documents closed is unknown."}
        raise LifecycleError(
            "document_close_timeout",
            f"Fusion did not finish closing documents within {timeout:.0f}s. "
            f"{outcome.get(cancelled, outcome[None])} Fusion was not quit.",
            "Tell the user; a dialog may be holding Fusion's main thread. Run quit again once "
            "it is answered.", pid=pid, cancelled=cancelled)
    if r["refused"]:
        # A document changed after the first check; the close refused as a whole.
        raise _model_changed(r["refused"], pid)
    if r["failed"]:
        raise LifecycleError(
            "document_close_failed", "Fusion refused to close some documents; it was not quit.",
            "Look at those documents in Fusion; then run quit again.", pid=pid,
            failed=r["failed"], closed=r["closed"])
    return r


def _run_exit(s: _Session, pid: int, probe_timeout: float) -> None:
    """Run Fusion's Exit command; fail at once if it is missing, refused or never ran."""
    try:
        r = _run_in_fusion(_EXIT_CODE, probe_timeout)
    except LifecycleError as e:
        if e.code == "bridge_timeout" and e.details.get("cancelled") is True:
            dialogs = [d.to_dict() for d in s.blocking_dialogs()] if s.macos.ax_trusted() else []
            raise LifecycleError(
                "blocked_by_dialog",
                f"Fusion's main thread did not take the Exit command within {probe_timeout:.0f}s, "
                f"so it was cancelled. The documents are already closed; Fusion is still running.",
                "Tell the user what `dialogs` show and let them answer; then run quit again.",
                pid=pid, dialogs=dialogs, windows=s.macos.window_titles(pid))
        if e.code not in EXIT_REPLY_LOST:
            raise
        return
    if not r.get("found"):
        raise LifecycleError(
            "exit_command_failed", "Fusion has no ExitApplicationCommand, so quit cannot exit it.",
            "Tell the user; this Fusion version may have renamed its Exit command. The documents "
            "are already closed.", pid=pid)
    if not r.get("executed"):
        raise LifecycleError(
            "exit_command_failed", "Fusion refused to run its Exit command.",
            "Tell the user what Fusion shows; the documents are already closed.", pid=pid,
            windows=s.macos.window_titles(pid))


@_state_files_typed
def quit(wait_uploads: bool = False, upload_timeout: float = 600.0, timeout: float = 180.0,
         probe_timeout: float = 45.0, discard_unsaved: bool = False,
         close_timeout: float = CLOSE_TIMEOUT) -> dict:
    """Close every document without saving, then exit Fusion through its own Exit command.

    Refuses with `model_changed` when that would lose a model change, unless
    `discard_unsaved`.
    """
    _require_macos()
    from fuzzydroid_fusion.core import macos

    t0 = time.monotonic()
    pids = macos.running_pids()
    if not pids:
        return {"status": "ok", "already_stopped": True, "message": "Fusion is not running."}
    pid = pids[0]

    ping = bridge.ping()
    if ping.get("status") != "ok" or ping.get("pid") != pid:
        raise LifecycleError(
            "bridge_unreachable",
            f"Fusion is running (pid {pid}) but its bridge does not answer, so its documents "
            "cannot be closed safely.",
            "Run `fzd-fusion launch`: it waits for the bridge and reports what blocks it. Never "
            "kill Fusion.", pid=pid, bridge=ping)
    _require_protocol(ping, pid)

    log = fs.newest_log(born_after=(macos.launch_date(pid) or 0) - 1)
    user_dir = fs.user_dir_of_log(log) if log else None
    queue_path = fs.upload_queue_path(user_dir) if user_dir else None
    queue_before = fs.read_upload_queue(queue_path) if queue_path else []
    crashes = fs.CrashWatch.start()

    try:
        state = _run_in_fusion(_STATE_CODE, probe_timeout)
    except LifecycleError as e:
        if e.code != "bridge_timeout":
            raise
        dialogs = [d.to_dict() for d in macos.dialogs(pid) if not d.kind.startswith(PANEL_KIND_PREFIX)] \
            if macos.ax_trusted() else []
        raise LifecycleError(
            "blocked_by_dialog",
            "Fusion's main thread does not answer, so documents cannot be closed. A dialog is "
            "probably open.",
            "Tell the user what the dialog says and let them answer it, then run quit again.",
            pid=pid, dialogs=dialogs, windows=macos.window_titles(pid))
    # Before anything waits or closes: would closing lose a model change?
    changes = _bridge_call({"cmd": "model_changes"}, BASELINE_TIMEOUT)["documents"]
    at_risk = [d for d in changes if d["would_lose_changes"]]
    if at_risk and not discard_unsaved:
        raise _model_changed(at_risk, pid)
    if state["has_active_jobs"] and not wait_uploads and not macos.ax_trusted():
        raise _needs_ax()  # Fusion will ask to pause its jobs; fail before closing anything

    s = _Session(pid, deadline=time.monotonic() + timeout)
    if log is not None:
        s.follow_log(log, from_start=False)

    if wait_uploads:
        # Before touching any document, so a failed wait leaves Fusion as it was.
        _wait_for_uploads(s, pid, upload_timeout, queue_path)
        s.deadline = time.monotonic() + timeout

    closed = _close_documents(pid, discard_unsaved, close_timeout)
    jobs = bool(closed["has_active_jobs"])
    if jobs and not macos.ax_trusted():
        raise _needs_ax()

    assistant = _await_assistant_panel(s, pid, log)
    s.deadline = time.monotonic() + timeout
    _run_exit(s, pid, probe_timeout)

    upload_dialog: Optional[dict] = None
    force_stop: Optional[dict] = None
    exit_seen = exit_now = False
    shutdown_at: Optional[float] = None  # when quit saw the log close
    while True:
        until = shutdown_at + EXIT_AFTER_SHUTDOWN if shutdown_at is not None else None
        ev = s.next_event(until=until)
        if ev is None:
            crashed = any(e.kind == "crashed" for e in s.log_events)
            if shutdown_at is not None and exit_now and not crashed:
                # Fusion shut down cleanly, every document already closed, and
                # only its process is left, hung in its own exit.
                force_stop = _force_stop(s, pid, shutdown_at)
                break
            if exit_seen or shutdown_at is not None:
                raise LifecycleError(
                    "exit_hung",
                    f"Fusion (pid {pid}) started shutting down but did not finish: "
                    + ("its log closed without the normal shutdown sequence"
                       if shutdown_at is not None else "its log never closed")
                    + ", and the process is still running.",
                    "Tell the user what `last_log_lines` show. quit stops a Fusion only after a "
                    "complete, clean shutdown; this one is not, so it was left running.",
                    pid=pid, last_log_lines=s.last_log_lines())
            dialogs = [d.to_dict() for d in s.blocking_dialogs()] if macos.ax_trusted() else []
            raise LifecycleError(
                "quit_timeout",
                f"Fusion (pid {pid}) was still running {timeout:.0f}s after its Exit command.",
                "Tell the user what `dialogs` show and let them answer. Never kill Fusion.",
                pid=pid, exit_started=exit_seen, dialogs=dialogs, windows=macos.window_titles(pid),
                last_log_lines=s.last_log_lines())
        if ev.source == "proc_exit":
            break
        for le in s.new_log_events():
            if le.kind == "exit_requested":
                exit_seen = True
            elif le.kind == "exit_now":
                exit_now = True
            elif le.kind == "log_closed" and shutdown_at is None:
                shutdown_at = time.monotonic()
            elif le.kind == "shutdown_cancelled":
                raise LifecycleError(
                    "shutdown_cancelled",
                    "Fusion's exit was cancelled (someone pressed Cancel in 'Cannot close until "
                    "jobs in progress complete'). Fusion is still running.",
                    "Ask the user before quitting again; `quit` answers Pause jobs, which keeps "
                    "the uploads queued.", pid=pid)
        if upload_dialog is None and macos.ax_trusted():
            for d in s.blocking_dialogs():
                if d.kind == UPLOAD_KIND:
                    upload_dialog = {
                        "dialog": "Cannot close until jobs in progress complete",
                        "jobs_remaining": next((t for t in d.texts if t.startswith("Jobs remaining")), None),
                        "answered": "Pause jobs",
                    }
                    if not macos.press(pid, UPLOAD_PAUSE_ID):
                        raise LifecycleError(
                            "dialog_answer_failed",
                            "Fusion asks to pause its upload jobs but 'Pause jobs' could not be pressed.",
                            "Ask the user to click Pause jobs (it keeps the uploads queued).",
                            pid=pid)

    s.new_log_events()  # the lines Fusion wrote while shutting down
    all_events = s.log_events
    crashed = [e.line[:300] for e in all_events if e.kind == "crashed"]
    log_closed = any(e.kind == "log_closed" for e in all_events)
    dumps, dump_incomplete = _await_crash_dumps(s, crashes, pid)
    reports = crashes.reports_for(pid, log)
    queue_after = fs.read_upload_queue(queue_path) if queue_path else []
    verified = {
        "process_gone": True,
        "log_closed_cleanly": log_closed if log is not None else None,
        "new_crash_reports": reports,
        "upload_queue_before": len(queue_before),
        "upload_queue_after": len(queue_after),
    }
    if force_stop is not None:
        # The signal, not Fusion, may have made these; they are recorded, not an error.
        force_stop["crash_reports"] = reports
        force_stop["crash_dumps"] = [asdict(d) for d in dumps]
    elif dumps or reports or crashed:
        raise LifecycleError(
            "crash_report_created",
            "Fusion is gone, but it crashed on the way out: Autodesk's crash reporter "
            + ("was still writing a report when quit stopped waiting." if dump_incomplete
               else "wrote a report."),
            "Tell the user; the report is under ~/Library/Application Support/Autodesk/CER.",
            pid=pid, verified=verified, crash_lines=crashed,
            crash_dumps=[asdict(d) for d in dumps])
    if log is not None and not log_closed:
        raise LifecycleError(
            "unclean_exit", "Fusion is gone, but its log did not record a normal shutdown.",
            "Tell the user; Fusion may offer recovered documents on its next launch.",
            pid=pid, verified=verified, last_log_lines=s.last_log_lines())
    return {
        "status": "ok",
        "pid": pid,
        "seconds": round(time.monotonic() - t0, 1),
        "closed_documents": [d["name"] for d in closed["closed"]],
        "discarded_changes": [{k: d[k] for k in ("name", "verdict", "changed") if k in d}
                              for d in closed["closed"] if d["would_lose_changes"]],
        "uploads_pending_at_quit": jobs,
        "upload_dialog": upload_dialog,
        "upload_queue_kept": [q.to_dict() for q in queue_after],
        "assistant_panel": assistant,
        "force_stopped": force_stop is not None,
        **({"force_stop": force_stop} if force_stop is not None else {}),
        "verified": verified,
        "log": str(log) if log else None,
    }


def _await_assistant_panel(s: _Session, pid: int, log: Optional[Path]) -> dict:
    """Wait until the Autodesk Assistant panel's web content has loaded, or
    there is no panel to wait for.

    Exiting while that web view still loads deadlocks Fusion's process exit.
    The panel appears about a second after the default document and loads in
    a few more, so a quit right after launch meets it. Read after a
    main-thread bridge call, the log shows Fusion's UI callbacks whole.
    Past ASSISTANT_WAIT, quit goes on and says so: a hang after a clean
    shutdown is still recovered by `_force_stop`.
    """
    if log is None:
        return {"state": "unknown", "waited_s": 0.0, "note": "Fusion's log was not found."}
    t0 = time.monotonic()
    events = fs.LogFollower(log, from_start=True).read_new_events()
    state = fs.assistant_panel_state(events)
    until = t0 + ASSISTANT_WAIT
    s.deadline = max(s.deadline, until)
    while state in fs.ASSISTANT_PENDING:
        ev = s.next_event(until=until)
        if ev is None:
            return {"state": state, "waited_s": round(time.monotonic() - t0, 1),
                    "note": f"The Assistant panel did not report it had loaded within "
                            f"{ASSISTANT_WAIT:.0f}s; quit went on."}
        if ev.source == "proc_exit":
            raise LifecycleError("fusion_exited", f"Fusion (pid {pid}) exited before its Exit command.",
                                 "Tell the user.", pid=pid, last_log_lines=s.last_log_lines())
        events += s.new_log_events()
        state = fs.assistant_panel_state(events)
    return {"state": state, "waited_s": round(time.monotonic() - t0, 1)}


def _signal(pid: int, sig: int) -> None:
    os.kill(pid, sig)


def _force_stop(s: _Session, pid: int, shutdown_at: float) -> dict:
    """Stop a Fusion that shut down cleanly but hangs in its process exit.

    Only reached when every document was closed, the log holds the normal
    shutdown sequence through `AppLogMgr::get()->shutdown()`, and the process
    outlived EXIT_AFTER_SHUTDOWN. SIGTERM first, SIGKILL if it is ignored;
    each waits on the process-exit event under a deadline.
    """
    shutdown_lines = [e.line[:300] for e in s.log_events
                      if e.kind in ("exit_requested", "exit_now", "log_closed")]
    hung_for = round(time.monotonic() - shutdown_at, 1)
    signals = []
    for sig, name, wait in ((signal.SIGTERM, "SIGTERM", TERM_WAIT), (signal.SIGKILL, "SIGKILL", KILL_WAIT)):
        if pid not in s.macos.running_pids():
            break
        _signal(pid, sig)
        signals.append(name)
        until = time.monotonic() + wait
        s.deadline = max(s.deadline, until)
        while True:
            ev = s.next_event(until=until)
            if ev is None or ev.source == "proc_exit":
                break
        if ev is not None:
            return {"signals": signals, "seconds_after_shutdown": hung_for,
                    "shutdown_lines": shutdown_lines}
    if pid not in s.macos.running_pids():
        return {"signals": signals, "seconds_after_shutdown": hung_for,
                "shutdown_lines": shutdown_lines}
    raise LifecycleError(
        "force_stop_failed",
        f"Fusion (pid {pid}) shut down cleanly but hung in its exit, and it survived "
        f"{' and '.join(signals)}.",
        "Tell the user: the process is stuck below what a signal can reach. Nothing is open in it.",
        pid=pid, signals=signals, shutdown_lines=shutdown_lines)


def _await_crash_dumps(s: _Session, crashes: fs.CrashWatch, pid: int) -> tuple[list, bool]:
    """Wait until every crash dump of `pid` that has started is finished, or
    CRASH_REPORT_WAIT passes. Returns (dumps, whether one is unfinished)."""
    dumps = crashes.dumps_for(pid)
    if all(d.finished for d in dumps):
        return dumps, False
    until = time.monotonic() + CRASH_REPORT_WAIT
    s.deadline = max(s.deadline, until)
    s.watch(crashes.dump_log_path, "crash_dump")
    while not all(d.finished for d in dumps):
        if s.next_event(until=until) is None:
            return dumps, True
        dumps = crashes.dumps_for(pid)
    return dumps, False


def _wait_for_uploads(s: _Session, pid: int, upload_timeout: float, queue_path: Optional[Path]) -> None:
    """Wait until Fusion reports no active jobs, re-checking on each upload log event."""
    deadline = time.monotonic() + upload_timeout
    last_status = None
    while True:
        if not _run_in_fusion(_JOBS_CODE, 30.0)["has_active_jobs"]:
            return
        while True:
            remaining = deadline - time.monotonic()
            ev = None
            if remaining > 0:
                try:
                    ev = s.events.get(timeout=remaining)
                except queue.Empty:
                    ev = None
            if ev is None:
                pending = fs.read_upload_queue(queue_path) if queue_path else []
                raise LifecycleError(
                    "uploads_pending",
                    f"Fusion still had upload jobs after {upload_timeout:.0f}s, so it was not quit "
                    "and no document was closed.",
                    "Run quit without --wait-uploads: Fusion pauses the jobs and resumes them on "
                    "its next launch.",
                    pid=pid, queue=[q.to_dict() for q in pending], last_upload_log_line=last_status)
            if ev.source == "proc_exit":
                raise LifecycleError("fusion_exited", "Fusion exited while waiting for uploads.", pid=pid)
            upload_evs = [e for e in s.new_log_events() if e.kind.startswith("upload_")]
            reasons = [e for e in upload_evs if e.kind in UPLOAD_REASON_KINDS]
            if reasons:
                last_status = reasons[-1].line[:300]
            if upload_evs:
                break
