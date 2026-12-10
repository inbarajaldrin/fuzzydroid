"""`launch` and `quit` end to end, against a fake Fusion.

The fake stands in for the bridge add-in (ping and its commands), the
process (Launch Services, kqueue exit events), the app log and crash
reporter files, and accessibility (dialogs, button presses, activation).
The real `launch` and `quit` code runs unchanged on top of it. Signals are
recorded by the fake, never sent.
"""
import json
import signal
import threading
import time

import pytest

from fuzzydroid_fusion.core import bridge, lifecycle, macos
from fuzzydroid_fusion.core import fusion_state as fs
from tests.test_lifecycle import ASSISTANT_SEQUENCE, REAL_LINES

PID = 4242
OTHER_PID = 777
SIG = "0123456789abcdef0123456789abcdef01234567"
BOOT = ["addins_start", "bridge_addin_running", "addins_end", "startup_complete", "default_document_ready"]
# A Fusion that has been up a few seconds: its Assistant panel has loaded.
STARTUP = BOOT + ASSISTANT_SEQUENCE
SHUTDOWN = ["exit_requested", "exit_now", "log_closed"]


class FakeKqueue:
    def __init__(self, world, events):
        self.world = world
        world.events = events

    def watch_exit(self, pid):
        return self.world.running

    def watch_path(self, path, tag):
        self.world.watched.append((path, tag))
        hook = self.world.on_watch.get(tag)
        if hook:
            hook()


class World:
    """One fake Fusion install, its files and its running process."""

    def __init__(self, tmp_path):
        self.support = tmp_path / "Autodesk Fusion 360"
        self.cer = tmp_path / "CER"
        self.config = tmp_path / "config"
        self.log = self.support / "USER" / "logs" / "AppLogFile20260101T120000.log"
        self.running = False
        self.events = None
        self.watched = []
        self.on_watch = {}
        # Bridge
        self.bridge_up = False
        self.protocol = 2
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
        self.on_exit = self.shut_down
        self.on_close = lambda: None
        # Signals quit sends; `ends_on` says which one ends the process.
        self.signals = []
        self.ends_on = {signal.SIGTERM, signal.SIGKILL}
        self.log_at_exit = None

    # ── files ──
    def write_log(self, *kinds, raw=()):
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log, "a") as fh:
            for k in kinds:
                fh.write(REAL_LINES[k] + "\n")
            for line in raw:
                fh.write(line + "\n")

    def push(self, source, tag=""):
        self.events.put(macos.Event(source, tag=tag))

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

    def signal(self, pid, sig):
        assert pid == PID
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
        self.pressed.append(identifier)
        before = len(self.visible)
        self.visible = [d for d in self.visible if identifier not in d.buttons]
        if identifier == lifecycle.UPLOAD_PAUSE_ID:
            self.shut_down()
        return len(self.visible) < before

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


def recovery_dialog():
    return macos.Dialog(kind=lifecycle.RECOVERY_KIND, texts=["Recovered Documents"],
                        buttons={lifecycle.RECOVERY_CLOSE_ID: "Close"}, cells=["plate v1", "x", "y"])


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path)
    monkeypatch.setattr(lifecycle, "_require_macos", lambda: None)
    monkeypatch.setattr(fs, "FUSION_SUPPORT", w.support)
    monkeypatch.setattr(fs, "CER_DIR", w.cer)
    monkeypatch.setattr(bridge, "_config_dir", lambda: w.config)
    monkeypatch.setattr(bridge, "send_command", w.send)
    monkeypatch.setattr(bridge, "resolve_endpoint", lambda verify=True: {"transport": "uds", "path": "s"})
    monkeypatch.setattr(macos, "resolve_app", lambda: macos.FusionApp("/Applications/Autodesk Fusion.app",
                                                                       macos.FUSION_BUNDLE_ID))
    monkeypatch.setattr(macos, "running_pids", lambda: [PID] if w.running else [])
    monkeypatch.setattr(macos, "open_in_background", lambda app, timeout: w.start())
    monkeypatch.setattr(macos, "launch_date", lambda pid: time.time() - 5)
    monkeypatch.setattr(macos, "activate", w.activate)
    monkeypatch.setattr(macos, "window_titles", lambda pid: ["Autodesk Fusion"])
    monkeypatch.setattr(macos, "ax_trusted", lambda: True)
    monkeypatch.setattr(macos, "dialogs", lambda pid: list(w.visible))
    monkeypatch.setattr(macos, "press", w.press)
    monkeypatch.setattr(macos, "KqueueWatcher", lambda events: FakeKqueue(w, events))
    monkeypatch.setattr(macos, "watch_new_windows", lambda pid, events: True)
    monkeypatch.setattr(lifecycle, "_signal", w.signal)  # no test ever signals a real process
    return w


def running(world, *log_kinds):
    """A Fusion that is already up when the command starts."""
    world.running = True
    world.bridge_up = True
    world.startup = True
    world.write_log(*log_kinds)
    return world


def error_of(fn, **kw):
    with pytest.raises(lifecycle.LifecycleError) as exc:
        fn(**kw)
    return exc.value


# ── launch ──────────────────────────────────────────────────────────────────


class TestLaunch:
    def test_fresh_start(self, world):
        r = lifecycle.launch(timeout=10)
        assert (r["status"], r["pid"], r["launched"], r["brought_forward"]) == ("ok", PID, True, False)
        assert r["documents"][0]["name"] == "Untitled"
        assert r["baselines"] == [{"name": "Untitled", "recorded": True}]
        assert world.activations == 0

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
        monkeypatch.setattr(macos, "open_in_background", lambda app, timeout: start())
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
        monkeypatch.setattr(macos, "open_in_background", lambda app, timeout: start())
        t0 = time.monotonic()
        assert error_of(lifecycle.launch, timeout=30).code == "addin_not_loaded"
        assert time.monotonic() - t0 < 5

    def test_outdated_bridge(self, world):
        running(world)
        world.protocol = None
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "bridge_outdated" and "quit Fusion by hand" in e.remedy

    def test_recovered_documents_closed_without_focus_change(self, world, monkeypatch):
        def start():
            world.start()
            world.write_log("recovery_dialog_pending")
            world.visible = [recovery_dialog()]
            return PID
        monkeypatch.setattr(macos, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert world.pressed == [lifecycle.RECOVERY_CLOSE_ID]
        assert r["recovered_documents"]["answered"] == "Close"
        assert (r["brought_forward"], world.activations) == (False, 0)

    def test_recovery_on_another_space_brings_fusion_forward_once(self, world, monkeypatch):
        def start():
            world.start()
            world.write_log("recovery_dialog_pending")
            world.off_space = [recovery_dialog()]
            return PID
        monkeypatch.setattr(macos, "open_in_background", lambda app, timeout: start())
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
        world.visible = [macos.Dialog(kind="QTSignIn", texts=["Sign in"], buttons={"x.ok": "OK"})]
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
        monkeypatch.setattr(macos, "open_in_background", lambda app, timeout: start())
        assert error_of(lifecycle.launch, timeout=10).code == "fusion_exited"

    def test_no_default_document_is_a_note(self, world, monkeypatch):
        monkeypatch.setattr(lifecycle, "DEFAULT_DOCUMENT_WAIT", 0.2)
        world.docs = []

        def start():
            world.start()
            world.log.write_text("".join(REAL_LINES[k] + "\n" for k in BOOT[:-1]))
            return PID
        monkeypatch.setattr(macos, "open_in_background", lambda app, timeout: start())
        r = lifecycle.launch(timeout=10)
        assert "opened no default document" in r["notes"][0]

    def test_half_written_upload_queue_is_typed(self, world):
        running(world)
        q = fs.upload_queue_path(world.log.parent.parent)
        q.parent.mkdir(parents=True)
        q.write_bytes('<?xml version="1.0"?><AutoSavedFileList><ID_1 QueueID="7"'.encode("utf-16"))
        e = error_of(lifecycle.launch, timeout=10)
        assert e.code == "state_file_unreadable" and e.details["path"] == str(q)


# ── quit ────────────────────────────────────────────────────────────────────


def changed(name, verdict="changed", sections=("geometry",)):
    return {"name": name, "modified": True, "verdict": verdict, "changed": list(sections),
            "would_lose_changes": True}


class TestQuit:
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
        assert "export f3d" in e.remedy and "cloud" in e.remedy and "--discard-unsaved" in e.remedy
        assert "yourself" not in e.remedy  # the flag is open to whatever the user chooses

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
            world.visible = [macos.Dialog(kind=lifecycle.UPLOAD_KIND, texts=["Jobs remaining: 1"],
                                          buttons={lifecycle.UPLOAD_PAUSE_ID: "Pause jobs"})]
            world.push("ax_window")
        world.on_exit = exit_with_question
        r = lifecycle.quit(timeout=10)
        assert world.pressed == [lifecycle.UPLOAD_PAUSE_ID]
        assert r["upload_dialog"]["answered"] == "Pause jobs"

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
        assert world.signals == [signal.SIGTERM]
        fstop = r["force_stop"]
        assert fstop["signals"] == ["SIGTERM"] and fstop["seconds_after_shutdown"] >= 0.3
        assert any("AppLogMgr::get()->shutdown()" in line for line in fstop["shutdown_lines"])
        assert r["closed_documents"] == ["Untitled"] and fstop["crash_reports"] == []

    def test_sigterm_ignored_then_sigkill(self, world):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)
        world.ends_on = {signal.SIGKILL}
        r = lifecycle.quit(timeout=10)
        assert world.signals == [signal.SIGTERM, signal.SIGKILL]
        assert r["force_stop"]["signals"] == ["SIGTERM", "SIGKILL"]

    def test_a_process_surviving_both_signals_is_typed(self, world):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)
        world.ends_on = set()
        e = error_of(lifecycle.quit, timeout=10)
        assert e.code == "force_stop_failed" and e.details["signals"] == ["SIGTERM", "SIGKILL"]

    def test_a_crash_report_the_signal_causes_is_recorded(self, world, monkeypatch):
        running(world, *STARTUP)
        hang_after(world, *SHUTDOWN)

        def signal_with_report(pid, sig):
            world.dump_lines(PID, "1796000000009")
            world.signal(pid, sig)
        monkeypatch.setattr(lifecycle, "_signal", signal_with_report)
        r = lifecycle.quit(timeout=10)
        assert r["status"] == "ok"
        assert r["force_stop"]["crash_reports"] == [f"{SIG}/1796000000009", "sandbox/1796000000009"]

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
