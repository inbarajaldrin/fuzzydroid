"""Tests for the Fusion launch/quit logic that runs without Fusion.

Log lines and XML layouts follow real Fusion installs (2706.1.17 on macOS, 2707.1.23 on Windows),
with neutral names, ids and times.
"""
import socket
import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

from fuzzydroid_fusion.core import bridge, desktop, lifecycle
from fuzzydroid_fusion.core import fusion_state as fs

Q = "/Users/u/Library/Application Support/Autodesk/Autodesk Fusion 360/USER/W.login/Q/00000000.f3d"

REAL_LINES = {
    "addins_start": "20260101T120013 I .22453065 (total 25.297s diff 0.000s) PERF: finishingSetup - "
                    "Xl::ScriptManager::get().runScriptsOnStartup() START.",
    "bridge_addin_running": "20260101T120014 I .22453065 \t\t\tRunning Add-In Name:fusion_bridge Path:/Users/u/"
                            "Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns/fusion_bridge/"
                            "fusion_bridge.py Internal:0",
    "addins_end": "20260101T120015 I .22453065 (total 27.355s diff 2.058s) PERF: finishingSetup - "
                  "Xl::ScriptManager::get().runScriptsOnStartup() 2.0583 END.",
    "recovery_dialog_pending": "20260101T120015 I .22453065 ApplicationImpl::initialize - set show recovery document",
    "startup_complete": "20260101T120016 I .22453065 (total 31.259s diff 0.000s) PERF: StartupCompleteTask 2.4032 END.",
    "default_document_ready": "20260101T120023 I .22777179 (total 26.397s diff 0.000s) PERF: CreateNewDocTask "
                              "0.986455 END.",
    "exit_requested": "20260101T120008 I .21698424 UIApplication::executeExit",
    "upload_dialog_paused": "20260101T120005 I .1373468 Pause jobs in UploadShutdownDialog",
    "upload_dialog_closed": "20260101T120009 I .21698424 UploadShutdownDialog closed",
    "shutdown_cancelled": "20260101T120010 I .21698424 Cancel shut down process (1)",
    "exit_now": "20260101T120019 I .22453065 Exit now",
    "log_closed": "20260101T120020 I .22453065 AppLogMgr::get()->shutdown()",
    "crashed": "20260101T120011 E .21698424 Current Document/Asset information is as following when program "
               "got crashed:",
    "upload_on_delay": f"20260101T120007 I 21703711 [CFS] Cannot pick up item {Q} because it is on delay",
    "upload_not_reserved": "20260101T120004 W 1375888 [CFSUploader] Cannot reserve : Either the "
                           "currentHubId(hub0001) or hudId with file() is empty .",
    "upload_failed": "20260101T120004 W 1375888 [CFS] Upload failed for: /x/_part_a.f3d, count: 0, Reason: ",
    "ui_ready": "20260101T120024 I .22453065 [FlagsManager] waitForFlagContextDownloaded(StartupLiveUpdateHandler::"
                "applicationUIReady): flags already downloaded, invoking callback immediately (success=true)",
    "assistant_ui_ready": "20260101T120024 I .22453065 [AAInsights] applicationUIReady callback: flagsDownloaded=true",
    "assistant_scheduled": "20260101T120024 I .22453065 [AAInsights] applicationUIReady idle task: "
                           "common-hidden-AA-for-inisghts=true",
    "assistant_created": "20260101T120025 I .22453065 [ADP] PanelCreateAssistant window: %p36605166336",
    "assistant_ready": "20260101T120031 I 22453066 [AA] React app reported panelReady — userPrompt listener is "
                       "active",
    # The sign-in phase, logged under Neutron Platform/logs before Fusion knows the user.
    "sign_in_started": "20260101T120008 I .1 (total 15.616s diff 0.000s) PERF: "
                       "Ns::BaseAuth::globalInstance()->login START.",
    "sign_in_shown": "20260101T120009 I 2 Thread QTSignInDialog::CheckServerTimeMismatchThread has been "
                     "started",
    "signed_in": "20260101T120009 I .1 (total 16.900s diff 0.000s) PERF: "
                 "Ns::BaseAuth::globalInstance()->login 3.6708e-05 END.",
    "home_tab_opened": "20260101T120017 I .22453065 [SingleBrowserHomeTabController] End of Launch. "
                       "launchPoint=HomeTab",
}
# Fusion's UI-ready callbacks and the Assistant panel, in the order Fusion logs them.
ASSISTANT_SEQUENCE = ["ui_ready", "assistant_ui_ready", "assistant_scheduled", "assistant_created",
                      "assistant_ready"]


class TestClassifyLine:
    @pytest.mark.parametrize("kind,line", sorted(REAL_LINES.items()))
    def test_real_lines(self, kind, line):
        ev = fs.classify_line(line)
        assert ev is not None and ev.kind == kind
        assert ev.time == line[:15]

    def test_exit_command_counts_as_exit_request(self):
        ev = fs.classify_line("20260101T120018 I .22453065 Xl::CommandDefinition::execute_raw: ExitApplicationCommand")
        assert ev.kind == "exit_requested"

    def test_subtask_end_is_not_the_document_event(self):
        line = ("20260101T120023 I .22777179 (total 26.397s diff 0.857s) PERF: "
                "CreateNewDocTask-initializeCommand 0.9864 END.")
        assert fs.classify_line(line) is None

    def test_task_start_is_not_an_end(self):
        assert fs.classify_line("20260101T120021 I .2 (total 21.7s) PERF: StartupCompleteTask START.") is None
        assert fs.classify_line("20260101T120022 I .2 (total 25.4s) PERF: CreateNewDocTask START.") is None

    def test_preferences_dialog_line_is_not_the_jobs_dialog(self):
        line = "20260101T120008 I .21698424 OptionsUploadShutdownDialog: No files to upload, skipping upload"
        assert fs.classify_line(line) is None

    def test_other_upload_lines_are_activity(self):
        line = "20260101T120024 I 22825962 [CFS] Setting queue health status for queue ID : 72 to Good"
        assert fs.classify_line(line).kind == "upload_activity"

    def test_ordinary_line(self):
        assert fs.classify_line("20260101T120017 I 22453235 GET 200 https://example/status.json") is None

    @pytest.mark.parametrize("kind,line", [
        ("bridge_addin_running", "20260101T120014 I  .5096 \t\t\tRunning Add-In Name:fusion_bridge "
                                 "Path:C:/Users/u/AppData/Roaming/Autodesk/Autodesk Fusion 360/API/AddIns/"
                                 "fusion_bridge/fusion_bridge.py Internal:0"),
        ("addins_end", "20260101T120014 I  .5096 (total 2003.843s diff 4.028s) PERF: finishingSetup - "
                       "Xl::ScriptManager::get().runScriptsOnStartup() 4.02777 END."),
        ("startup_complete", "20260101T120016 I  .5096 (total 2008.673s diff 0.000s) PERF: "
                             "StartupCompleteTask 0.676028 END."),
        ("assistant_created", "20260101T120024 I  .5096 [ADP] PanelCreateAssistant window: %p263618"),
        ("assistant_ready", "20260101T120029 I   4304 [AA] React app reported panelReady - userPrompt "
                            "listener is active"),
        ("home_tab_opened", "20260101T120017 I   .704 [SingleBrowserHomeTabController] End of Launch. "
                            "launchPoint=HomeTab"),
    ])
    def test_windows_lines_are_the_same_events(self, kind, line):
        assert fs.classify_line(line).kind == kind


class TestStateFolders:
    def test_windows_keeps_them_under_local_appdata(self, monkeypatch):
        monkeypatch.setenv("LOCALAPPDATA", r"C:\Users\u\AppData\Local")
        assert fs.autodesk_support("win32") == Path(r"C:\Users\u\AppData\Local") / "Autodesk"

    def test_macos_keeps_them_under_application_support(self):
        assert fs.autodesk_support("darwin") == Path.home() / "Library" / "Application Support" / "Autodesk"


class TestAssistantPanelState:
    @pytest.mark.parametrize("seen,state", [
        ([], "ui_not_ready"),
        (ASSISTANT_SEQUENCE[:1], "absent"),
        (ASSISTANT_SEQUENCE[:2], "deciding"),
        (ASSISTANT_SEQUENCE[:3], "scheduled"),
        (ASSISTANT_SEQUENCE[:4], "loading"),
        (ASSISTANT_SEQUENCE, "ready"),
    ])
    def test_follows_fusions_sequence(self, seen, state):
        events = fs.scan_log(REAL_LINES[k] for k in seen)
        assert fs.assistant_panel_state(events) == state
        assert (state in fs.ASSISTANT_PENDING) is (state in ("ui_not_ready", "deciding", "scheduled", "loading"))

    def test_show_dockable_schedules_the_panel(self):
        line = ("20260101T120025 I .22453065 [AAInsights] showDockableAutodeskAssistant: insightsEnabled=false "
                "(createOnly=true)")
        assert fs.classify_line(line).kind == "assistant_scheduled"

    def test_an_idle_task_that_does_not_ask_for_the_panel(self):
        # The flag's other value, for a session that builds no Assistant panel.
        line = "20260101T120024 I .22453065 [AAInsights] applicationUIReady idle task: common-hidden-AA-for-inisghts=false"
        events = fs.scan_log([REAL_LINES["ui_ready"], REAL_LINES["assistant_ui_ready"], line])
        assert fs.assistant_panel_state(events) == "not_scheduled"


class TestLogFollower:
    def test_reads_only_complete_new_lines(self, tmp_path):
        log = tmp_path / "AppLogFile.log"
        log.write_text(REAL_LINES["exit_requested"] + "\n" + "20260101T1 partial")
        f = fs.LogFollower(log)
        assert [e.kind for e in f.read_new_events()] == ["exit_requested"]
        with open(log, "a") as fh:
            fh.write(" line\n" + REAL_LINES["log_closed"] + "\n")
        assert f.read_new_lines() == ["20260101T1 partial line", REAL_LINES["log_closed"]]
        assert f.read_new_lines() == []

    def test_crlf_lines_come_without_their_ending(self, tmp_path):
        # Fusion's Windows log ends each line CRLF; a CR can also arrive before its LF.
        log = tmp_path / "AppLogFile.log"
        log.write_bytes(REAL_LINES["exit_requested"].encode() + b"\r\npartial\r")
        f = fs.LogFollower(log)
        assert f.read_new_lines() == [REAL_LINES["exit_requested"]]
        with open(log, "ab") as fh:
            fh.write(b"\n")
        assert f.read_new_lines() == ["partial"]

    def test_from_end_skips_history(self, tmp_path):
        log = tmp_path / "AppLogFile.log"
        log.write_text(REAL_LINES["shutdown_cancelled"] + "\n")
        f = fs.LogFollower(log, from_start=False)
        with open(log, "a") as fh:
            fh.write(REAL_LINES["exit_now"] + "\n")
        assert [e.kind for e in f.read_new_events()] == ["exit_now"]

    def test_undecodable_bytes_do_not_break_reading(self, tmp_path):
        log = tmp_path / "AppLogFile.log"
        log.write_bytes(b"20260101T120006 I .1 OfflineFileCache: update g\x1b[\xff\xfeBeTA\n"
                        + REAL_LINES["log_closed"].encode() + b"\n")
        assert [e.kind for e in fs.LogFollower(log).read_new_events()] == ["log_closed"]


class TestSignInLog:
    def test_its_folder_sits_beside_fusions_support_folder(self, tmp_path):
        assert fs.pre_sign_in_log_dir(tmp_path / "Autodesk Fusion 360") == tmp_path / "Neutron Platform" / "logs"

    def test_newest_born_after(self, tmp_path):
        folder = tmp_path / "Neutron Platform" / "logs"
        folder.mkdir(parents=True)
        log = folder / "AppLogFile20260101T120000.log"
        log.write_text("x")
        assert fs.newest_pre_sign_in_log(tmp_path / "Autodesk Fusion 360") == log
        assert fs.newest_pre_sign_in_log(tmp_path / "Autodesk Fusion 360", born_after=time.time() + 60) is None

    def test_missing_folder(self, tmp_path):
        assert fs.newest_pre_sign_in_log(tmp_path / "Autodesk Fusion 360") is None

    def test_the_sign_in_window_needs_no_login_end_line(self):
        events = fs.scan_log([REAL_LINES["sign_in_started"], REAL_LINES["sign_in_shown"]])
        assert [e.kind for e in events] == ["sign_in_started", "sign_in_shown"]


class TestLastLogWrite:
    def test_newest_write_before_a_time(self, tmp_path):
        logs = tmp_path / "USER" / "logs"
        logs.mkdir(parents=True)
        for name, mtime in (("AppLogFile1.log", 1000.0), ("AppLogFile2.log", 2000.0), ("AppLogFile3.log", 3000.0)):
            (logs / name).write_text("x")
            import os
            os.utime(logs / name, (mtime, mtime))
        assert fs.last_log_write_before(2500.0, tmp_path) == 2000.0
        assert fs.last_log_write_before(500.0, tmp_path) is None


class TestNewestLog:
    def test_picks_newest_born_after(self, tmp_path):
        a = tmp_path / "USER1" / "logs"
        b = tmp_path / "USER2" / "logs"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        old = a / "AppLogFile20260101T120003.log"
        old.write_text("x")
        cut = time.time() + 0.01
        time.sleep(0.05)
        new = b / "AppLogFile20260101T120012.log"
        new.write_text("y")
        assert fs.newest_log(tmp_path) == new
        assert fs.newest_log(tmp_path, born_after=cut) == new
        assert fs.newest_log(tmp_path, born_after=time.time() + 60) is None
        assert fs.user_dir_of_log(new) == tmp_path / "USER2"


def _utf16(xml: str) -> bytes:
    return xml.encode("utf-16")


QUEUE_XML = (
    '<?xml version="1.0" encoding="UTF-16" standalone="no" ?>\n<AutoSavedFileList>\n    \n'
    '    <ID_00000000-0000-4000-8000-000000000001 AnalyticsReported="1" DocId="" '
    'ItemID="00000000-0000-4000-8000-000000000002" OriginalFile="/x/W.login/F/_part_a.e38b8570.f3d" '
    'QueueID="72" QueuePimOnly="0" QueuedTime="20260101T120001.436176" '
    'ReqInfo="{&quot;workflowId&quot;:&quot;save&quot;}">{queued}</ID_00000000-0000-4000-8000-000000000001>'
    '</AutoSavedFileList>\n'
)


class TestUploadQueue:
    def test_reads_fusion_utf16_queue(self, tmp_path):
        queued = tmp_path / "00000000.f3d"
        queued.write_bytes(b"f3d")
        path = tmp_path / "UploadQueuedFileList.xml"
        path.write_bytes(_utf16(QUEUE_XML.replace("{queued}", str(queued))))
        [q] = fs.read_upload_queue(path)
        assert q.queue_id == "72"
        assert q.original_file == "_part_a.e38b8570.f3d"
        assert q.queued_time == "20260101T120001.436176"
        assert q.queued_file_exists is True
        assert q.to_dict()["queued_file"] == str(queued)

    def test_missing_file_is_empty_queue(self, tmp_path):
        assert fs.read_upload_queue(tmp_path / "nope.xml") == []

    def test_empty_queue(self, tmp_path):
        path = tmp_path / "UploadQueuedFileList.xml"
        path.write_bytes(_utf16('<?xml version="1.0" encoding="UTF-16" ?>\n<AutoSavedFileList>\n</AutoSavedFileList>'))
        assert fs.read_upload_queue(path) == []

    def test_paths(self, tmp_path):
        assert fs.upload_queue_path(tmp_path) == tmp_path / "W.login" / "UploadQueuedFileList.xml"
        assert fs.recovery_list_path(tmp_path) == tmp_path / "CrashRecovery" / "AutoSavedFileList.xml"


class TestRecoveryList:
    def test_reads_and_sorts_newest_first(self, tmp_path):
        backup = tmp_path / "9f41.backup"
        backup.write_bytes(b"x")
        xml = (
            '<?xml version="1.0" encoding="UTF-16" standalone="no" ?>\n<AutoSavedFileList>\n'
            '  <ID_9f41 DocHubId="hub0001" DocHubName="Example Hub" DocIdentifier="FusionDocType" '
            'Fusion_PID="32801" Name="plate v1" SavedTime="20260101T120000" SourceFile="/x.f3d">\n'
            f'    <RecoveryPath>{backup}</RecoveryPath>\n  </ID_9f41>\n'
            '  <ID_0379 DocHubName="Example Hub" Name="bracket v4" SavedTime="20260101T120002">\n'
            f'    <RecoveryPath>{tmp_path / "gone.backup"}</RecoveryPath>\n  </ID_0379>\n'
            '</AutoSavedFileList>\n')
        path = tmp_path / "AutoSavedFileList.xml"
        path.write_bytes(_utf16(xml))
        docs = fs.read_recovery_list(path)
        assert [d.name for d in docs] == ["bracket v4", "plate v1"]
        assert [d.backup_exists for d in docs] == [False, True]
        assert docs[1].hub == "Example Hub"


class TestCrashReporter:
    def test_new_report_and_sandbox_entries_are_seen(self, tmp_path):
        sig = "796cb9cbe905a83de0c68bfe1a7ce61df5a887da"
        (tmp_path / sig / "1796764983450").mkdir(parents=True)
        (tmp_path / "sandbox" / "1796764983450").mkdir(parents=True)
        (tmp_path / "cache").mkdir()
        (tmp_path / "dialog.log").write_text("x")
        before = fs.cer_snapshot(tmp_path)
        assert before == {sig, f"{sig}/1796764983450", "sandbox/1796764983450"}
        assert fs.cer_new_entries(before, fs.cer_snapshot(tmp_path)) == []
        (tmp_path / sig / "1796765000000").mkdir()
        (tmp_path / "sandbox" / "1796765000000").mkdir()
        assert fs.cer_new_entries(before, fs.cer_snapshot(tmp_path)) == [
            f"{sig}/1796765000000", "sandbox/1796765000000"]

    def test_missing_folder(self, tmp_path):
        assert fs.cer_snapshot(tmp_path / "CER") == set()

    def test_senddmp_runs_carry_pid_folder_and_completion(self):
        lines = [
            "[01/01/26 12:00:00] info     ================= senddmp started =================",
            "[01/01/26 12:00:00] info     Setting key SP/PID, value 4242 (maxCount 1)",
            "[01/01/26 12:00:00] info     Get key SP/PID, index 0: \"4242\"",
            "[01/01/26 12:00:00] info     generating crash log in folder /x/CER/abc/1796000000001",
            "[01/01/26 12:00:01] info     ================= senddmp stopped =================",
            "[01/01/26 12:00:02] info     ================= senddmp started =================",
            "[01/01/26 12:00:02] info     Setting key SP/PID, value 777 (maxCount 1)",
        ]
        runs = fs.parse_senddmp(lines[:3])
        assert (runs[0].pid, runs[0].finished) == (4242, False)
        fs.parse_senddmp(lines[3:], runs)  # a later read continues the open run
        assert [(r.pid, r.report_id, r.finished) for r in runs] == [
            (4242, "1796000000001", True), (777, None, False)]

    def test_crash_watch_starts_at_the_end_of_the_dump_log(self, tmp_path):
        (tmp_path / "senddmp.log").write_text(
            "================= senddmp started =================\nSetting key SP/PID, value 1 (x)\n")
        watch = fs.CrashWatch.start(tmp_path)
        assert watch.dumps_for(1) == []

    def test_crash_watch_without_a_dump_log_yet(self, tmp_path):
        watch = fs.CrashWatch.start(tmp_path)
        (tmp_path / "senddmp.log").write_text(
            "================= senddmp started =================\nSetting key SP/PID, value 1 (x)\n")
        assert [d.pid for d in watch.dumps_for(1)] == [1]


class TestUnreadableStateFiles:
    def test_half_written_xml_is_typed(self, tmp_path):
        path = tmp_path / "UploadQueuedFileList.xml"
        path.write_bytes(_utf16(QUEUE_XML.replace("{queued}", "x"))[:120])
        with pytest.raises(fs.StateFileError) as exc:
            fs.read_upload_queue(path)
        assert exc.value.path == path and "half-written" in exc.value.reason

    def test_undecodable_xml_is_typed(self, tmp_path):
        path = tmp_path / "AutoSavedFileList.xml"
        path.write_bytes(b"\xff\xfe\x00")
        with pytest.raises(fs.StateFileError):
            fs.read_recovery_list(path)

    def test_following_a_missing_log_is_typed(self, tmp_path):
        with pytest.raises(fs.StateFileError):
            fs.LogFollower(tmp_path / "AppLogFile.log", from_start=False)

    def test_a_log_deleted_while_followed_is_typed(self, tmp_path):
        log = tmp_path / "AppLogFile.log"
        log.write_text("x\n")
        f = fs.LogFollower(log)
        log.unlink()
        with pytest.raises(fs.StateFileError):
            f.read_new_lines()

    def test_a_log_deleted_while_listed_is_skipped(self, tmp_path, monkeypatch):
        logs = tmp_path / "USER" / "logs"
        logs.mkdir(parents=True)
        (logs / "AppLogFile1.log").write_text("x")
        gone = logs / "AppLogFile2.log"
        real_glob = type(logs).glob

        def glob_then_delete(self, pattern):
            out = list(real_glob(self, pattern)) + [gone]
            return out
        monkeypatch.setattr(type(logs), "glob", glob_then_delete)
        assert fs.newest_log(tmp_path) == logs / "AppLogFile1.log"


class TestProcessList:
    def test_finds_only_the_fusion_app(self):
        out = (
            "  1400 /Users/u/Library/Application Support/Autodesk/webdeploy/production/b43a/Autodesk Fusion.app/"
            "Contents/Frameworks/ADP/ADPClientService.app/Contents/MacOS/ADPClientService -f x\n"
            " 56650 /Users/u/Library/Application Support/Autodesk/webdeploy/production/b43a/Autodesk Fusion.app/"
            "Contents/MacOS/Autodesk Fusion\n"
            "   999 /Users/u/Applications/Autodesk Fusion Service Utility.app/Contents/MacOS/Autodesk Fusion Service"
            " Utility\n"
            "   123 grep Autodesk Fusion\n"
            "  7 /x/Autodesk Fusion.app/Contents/MacOS/Autodesk Fusion -psn_0_123\n")
        assert lifecycle.parse_ps(out) == [7, 56650]

    def test_empty(self):
        assert lifecycle.parse_ps("") == []


class TestBridgeUnreachable:
    def test_on_macos_no_process_says_launch(self, monkeypatch):
        monkeypatch.setattr(lifecycle, "fusion_pids", lambda: [])
        monkeypatch.setattr(sys, "platform", "darwin")
        err = bridge.unreachable_error()
        assert err["error"] == "fusion_not_running"
        assert "fzd-fusion launch" in err["remedy"]
        assert "Shift+S" not in err["remedy"]

    def test_running_without_bridge_names_the_addin(self, monkeypatch):
        monkeypatch.setattr(lifecycle, "fusion_pids", lambda: [56650])
        err = bridge.unreachable_error()
        assert err["error"] == "bridge_not_loaded"
        assert err["pid"] == 56650
        assert "fusion_bridge" in err["remedy"]

    def test_on_windows_no_process_says_launch(self, monkeypatch):
        monkeypatch.setattr(lifecycle, "fusion_pids", lambda: [])
        monkeypatch.setattr(sys, "platform", "win32")
        assert "fzd-fusion launch" in bridge.unreachable_error()["remedy"]

    @pytest.mark.parametrize("pids", [[], [56650]])
    def test_where_launch_does_not_run_it_asks_the_user_to_start_fusion(self, monkeypatch, pids):
        monkeypatch.setattr(lifecycle, "fusion_pids", lambda: pids)
        monkeypatch.setattr(sys, "platform", "linux")
        err = bridge.unreachable_error()
        assert "launch" not in err["remedy"]  # launch runs on macOS and Windows
        assert "user" in err["remedy"]

    def test_send_command_uses_it(self, monkeypatch):
        monkeypatch.setattr(bridge, "resolve", lambda: (None, []))
        monkeypatch.setattr(lifecycle, "fusion_pids", lambda: [])
        assert bridge.ping()["error"] == "fusion_not_running"


class TestLifecycleError:
    def test_to_dict_is_typed(self):
        e = lifecycle.LifecycleError("uploads_pending", "still uploading", "quit without --wait-uploads",
                                     pid=1, queue=[])
        assert e.to_dict() == {"status": "error", "error": "uploads_pending", "message": "still uploading",
                               "remedy": "quit without --wait-uploads", "pid": 1, "queue": []}

    def test_an_unsupported_platform_is_refused(self, monkeypatch):
        monkeypatch.setattr(lifecycle.sys, "platform", "linux")
        with pytest.raises(lifecycle.LifecycleError) as exc:
            lifecycle.quit()
        assert exc.value.code == "unsupported_platform"
        assert "macOS and Windows" in exc.value.message

    def test_a_missing_platform_dependency_is_runtime_outdated(self, monkeypatch):
        monkeypatch.setattr(lifecycle.sys, "platform", "win32")
        monkeypatch.setitem(lifecycle._PLATFORMS, "win32", ("windows", ("a_module_that_is_not_installed",)))
        with pytest.raises(lifecycle.LifecycleError) as exc:
            lifecycle.launch()
        assert exc.value.code == "runtime_outdated"


class TestActiveSessions:
    NAMES = {"DESKTOP-THIS", "desktop-this.example.com"}

    @pytest.mark.parametrize("listed", ["DESKTOP-THIS", "desktop-this", " DESKTOP-THIS ", "Desktop-This.Example.com"])
    def test_this_computer_under_any_case(self, listed):
        assert lifecycle.same_computer(listed, self.NAMES)

    @pytest.mark.parametrize("listed", ["LAB-PC", "DESKTOP-THI", "desktop-this.local", "desktop-this.example.org",
                                        "", "  "])
    def test_another_computer(self, listed):
        assert not lifecycle.same_computer(listed, self.NAMES)

    def test_a_listed_domain_is_never_cut_away(self):
        names = {"ws01", "ws01.dept1.example.edu"}
        assert not lifecycle.same_computer("ws01.dept2.example.edu", names)

    def test_dots_in_a_display_name_are_not_a_domain(self):
        names = desktop.computer_names_from(display=["J.Smith iMac"], hosts=["j-smith-imac.local"])
        assert not lifecycle.same_computer("J.Doe-PC", names)
        assert not lifecycle.same_computer("J", names)
        assert lifecycle.same_computer("J.Smith iMac", names)

    def test_host_names_count_with_and_without_their_domain(self):
        names = desktop.computer_names_from(display=["Jo's MacBook Pro"], hosts=["jo-mbp.example.com", "jo-mbp.local"])
        assert names == {"Jo's MacBook Pro", "jo-mbp.example.com", "jo-mbp", "jo-mbp.local"}

    def test_a_truncated_netbios_name_is_not_this_computers(self, monkeypatch):
        # NetBIOS keeps 15 characters: -01 and -02 would both be listed as ENGR-LAB-WORKST.
        monkeypatch.setenv("COMPUTERNAME", "ENGR-LAB-WORKST")
        monkeypatch.setattr(socket, "gethostname", lambda: "ENGR-LAB-WORKSTATION-01")
        from fuzzydroid_fusion.core import windows
        names = windows.computer_names()
        assert names == {"ENGR-LAB-WORKSTATION-01"}
        assert not lifecycle.same_computer("ENGR-LAB-WORKST", names)

    def test_a_netbios_name_that_holds_the_whole_host_name_counts(self, monkeypatch):
        monkeypatch.setenv("COMPUTERNAME", "DESKTOP-THIS")
        monkeypatch.setattr(socket, "gethostname", lambda: "DESKTOP-THIS")
        from fuzzydroid_fusion.core import windows
        assert lifecycle.same_computer("desktop-this", windows.computer_names())


class TestStaleSession:
    """`stale_session_doubt`: a session under this computer's name is answered
    only if every reading of its last activity is before this Fusion started
    and no later than the last log an earlier Fusion here wrote."""

    @staticmethod
    def at(text):
        return datetime.strptime(text, "%m/%d/%Y %I:%M %p").timestamp()

    def session(self, last):
        return {"system": "DESKTOP-THIS", "opened": "1/1/2026 1:07 PM", "last_activity": last}

    def test_a_session_left_by_an_earlier_fusion_here(self):
        log_end = self.at("1/1/2026 5:50 PM") + 7
        assert lifecycle.stale_session_doubt(self.session("1/1/2026 5:49 PM"), time.time(), log_end) is None

    def test_active_after_the_last_log_here_ended(self):
        log_end = self.at("1/1/2026 5:50 PM")
        doubt = lifecycle.stale_session_doubt(self.session("1/1/2026 9:49 PM"), time.time(), log_end)
        assert "stopped writing its log" in doubt

    def test_active_after_this_fusion_started(self):
        started = self.at("1/1/2026 5:49 PM") + 30  # within the minute the dialog shows
        doubt = lifecycle.stale_session_doubt(self.session("1/1/2026 5:49 PM"), started, started)
        assert "after this Fusion started" in doubt

    def test_no_earlier_log_here(self):
        doubt = lifecycle.stale_session_doubt(self.session("1/1/2026 5:49 PM"), time.time(), None)
        assert "no earlier Fusion" in doubt

    @pytest.mark.parametrize("shown", ["", "yesterday", "5:49 PM"])
    def test_an_unreadable_last_activity(self, shown):
        doubt = lifecycle.stale_session_doubt(self.session(shown), time.time(), time.time())
        assert "could not be read" in doubt

    def test_a_date_that_reads_two_ways_must_pass_both(self):
        # 1/2: January 2 (month first) or February 1 (day first).
        log_end = self.at("1/2/2026 5:50 PM")
        doubt = lifecycle.stale_session_doubt(self.session("1/2/2026 5:49 PM"), time.time(), log_end)
        assert "more than one date" in doubt
        assert lifecycle.stale_session_doubt(self.session("1/2/2026 5:49 PM"), time.time(),
                                             self.at("2/1/2026 6:00 PM")) is None

    def test_readings_in_the_future_are_impossible(self):
        # 1/12 read day first is December 1, still to come on January 13.
        assert lifecycle.session_minutes("1/12/2026 5:49 PM", now=self.at("1/13/2026 9:00 AM")) == \
            [self.at("1/12/2026 5:49 PM")]

    def test_24_hour_and_iso_times(self):
        assert lifecycle.session_minutes("2026-01-01 17:49") == [self.at("1/1/2026 5:49 PM")]

    def test_rows_follow_the_headers(self):
        from fuzzydroid_fusion.core.desktop import Dialog
        d = Dialog(kind=lifecycle.SESSIONS_KIND, headers=["System Name", "Open since", "Last activity"],
                   cells=["A", "1", "2", "B", "3", "4", "C"])  # a half-read last row is dropped
        assert lifecycle._listed_sessions(d) == [
            {"system": "A", "opened": "1", "last_activity": "2"},
            {"system": "B", "opened": "3", "last_activity": "4"}]


class TestRunInFusion:
    def test_parses_last_json_line(self, monkeypatch):
        monkeypatch.setattr(bridge, "send_command",
                            lambda cmd, timeout=None: {"status": "ok", "output": 'noise\n{"a": 1}\n'})
        assert lifecycle._run_in_fusion("x", 5) == {"a": 1}

    def test_fusion_exception_is_typed(self, monkeypatch):
        monkeypatch.setattr(bridge, "send_command",
                            lambda cmd, timeout=None: {"status": "ok", "output": "ERROR: boom\nTraceback"})
        with pytest.raises(lifecycle.LifecycleError) as exc:
            lifecycle._run_in_fusion("x", 5)
        assert exc.value.code == "bridge_exec_failed"

    def test_bridge_timeout_keeps_its_code(self, monkeypatch):
        monkeypatch.setattr(bridge, "send_command", lambda cmd, timeout=None: {
            "status": "error", "error": "bridge_timeout", "message": "timed out"})
        with pytest.raises(lifecycle.LifecycleError) as exc:
            lifecycle._run_in_fusion("x", 5)
        assert exc.value.code == "bridge_timeout"


@pytest.mark.skipif(sys.platform != "darwin", reason="kqueue process events are BSD-only")
class TestKqueueWatcher:
    def test_process_exit_and_file_write_are_events(self, tmp_path):
        import queue
        import subprocess

        from fuzzydroid_fusion.core import macos

        q = queue.Queue()
        w = macos.KqueueWatcher(q)
        log = tmp_path / "AppLogFile.log"
        log.write_text("")
        w.watch_path(log, "log")
        proc = subprocess.Popen(["/bin/cat"], stdin=subprocess.PIPE)
        assert w.watch_exit(proc.pid)
        with open(log, "a") as fh:
            fh.write("line\n")
        assert q.get(timeout=5).tag == "log"
        proc.stdin.close()
        proc.wait()
        ev = q.get(timeout=5)
        assert (ev.source, ev.tag) == ("proc_exit", str(proc.pid))
        assert w.watch_exit(proc.pid) is False
