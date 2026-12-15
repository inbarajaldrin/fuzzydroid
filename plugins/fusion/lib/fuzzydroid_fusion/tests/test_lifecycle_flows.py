"""`launch` and `quit` end to end, against a fake Fusion, on each platform.

The fake stands in for the bridge add-in (ping and its commands), the
process (start, exit events), the app log and crash reporter files, and the
accessibility layer (dialogs, button presses, activation). Every test runs
once against the macOS platform module and once against the Windows one,
except the few that model what only one platform's Fusion does: the fake
replaces their system calls, and the real `launch` and `quit` code
runs unchanged on top, with each platform's own constants (force-stop steps,
whether a launch needs the desktop). Force-stops are recorded by the fake,
never sent.

The accessibility fake models what an answer changes: which radio button of
"Active Sessions Exceeded" is chosen, which table row is selected, and what
Continue then does, so a test sees the session `launch` would really end.
"""
import json
import os
import threading
import time
from datetime import datetime

import pytest

from fuzzydroid_fusion.core import addins, bridge, desktop, lifecycle, macos, windows
from fuzzydroid_fusion.core import fusion_state as fs
from fuzzydroid_fusion.core.desktop import Dialog, Event
from tests.test_lifecycle import ASSISTANT_SEQUENCE, REAL_LINES

PID = 4242
OTHER_PID = 777
OTHER_USER_PID = 888  # a Fusion another user of this computer runs
INSTALLED = os.path.realpath("/plugins/fusion/1.1.0/addin/fusion_bridge")
SIG = "0123456789abcdef0123456789abcdef01234567"
BOOT = ["addins_start", "bridge_addin_running", "addins_end", "startup_complete", "default_document_ready"]
# A Fusion that has been up a few seconds: its Assistant panel has loaded.
STARTUP = BOOT + ASSISTANT_SEQUENCE
SHUTDOWN = ["exit_requested", "exit_now", "log_closed"]


class FakeWatcher:
    def __init__(self, world, events):
        self.world = world
        self.events = events
        if world.events is None:
            world.events = events

    def watch_exit(self, pid):
        if pid == OTHER_PID:  # launch waits on a declined duplicate start's exit
            self.world.other_exits = self.events
            return self.world.other_fusion and not self.world.duplicate_exits_first
        self.world.events = self.events  # the session watching Fusion
        return self.world.running

    def watch_path(self, path, tag):
        self.world.watched.append((path, tag))
        if tag in self.world.unwatchable:
            raise self.world.unwatchable[tag]
        hook = self.world.on_watch.get(tag)
        if hook:
            hook()


class World:
    """One fake Fusion install, its files and its running process."""

    def __init__(self, tmp_path, platform):
        self.P = platform
        self.support = tmp_path / "Autodesk Fusion 360"
        self.cer = tmp_path / "CER"
        self.config = tmp_path / "config"
        self.log = self.support / "USER" / "logs" / "AppLogFile20260101T120000.log"
        # Where Fusion logs a start until it knows the user (fs.pre_sign_in_log_dir).
        self.pre_log = tmp_path / "Neutron Platform" / "logs" / "AppLogFile20260101T115950.log"
        self.running = False
        self.events = None
        self.watched = []
        self.on_watch = {}
        self.unwatchable = {}  # tag -> the OSError watching it raises
        # Bridge
        self.bridge_up = False
        self.protocol = 2
        # The folder of the add-in copy that serves, and the installed copy's
        # (the AddIns link's target the state file names; None: no state file).
        self.addin_path = INSTALLED
        self.installed = INSTALLED
        # The add-in code the serving copy runs, and the installed files' fingerprint.
        self.running_code = "0123456789abcdef"
        self.installed_code = "0123456789abcdef"
        self.startup = False
        self.startup_after_pings = None
        self.pings = 0
        self.main_thread_blocked = False
        self.calls = []
        # Fusion state
        self.docs = [{"name": "Untitled", "modified": False, "saved": False, "active": True}]
        self.verdicts = [{"name": "Untitled", "modified": False, "verdict": "unchanged", "changed": [],
                          "would_lose_changes": False}]
        self.verdicts_at_close = None
        self.close_reply = None
        self.exit_reply = {"found": True, "executed": True}
        self.has_active_jobs = False
        # Accessibility
        self.visible = []
        self.off_space = []
        self.pressed = []
        self.activations = 0
        self.selected = []
        self.fusion_took_focus = False
        self.focus_restores = []
        self.other_fusion = False  # a second Fusion process runs here
        self.duplicate = False     # ...and all it shows is "Fusion is already open"
        self.duplicate_exits_on_no = True
        self.duplicate_exits_first = False  # ...and it exits before launch can answer it
        self.other_user_fusion = False      # another user of this computer runs Fusion
        self.other_exits = None
        # "Active Sessions Exceeded": the radio button chosen, the row selected,
        # and the session Continue suspended.
        self.chosen = None
        self.option_sticks = True   # pressing a radio button chooses it
        self.row_unchooses = False  # selecting a row clears the chosen option
        self.selected_row = None
        self.suspended = None
        self.on_continue = lambda: None
        self.on_exit = self.shut_down
        self.on_close = lambda: None
        # Force-stop steps quit runs; `ends_on` says which ones end the process.
        self.signals = []
        self.ends_on = set(platform.STOP_STEPS)
        self.log_at_exit = None

    # ── files ──
    def write_log(self, *kinds, raw=(), path=None):
        path = path or self.log
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a") as fh:
            for k in kinds:
                fh.write(REAL_LINES[k] + "\n")
            for line in raw:
                fh.write(line + "\n")

    def write_pre_log(self, *kinds):
        """Lines of the sign-in phase, logged before Fusion knows the user."""
        self.write_log(*kinds, path=self.pre_log)

    def earlier_fusion(self, last_write):
        """The log an earlier Fusion here left, last written at `last_write` (epoch)."""
        log = self.support / "USER" / "logs" / "AppLogFile20251231T090000.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(REAL_LINES["addins_start"] + "\n")
        os.utime(log, (last_write, last_write))

    def push(self, source, tag=""):
        self.events.put(Event(source, tag=tag))

    def dump_lines(self, pid, report_id, stop=True):
        folder = self.cer / SIG / report_id
        lines = ["[01/01/26 12:00:00] info     ================= senddmp started =================",
                 f"[01/01/26 12:00:00] info     Setting key SP/PID, value {pid} (maxCount 1)",
                 f"[01/01/26 12:00:00] info     generating crash log in folder {folder}"]
        if stop:
            lines.append("[01/01/26 12:00:01] info     ================= senddmp stopped =================")
        self.cer.mkdir(parents=True, exist_ok=True)
        with open(self.cer / "senddmp.log", "a") as fh:
            fh.write("\n".join(lines) + "\n")
        folder.mkdir(parents=True, exist_ok=True)
        (self.cer / "sandbox" / report_id).mkdir(parents=True, exist_ok=True)
        return folder

    # ── process ──
    def start(self):
        """What a normal Fusion start leaves behind by the time launch looks."""
        self.running = True
        self.write_log(*STARTUP)
        self.bridge_up = True
        self.startup = True
        return PID

    def shut_down(self):
        self.write_log(*SHUTDOWN)
        self.running = False
        self.push("path", "log")
        self.push("proc_exit", str(PID))

    def signal(self, s, pid, sig):
        assert (s.P, pid) == (self.P, PID)
        self.signals.append(sig)
        if sig in self.ends_on:
            self.running = False
            self.push("proc_exit", str(PID))

    def later(self, seconds, *kinds):
        """Fusion writes these log lines a moment from now (e.g. a web view finishing its load)."""
        def write():
            self.write_log(*kinds)
            self.push("path", "log")
        threading.Timer(seconds, write).start()

    def activate(self, pid):
        self.activations += 1
        self.visible += self.off_space
        self.off_space = []

    def press(self, pid, identifier):
        if pid == OTHER_PID:
            self.pressed.append((OTHER_PID, identifier))
            if identifier == lifecycle.DUPLICATE_DECLINE_ID and self.duplicate_exits_on_no:
                self.other_fusion = self.duplicate = False
                self.other_exits.put(Event("proc_exit", tag=str(OTHER_PID)))
            return True
        self.pressed.append(identifier)
        if any(identifier in d.options for d in self.visible):
            if self.option_sticks:
                self.chosen = identifier
            return True  # a radio button: pressed, the dialog stays
        if identifier == lifecycle.SESSIONS_CONTINUE_ID and not (self.chosen == SUSPEND_ID and self.selected_row):
            return True  # Fusion ignores Continue until an option (and for suspend, a row) is chosen
        before = len(self.visible)
        self.visible = [d for d in self.visible if identifier not in d.buttons]
        if identifier == lifecycle.UPLOAD_PAUSE_ID:
            self.shut_down()
        if identifier == lifecycle.SESSIONS_CONTINUE_ID:
            self.suspended = self.selected_row
            self.on_continue()
        if identifier == lifecycle.RECOVERY_CLOSE_ID:
            self.main_thread_blocked = False  # the modal window held Fusion's main thread
        return len(self.visible) < before

    def focus_restore(self, mark, pid):
        self.focus_restores.append((mark, pid))
        return self.fusion_took_focus

    def select(self, pid, identifier, text):
        """Select the row whose first cell shows `text` exactly, as select_row does."""
        self.selected.append((identifier, text))
        for d in self.visible:
            if d.kind == lifecycle.SESSIONS_KIND and identifier == lifecycle.SESSIONS_TABLE_ID:
                rows = [r for r in d.rows(3) if r[0] == text]
                if rows:
                    self.selected_row = rows[0]
                    if self.row_unchooses:
                        self.chosen = None
                    return True
        return False

    def is_selected(self, pid, identifier):
        return self.chosen == identifier

    # ── bridge ──
    def send(self, cmd, timeout=None):
        name = cmd["cmd"]
        self.calls.append(name)
        if not self.bridge_up:
            return {"status": "error", "error": "fusion_not_running" if not self.running
                    else "bridge_not_loaded", "message": "no bridge"}
        if name == "ping":
            self.pings += 1
            pong = {"status": "ok", "bridge": "fusion_bridge", "pid": PID,
                    "startup_complete": self.startup}
            if self.protocol is not None:
                pong["protocol"] = self.protocol
            if self.addin_path is not None:
                pong["addin_path"] = self.addin_path
            if self.running_code is not None:
                pong["addin_fingerprint"] = self.running_code
            if self.pings == self.startup_after_pings and not self.startup:
                # Fusion finishes starting just after this answer: the add-in
                # hears startupCompleted and rewrites its discovery file.
                self.startup = True
                self.push("path", "config")
            return pong
        if self.main_thread_blocked:
            time.sleep(0.02)
            return {"status": "error", "error": "bridge_timeout", "cancelled": True, "message": "late"}
        if name == "exec_python":
            code = cmd["code"]
            if code == lifecycle._STATE_CODE:
                out = {"pid": PID, "startup_complete": self.startup, "has_active_jobs": self.has_active_jobs,
                       "offline": False, "documents": self.docs, "active_product": "DesignProductType",
                       "viewport": True, "workspace": "FusionSolidEnvironment"}
            elif code == lifecycle._EXIT_CODE:
                out = self.exit_reply
                self.log_at_exit = self.log.read_text() if self.log.exists() else ""
                if out.get("executed"):
                    self.on_exit()
            elif code == lifecycle._JOBS_CODE:
                out = {"has_active_jobs": self.has_active_jobs}
            else:
                raise AssertionError("unexpected code")
            return {"status": "ok", "output": json.dumps(out) + "\n"}
        if name == "record_baselines":
            return {"status": "ok", "documents": [{"name": d["name"], "recorded": True} for d in self.docs]}
        if name == "model_changes":
            return {"status": "ok", "documents": [dict(v) for v in self.verdicts]}
        if name == "close_documents":
            self.on_close()
            if self.close_reply is not None:
                return self.close_reply
            verdicts = [dict(v) for v in (self.verdicts_at_close or self.verdicts)]
            risk = [v for v in verdicts if v["would_lose_changes"]]
            if risk and not cmd["discard_unsaved"]:
                return {"status": "ok", "refused": risk, "closed": [], "failed": [], "has_active_jobs": False}
            self.docs = []
            return {"status": "ok", "refused": [], "closed": verdicts, "failed": [],
                    "has_active_jobs": self.has_active_jobs}
        raise AssertionError(f"unexpected command {name}")


SUSPEND_ID = "QTApplication.QTSessionBlockedStartup.SessionDialogBody.RadioButton0"
EXIT_ID = "QTApplication.QTSessionBlockedStartup.SessionDialogBody.RadioButton3"
# A stale session of this computer: it was last active a minute before the
# Fusion that left it stopped writing its log.
STALE = ("DESKTOP-THIS", "1/1/2026 1:07 PM", "1/1/2026 5:49 PM")
STALE_LOG_END = datetime(2026, 1, 1, 17, 50, 7).timestamp()
# A session of another computer, in use.
LAB = ("LAB-PC", "1/2/2026 9:00 AM", "1/2/2026 2:30 PM")


def sessions_dialog(*rows):
    """Fusion's "Active Sessions Exceeded", as UI Automation reads it."""
    return Dialog(
        kind=lifecycle.SESSIONS_KIND,
        texts=["Active Sessions Exceeded", "There are more active sessions running than are allowed "
               "for this user account. \nTo continue, select one of the following options:"],
        buttons={"QTApplication.QTSessionBlockedStartup.SessionDialogFooter.SecondaryButton": "Check again",
                 lifecycle.SESSIONS_CONTINUE_ID: "Continue"},
        options={SUSPEND_ID: "Suspend Fusion on the computer selected below and continue on this computer.",
                 EXIT_ID: "Exit Fusion now and cancel this session."},
        headers=["System Name", "Open since", "Last activity"],
        cells=[c for row in rows for c in row])


def blocked_by_sessions(world, *rows, earlier_log_end=STALE_LOG_END):
    """A Fusion start that stops at "Active Sessions Exceeded" until Continue.
    An earlier Fusion here left its log, last written at `earlier_log_end`."""
    if earlier_log_end is not None:
        world.earlier_fusion(earlier_log_end)
    world.running = True
    world.write_log("addins_start")
    world.visible = [sessions_dialog(*rows)]

    def resume():
        world.write_log("bridge_addin_running", "addins_end", "startup_complete", "default_document_ready")
        world.bridge_up = world.startup = True
        world.push("path", "config")
    world.on_continue = resume
    world.on_watch["config"] = lambda: world.push("window")  # the dialog opens once launch watches
    return PID


def duplicate_prompt():
    """The task dialog a second Fusion start shows, as UI Automation reads it."""
    return Dialog(kind=lifecycle.DUPLICATE_KIND,
                  texts=["Multiple instances are not supported.",
                         "Are you sure you want to launch another Fusion instance?"],
                  buttons={"2": "Cancel", "1": "Launch", "Close": "Close"})


def recovery_dialog():
    return Dialog(kind=lifecycle.RECOVERY_KIND, texts=["Recovered Documents"],
                  buttons={lifecycle.RECOVERY_CLOSE_ID: "Close"}, cells=["plate v1", "x", "y"])


APPS = {macos: macos.FusionApp("/Applications/Autodesk Fusion.app", macos.FUSION_BUNDLE_ID),
        windows: windows.FusionApp(r"C:\Users\u\AppData\Local\Autodesk\webdeploy\production"
                                   r"\0123abcd\FusionLauncher.exe")}


@pytest.fixture(params=[macos, windows], ids=["macos", "windows"])
def world(request, tmp_path, monkeypatch):
    P = request.param
    w = World(tmp_path, P)
    w.ui = True  # this process may read and press Fusion's dialogs
    monkeypatch.setattr(lifecycle, "_platform", lambda: P)
    monkeypatch.setattr(fs, "FUSION_SUPPORT", w.support)
    monkeypatch.setattr(fs, "CER_DIR", w.cer)
    monkeypatch.setattr(bridge, "_config_dir", lambda: w.config)
    monkeypatch.setattr(addins, "installed_folder", lambda state=None: w.installed)
    monkeypatch.setattr("fuzzydroid_fusion.core.addin_install.fingerprint", lambda folder: w.installed_code)
    monkeypatch.setattr(bridge, "send_command", w.send)
    monkeypatch.setattr(bridge, "resolve_endpoint", lambda verify=True: {"transport": "uds", "path": "s"})
    monkeypatch.setattr(P, "resolve_app", lambda: APPS[P])
    monkeypatch.setattr(P, "open_in_background", lambda app, timeout: w.start())
    monkeypatch.setattr(P, "launch_date", lambda pid: time.time() - 5)
    monkeypatch.setattr(P, "activate", w.activate)
    monkeypatch.setattr(P, "focus_mark", lambda: "foreground at start")
    monkeypatch.setattr(P, "focus_restore", w.focus_restore)
    monkeypatch.setattr(P, "window_titles", lambda pid: [lifecycle.DUPLICATE_TITLE]
                        if pid == OTHER_PID and w.duplicate else ["Autodesk Fusion"])
    monkeypatch.setattr(P, "parent_pid", lambda pid: 4000)
    monkeypatch.setattr(P, "ui_access", lambda pid=None: w.ui)
    monkeypatch.setattr(P, "ui_access_error", lambda pid=None: (
        "no_ui_access", "this process cannot reach Fusion's dialogs", "grant it"))
    monkeypatch.setattr(P, "dialogs", lambda pid: list(w.visible) if pid == PID
                        else [duplicate_prompt()] if w.duplicate else [])
    monkeypatch.setattr(P, "press", w.press)
    monkeypatch.setattr(P, "select_row", w.select)
    monkeypatch.setattr(P, "is_selected", w.is_selected)
    monkeypatch.setattr(P, "computer_names", lambda: {"DESKTOP-THIS", "desktop-this.example.com"})
    monkeypatch.setattr(P, "running_pids", lambda: ([PID] if w.running else []) + ([OTHER_PID] if w.other_fusion else []))
    # Fusion processes of every user of this computer
    monkeypatch.setattr(lifecycle, "fusion_pids", lambda: P.running_pids() + (
        [OTHER_USER_PID] if w.other_user_fusion else []))
    monkeypatch.setattr(P, "Watcher", lambda events: FakeWatcher(w, events))
    monkeypatch.setattr(P, "watch_new_windows", lambda pid, events: True)
    monkeypatch.setattr(lifecycle, "_stop_process", w.signal)  # no test ever stops a real process
    return w


def running(world, *log_kinds):
    """A Fusion that is already up when the command starts."""
    world.running = True
    world.bridge_up = True
    world.startup = True
    world.write_log(*log_kinds)
    return world


def _serves_tcp(world, monkeypatch):
    """Fusion runs an older add-in, which serves TCP: no command reaches it."""
    real = world.send

    def send(cmd, timeout=None):
        world.calls.append(cmd["cmd"])
        if cmd["cmd"] == "ping":
            return {"status": "error", "error": "bridge_serves_tcp", "pid": PID,
                    "message": "older add-in", "remedy": "File > Exit, then setup"}
        return real(cmd, timeout)
    monkeypatch.setattr(bridge, "send_command", send)


def error_of(fn, **kw):
    with pytest.raises(lifecycle.LifecycleError) as exc:
        fn(**kw)
    return exc.value


# ── launch ──────────────────────────────────────────────────────────────────


class TestLaunch:
    def test_an_older_add_in_serving_tcp_is_typed_at_once(self, world, monkeypatch):
        running(world, *STARTUP)
        _serves_tcp(world, monkeypatch)
        t0 = time.monotonic()
        e = error_of(lifecycle.launch, timeout=30)
        assert e.code == "bridge_serves_tcp" and "File > Exit" in e.remedy
        assert time.monotonic() - t0 < 5 and world.running

    def test_fresh_start(self, world):
        r = lifecycle.launch(timeout=10)
        assert (r["status"], r["pid"], r["launched"], r["brought_forward"]) == ("ok", PID, True, False)
        assert r["documents"][0]["name"] == "Untitled"
        assert r["baselines"] == [{"name": "Untitled", "recorded": True}]
        assert world.activations == 0

    def test_focus_fusion_took_is_given_back(self, world):
        world.fusion_took_focus = True  # Windows lets Fusion activate itself when no one types
        r = lifecycle.launch(timeout=10)
        assert r["focus_returned"] is True
        assert world.focus_restores == [("foreground at start", PID)]

    def test_focus_is_left_alone_when_launch_brought_fusion_forward(self, world, monkeypatch):
        def start():
            world.start()
            world.write_log("recovery_dialog_pending")
            world.off_space = [recovery_dialog()]
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        world.fusion_took_focus = True
        r = lifecycle.launch(timeout=10)
        assert (r["brought_forward"], r["focus_returned"], world.focus_restores) == (True, False, [])

    def test_fresh_start_without_any_log(self, world, monkeypatch):
        monkeypatch.setattr(world, "write_log", lambda *a, **k: None)
        r = lifecycle.launch(timeout=10)
        assert r["status"] == "ok" and r["documents"]

    def test_fresh_start_with_reworded_log(self, world, monkeypatch):
        def start():
            world.running = True
            world.write_log(raw=["20260101T120001 I .1 Add-ins done (new wording)",
                                 "20260101T120002 I .1 Ready (new wording)"])
            world.bridge_up = True
            world.startup_after_pings = 1
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert r["status"] == "ok"
        assert ("config" in [t for _, t in world.watched])

    def test_adopts_fusion_whose_addin_was_started_by_hand(self, world):
        running(world, "addins_start", "addins_end", "startup_complete")  # no "Running Add-In" line
        r = lifecycle.launch(timeout=10)
        assert (r["status"], r["launched"]) == ("ok", False)

    def test_startup_without_the_bridge_is_addin_not_loaded(self, world, monkeypatch):
        def start():
            world.running = True
            world.write_log("addins_start", "addins_end", "startup_complete")
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        t0 = time.monotonic()
        assert error_of(lifecycle.launch, timeout=30).code == "addin_not_loaded"
        assert time.monotonic() - t0 < 5

    def test_startup_with_only_idle_copies_names_why(self, world, monkeypatch):
        idle = ("20260101T120001 W .1 Fusion Bridge: idle: this copy (/old/fusion_bridge) is not "
                "the installed add-in (/new/fusion_bridge); Fusion still lists it")

        def start():
            world.running = True
            world.write_log("addins_start")
            with open(world.log, "a") as fh:
                fh.write(idle + "\n")
            world.write_log("addins_end", "startup_complete")
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        e = error_of(lifecycle.launch, timeout=30)
        assert e.code == "addin_not_loaded" and e.details["idle_copies"] == [idle]

    def test_startup_without_a_state_file_is_setup_required(self, world, monkeypatch):
        world.installed = None

        def start():
            world.running = True
            world.write_log("addins_start", "addins_end", "startup_complete")
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        e = error_of(lifecycle.launch, timeout=30)
        assert e.code == "setup_required" and "setup workflow" in e.remedy

    @pytest.mark.parametrize("serving", ["/plugins/fusion/1.0.0/addin/fusion_bridge", None],
                             ids=["an earlier install", "a copy whose ping reports no addin_path"])
    def test_a_bridge_served_by_another_copy_is_refused(self, world, serving):
        running(world, *STARTUP)
        world.addin_path = serving
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "bridge_not_installed_copy"
        assert (e.details["addin_path"], e.details["installed_path"]) == (serving, INSTALLED)
        assert INSTALLED in e.message and (serving or "reports no `addin_path`") in e.message
        assert "fzd-fusion quit" in e.remedy and "setup workflow" in e.remedy
        assert "exec_python" not in world.calls  # no command ran through that copy

    def test_quit_works_through_another_copy(self, world):
        running(world, *STARTUP)
        world.addin_path = "/plugins/fusion/1.0.0/addin/fusion_bridge"
        assert lifecycle.quit(timeout=10)["status"] == "ok"

    def test_a_running_fusion_with_older_addin_code_needs_a_restart(self, world):
        """Setup replaced the installed files after this Fusion loaded the add-in."""
        running(world, *STARTUP)
        world.installed_code = "fedcba9876543210"
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "bridge_restart_required"
        assert e.remedy.startswith("Run `fzd-fusion quit`, then `fzd-fusion launch`")
        assert (e.details["running_fingerprint"], e.details["installed_fingerprint"]) == (
            "0123456789abcdef", "fedcba9876543210")
        assert "exec_python" not in world.calls  # no command ran on the older code
        world.installed_code = world.running_code
        assert lifecycle.launch(timeout=10)["status"] == "ok"

    def test_an_addin_older_than_fingerprints_needs_a_restart(self, world):
        running(world)
        world.protocol, world.running_code = None, None
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "bridge_restart_required" and "reports no fingerprint" in e.message

    def test_recovered_documents_closed_without_focus_change(self, world, monkeypatch):
        def start():
            world.start()
            world.write_log("recovery_dialog_pending")
            world.visible = [recovery_dialog()]
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert world.pressed == [lifecycle.RECOVERY_CLOSE_ID]
        assert r["recovered_documents"]["answered"] == "Close"
        assert (r["brought_forward"], world.activations) == (False, 0)

    @pytest.mark.parametrize("world", [macos], indirect=True, ids=["macos"])
    def test_macos_waits_past_the_home_tab_for_its_default_document(self, world, monkeypatch):
        # Fusion on macOS logs its Home tab's "End of Launch" a few seconds before
        # CreateNewDocTask ends; until then there is no document to work in or record.
        world.docs = []

        def start():
            world.running = True
            world.write_log("addins_start", "bridge_addin_running", "addins_end", "startup_complete",
                            "home_tab_opened")
            world.bridge_up = world.startup = True

            def default_document():
                world.docs = [{"name": "Untitled", "modified": False, "saved": False, "active": True}]
                world.write_log("default_document_ready")
                world.push("path", "log")
            threading.Timer(0.3, default_document).start()
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert [d["name"] for d in r["documents"]] == ["Untitled"] and r["design_active"] is True
        assert r["baselines"] == [{"name": "Untitled", "recorded": True}]
        assert "notes" not in r

    @pytest.mark.parametrize("world", [windows], indirect=True, ids=["windows"])
    def test_recovery_waits_for_the_first_document_when_fusion_starts_at_home(self, world, monkeypatch):
        # Fusion on Windows logs that it will offer Recovered Documents, opens its
        # Home tab and no document, and shows the window only when a document opens.
        world.docs = []

        def start():
            world.running = True
            world.write_log("addins_start", "bridge_addin_running", "addins_end", "recovery_dialog_pending",
                            "startup_complete",
                            raw=["20260101T120017 I .704 [SingleBrowserHomeTabController] End of Launch. "
                                 "launchPoint=HomeTab"])
            world.bridge_up = world.startup = True
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        t0 = time.monotonic()
        r = lifecycle.launch(timeout=30)
        assert time.monotonic() - t0 < 5  # neither the default-document wait nor the timeout
        assert r["recovered_documents"]["answered"] is None
        assert "first document opens" in r["recovered_documents"]["note"]
        assert (r["brought_forward"], world.activations, world.pressed) == (False, 0, [])
        assert "notes" not in r

    def test_recovery_on_another_space_brings_fusion_forward_once(self, world, monkeypatch):
        def start():
            world.start()
            world.write_log("recovery_dialog_pending")
            world.off_space = [recovery_dialog()]
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert (r["brought_forward"], world.activations) == (True, 1)
        assert world.pressed == [lifecycle.RECOVERY_CLOSE_ID]

    def test_blocked_main_thread_is_reported_without_focus_change(self, world):
        running(world)
        world.main_thread_blocked = True
        e = error_of(lifecycle.launch, timeout=0.5)
        assert e.code == "main_thread_blocked"
        assert world.activations == 0

    def test_a_dialog_on_the_main_thread_is_named(self, world):
        running(world)
        world.main_thread_blocked = True
        world.visible = [Dialog(kind="QTSignIn", texts=["Sign in"], buttons={"x.ok": "OK"})]
        e = error_of(lifecycle.launch, timeout=5)
        assert e.code == "blocked_by_dialog" and e.details["dialogs"][0]["texts"] == ["Sign in"]

    def test_bridge_answers_but_startup_never_completes(self, world):
        running(world)
        world.startup = False
        assert error_of(lifecycle.launch, timeout=0.3).code == "startup_incomplete"

    def test_fusion_exits_while_starting(self, world, monkeypatch):
        def start():
            world.running = True
            world.on_watch["config"] = lambda: world.push("proc_exit", str(PID))
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        assert error_of(lifecycle.launch, timeout=10).code == "fusion_exited"

    def test_no_default_document_is_a_note(self, world, monkeypatch):
        monkeypatch.setattr(lifecycle, "DEFAULT_DOCUMENT_WAIT", 0.2)
        world.docs = []

        def start():
            world.start()
            world.log.write_text("".join(REAL_LINES[k] + "\n" for k in BOOT[:-1]))
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert "opened no default document" in r["notes"][0]

    def test_a_cold_launch_without_the_desktop(self, world):
        world.ui = False
        if world.P.LAUNCH_NEEDS_DESKTOP:  # Windows: Fusion would start where nobody sees it
            e = error_of(lifecycle.launch, timeout=10)
            assert e.code == "no_ui_access" and "`launch` must start Fusion" in e.message
            assert not world.running
        else:  # macOS: Launch Services starts it in the user's session
            assert lifecycle.launch(timeout=10)["launched"] is True

    def test_adopting_without_the_desktop_needs_no_dialog_access(self, world):
        running(world, *STARTUP)
        world.ui = False
        assert lifecycle.launch(timeout=10)["launched"] is False

    def test_a_blocked_main_thread_without_dialog_access_is_typed(self, world):
        running(world)
        world.main_thread_blocked = True
        world.ui = False
        e = error_of(lifecycle.launch, timeout=5)
        assert e.code == "no_ui_access" and "must answer" in e.message

    def test_a_stale_session_of_this_computer_is_suspended(self, world, monkeypatch):
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: blocked_by_sessions(world, STALE))
        r = lifecycle.launch(timeout=10)
        assert r["suspended_stale_session"] == {"system": "DESKTOP-THIS", "opened": "1/1/2026 1:07 PM",
                                                "last_activity": "1/1/2026 5:49 PM"}
        assert world.suspended == list(STALE)  # the row Continue acted on
        assert world.pressed == [SUSPEND_ID, lifecycle.SESSIONS_CONTINUE_ID]
        assert world.selected == [(lifecycle.SESSIONS_TABLE_ID, "DESKTOP-THIS")]
        assert r["status"] == "ok" and world.activations == 0

    def test_this_computer_is_found_among_others(self, world, monkeypatch):
        mine = ("desktop-this", *STALE[1:])
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: blocked_by_sessions(
            world, LAB, mine))
        r = lifecycle.launch(timeout=10)
        assert r["suspended_stale_session"]["system"] == "desktop-this"
        assert world.suspended == list(mine)

    def test_a_dialog_shown_before_the_window_watch_is_answered(self, world, monkeypatch):
        def start():
            pid = blocked_by_sessions(world, STALE)
            world.on_watch.pop("config")  # no window event: the dialog was up before the watch began
            return pid
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        t0 = time.monotonic()
        r = lifecycle.launch(timeout=5)
        assert r["suspended_stale_session"]["system"] == "DESKTOP-THIS" and time.monotonic() - t0 < 3

    def refused(self, world, monkeypatch, *rows, **kw):
        """launch meets "Active Sessions Exceeded" and must answer nothing."""
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: blocked_by_sessions(
            world, *rows, **kw))
        t0 = time.monotonic()
        e = error_of(lifecycle.launch, timeout=30)
        assert e.code == "active_sessions_exceeded" and time.monotonic() - t0 < 5
        assert world.pressed == [] and world.selected == [] and world.suspended is None
        return e

    def test_a_session_of_another_computer_is_never_answered(self, world, monkeypatch):
        e = self.refused(world, monkeypatch, LAB)
        assert "LAB-PC, last active 1/2/2026 2:30 PM" in e.message
        assert "LAB-PC" in e.remedy and "may be in use" in e.remedy

    def test_two_rows_with_this_computers_name_are_never_answered(self, world, monkeypatch):
        e = self.refused(world, monkeypatch, STALE, ("desktop-this", "1/1/2026 2:00 PM", "1/1/2026 4:00 PM"))
        assert "2 of them carry this computer's name" in e.message

    def test_the_same_name_in_another_domain_is_another_computer(self, world, monkeypatch):
        e = self.refused(world, monkeypatch, ("desktop-this.example.org", *STALE[1:]))
        assert "none of them is this computer" in e.message

    def test_a_session_active_after_the_last_fusion_here_stopped_is_never_answered(self, world, monkeypatch):
        # Listed under this computer's name, but still active after the last Fusion
        # here stopped writing its log: another computer of the same name may use it.
        e = self.refused(world, monkeypatch, ("DESKTOP-THIS", "1/1/2026 1:07 PM", "1/1/2026 9:30 PM"))
        assert "stopped writing its log" in e.message

    def test_without_an_earlier_log_here_nothing_is_answered(self, world, monkeypatch):
        e = self.refused(world, monkeypatch, STALE, earlier_log_end=None)
        assert "no earlier Fusion on this computer" in e.message

    def test_rows_without_readable_names_are_never_answered(self, world, monkeypatch):
        e = self.refused(world, monkeypatch, ("", "", ""))
        assert "none of them is this computer" in e.message

    def test_a_fusion_of_another_user_here_keeps_the_session(self, world, monkeypatch):
        world.other_user_fusion = True
        e = self.refused(world, monkeypatch, STALE)
        assert e.details["other_fusion_pids"] == [OTHER_USER_PID]

    def test_this_computers_session_is_left_alone_while_another_fusion_runs_here(self, world):
        running(world, "addins_start")  # Fusion asks while it signs in, before its add-ins run
        world.other_fusion = True
        world.bridge_up = False
        world.visible = [sessions_dialog(STALE)]
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "multiple_fusion_processes" and world.pressed == []
        assert f"pid {PID}, {OTHER_PID}" in e.message and e.details["pids"] == [PID, OTHER_PID]

    def test_a_duplicate_start_is_declined_when_adopting(self, world):
        running(world, *STARTUP)
        world.other_fusion = world.duplicate = True
        r = lifecycle.launch(timeout=10)
        assert (r["status"], r["launched"], r["pid"]) == ("ok", False, PID)
        assert r["declined_duplicate_start"] == {"pid": OTHER_PID, "parent": 4000}
        assert world.pressed == [(OTHER_PID, lifecycle.DUPLICATE_DECLINE_ID)]

    def test_a_duplicate_that_exits_by_itself_is_not_reported_as_declined(self, world):
        running(world, *STARTUP)
        world.other_fusion = world.duplicate = world.duplicate_exits_first = True
        r = lifecycle.launch(timeout=10)
        assert r["status"] == "ok" and r["declined_duplicate_start"] is None
        assert world.pressed == []

    def test_a_duplicate_start_while_launch_waits_is_declined(self, world):
        running(world, *STARTUP)

        def race():  # the Startup folder starts Fusion again just after launch adopted it
            world.other_fusion = world.duplicate = True
        world.on_watch["config"] = race
        r = lifecycle.launch(timeout=10)
        assert r["declined_duplicate_start"] == {"pid": OTHER_PID, "parent": 4000}
        assert world.pressed == [(OTHER_PID, lifecycle.DUPLICATE_DECLINE_ID)]

    def test_a_duplicate_start_racing_a_stale_session_is_declined_first(self, world, monkeypatch):
        def start_and_race():
            pid = blocked_by_sessions(world, STALE)
            world.other_fusion = world.duplicate = True  # the Startup folder starts Fusion too
            return pid
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start_and_race())
        r = lifecycle.launch(timeout=10)
        assert r["declined_duplicate_start"] == {"pid": OTHER_PID, "parent": 4000}
        assert r["suspended_stale_session"]["system"] == "DESKTOP-THIS"
        assert world.pressed == [(OTHER_PID, lifecycle.DUPLICATE_DECLINE_ID), SUSPEND_ID,
                                 lifecycle.SESSIONS_CONTINUE_ID]

    def test_a_second_fusion_that_is_not_a_duplicate_start_is_never_touched(self, world):
        running(world, *STARTUP)
        world.other_fusion = True  # a full second Fusion, not the prompt
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "multiple_fusion_processes" and e.details["pids"] == [PID, OTHER_PID]
        assert world.pressed == [] and world.other_fusion

    def test_a_declined_duplicate_that_stays_is_typed(self, world, monkeypatch):
        monkeypatch.setattr(lifecycle, "DUPLICATE_EXIT_WAIT", 0.2)
        running(world, *STARTUP)
        world.other_fusion = world.duplicate = True
        world.duplicate_exits_on_no = False
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "duplicate_start_hung" and world.other_fusion

    def test_a_suspend_option_that_cannot_be_found_is_typed(self, world, monkeypatch):
        def no_suspend_option():
            pid = blocked_by_sessions(world, STALE)
            world.visible[0].options = {EXIT_ID: "Exit Fusion now and cancel this session."}
            return pid
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: no_suspend_option())
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "dialog_answer_failed" and "suspend option" in e.message
        assert world.pressed == []

    def test_a_suspend_option_that_does_not_stay_chosen_is_typed(self, world, monkeypatch):
        world.option_sticks = False  # the press reports success, but the option is not chosen
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: blocked_by_sessions(world, STALE))
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "dialog_answer_failed" and "suspend option could not be chosen" in e.message
        assert lifecycle.SESSIONS_CONTINUE_ID not in world.pressed and world.suspended is None

    def test_an_option_cleared_by_the_row_selection_is_typed(self, world, monkeypatch):
        world.row_unchooses = True
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: blocked_by_sessions(world, STALE))
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "dialog_answer_failed" and "no longer chosen" in e.message
        assert lifecycle.SESSIONS_CONTINUE_ID not in world.pressed

    def test_a_row_that_cannot_be_selected_is_typed(self, world, monkeypatch):
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: blocked_by_sessions(world, STALE))
        monkeypatch.setattr(world.P, "select_row", lambda pid, identifier, text: False)
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "dialog_answer_failed" and "row of DESKTOP-THIS" in e.message
        assert lifecycle.SESSIONS_CONTINUE_ID not in world.pressed

    def test_an_unwatchable_folder_is_typed(self, world):
        world.unwatchable["config"] = PermissionError(5, "access is denied", str(world.config))
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "state_file_unreadable" and "could not be watched" in e.message
        assert "deleted" not in e.message

    def test_a_platform_failure_is_typed(self, world, monkeypatch):
        def broken(pid):
            raise desktop.PlatformError("ui_automation_unavailable", "UI Automation could not be started",
                                        "Run the command again.")
        running(world, *STARTUP)
        monkeypatch.setattr(world.P, "dialogs", broken)
        e = error_of(lifecycle.launch, timeout=10)
        assert (e.code, e.remedy) == ("ui_automation_unavailable", "Run the command again.")

    def test_a_signed_out_fusion_is_sign_in_required(self, world, monkeypatch):
        def start():  # Fusion stops at its sign-in window; it logs only its sign-in phase
            world.running = True
            world.write_pre_log("sign_in_started", "sign_in_shown")
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        t0 = time.monotonic()
        e = error_of(lifecycle.launch, timeout=30)
        assert e.code == "sign_in_required" and time.monotonic() - t0 < 5
        assert "sign in to Autodesk" in e.remedy and "Never type credentials" in e.remedy
        assert "QTSignInDialog" in e.details["log_line"] and world.running

    def test_the_sign_in_log_is_followed_until_the_users_log_opens(self, world, monkeypatch):
        def start():
            world.running = True
            world.write_pre_log("sign_in_started")
            world.on_watch["config"] = signed_in
            return PID

        def signed_in():  # the login ends, and Fusion goes on in the user's log
            world.write_pre_log("signed_in")
            world.start()
            world.push("path", "logs_dir")
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert r["status"] == "ok" and r["documents"][0]["name"] == "Untitled"

    def test_a_user_who_signs_in_at_once_is_not_stopped(self, world, monkeypatch):
        def start():
            world.write_pre_log("sign_in_started", "sign_in_shown", "signed_in")
            return world.start()
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        assert lifecycle.launch(timeout=10)["status"] == "ok"

    def test_a_sign_in_that_never_ends_times_out_saying_so(self, world, monkeypatch):
        def start():
            world.running = True
            world.write_pre_log("sign_in_started")
            return PID
        monkeypatch.setattr(world.P, "open_in_background", lambda app, timeout: start())
        e = error_of(lifecycle.launch, timeout=0.5)
        assert e.code == "bridge_not_ready" and "still signing in" in e.message
        assert "login START" in e.details["last_log_lines"][-1]

    def test_half_written_upload_queue_is_typed(self, world):
        running(world)
        q = fs.upload_queue_path(world.log.parent.parent)
        q.parent.mkdir(parents=True)
        q.write_bytes('<?xml version="1.0"?><AutoSavedFileList><ID_1 QueueID="7"'.encode("utf-16"))
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "state_file_unreadable" and e.details["path"] == str(q)


# ── quit ────────────────────────────────────────────────────────────────────


def changed(name, verdict="changed", sections=("geometry",), id=None, saved=True):
    return {"name": name, "id": id or "id-of-" + name.replace(" ", "-"), "modified": True, "saved": saved,
            "verdict": verdict, "changed": list(sections), "would_lose_changes": True}


class TestQuit:
    def test_an_older_add_in_serving_tcp_is_typed_and_nothing_closes(self, world, monkeypatch):
        running(world, *STARTUP)
        _serves_tcp(world, monkeypatch)
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "bridge_serves_tcp" and "File > Exit" in e.remedy
        assert world.calls == ["ping"] and world.running

    def test_clean_quit(self, world):
        running(world, *STARTUP)
        r = lifecycle.quit(timeout=10)
        assert r["status"] == "ok" and r["closed_documents"] == ["Untitled"]
        assert r["discarded_changes"] == []
        assert r["verified"]["log_closed_cleanly"] is True
        assert r["verified"]["new_crash_reports"] == []

    def test_not_running(self, world):
        assert lifecycle.quit()["already_stopped"] is True

    def test_a_pan_only_document_closes_silently(self, world):
        running(world, *STARTUP)
        world.docs[0]["modified"] = True  # Fusion's flag after a camera move
        world.verdicts[0]["modified"] = True
        assert lifecycle.quit(timeout=10)["status"] == "ok"

    def test_a_model_change_refuses_before_anything_closes(self, world):
        running(world, *STARTUP)
        world.verdicts = [changed("bracket"), dict(world.verdicts[0])]
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "model_changed"
        assert [d["name"] for d in e.details["documents"]] == ["bracket"]
        assert e.details["documents"][0]["changed"] == ["geometry"]
        assert "--discard-unsaved" in e.remedy
        assert "close_documents" not in world.calls and world.running

    def test_the_refusal_offers_every_way_to_close(self, world):
        running(world, *STARTUP)
        world.verdicts = [changed("user design", verdict="unsaved_when_first_seen", sections=())]
        e = error_of(lifecycle.quit, timeout=10)
        assert "export_command" in e.remedy and "cloud" in e.remedy and "--discard-unsaved" in e.remedy
        assert "yourself" not in e.remedy  # the flag is open to whatever the user chooses
        [doc] = e.details["documents"]
        assert doc["export_command"].startswith("fzd-fusion --json export f3d --document-id ")
        assert doc["save_command"].startswith("fzd-fusion --json save --document-id ")

    def test_documents_of_one_name_get_commands_with_their_own_ids_and_files(self, world):
        """Two "Untitled" designs, or "Base v3" and "Base v7": each keeps its own changes."""
        running(world, *STARTUP)
        world.verdicts = [changed("Untitled", id="aaaaaaaa-1111", saved=False),
                          changed("Untitled", id="aaaaaaaa-2222", saved=False),
                          changed("Base v3", id="b3"), changed("Base v7", id="b7")]
        docs = error_of(lifecycle.quit, timeout=10).details["documents"]
        paths = [d["export_command"].split("--path ")[1] for d in docs]
        assert len(set(paths)) == 4 and all(p.startswith("outputs/") for p in paths)
        assert [d["export_command"].split("--document-id ")[1].split()[0] for d in docs] == [
            "aaaaaaaa-1111", "aaaaaaaa-2222", "b3", "b7"]
        assert all("--project <project> --name <name>" in d["save_command"] for d in docs[:2])
        assert all("--project" not in d["save_command"] for d in docs[2:])

    def test_a_document_name_never_reaches_a_shell_as_code(self, world):
        """The suggested commands are run as written: a document's name may
        hold anything, so none of it reaches them but plain characters."""
        running(world, *STARTUP)
        world.verdicts = [changed("a$(touch pwned) `id`; b & c | 'd' \"e\" %PATH% ^f", id="g1"),
                          changed("Bracket", id="x; rm -rf ~")]
        first, second = error_of(lifecycle.quit, timeout=10).details["documents"]
        for command in (first["save_command"], first["export_command"]):
            assert not set(command) & set("$`;&|'\"%^()"), command
        assert first["export_command"].endswith("--document-id g1 --path outputs/a_touch_pwned_id_b_c_d_e_PATH_f.f3d")
        assert second["save_command"] is None and second["export_command"] is None

    def test_a_file_name_is_kept_apart_from_documents_already_safe(self, world):
        """One "Untitled" was exported (unchanged now), the other was not: the
        changed one's .f3d must not take the name the first one's export uses."""
        running(world, *STARTUP)
        safe = dict(changed("Untitled", id="aaaaaaaa-1111", saved=False), verdict="unchanged",
                    would_lose_changes=False)
        world.verdicts = [safe, changed("Untitled", id="bbbbbbbb-2222", saved=False)]
        [doc] = error_of(lifecycle.quit, timeout=10).details["documents"]
        assert doc["export_command"].endswith("--path outputs/Untitled_bbbbbbbb.f3d")

    def test_an_unknown_modified_document_fails_safe(self, world):
        running(world, *STARTUP)
        world.verdicts = [changed("by hand", verdict="no_baseline", sections=())]
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "model_changed"
        assert "never recorded" in e.details["documents"][0]["note"]

    def test_a_document_modified_when_first_seen_is_explained(self, world):
        running(world, *STARTUP)
        world.verdicts = [changed("user design", verdict="unsaved_when_first_seen", sections=())]
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "model_changed"
        assert "before" in e.details["documents"][0]["note"]

    def test_discard_unsaved_closes_and_reports(self, world):
        running(world, *STARTUP)
        world.verdicts = [changed("scratch")]
        r = lifecycle.quit(timeout=10, discard_unsaved=True)
        assert r["discarded_changes"] == [{"name": "scratch", "verdict": "changed", "changed": ["geometry"]}]

    def test_a_change_between_check_and_close_refuses(self, world):
        running(world, *STARTUP)
        world.verdicts_at_close = [changed("Untitled")]
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "model_changed" and world.running

    def test_a_close_that_never_started_is_cancelled(self, world):
        running(world, *STARTUP)
        world.close_reply = {"status": "error", "error": "bridge_timeout", "cancelled": True, "message": "late"}
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "document_close_timeout" and e.details["cancelled"] is True
        assert "no document was closed" in e.message
        assert world.calls[-1] == "close_documents"  # no Exit after it

    def test_missing_exit_command_fails_at_once(self, world):
        running(world, *STARTUP)
        world.exit_reply = {"found": False, "executed": False}
        t0 = time.monotonic()
        assert error_of(lifecycle.quit, timeout=30).code == "exit_command_failed"
        assert time.monotonic() - t0 < 5

    def test_refused_exit_command_fails_at_once(self, world):
        running(world, *STARTUP)
        world.exit_reply = {"found": True, "executed": False}
        assert error_of(lifecycle.quit, timeout=30).code == "exit_command_failed"

    def test_upload_question_is_answered_with_pause(self, world):
        running(world, *STARTUP)
        world.has_active_jobs = True

        def exit_with_question():
            world.visible = [Dialog(kind=lifecycle.UPLOAD_KIND, texts=["Jobs remaining: 1"],
                                    buttons={lifecycle.UPLOAD_PAUSE_ID: "Pause jobs"})]
            world.push("window")
        world.on_exit = exit_with_question
        r = lifecycle.quit(timeout=10)
        assert world.pressed == [lifecycle.UPLOAD_PAUSE_ID]
        assert r["upload_dialog"]["answered"] == "Pause jobs"

    def test_upload_question_without_dialog_access_fails_before_closing(self, world):
        running(world, *STARTUP)
        world.has_active_jobs = True
        world.ui = False
        assert error_of(lifecycle.quit, timeout=10).code == "no_ui_access"
        assert "close_documents" not in world.calls and world.running

    def test_recovered_documents_shown_after_launch_is_closed_first(self, world):
        running(world, *STARTUP)
        world.visible = [recovery_dialog()]  # Windows shows it when the first document opens
        world.main_thread_blocked = True
        r = lifecycle.quit(timeout=10)
        assert world.pressed[0] == lifecycle.RECOVERY_CLOSE_ID
        assert r["recovered_documents"]["answered"] == "Close" and r["status"] == "ok"

    def test_two_fusions_are_never_quit(self, world):
        running(world, *STARTUP)
        world.other_fusion = True  # a second, full Fusion
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "multiple_fusion_processes" and e.details["pids"] == [PID, OTHER_PID]
        assert world.calls == [] and world.running and world.pressed == []

    def test_a_duplicate_start_is_declined_before_quitting(self, world):
        running(world, *STARTUP)
        world.other_fusion = world.duplicate = True
        r = lifecycle.quit(timeout=10)
        assert r["status"] == "ok" and r["declined_duplicate_start"] == {"pid": OTHER_PID, "parent": 4000}
        assert world.pressed[0] == (OTHER_PID, lifecycle.DUPLICATE_DECLINE_ID)

    def test_a_process_that_never_shuts_down_is_quit_timeout(self, world):
        running(world, *STARTUP)
        world.on_exit = lambda: None
        assert error_of(lifecycle.quit, timeout=0.3).code == "quit_timeout"
        assert world.signals == []


def hang_after(world, *kinds):
    """Fusion logs these shutdown lines, then its process never ends by itself."""
    def exit_then_hang():
        world.write_log(*kinds)
        world.push("path", "log")
    world.on_exit = exit_then_hang


class TestQuitAssistantPanel:
    def test_waits_for_a_loading_panel_before_exit(self, world):
        running(world, *BOOT, *ASSISTANT_SEQUENCE[:4])  # panel created, content loading
        world.on_close = lambda: world.later(0.3, "assistant_ready")
        r = lifecycle.quit(timeout=10)
        assert r["assistant_panel"]["state"] == "ready"
        assert r["assistant_panel"]["waited_s"] >= 0.2
        assert "panelReady" in world.log_at_exit  # Exit ran only after the panel loaded

    def test_quit_right_after_launch_waits_for_the_panel_to_appear_and_load(self, world):
        running(world, *BOOT)  # launch has returned; Fusion's UI callbacks have not run yet
        world.on_close = lambda: (world.later(0.1, *ASSISTANT_SEQUENCE[:2]),
                                  world.later(0.2, *ASSISTANT_SEQUENCE[2:4]),
                                  world.later(0.4, "assistant_ready"))
        r = lifecycle.quit(timeout=10)
        assert r["assistant_panel"]["state"] == "ready"
        assert "panelReady" in world.log_at_exit

    def test_a_loaded_panel_costs_no_wait(self, world):
        running(world, *STARTUP)
        assert lifecycle.quit(timeout=10)["assistant_panel"] == {"state": "ready", "waited_s": 0.0}

    def test_no_panel_scheduled_means_no_wait(self, world):
        running(world, *BOOT, "ui_ready", "assistant_ui_ready")
        world.write_log(raw=["20260101T120024 I .22453065 [AAInsights] applicationUIReady idle task: "
                             "common-hidden-AA-for-inisghts=false"])
        r = lifecycle.quit(timeout=10)
        assert r["assistant_panel"]["state"] == "not_scheduled" and r["assistant_panel"]["waited_s"] < 0.2

    def test_a_fusion_without_the_assistant_means_no_wait(self, world):
        running(world, *BOOT, "ui_ready")
        assert lifecycle.quit(timeout=10)["assistant_panel"]["state"] == "absent"

    def test_a_panel_that_never_loads_is_reported_after_the_deadline(self, world, monkeypatch):
        monkeypatch.setattr(lifecycle, "ASSISTANT_WAIT", 0.3)
        running(world, *BOOT, *ASSISTANT_SEQUENCE[:4])
        r = lifecycle.quit(timeout=10)
        assert r["assistant_panel"]["state"] == "loading"
        assert "did not report it had loaded" in r["assistant_panel"]["note"]


class TestQuitForceStop:
    @pytest.fixture(autouse=True)
    def short_waits(self, monkeypatch):
        monkeypatch.setattr(lifecycle, "EXIT_AFTER_SHUTDOWN", 0.3)
        monkeypatch.setattr(lifecycle, "TERM_WAIT", 0.3)
        monkeypatch.setattr(lifecycle, "KILL_WAIT", 0.3)

    def test_a_hang_after_a_clean_shutdown_is_force_stopped(self, world):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)
        r = lifecycle.quit(timeout=10)
        assert (r["status"], r["force_stopped"]) == ("ok", True)
        first = world.P.STOP_STEPS[0]  # macOS: SIGTERM; Windows: TerminateProcess
        assert world.signals == [first]
        fstop = r["force_stop"]
        assert fstop["signals"] == [first] and fstop["seconds_after_shutdown"] >= 0.3
        assert any("AppLogMgr::get()->shutdown()" in line for line in fstop["shutdown_lines"])
        assert r["closed_documents"] == ["Untitled"] and fstop["crash_reports"] == []

    def test_an_ignored_step_is_followed_by_the_next(self, world):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)
        world.ends_on = {world.P.STOP_STEPS[-1]}  # macOS: SIGTERM ignored, SIGKILL ends it
        r = lifecycle.quit(timeout=10)
        assert world.signals == list(world.P.STOP_STEPS)
        assert r["force_stop"]["signals"] == list(world.P.STOP_STEPS)

    def test_a_process_surviving_every_step_is_typed(self, world):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)
        world.ends_on = set()
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "force_stop_failed" and e.details["signals"] == list(world.P.STOP_STEPS)

    def test_the_steps_are_the_platforms_own(self, world):
        assert world.P.STOP_STEPS == {macos: ("SIGTERM", "SIGKILL"),
                                      windows: ("TerminateProcess",)}[world.P]

    def test_a_crash_report_the_force_stop_causes_is_recorded(self, world, monkeypatch):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)

        def signal_with_report(s, pid, sig):
            world.dump_lines(PID, "1796000000009")
            world.signal(s, pid, sig)
        monkeypatch.setattr(lifecycle, "_stop_process", signal_with_report)
        r = lifecycle.quit(timeout=10)
        assert r["status"] == "ok"
        assert r["force_stop"]["crash_reports"] == [f"{SIG}/1796000000009", "sandbox/1796000000009"]

    def test_a_step_that_fails_is_typed(self, world, monkeypatch):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)

        def denied(s, pid, sig):
            raise PermissionError(5, "Access is denied")
        monkeypatch.setattr(lifecycle, "_stop_process", denied)
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "force_stop_failed" and e.details["failed_step"] == world.P.STOP_STEPS[0]
        assert e.details["os_error"] == 5 and e.details["signals"] == [] and world.running

    def test_a_step_that_fails_because_fusion_just_ended_is_a_success(self, world, monkeypatch):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)

        def ended_meanwhile(s, pid, sig):
            world.running = False
            world.push("proc_exit", str(PID))
            raise ProcessLookupError(3, "No such process")
        monkeypatch.setattr(lifecycle, "_stop_process", ended_meanwhile)
        r = lifecycle.quit(timeout=10)
        assert (r["status"], r["force_stopped"], r["force_stop"]["signals"]) == ("ok", True, [])

    @pytest.mark.parametrize("lines", [["exit_requested", "exit_now"], ["exit_requested"],
                                       ["exit_requested", "log_closed"]])
    def test_a_hang_without_a_clean_shutdown_is_exit_hung_and_never_signalled(self, world, lines):
        running(world, *STARTUP)
        hang_after(world, *lines)
        e = error_of(lifecycle.quit, timeout=0.5)
        assert e.code == "exit_hung"
        assert world.signals == []

    def test_a_shutdown_with_a_crash_line_is_never_signalled(self, world):
        running(world, *STARTUP)
        hang_after(world, "exit_requested", "exit_now", "crashed", "log_closed")
        assert error_of(lifecycle.quit, timeout=0.5).code == "exit_hung"
        assert world.signals == []

    def test_outdated_bridge_is_refused(self, world):
        running(world, *STARTUP)
        world.protocol = 1
        assert error_of(lifecycle.quit, timeout=10).code == "bridge_outdated"
        assert world.running

    def test_log_deleted_while_followed_is_typed(self, world):
        running(world, *STARTUP)

        def exit_and_delete_log():
            world.log.unlink()
            world.running = False
            world.push("path", "log")
        world.on_exit = exit_and_delete_log
        assert error_of(lifecycle.quit, timeout=10).code == "state_file_unreadable"


class TestQuitCrashReports:
    def test_a_dump_still_being_written_is_awaited_and_attributed(self, world):
        running(world, *STARTUP)

        def crash():
            world.dump_lines(PID, "1796000000001", stop=False)
            world.running = False
            world.push("proc_exit", str(PID))

        def dumper_finishes():
            with open(world.cer / "senddmp.log", "a") as fh:
                fh.write("[01/01/26 12:00:05] info     ================= senddmp stopped =================\n")
            world.push("path", "crash_dump")
        world.on_exit = crash
        world.on_watch["crash_dump"] = dumper_finishes
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "crash_report_created" and "wrote a report" in e.message
        assert e.details["verified"]["new_crash_reports"] == [f"{SIG}/1796000000001", "sandbox/1796000000001"]
        assert e.details["crash_dumps"][0]["finished"] is True

    def test_a_dump_that_never_finishes_is_reported_after_the_wait(self, world, monkeypatch):
        monkeypatch.setattr(lifecycle, "CRASH_REPORT_WAIT", 0.2)
        running(world, *STARTUP)

        def crash():
            world.dump_lines(PID, "1796000000002", stop=False)
            world.running = False
            world.push("proc_exit", str(PID))
        world.on_exit = crash
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "crash_report_created" and "still writing" in e.message

    def test_another_apps_crash_report_is_not_fusions(self, world):
        running(world, *STARTUP)

        def other_app_crashes_then_fusion_exits():
            world.dump_lines(OTHER_PID, "1796000000003")
            world.shut_down()
        world.on_exit = other_app_crashes_then_fusion_exits
        r = lifecycle.quit(timeout=10)
        assert r["verified"]["new_crash_reports"] == []

    def test_a_report_holding_fusions_log_is_fusions(self, world):
        running(world, *STARTUP)

        def crash_without_dump_log():
            folder = world.cer / SIG / "1796000000004"
            folder.mkdir(parents=True)
            (folder / f"{world.log.name}.extra.zip").write_bytes(b"zip")
            world.shut_down()
        world.on_exit = crash_without_dump_log
        e = error_of(lifecycle.quit, timeout=10)
        assert e.details["verified"]["new_crash_reports"] == [f"{SIG}/1796000000004"]
