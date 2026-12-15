"""Windows: `launch` and `quit` run outside the user's desktop are handed off
to it through a one-off scheduled task (core.handoff), which runs the
signed-in user's own install of the plugin, against a fake of the Windows
calls: sessions, accounts, the caller's own call folder, schtasks and the
waits. The fake's task acts as handoff_child.ps1 does: it writes started.json
and result.json in place. core.winfs's folders and files are tested on
Windows itself, in test_winfs; child.ps1 itself at the end of this file."""
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path, PureWindowsPath

import pytest
from click.testing import CliRunner

from fuzzydroid_fusion.core import handoff, handoff_child
from fuzzydroid_fusion.core.desktop import PlatformError

REAL_NEEDED = handoff.needed  # conftest stands in for it in every other test
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
ADMIN_SID, USER_SID = "S-1-5-21-1-2-3-500", "S-1-5-21-9-8-7-1104"
RESULT = {"status": "ok", "launched": False, "pid": 4272, "documents": []}
SYSTEM32 = PureWindowsPath("C:\\Windows\\System32")
VENV = "C:\\Users\\alice\\AppData\\Local\\fuzzydroid\\fusion\\venv"

# Every path opened, listed or looked at while a test watches (see `watched`).
_SEEN: list = []
_WATCHING: list = []


def _audit(event, args):
    if _WATCHING and event in ("open", "os.listdir", "os.scandir", "os.chdir") and args:
        _SEEN.append(str(args[0]))


sys.addaudithook(_audit)


class FakeSystem:
    """One PC: who is signed in where, the ssh account, the caller's own
    handoff folder (in `tmp`/caller-temp), and a task that behaves as `task`
    says once run, writing started.json and result.json in place as
    child.ps1 does: "ok" (the command's result), "hangs" (starts and never
    ends), "never starts", "crashes" (ends without a result), "prints
    garbage", "cannot import" (the user's venv cannot load the plugin),
    "usage error" (the user's CLI does not take the arguments), "no install",
    "python fails" (the venv's Python does not run), "script fails" (child.ps1
    fails), or "huge" (a result over the limit). Once its task is ended, the
    task's script reports that it stopped the command, unless `stops` is
    False."""

    def __init__(self, tmp_path, task="ok", result=RESULT, exit_code=0):
        self.tmp = tmp_path
        self.fusion = [1]  # the session of each Fusion
        self.fusion_owners = {}  # session -> the account its Fusion runs as, if not its user's
        self.console = 1
        self.users = {1: "EXAMPLE\\alice"}
        self.sids = {1: USER_SID}
        self.me, self.admin = ADMIN_SID, True
        self.task, self.result, self.exit_code = task, result, exit_code
        self.clock = 1000.0
        self.stops = True
        self.programs = set()  # every program run
        self.calls = []
        self.xml = self.xml_path = None
        self.registered = set()
        self.listed = []  # task names /Query lists beside the registered ones
        self.create = (0, "SUCCESS: The scheduled task was successfully created.")
        self.base = tmp_path / "caller-temp" / handoff.FOLDER
        self.folder = None
        self.grants = {}  # file name -> what the target may do with it
        self.planted = None  # a file name already in the call folder when it is made
        self.unsafe = None  # the PlatformError call_folder raises, if any
        self.pending_exit = False
        self.reads = []
        # The user's profile, with an install the caller must never look at.
        self.profile = tmp_path / "Users" / "alice"
        state = self.profile / "AppData" / "Roaming" / "fuzzydroid" / "fusion.toml"
        state.parent.mkdir(parents=True)
        state.write_text(f'venv_path = "{VENV}"\n')

    # sessions and accounts
    def fusion_processes(self):
        return [(4272 + i, s, self.fusion_owners.get(s, self.sids.get(s)))
                for i, s in enumerate(self.fusion)]

    def console_session(self):
        return self.console

    def session_user(self, session):
        return self.users.get(session)

    def session_sid(self, session):
        return self.sids.get(session)

    def my_sid(self):
        return self.me

    def is_admin(self):
        return self.admin

    def system32(self):
        return SYSTEM32

    # the caller's call folder
    def call_folder(self, name, target_sid):
        if self.unsafe:
            raise self.unsafe
        self.base.mkdir(parents=True, exist_ok=True)
        self.folder = self.base / name
        self.folder.mkdir()
        if self.planted:
            (self.folder / self.planted).write_text("planted")
        return types.SimpleNamespace(path=self.folder, target_sid=target_sid, made=[])

    def path(self, folder):
        return folder.path

    def write(self, folder, name, data, grant):
        with open(folder.path / name, "xb") as f:  # CREATE_NEW
            f.write(data)
        folder.made.append(name)
        self.grants[name] = (folder.target_sid, grant)

    def read(self, folder, name, limit):
        self.reads.append((name, limit))
        with open(folder.path / name, "rb") as f:
            return f.read(limit + 1)

    def discard(self, folder):
        """As WindowsSystem.discard: only the files made, then the folder."""
        for name in folder.made:
            (folder.path / name).unlink()
        try:
            folder.path.rmdir()
        except OSError:
            pass

    def leftovers(self):
        return os.listdir(self.base) if self.base.is_dir() else []

    def remove_leftover(self, name):
        shutil.rmtree(self.base / name)
        return True

    # tasks and waits
    def now(self):
        return self.clock

    def watch_exit(self, pid):
        return pid == 4321

    def wait(self, timeout):
        if self.pending_exit:
            self.pending_exit = False
            return "exit"
        self.clock += timeout
        return None

    def run(self, argv):
        self.programs.add(argv[0])
        self.calls.append(argv[1:])
        verb = argv[1]
        if verb == "/Create":
            name = argv[argv.index("/TN") + 1]
            self.xml_path = Path(argv[argv.index("/XML") + 1])
            self.xml = self.xml_path.read_bytes().decode("utf-16")
            if self.create[0] == 0:
                self.registered.add(name)
            return self.create
        if verb == "/Run":
            self._run_task()
            return 0, "SUCCESS"
        if verb == "/End" and self.task == "hangs" and self.stops and self.folder.exists():
            self.write_in_place(handoff.RESULT, {"failure": "stopped", "detail": "ended"})
            return 0, "SUCCESS"
        if verb == "/Delete":
            self.registered.discard(argv[argv.index("/TN") + 1])
            return 0, "SUCCESS"
        if verb == "/Query":
            names = sorted(self.registered) + self.listed
            return 0, "\n".join(f'"\\{n}","N/A","Ready"' for n in names)
        return 0, ""

    def write_in_place(self, name, data):
        """As child.ps1 writes: truncate the file the caller made, and write."""
        path = self.folder / name
        before = path.stat().st_ino
        with open(path, "r+b") as f:
            f.truncate(0)
            f.write(data if isinstance(data, bytes) else json.dumps(data).encode())
        assert path.stat().st_ino == before

    def _run_task(self):
        if self.task == "never starts":
            return
        self.write_in_place(handoff.STARTED, {"pid": 4321})
        if self.task == "hangs":
            return
        if self.task == "crashes":
            self.pending_exit = True
            return
        record = {"exit_code": self.exit_code, "stdout": json.dumps(self.result), "stderr": "",
                  "failure": None}
        wrapper = {"venv": VENV, "failure": None, "detail": None, "python_exit": self.exit_code,
                   "record": None, "stderr": ""}
        if self.task == "prints garbage":
            record.update(stdout="Traceback: boom", failure="crash")
        elif self.task == "cannot import":
            record.update(exit_code=1, stdout="", failure="import",
                          stderr="Traceback ...\nModuleNotFoundError: No module named 'click'")
        elif self.task == "usage error":
            record.update(exit_code=2, stdout="", failure="usage",
                          stderr="No such option: --discard-unsaved")
        elif self.task == "no install":
            wrapper.update(venv=None, failure="no_install",
                           detail="there is no C:\\Users\\alice\\AppData\\Roaming\\fuzzydroid\\fusion.toml")
            record = None
        elif self.task == "python fails":
            wrapper.update(python_exit=103, stderr="No Python at 'C:\\Python311\\python.exe'\r\n")
            record = None
        elif self.task == "script fails":
            wrapper.update(venv=None, failure="child", detail="Exception calling Start: boom")
            record = None
        if record is not None:
            wrapper["record"] = json.dumps(record)
        if self.task == "huge":
            wrapper["stderr"] = "x" * (handoff.RESULT_LIMIT + 10)
        self.write_in_place(handoff.RESULT, wrapper)

    def verbs(self):
        return [c[0] for c in self.calls]


@pytest.fixture
def pc(tmp_path):
    return FakeSystem(tmp_path)


def _args():
    return ["--json", "launch", "--timeout", "300.0"]


def _scripted(pc):
    """Keep the script the caller wrote, for tests that read it after the folder is gone."""
    real = pc.write

    def write(folder, name, data, grant):
        if name == handoff.SCRIPT:
            pc.last_script = data.decode("utf-8-sig")
        real(folder, name, data, grant)
    pc.write = write
    return pc


class TestWhenToHandOff:
    @pytest.fixture
    def windows(self, monkeypatch):
        fake = types.SimpleNamespace(running_pids=lambda: [], ui_access=lambda pid: False)
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setitem(sys.modules, "fuzzydroid_fusion.core.windows", fake)
        import fuzzydroid_fusion.core as core
        monkeypatch.setattr(core, "windows", fake, raising=False)
        monkeypatch.delenv(handoff.HANDED_OFF_ENV, raising=False)
        return fake

    def test_an_ssh_login_hands_off(self, windows):
        assert REAL_NEEDED() is True

    def test_the_users_desktop_runs_it_here(self, windows):
        windows.ui_access = lambda pid: True
        assert REAL_NEEDED() is False

    def test_it_asks_about_fusions_own_session(self, windows):
        seen = []
        windows.running_pids = lambda: [4272, 5000]
        windows.ui_access = lambda pid: seen.append(pid) or True
        assert REAL_NEEDED() is False and seen == [4272]

    def test_a_handed_off_command_never_hands_off_again(self, windows, monkeypatch):
        monkeypatch.setenv(handoff.HANDED_OFF_ENV, "1")
        assert REAL_NEEDED() is False

    @pytest.mark.parametrize("platform", ["darwin", "linux"])
    def test_other_platforms_never_hand_off(self, monkeypatch, platform):
        monkeypatch.setattr(sys, "platform", platform)
        assert REAL_NEEDED() is False


class TestTarget:
    def test_the_session_holding_fusion_comes_first(self, pc):
        pc.fusion, pc.console = [2], 1
        pc.users[2], pc.sids[2] = "EXAMPLE\\bob", "S-1-5-21-2"
        assert handoff.find_target(pc) == handoff.Target(2, "EXAMPLE\\bob", "S-1-5-21-2")

    def test_without_fusion_the_console_session(self, pc):
        pc.fusion = []
        assert handoff.find_target(pc) == handoff.Target(1, "EXAMPLE\\alice", USER_SID)

    @pytest.mark.parametrize("console, users", [(None, {}), (1, {}), (0, {0: "SYSTEM"})],
                             ids=["no console session", "the sign-in screen", "session 0"])
    def test_no_one_signed_in_is_a_typed_error(self, pc, console, users):
        pc.fusion, pc.console, pc.users = [], console, users
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "no_desktop_session" and "sign in" in e.value.remedy
        assert pc.calls == []

    def test_fusion_in_several_sessions_none_the_consoles_is_refused_naming_them(self, pc):
        pc.fusion, pc.console = [2, 3], 1
        pc.users.update({2: "EXAMPLE\\bob", 3: "EXAMPLE\\carol"})
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_ambiguous" and e.value.remedy
        assert "session 2 (EXAMPLE\\bob)" in e.value.message and "session 3 (EXAMPLE\\carol)" in e.value.message
        assert pc.calls == []

    def test_fusion_in_several_sessions_one_the_consoles_is_the_consoles(self, pc):
        pc.fusion, pc.console = [2, 1], 1
        pc.users[2], pc.sids[2] = "EXAMPLE\\bob", "S-1-5-21-2"
        assert handoff.find_target(pc) == handoff.Target(1, "EXAMPLE\\alice", USER_SID)

    @pytest.mark.parametrize("owner", ["S-1-5-21-6-6-6-1005", None], ids=["another account",
                                                                        "unreadable"])
    def test_a_fusion_of_another_account_in_the_session_is_refused(self, pc, owner):
        """Fusion360.exe in alice's session, run as another account: alice's
        command could not reach it, so nothing runs."""
        pc.fusion_owners[1] = owner
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_ambiguous" and "pid 4272" in e.value.message
        assert (owner or "may not read") in e.value.message and pc.calls == []


class TestPermission:
    def test_a_non_administrator_may_not_run_as_another_user(self, pc):
        pc.admin = False
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_not_permitted" and "administrator" in e.value.remedy
        assert pc.calls == [] and pc.folder is None

    def test_the_signed_in_user_over_ssh_needs_no_administrator(self, pc):
        """The same design, in the user's own temporary folder."""
        pc.admin, pc.me = False, USER_SID
        result, code = handoff.run(_args(), 300, pc)
        assert code == 0 and result["handed_off"]["user"] == "EXAMPLE\\alice"
        assert pc.grants[handoff.SCRIPT] == (USER_SID, "read")

    def test_another_registration_failure_is_run_again(self, pc):
        pc.create = (1, "ERROR: The task XML is malformed.")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and e.value.remedy == "Run the command again."

    def test_a_refused_registration_is_not_permitted(self, pc):
        pc.create = (1, "ERROR: Access is denied.")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_not_permitted"
        assert "/Delete" not in pc.verbs() and not pc.folder.exists()


class TestTheTask:
    def test_it_runs_windows_powershell_on_the_script_as_the_user_in_their_session(self, pc):
        handoff.run(_args(), 300, pc)
        task = ET.fromstring(pc.xml.split("?>", 1)[1])
        principal = task.find("t:Principals/t:Principal", NS)
        assert principal.findtext("t:UserId", namespaces=NS) == USER_SID
        assert principal.findtext("t:LogonType", namespaces=NS) == "InteractiveToken"
        assert principal.findtext("t:RunLevel", namespaces=NS) == "LeastPrivilege"
        exec_ = task.find("t:Actions/t:Exec", NS)
        assert exec_.findtext("t:Command", namespaces=NS) == "C:\\Windows\\System32\\conhost.exe"
        command = handoff.action(SYSTEM32, pc.folder / "child.ps1")[1][-1]
        assert exec_.findtext("t:Arguments", namespaces=NS) == subprocess.list2cmdline([
            "--headless", "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
            "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
            "-EncodedCommand", command])
        assert exec_.find("t:WorkingDirectory", NS) is None
        assert task.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=NS) == \
            f"PT{int(300 + handoff.START_TIMEOUT)}S"

    def test_schtasks_runs_by_its_full_path(self, pc):
        """A bare name is looked up in the current folder first, where anyone
        could have put a schtasks.exe for an administrator to run."""
        pc.listed = [f"{handoff.TASK_PREFIX}1000-abc"]
        handoff.run(_args(), 300, pc)
        assert pc.programs == {"C:\\Windows\\System32\\schtasks.exe"}

    @pytest.mark.parametrize("folder", ["C:\\Users\\a[1]\\Temp\\call", "C:\\x]y[\\call",
                                        "C:\\q'u\u2019o `$(x)\\call", "C:\\plain\\call"],
                             ids=["brackets", "unbalanced brackets", "quotes and code", "plain"])
    def test_powershell_runs_the_script_by_its_literal_path(self, folder):
        """`-File` reads [ and ] as a wildcard, and could run another file
        (a[1] would also match a1). The script's path travels in base64 and
        is escaped as a wildcard; no character of it is parsed as code."""
        script = PureWindowsPath(folder) / "child.ps1"
        args = handoff.action(SYSTEM32, script)[1]
        assert "-File" not in args and args[-2] == "-EncodedCommand"
        command = base64.b64decode(args[-1]).decode("utf-16-le")
        assert command == handoff.bootstrap(script)
        literal = base64.b64encode(str(script).encode("utf-8")).decode("ascii")
        assert command == (f"$script = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("
                           f"'{literal}')); "
                           "& ([Management.Automation.WildcardPattern]::Escape($script))")

    def test_the_command_is_written_into_the_script_as_plain_words(self, pc):
        _scripted(pc)
        handoff.run(["--json", "quit", "--timeout", "180.0", "--discard-unsaved"], 600, pc)
        assert "$Arguments = @('--json', 'quit', '--timeout', '180.0', '--discard-unsaved')" \
            in pc.last_script
        assert "@(ARGUMENTS)" not in pc.last_script

    @pytest.mark.parametrize("arg", ["a b", "'; Remove-Item C:\\ -Recurse; '", "$(x)", "--x=`y",
                                     "", "-", 3],
                             ids=["space", "quote", "subexpression", "backtick", "empty", "dash",
                                  "not text"])
    def test_an_argument_that_is_not_a_plain_word_is_refused_before_anything(self, pc, arg):
        with pytest.raises(ValueError):
            handoff.run(["--json", "launch", arg], 300, pc)
        assert pc.calls == [] and pc.folder is None

    def test_the_task_expires_with_its_deadline_and_then_deletes_itself(self, pc):
        """Should the caller be killed before it deletes the task, Task
        Scheduler deletes it once expired; its one trigger lies in the past,
        so only /Run starts it."""
        before = time.time()
        handoff.run(_args(), 300, pc)
        task = ET.fromstring(pc.xml.split("?>", 1)[1])
        trigger = task.find("t:Triggers/t:TimeTrigger", NS)

        def at(tag):
            return datetime.strptime(trigger.findtext(tag, namespaces=NS) + "+0000",
                                     "%Y-%m-%dT%H:%M:%SZ%z").timestamp()
        assert at("t:StartBoundary") < before
        assert abs(at("t:EndBoundary") - (before + 300 + handoff.START_TIMEOUT)) < 5
        assert task.findtext("t:Settings/t:DeleteExpiredTaskAfter", namespaces=NS) == "PT0S"
        assert task.findtext("t:Settings/t:StartWhenAvailable", namespaces=NS) == "false"

    def test_its_definition_is_written_in_the_callers_own_temporary_folder(self, pc):
        handoff.run(_args(), 300, pc)
        assert pc.xml_path.parent == Path(tempfile.gettempdir())
        assert not pc.xml_path.exists()  # deleted once registered

    def test_each_call_gets_its_own_task_named_with_its_deadline(self, pc):
        names = []
        for _ in range(2):
            handoff.run(_args(), 300, pc)
            names.append(pc.calls[0][pc.calls[0].index("/TN") + 1])
            pc.calls = []
        assert names[0] != names[1] and all(n.startswith(handoff.TASK_PREFIX) for n in names)
        assert all(not handoff.expired(n, time.time()) for n in names)


class TestTheCallFolder:
    def test_it_is_the_callers_own_and_the_user_may_only_read_or_write_data(self, pc):
        """The caller ships both halves of the child, whatever the user's
        plugin is; the user may read them, and only write the data of the two
        files the caller made empty for them."""
        made = {}
        real = pc.write

        def write(folder, name, data, grant):
            made[name] = data
            real(folder, name, data, grant)
        pc.write = write
        handoff.run(_args(), 300, pc)
        assert pc.folder.parent == pc.base and pc.profile not in pc.folder.parents
        assert pc.grants == {handoff.SCRIPT: (USER_SID, "read"), handoff.CHILD: (USER_SID, "read"),
                             handoff.STARTED: (USER_SID, "write data"),
                             handoff.RESULT: (USER_SID, "write data")}
        assert made[handoff.CHILD] == Path(handoff_child.__file__).read_bytes()
        assert made[handoff.STARTED] == made[handoff.RESULT] == b""

    def test_an_unsafe_handoff_folder_is_refused_before_any_task(self, pc):
        pc.unsafe = PlatformError("handoff_unsafe_folder", "owned by S-1-5-21-6", "remedy")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_unsafe_folder" and "/Create" not in pc.verbs()

    def test_a_file_already_in_the_new_folder_is_never_written_over(self, pc):
        pc.planted = handoff.SCRIPT
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "/Create" not in pc.verbs()
        assert (pc.folder / handoff.SCRIPT).read_text() == "planted"

    def test_cleanup_deletes_only_what_the_caller_made(self, pc):
        """Nothing but the caller's four files and its folder is deleted: a
        file the caller did not make stays, and so does the folder holding it."""
        neighbour = pc.base / "not-a-call"
        neighbour.mkdir(parents=True)
        (neighbour / "keep.txt").write_text("keep")
        real = pc.call_folder

        def call_folder(name, sid):
            folder = real(name, sid)
            (folder.path / "unknown.txt").write_text("not the caller's")
            return folder
        pc.call_folder = call_folder
        handoff.run(_args(), 300, pc)
        assert sorted(os.listdir(pc.folder)) == ["unknown.txt"]
        assert (neighbour / "keep.txt").read_text() == "keep"

    def test_the_users_profile_is_never_opened_or_listed(self, pc):
        """The caller learns where the user's install is only from what their
        own task reports: nothing under their profile is opened or listed."""
        _WATCHING.append(True)
        try:
            result, _ = handoff.run(_args(), 300, pc)
        finally:
            _WATCHING.clear()
        assert _SEEN and not [p for p in _SEEN if str(pc.profile) in p]
        assert result["handed_off"]["venv"] == VENV


class TestNoInstallOfTheirOwn:
    def test_no_install_is_reported_by_the_users_task_typed(self, tmp_path):
        pc = FakeSystem(tmp_path, task="no install")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"
        assert "EXAMPLE\\alice" in e.value.message and "there is no C:\\Users\\alice" in e.value.message
        assert "setup signed in as EXAMPLE\\alice" in e.value.remedy
        assert pc.registered == set() and not pc.folder.exists()

    def test_a_python_that_does_not_run_is_no_install(self, tmp_path):
        pc = FakeSystem(tmp_path, task="python fails")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"
        assert "No Python at" in e.value.message and VENV in e.value.message

    def test_a_failing_script_is_a_typed_failure(self, tmp_path):
        pc = FakeSystem(tmp_path, task="script fails")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "boom" in e.value.message


class TestAnotherVersionOfThePlugin:
    """The user's install may be older or newer than the caller's: the
    result's layout is the caller's own child's, and the command's result is
    any JSON object their CLI prints."""

    def test_fields_this_version_does_not_know_come_back_as_they_are(self, tmp_path):
        newer = dict(RESULT, something_new={"x": 1})
        result, code = handoff.run(_args(), 300, FakeSystem(tmp_path, result=newer))
        assert code == 0 and result["something_new"] == {"x": 1} and "handed_off" in result

    def test_a_cli_that_does_not_take_the_command_is_outdated(self, tmp_path):
        pc = FakeSystem(tmp_path, task="usage error")
        with pytest.raises(PlatformError) as e:
            handoff.run(["--json", "quit", "--discard-unsaved"], 600, pc)
        assert e.value.code == "handoff_user_install_outdated"
        assert "--discard-unsaved" in e.value.message and "Update" in e.value.remedy
        assert pc.registered == set() and not pc.folder.exists()

    def test_a_venv_that_cannot_load_the_plugin_is_no_install(self, tmp_path):
        pc = FakeSystem(tmp_path, task="cannot import")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"
        assert "No module named 'click'" in e.value.message and VENV in e.value.message


class TestResult:
    def test_the_result_comes_back_with_handed_off(self, pc):
        result, code = handoff.run(_args(), 300, pc)
        assert code == 0
        assert result == dict(RESULT, handed_off={"session": 1, "user": "EXAMPLE\\alice",
                                                  "venv": VENV})

    def test_a_typed_error_and_its_exit_code_come_back(self, tmp_path):
        refused = {"status": "error", "error": "model_changed", "message": "m", "remedy": "r"}
        pc = FakeSystem(tmp_path, result=refused, exit_code=1)
        result, code = handoff.run(["--json", "quit"], 600, pc)
        assert code == 1 and result["error"] == "model_changed" and result["handed_off"]["session"] == 1

    def test_the_task_and_folder_are_gone_after_success(self, pc):
        handoff.run(_args(), 300, pc)
        assert pc.verbs()[:2] == ["/Create", "/Run"] and "/Delete" in pc.verbs()
        assert pc.registered == set() and not pc.folder.exists()


class TestAnUntrustedResult:
    """Everything the user's task writes is the user's to choose."""

    def test_a_result_over_the_limit_is_refused_and_read_no_further(self, tmp_path):
        pc = FakeSystem(tmp_path, task="huge")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "larger than" in e.value.message
        assert all(limit == handoff.RESULT_LIMIT == 1 << 20 for _, limit in pc.reads)
        assert not pc.folder.exists()

    @pytest.mark.parametrize("record", [[1, 2], "text", 7], ids=["a list", "a string", "a number"])
    def test_a_record_that_is_not_an_object_is_no_result(self, pc, record):
        pc._run_task = lambda: (pc.write_in_place(handoff.STARTED, {"pid": 4321}),
                                pc.write_in_place(handoff.RESULT, {"record": json.dumps(record)}))
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"

    @pytest.mark.parametrize("code", [True, "0", None], ids=["a bool", "a string", "none"])
    def test_an_exit_code_that_is_not_a_number_is_no_result(self, pc, code):
        record = {"exit_code": code, "stdout": json.dumps(RESULT), "stderr": "", "failure": None}
        pc._run_task = lambda: (pc.write_in_place(handoff.STARTED, {"pid": 4321}),
                                pc.write_in_place(handoff.RESULT, {"record": json.dumps(record)}))
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed"

    def test_a_result_nested_too_deep_to_parse_is_no_result(self, pc):
        """Within the size limit, JSON nested deeper than Python parses
        (RecursionError) is no result yet: the wait goes on to the deadline."""
        deep = b"[" * 200_000 + b"]" * 200_000
        pc._run_task = lambda: (pc.write_in_place(handoff.STARTED, deep),
                                pc.write_in_place(handoff.RESULT, deep))
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "did not start" in e.value.message

    @pytest.mark.parametrize("field, code", [("record", "handoff_no_user_install"),
                                             ("stdout", "handoff_failed")])
    def test_a_record_or_output_nested_too_deep_to_parse_is_refused_typed(self, pc, field, code):
        deep = "[" * 200_000 + "]" * 200_000
        record = {"exit_code": 0, "stdout": deep if field == "stdout" else json.dumps(RESULT),
                  "stderr": "", "failure": None}
        wrapper = {"record": deep if field == "record" else json.dumps(record)}
        pc._run_task = lambda: (pc.write_in_place(handoff.STARTED, {"pid": 4321}),
                                pc.write_in_place(handoff.RESULT, wrapper))
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == code

    def test_what_it_names_is_cut_short(self, pc):
        record = {"exit_code": 0, "stdout": json.dumps(RESULT), "stderr": "", "failure": None}
        pc._run_task = lambda: (
            pc.write_in_place(handoff.STARTED, {"pid": 4321}),
            pc.write_in_place(handoff.RESULT, {"record": json.dumps(record), "venv": "v" * 5000}))
        result, _ = handoff.run(_args(), 300, pc)
        assert result["handed_off"]["venv"] == "v" * 1000

    def test_a_half_written_result_is_waited_for(self, pc):
        """Read while the task writes it, a result that is not yet JSON is no
        result yet."""
        pc._run_task = lambda: (pc.write_in_place(handoff.STARTED, {"pid": 4321}),
                                pc.write_in_place(handoff.RESULT, b'{"record": "{\\"exit'))
        later = pc.wait

        def wait(timeout):
            FakeSystem._run_task(pc)
            return later(timeout)
        pc.wait = wait
        result, code = handoff.run(_args(), 300, pc)
        assert code == 0 and result["status"] == "ok"


class TestFailures:
    @pytest.mark.parametrize("task, code", [("hangs", "handoff_timeout"),
                                            ("never starts", "handoff_failed"),
                                            ("crashes", "handoff_failed"),
                                            ("prints garbage", "handoff_failed")])
    def test_each_failure_is_typed_and_leaves_nothing(self, tmp_path, task, code):
        pc = FakeSystem(tmp_path, task=task)
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == code and e.value.remedy
        assert "/End" in pc.verbs() and "/Delete" in pc.verbs()
        assert pc.registered == set() and not pc.folder.exists()

    def test_a_timeout_ends_the_task_and_says_its_script_stopped_the_command(self, tmp_path):
        pc = FakeSystem(tmp_path, task="hangs")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_timeout"
        assert "within 300s, so its task was ended" in e.value.message
        assert "stopped the command's Python" in e.value.message
        assert "never stops Fusion itself" in e.value.message
        assert pc.verbs().index("/End") < pc.verbs().index("/Delete")

    def test_a_timeout_the_session_does_not_confirm_says_it_may_still_run(self, tmp_path):
        pc = FakeSystem(tmp_path, task="hangs")
        pc.stops = False
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_timeout" and "may still be running there" in e.value.message
        assert "stopped the command" not in e.value.message and "Wait" in e.value.remedy
        assert pc.clock == 1000.0 + 300 + handoff.STOP_GRACE

    def test_a_result_written_as_the_task_is_ended_comes_back(self, tmp_path):
        """The command finished just as its deadline passed: its result stands."""
        pc = FakeSystem(tmp_path, task="hangs")
        real = pc.run

        def run(argv):
            if argv[1] == "/End" and pc.folder.exists():
                pc.task = "ok"
                pc._run_task()
                return 0, "SUCCESS"
            return real(argv)
        pc.run = run
        result, code = handoff.run(_args(), 300, pc)
        assert code == 0 and result["status"] == "ok"

    def test_the_caller_never_stops_a_process_the_users_side_names(self, tmp_path, monkeypatch):
        """started.json's pid is only watched: the caller ends the task,
        never a process by that id."""
        pc = FakeSystem(tmp_path, task="hangs")
        killed = []
        monkeypatch.setattr(os, "kill", lambda *a: killed.append(a))
        with pytest.raises(PlatformError):
            handoff.run(_args(), 300, pc)
        assert killed == [] and not any("4321" in arg for call in pc.calls for arg in call)

    @pytest.mark.parametrize("task", ["never starts", "crashes", "script fails"])
    def test_a_script_that_does_not_run_names_the_policies_that_stop_it(self, tmp_path, task):
        pc = FakeSystem(tmp_path, task=task)
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed"
        for policy in ("AllSigned", "group policy", "AppLocker", "WDAC",
                       "Constrained Language Mode"):
            assert policy in e.value.remedy

    def test_a_hang_waits_the_commands_own_budget(self, tmp_path):
        pc = FakeSystem(tmp_path, task="hangs")
        with pytest.raises(PlatformError):
            handoff.run(_args(), 300, pc)
        assert pc.clock == 1000.0 + 300

    def test_a_task_that_never_starts_is_given_up_early(self, tmp_path):
        pc = FakeSystem(tmp_path, task="never starts")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert pc.clock == 1000.0 + handoff.START_TIMEOUT
        assert "PowerShell" in e.value.remedy and "/End" in pc.verbs()

    def test_old_tasks_and_call_folders_past_their_deadline_are_swept(self, pc):
        old = f"{handoff.TASK_PREFIX}1000-abc"
        live = f"{handoff.TASK_PREFIX}{2 ** 40}-def"
        pc.listed = [old, live, "SomeoneElsesTask"]
        (pc.base / old).mkdir(parents=True)
        (pc.base / live).mkdir()
        handoff.run(_args(), 300, pc)
        deleted = [c[c.index("/TN") + 1] for c in pc.calls if c[0] == "/Delete"]
        assert old in deleted and live not in deleted and "SomeoneElsesTask" not in deleted
        assert not (pc.base / old).exists() and (pc.base / live).exists()


class TestThePythonHalf:
    """handoff_child.py, which child.ps1 runs with the user's Python."""

    @pytest.fixture(autouse=True)
    def fresh_env(self, monkeypatch):
        monkeypatch.setenv(handoff.HANDED_OFF_ENV, "")

    def test_the_command_reports_its_output_and_exit_code(self, monkeypatch):
        from fuzzydroid_fusion.core import bridge
        monkeypatch.setattr(bridge, "ping", lambda: {"status": "error", "error": "fusion_not_running"})
        record = handoff_child.child(["--json", "ping"])
        assert record["exit_code"] == 1 and record["failure"] is None
        assert json.loads(record["stdout"])["error"] == "fusion_not_running"

    def test_a_crash_is_reported_not_lost(self, monkeypatch):
        from fuzzydroid_fusion.core import bridge

        def boom():
            raise RuntimeError("boom")
        monkeypatch.setattr(bridge, "ping", boom)
        record = handoff_child.child(["--json", "ping"])
        assert "boom" in record["stderr"] and record["failure"] == "crash"

    def test_arguments_the_cli_does_not_take_are_a_usage_failure(self):
        record = handoff_child.child(["--json", "quit", "--no-such-flag"])
        assert record["exit_code"] == 2 and record["failure"] == "usage"
        assert "--no-such-flag" in record["stderr"]

    def test_a_plugin_that_cannot_load_is_an_import_failure(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "fuzzydroid_fusion.cli", None)
        record = handoff_child.child(["--json", "ping"])
        assert record["failure"] == "import" and "fuzzydroid_fusion.cli" in record["stderr"]

    def test_the_shipped_file_runs_on_its_own_with_an_isolated_python(self, tmp_path):
        """As child.ps1 runs it: a copy outside the package, `python -I`,
        printing its record as one line of ASCII."""
        (tmp_path / handoff.CHILD).write_bytes(handoff.child_program())
        p = subprocess.run([sys.executable, "-I", str(tmp_path / handoff.CHILD), "--json", "nope"],
                           capture_output=True, timeout=120)
        line = p.stdout.decode("ascii").strip().splitlines()[-1]
        record = json.loads(line)
        assert p.returncode == 2 and record["failure"] == "usage" and "nope" in record["stderr"]


def _powershell(folder):
    """The task's command line for the script in `folder`, without the
    windowless console it runs in, which only a desktop session has."""
    command, arguments = handoff.action(handoff.system_folder(), folder / handoff.SCRIPT)
    assert Path(command).name == "conhost.exe" and arguments[0] == "--headless"
    return arguments[1:]


def _call(folder, args, child=None):
    """A call folder as the handoff makes it, for this account: child.ps1 for
    `args`, child.py (or `child`, a stand-in), and the empty results."""
    from fuzzydroid_fusion.core import winfs

    me = handoff.process_sid(os.getpid())
    folder.mkdir()
    files = {handoff.SCRIPT: handoff.child_script(args),
             handoff.CHILD: handoff.child_program() if child is None else child.encode(),
             handoff.STARTED: b"", handoff.RESULT: b""}
    for name, data in files.items():
        winfs.create_file(folder / name, data, [handoff.SYSTEM_SID, me])
    return files


def _install(tmp_path, monkeypatch):
    """This test's own Python environment as the user's install."""
    appdata = tmp_path / "Roaming"
    (appdata / "fuzzydroid").mkdir(parents=True)
    venv = Path(sys.prefix)
    (appdata / "fuzzydroid" / "fusion.toml").write_text(
        'addin_mode = "copy"\nvenv_path = "' + str(venv).replace("\\", "\\\\") + '"\n')
    monkeypatch.setenv("APPDATA", str(appdata))
    return venv


def _alive(pid: int) -> bool:
    import ctypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return k.WaitForSingleObject(handle, 0) == 0x102  # still running
    finally:
        k.CloseHandle(handle)


def _until(condition, seconds):
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.1)


# A stand-in for child.py: starts a "Fusion" as `launch` starts Fusion (a
# detached process of its own), says who is who in REPORT, then waits or ends.
_STARTS_FUSION = """import json, os, subprocess, sys, time
fusion = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                          creationflags=subprocess.DETACHED_PROCESS
                          | subprocess.CREATE_NEW_PROCESS_GROUP,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL)
with open(REPORT, "w") as f:
    json.dump({"python": os.getpid(), "fusion": fusion.pid}, f)
if WAIT:
    time.sleep(300)
print(json.dumps({"exit_code": 0, "stdout": "{}", "stderr": "", "failure": None}))
"""


class TestThePowerShellHalf:
    def test_the_arguments_are_filled_in_once_as_literals(self):
        script = handoff.child_script(["--json", "launch", "--timeout", "300.0"])
        assert script.startswith("\ufeff".encode("utf-8"))
        text = script.decode("utf-8-sig")
        assert text.count("$Arguments = @('--json', 'launch', '--timeout', '300.0')") == 1
        assert "ARGUMENTS)" not in text

    def test_it_writes_its_files_in_place_with_write_data_rights_only(self):
        text = handoff.child_script([]).decode("utf-8-sig")
        assert "'WriteData, AppendData, Synchronize'" in text and "SetLength(0)" in text
        assert "Move" not in text and "Delete(" not in text and "Rename" not in text

    @pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell is Windows only")
    def test_as_run_it_finds_the_install_and_writes_its_result_in_place(self, tmp_path,
                                                                        monkeypatch):
        """child.ps1 run here, as this account, on files made as the handoff
        makes them; the install is this test's own Python environment."""
        from fuzzydroid_fusion.core import winfs

        me = handoff.process_sid(os.getpid())
        folder = tmp_path / "call"
        folder.mkdir()
        files = {handoff.SCRIPT: handoff.child_script(["--json", "nope"]),
                 handoff.CHILD: handoff.child_program(), handoff.STARTED: b"", handoff.RESULT: b""}
        for name, data in files.items():
            winfs.create_file(folder / name, data, [handoff.SYSTEM_SID, me])
        ids = {name: os.stat(folder / name).st_ino for name in files}
        appdata = tmp_path / "Roaming"
        (appdata / "fuzzydroid").mkdir(parents=True)
        venv = Path(sys.prefix)
        (appdata / "fuzzydroid" / "fusion.toml").write_text(
            'addin_mode = "copy"\nvenv_path = "' + str(venv).replace("\\", "\\\\") + '"\n')
        monkeypatch.setenv("APPDATA", str(appdata))
        p = subprocess.run(_powershell(folder), capture_output=True, timeout=180)
        assert p.returncode == 0, p.stderr
        started = json.loads((folder / handoff.STARTED).read_bytes())
        result = json.loads((folder / handoff.RESULT).read_bytes())
        assert isinstance(started["pid"], int)
        assert result["failure"] is None and result["venv"] == str(venv)
        record = json.loads(result["record"])
        assert record["failure"] == "usage" and "nope" in record["stderr"]
        assert sorted(os.listdir(folder)) == sorted(files)  # nothing replaced or added
        assert {name: os.stat(folder / name).st_ino for name in files} == ids

    @pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell is Windows only")
    def test_as_run_from_a_folder_named_like_a_wildcard_it_runs_its_own_script(self, tmp_path,
                                                                               monkeypatch):
        """a[1] read as a wildcard matches a1 too: `-File` would run a1's script."""
        decoy = tmp_path / "a1"
        decoy.mkdir()
        (decoy / handoff.SCRIPT).write_text(
            "Set-Content -LiteralPath (Join-Path $PSScriptRoot 'ran.txt') -Value decoy",
            encoding="utf-8")
        folder = tmp_path / "a[1]"
        _call(folder, ["--json", "ping"])
        monkeypatch.setenv("APPDATA", str(tmp_path / "nobody"))
        subprocess.run(_powershell(folder), capture_output=True, timeout=180)
        result = json.loads((folder / handoff.RESULT).read_bytes())
        assert result["failure"] == "no_install" and not (decoy / "ran.txt").exists()

    @pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell is Windows only")
    def test_once_what_started_it_ends_it_stops_the_command_but_not_what_that_started(
            self, tmp_path, monkeypatch):
        """Task Scheduler ends a task by ending the console it started the
        script in. The script then ends the command's Python, and leaves the
        "Fusion" it started running."""
        _install(tmp_path, monkeypatch)
        report = tmp_path / "report.json"
        folder = tmp_path / "call"
        _call(folder, ["--json", "launch"],
              f"REPORT, WAIT = {str(report)!r}, True\n" + _STARTS_FUSION)
        console = subprocess.Popen([str(handoff.system_folder() / "cmd.exe"), "/c",
                                    *_powershell(folder)], stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        try:
            _until(lambda: report.exists() and report.stat().st_size, 120)
            pids = json.loads(report.read_text())
            assert _alive(pids["python"]) and _alive(pids["fusion"])
            console.kill()  # as Task Scheduler ends the task
            _until(lambda: (folder / handoff.RESULT).stat().st_size, 30)
            result = json.loads((folder / handoff.RESULT).read_bytes())
            assert result["failure"] == "stopped" and "ended" in result["detail"]
            _until(lambda: not _alive(pids["python"]), 10)
            assert _alive(pids["fusion"])
        finally:
            console.kill()
            if report.exists():
                subprocess.run([str(handoff.system_folder() / "taskkill.exe"), "/F", "/PID",
                                str(json.loads(report.read_text())["fusion"])],
                               capture_output=True)

    @pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell is Windows only")
    def test_a_command_that_ends_leaves_what_it_started_running(self, tmp_path, monkeypatch):
        """The job ends with the script, and the "Fusion" the command started
        is not in it."""
        _install(tmp_path, monkeypatch)
        report = tmp_path / "report.json"
        folder = tmp_path / "call"
        _call(folder, ["--json", "launch"],
              f"REPORT, WAIT = {str(report)!r}, False\n" + _STARTS_FUSION)
        try:
            p = subprocess.run(_powershell(folder), capture_output=True, timeout=180)
            assert p.returncode == 0, p.stderr
            result = json.loads((folder / handoff.RESULT).read_bytes())
            assert result["failure"] is None and json.loads(result["record"])["exit_code"] == 0
            pids = json.loads(report.read_text())
            time.sleep(1)
            assert not _alive(pids["python"]) and _alive(pids["fusion"])
        finally:
            if report.exists():
                subprocess.run([str(handoff.system_folder() / "taskkill.exe"), "/F", "/PID",
                                str(json.loads(report.read_text())["fusion"])],
                               capture_output=True)

    @pytest.mark.skipif(os.name != "nt", reason="Windows PowerShell is Windows only")
    def test_as_run_without_an_install_it_says_so(self, tmp_path, monkeypatch):
        from fuzzydroid_fusion.core import winfs

        me = handoff.process_sid(os.getpid())
        folder = tmp_path / "call"
        folder.mkdir()
        for name, data in {handoff.SCRIPT: handoff.child_script(["--json", "ping"]),
                           handoff.CHILD: handoff.child_program(), handoff.STARTED: b"",
                           handoff.RESULT: b""}.items():
            winfs.create_file(folder / name, data, [handoff.SYSTEM_SID, me])
        monkeypatch.setenv("APPDATA", str(tmp_path / "nobody"))
        subprocess.run(_powershell(folder), capture_output=True, timeout=180)
        result = json.loads((folder / handoff.RESULT).read_bytes())
        assert result["failure"] == "no_install" and "there is no" in result["detail"]


class TestTheCli:
    @pytest.fixture
    def handing_off(self, monkeypatch, pc):
        monkeypatch.setattr(handoff, "needed", lambda: True)
        monkeypatch.setattr(handoff, "WindowsSystem", lambda: _scripted(pc))
        from fuzzydroid_fusion.core import lifecycle

        def never(**kw):
            raise AssertionError("ran here instead of handing off")
        monkeypatch.setattr(lifecycle, "launch", never)
        monkeypatch.setattr(lifecycle, "quit", never)
        return pc

    def run(self, *args):
        from fuzzydroid_fusion.cli import cli
        r = CliRunner().invoke(cli, ["--json", *args], obj={})
        return r.exit_code, json.loads(r.output)

    def test_launch_hands_off_with_its_arguments(self, handing_off):
        code, out = self.run("launch", "--timeout", "120")
        assert code == 0 and out["handed_off"] == {"session": 1, "user": "EXAMPLE\\alice",
                                                   "venv": VENV}
        assert "@('--json', 'launch', '--timeout', '120.0')" in handing_off.last_script

    def test_quit_hands_off_with_its_flags(self, handing_off):
        code, out = self.run("quit", "--discard-unsaved")
        assert code == 0 and "'--discard-unsaved'" in handing_off.last_script
        assert "--wait-uploads" not in handing_off.last_script

    @pytest.mark.parametrize("args", [["launch", "--timeout", "inf"], ["launch", "--timeout", "nan"],
                                      ["quit", "--timeout", "1e400"], ["quit", "--timeout", "0"],
                                      ["quit", "--wait-uploads", "--upload-timeout", "-inf"]],
                             ids=["inf", "nan", "overflow", "zero", "negative"])
    def test_a_timeout_no_deadline_can_hold_is_a_usage_error_before_anything(self, handing_off,
                                                                             args):
        from fuzzydroid_fusion.cli import cli
        r = CliRunner().invoke(cli, ["--json", *args], obj={})
        assert r.exit_code == 2 and "number of seconds" in r.output
        assert handing_off.calls == []  # no task, no handoff

    def test_a_handoff_failure_is_a_typed_error(self, handing_off):
        handing_off.users = {}
        handing_off.fusion, handing_off.console = [], None
        code, out = self.run("launch")
        assert code == 1 and out["error"] == "no_desktop_session" and out["remedy"]
