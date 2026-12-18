"""Windows: `launch` and `quit` run outside the user's desktop are handed off
to it through a one-off scheduled task (core.handoff), which runs the
signed-in user's own install of the plugin, against a fake of the Windows
calls: sessions, accounts, the user's state file, the caller's own call
folder, schtasks and the waits. The fake's task acts as child.py's task
does: it writes started.json and result.json in place. core.winfs's folders
and files are tested on Windows itself, in test_winfs; child.py itself, as
the task runs it, at the end of this file."""
import json
import os
import re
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
PROFILE = "C:\\Users\\alice"
APPDATA = PROFILE + "\\AppData\\Roaming"
VENV = "C:\\Users\\alice\\AppData\\Local\\fuzzydroid\\fusion\\venv"
PYTHONW = VENV + "\\Scripts\\pythonw.exe"
# Task Scheduler's last result for a task not yet run, and for one running.
NOT_RUN, RUNNING = 0x41303, 0x41301

# Every path opened, listed or looked at while a test watches (see `watched`).
_SEEN: list = []
_WATCHING: list = []


def _audit(event, args):
    if _WATCHING and event in ("open", "os.listdir", "os.scandir", "os.chdir") and args:
        _SEEN.append(str(args[0]))


sys.addaudithook(_audit)


class FakeSystem:
    """One PC: who is signed in where, the ssh account, the user's profile
    and state file, the caller's own handoff folder (in `tmp`/caller-temp),
    and a task that behaves as `task` says once run, writing started.json
    and result.json in place as child.py does: "ok" (the command's result),
    "hangs" (starts and never ends), "never starts", "no pythonw" (Task
    Scheduler finds no pythonw.exe to run), "blocked" (Task Scheduler may not
    run it), "crashes" (ends without a result), "prints garbage", "cannot
    import" (the user's venv cannot load the plugin), "usage error" (the
    user's CLI does not take the arguments), "no install" (child.py finds
    none), "python fails" (the venv's Python does not run), "child fails"
    (child.py fails), or "huge" (a result over the limit). Once its task is
    ended, child.py's process ends with it, if `stops` is "ends"; reports
    that it stopped the command, if "reports"; else neither."""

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
        self.stops = "reports"
        self.last_result = NOT_RUN
        self.unreadable = None  # what reading the state file raises, if anything
        self.no_profile = None  # what asking for the user's profile folder raises, if anything
        # The AppData of the user's User Shell Folders, as their registry holds it (None: unset);
        # an exception is what reading it raises.
        self.appdata = "%USERPROFILE%\\AppData\\Roaming"
        self.read_from = None  # (folder, names) the state file was read beneath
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
        self.drives = {"C": 3, "D": 3}  # GetDriveTypeW of each letter this PC has
        # The user's profile, C:\\Users\\alice, with their state file, the one file of theirs
        # the caller reads; each drive of the PC is a folder of `tmp`/drive.
        self.profile = self.real(PROFILE)
        self.state = self.real(APPDATA).joinpath(*handoff.STATE)
        self.state_where = str(PureWindowsPath(APPDATA, *handoff.STATE))
        self.state.parent.mkdir(parents=True)
        self.name_venv(VENV)

    def real(self, path):
        """Where the PC's path `path` (C:\\...) is in `tmp`."""
        path = PureWindowsPath(path)
        return self.tmp.joinpath("drive", path.drive[0].upper(), *path.parts[1:])

    def name_venv(self, venv):
        """Write the user's state file as the plugin's setup does, naming `venv`."""
        self.state.write_text('addin_mode = "copy"\nvenv_path = "' + venv.replace("\\", "\\\\")
                              + '"\n')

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

    def drive_type(self, root):
        assert len(root) == 3 and root.endswith(":\\"), root
        return self.drives.get(root[0], 1)  # DRIVE_NO_ROOT_DIR

    # the user's profile, registry and state file
    def profile_folder(self, sid):
        assert sid == USER_SID
        if self.no_profile:
            raise self.no_profile
        return PureWindowsPath(PROFILE)

    def appdata_setting(self, sid):
        assert sid == USER_SID
        if isinstance(self.appdata, BaseException):
            raise self.appdata
        return self.appdata

    def read_beneath(self, folder, names, limit):
        """As winfs.read_beneath: plain names below `folder`, nothing else."""
        names = tuple(names)
        assert names and all(n not in ("", ".", "..") and not re.search(r"[\\/:]", n)
                             for n in names), names
        self.read_from = (str(folder), names)
        if self.unreadable:
            raise self.unreadable
        with open(self.real(folder).joinpath(*names), "rb") as f:
            return f.read(limit + 1)

    # the caller's call folder
    def handoff_folder(self):
        return self.base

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
        if verb == "/End" and self.task == "hangs" and self.folder.exists():
            if self.stops == "reports":
                self.write_in_place(handoff.RESULT, {"failure": "stopped", "detail": "ended"})
            elif self.stops == "ends":
                self.pending_exit = True
            return 0, "SUCCESS"
        if verb == "/Delete":
            self.registered.discard(argv[argv.index("/TN") + 1])
            return 0, "SUCCESS"
        if verb == "/Query" and "/TN" in argv:
            name = argv[argv.index("/TN") + 1]
            self.status()
            return 0, (f'"PC","\\{name}","N/A","Running","Interactive only","N/A",'
                       f'"{self.last_result}","EXAMPLE\\admin","{PYTHONW} -I ..."')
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

    def status(self):
        """Task Scheduler is asked how the task fares."""

    def _run_task(self):
        self.last_result = RUNNING
        if self.task == "never starts":
            return
        if self.task == "no pythonw":
            self.last_result = 0x80070002
            return
        if self.task == "blocked":
            self.last_result = -2147023636  # 0x800704EC, as schtasks prints it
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
        elif self.task == "appdata elsewhere":
            wrapper.update(venv=None, failure="appdata",
                           detail=f"there, %APPDATA% is \\\\fs01\\alice\\Roaming, not {APPDATA}")
            record = None
        elif self.task == "not local":
            wrapper.update(failure="not_local",
                           detail=f"the venv_path in C:\\...\\fusion.toml, {VENV}, is on C:, a "
                                  "network drive, not a drive of this computer")
            record = None
        elif self.task == "python fails":
            wrapper.update(python_exit=103, stderr="No Python at 'C:\\Python311\\python.exe'\r\n")
            record = None
        elif self.task == "child fails":
            wrapper.update(venv=None, failure="child", detail="Traceback ...\nOSError: boom")
            record = None
        if record is not None:
            wrapper["record"] = json.dumps(record)
        if self.task == "huge":
            wrapper["stderr"] = "x" * (handoff.RESULT_LIMIT + 10)
        self.write_in_place(handoff.RESULT, wrapper)

    def verbs(self):
        return [c[0] for c in self.calls]

    def action(self):
        """The task's program and its arguments, as registered."""
        task = ET.fromstring(self.xml.split("?>", 1)[1])
        exec_ = task.find("t:Actions/t:Exec", NS)
        return exec_.findtext("t:Command", namespaces=NS), exec_.findtext("t:Arguments",
                                                                         namespaces=NS)


@pytest.fixture
def pc(tmp_path):
    return FakeSystem(tmp_path)


def _args():
    return ["--json", "launch", "--timeout", "300.0"]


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
        assert pc.grants[handoff.CHILD] == (USER_SID, "read")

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
    def test_it_runs_the_users_own_pythonw_on_child_py_as_the_user_in_their_session(self, pc):
        handoff.run(_args(), 300, pc)
        task = ET.fromstring(pc.xml.split("?>", 1)[1])
        principal = task.find("t:Principals/t:Principal", NS)
        assert principal.findtext("t:UserId", namespaces=NS) == USER_SID
        assert principal.findtext("t:LogonType", namespaces=NS) == "InteractiveToken"
        assert principal.findtext("t:RunLevel", namespaces=NS) == "LeastPrivilege"
        assert pc.action() == (PYTHONW, subprocess.list2cmdline(
            ["-I", str(pc.folder / "child.py"), "task", APPDATA, *_args()]))
        assert task.find("t:Actions/t:Exec/t:WorkingDirectory", NS) is None
        assert task.findtext("t:Settings/t:ExecutionTimeLimit", namespaces=NS) == \
            f"PT{int(300 + handoff.START_TIMEOUT)}S"

    def test_no_shell_script_host_or_console_host_runs_and_nothing_is_encoded_or_hidden(self, pc):
        """What endpoint security reads as malware: a signed Windows program
        (conhost, rundll32, mshta ...) running another, PowerShell or a
        script host, an encoded command, a bypassed execution policy, a
        hidden task. The task runs the user's own Python, as itself."""
        handoff.run(_args(), 300, pc)
        command, arguments = pc.action()
        assert PureWindowsPath(command).name == "pythonw.exe"
        assert not PureWindowsPath(command).is_relative_to(SYSTEM32.parent)
        text = pc.xml.lower()
        for word in ("powershell", "pwsh", "conhost", "cmd.exe", "wscript", "cscript", "mshta",
                     "rundll32", "regsvr32", "installutil", "msbuild", "encoded", "bypass",
                     "-c ", "<hidden>true"):
            assert word not in text, word
        assert handoff.child_program() == Path(handoff_child.__file__).read_bytes()

    def test_schtasks_runs_by_its_full_path(self, pc):
        """A bare name is looked up in the current folder first, where anyone
        could have put a schtasks.exe for an administrator to run."""
        pc.listed = [f"{handoff.TASK_PREFIX}1000-abc"]
        pc.task = "never starts"
        with pytest.raises(PlatformError):
            handoff.run(_args(), 300, pc)
        assert "/TN" in pc.calls[pc.verbs().index("/Query")]  # it asked how the task fared
        assert pc.programs == {"C:\\Windows\\System32\\schtasks.exe"}

    def test_the_command_travels_as_plain_words(self, pc):
        handoff.run(["--json", "quit", "--timeout", "180.0", "--discard-unsaved"], 600, pc)
        assert pc.action()[1].endswith(f" task {APPDATA} --json quit --timeout 180.0 "
                                       "--discard-unsaved")

    @pytest.mark.parametrize("arg", ["a b", "'; Remove-Item C:\\ -Recurse; '", "$(x)", "--x=`y",
                                     "%PATH%", "a\"b", "", "-", 3],
                             ids=["space", "quote", "subexpression", "backtick", "variable",
                                  "double quote", "empty", "dash", "not text"])
    def test_an_argument_that_is_not_a_plain_word_is_refused_before_anything(self, pc, arg):
        with pytest.raises(ValueError):
            handoff.run(["--json", "launch", arg], 300, pc)
        assert pc.calls == [] and pc.folder is None

    @pytest.mark.parametrize("name", ["100%", 'say "hi"'], ids=["percent", "double quote"])
    def test_a_temporary_folder_no_command_line_carries_is_refused_before_any_task(self, pc,
                                                                                    name):
        """Task Scheduler reads %...% in a command line as a variable of the
        user's, and a double quote would end the path. The folder's path is
        refused before anything is made there (Windows could make no folder
        named with a double quote)."""
        pc.base = pc.tmp / name / handoff.FOLDER
        _WATCHING.append(True)
        try:
            with pytest.raises(PlatformError) as e:
                handoff.run(_args(), 300, pc)
        finally:
            _WATCHING.clear()
        assert e.value.code == "handoff_failed" and "TEMP" in e.value.remedy
        assert name in e.value.message
        assert pc.calls == [] and pc.folder is None and not (pc.tmp / name).exists()
        assert not [seen for seen in _SEEN if name in seen]

    def test_a_short_name_that_spells_out_to_one_no_command_line_carries_is_refused(self, pc):
        """The folder's final path, every short name spelled out, is checked
        again before anything is written into it."""
        real = pc.call_folder

        def call_folder(name, sid):
            folder = real(name, sid)
            folder.path = pc.tmp / "100%" / name
            return folder
        pc.call_folder = call_folder
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "100%" in e.value.message
        assert "/Create" not in pc.verbs() and pc.grants == {}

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
        assert pc.grants == {handoff.CHILD: (USER_SID, "read"),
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
        pc.planted = handoff.CHILD
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "/Create" not in pc.verbs()
        assert (pc.folder / handoff.CHILD).read_text() == "planted"

    def test_cleanup_deletes_only_what_the_caller_made(self, pc):
        """Nothing but the caller's three files and its folder is deleted: a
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

    def test_of_the_users_profile_only_the_state_file_is_opened_never_the_venv(self, pc):
        """The caller reads the user's state file, to name the Python the
        task runs, and opens nothing else of theirs: not their venv."""
        venv = pc.profile / "venv"
        (venv / "Scripts").mkdir(parents=True)
        _WATCHING.append(True)
        try:
            result, _ = handoff.run(_args(), 300, pc)
        finally:
            _WATCHING.clear()
        mine = [p for p in _SEEN if str(pc.profile) in p]
        assert mine and set(mine) == {str(pc.state)}
        assert result["handed_off"]["venv"] == VENV


class TestTheUsersInstall:
    """The task runs the user's own Python, which the caller must name
    first: the venv that venv_path names in the user's state file, a file
    the user controls. Nothing in it is trusted, and a venv that is not a
    plain folder on a drive of this computer is refused before any task."""

    def test_the_task_runs_the_venv_the_state_file_names(self, pc):
        pc.name_venv("D:\\tools\\fzd venv")
        handoff.run(_args(), 300, pc)
        assert pc.action()[0] == "D:\\tools\\fzd venv\\Scripts\\pythonw.exe"

    def test_no_state_file_is_no_install_and_nothing_is_made(self, pc):
        pc.state.unlink()
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"
        assert f"there is no {pc.state_where}" in e.value.message and "EXAMPLE\\alice" in e.value.message
        assert "setup signed in as EXAMPLE\\alice" in e.value.remedy
        assert pc.calls == [] and pc.folder is None

    def test_a_state_file_naming_no_venv_is_no_install(self, pc):
        pc.state.write_text('addin_mode = "copy"\nvenv_path = 7\n')
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install" and "names no venv_path" in e.value.message
        assert pc.calls == [] and pc.folder is None

    @pytest.mark.parametrize("venv, why", [
        ("\\\\server\\share\\venv", "not a folder on a drive"),
        ("\\\\?\\C:\\venv", "not a folder on a drive"),
        ("\\\\.\\pipe\\venv", "not a folder on a drive"),
        ("venv", "not a folder on a drive"),
        ("C:venv", "not a folder on a drive"),
        ("/home/alice/venv", "not a folder on a drive"),
        ("C:\\Users\\alice\\..\\bob\\venv", "not a plain path"),
        ("C:\\Users\\.\\alice\\venv", "not a plain path"),
        ("C:\\Users\\alice\\venv.", "not a plain path"),
        ("C:\\Users\\alice\\\\venv", "not a plain path"),
        ("C:\\Users\\%USERNAME%\\venv", "holds a character"),
        ("C:\\Users\\alice\\venv:stream", "holds a character"),
        ("C:\\Users\\alice\\ven*", "holds a character"),
        ("C:\\Users\\alice\\v\tenv", "holds a character"),
        ("C:\\" + "v" * 200, "longer than"),
        ("C:\\tools/../elsewhere", "not a plain path"),
        ("C:/tools/./venv", "not a plain path"),
        ("C:\\tools/..\\venv", "not a plain path"),
        ("C:\\tools\\venv/..", "not a plain path"),
        ("C:/tools/venv", "uses / as a separator"),
        ("C:\\tools/venv", "uses / as a separator"),
        ("//server/share/venv", "not a folder on a drive"),
        ("\\\\?\\UNC\\server\\share\\venv", "not a folder on a drive"),
        ("/\\?\\C:\\venv", "not a folder on a drive"),
        ("C:\\Users\\alice\\venv ", "not a plain path"),
        ("C:\\Users\\alice\\venv\\\\", "not a plain path"),
        ("C:\\Users\\alice\\venv:$DATA", "holds a character"),
        ("C:\\Users\\NUL\\venv", "names a device"),
        ("C:\\Users\\com1.txt\\venv", "names a device"),
        ("C:\\Users\\conout$\\venv", "names a device"),
        ("C:\\", "not a plain path"),
    ], ids=["share", "device path", "pipe", "relative", "drive-relative", "posix", "dot dot",
            "dot", "trailing dot", "empty step", "variable", "stream", "wildcard", "control",
            "too long", "slash dot dot", "slash dot", "mixed dot dot", "closing slash dot dot",
            "slashes", "mixed", "slash share", "long unc", "slash device path", "trailing space",
            "two closing backslashes", "data stream", "nul", "com1", "conout", "a drive's root"])
    def test_a_venv_that_is_not_a_plain_folder_on_a_drive_is_refused_before_any_task(
            self, pc, venv, why):
        pc.name_venv(venv)
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install" and why in e.value.message
        assert pc.state_where in e.value.message and "setup" in e.value.remedy
        assert pc.calls == [] and pc.folder is None

    @pytest.mark.parametrize("letter, kind, why", [
        ("Z", 4, "a network drive"),
        ("M", 1, "which no drive of this computer is"),
        ("Q", 0, "which no drive of this computer is"),
    ], ids=["network drive", "a letter only a session maps", "unknown"])
    def test_a_venv_on_a_drive_not_of_this_pc_is_not_local_before_any_task(self, pc, letter,
                                                                          kind, why):
        """A mapped network drive shows as one to this account, as does a
        letter this PC has no drive for: one the user's session alone maps,
        to a share or with subst. Neither is run from."""
        pc.drives[letter] = kind
        pc.name_venv(f"{letter}:\\fuzzydroid\\venv")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_not_local" and why in e.value.message
        assert f"{letter}:\\fuzzydroid\\venv" in e.value.message
        assert "EXAMPLE\\alice's desktop" in e.value.remedy
        assert pc.calls == [] and pc.folder is None

    @pytest.mark.parametrize("kind", [2, 3, 5, 6], ids=["removable", "fixed", "cd", "ram disk"])
    def test_a_venv_on_any_drive_of_this_pc_is_run(self, pc, kind):
        pc.drives["E"] = kind
        pc.name_venv("E:\\venv")
        handoff.run(_args(), 300, pc)
        assert pc.action()[0] == "E:\\venv\\Scripts\\pythonw.exe"

    def test_a_state_file_over_the_limit_is_not_read_further(self, pc):
        pc.state.write_bytes(f'venv_path = "{VENV}"\n'.encode() + b"#" * handoff.STATE_LIMIT)
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install" and "larger than" in e.value.message
        assert pc.calls == []

    @pytest.mark.parametrize("error, code, remedy", [
        (handoff.winfs.UnsafeFolder("C:\\Users\\alice\\AppData is a link (a junction or "
                                    "symlink), not a folder"), "handoff_failed",
         handoff.DESKTOP_REMEDY),
        (TimeoutError("reading C:\\...\\fusion.toml was given up after 10s: another process "
                      "holds it (an oplock) and lets nothing through"), "handoff_failed",
         "Run the command again."),
        (PermissionError(13, "Access is denied"), "handoff_failed", "Run the command again."),
        (FileNotFoundError("Windows records no profile folder for S-1-5-21-9-8-7-1104"),
         "handoff_no_user_install", None),
        (handoff.winfs.UnsafeFolder("the profile folder of S-1-5-21-9-8-7-1104, '\\\\s\\p', is "
                                    "not on a drive of this computer"), "handoff_failed",
         handoff.DESKTOP_REMEDY),
    ], ids=["a link", "an oplock", "denied", "no profile", "a profile not on a drive"])
    def test_a_state_file_not_safe_to_read_is_a_typed_error_before_any_task(self, pc, error,
                                                                           code, remedy):
        if "profile" in str(error):
            pc.no_profile = error
        else:
            pc.unreadable = error
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == code and str(error) in e.value.message
        assert e.value.remedy == (remedy or handoff.setup_remedy("EXAMPLE\\alice"))
        assert pc.calls == [] and pc.folder is None


class TestTheUsersAppData:
    """The user's state file is in their Roaming AppData, which folder
    redirection or a policy may put anywhere: the caller finds it where
    their own registry says, expanded as their session expands it, never
    with the caller's environment, and reads no network share as itself.
    child.py then checks that its own %APPDATA% is that folder."""

    def put_state(self, pc, appdata, venv=VENV):
        state = pc.real(appdata).joinpath(*handoff.STATE)
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text('venv_path = "' + venv.replace("\\", "\\\\") + '"\n')

    def test_by_default_it_is_in_the_profile_and_read_beneath_it(self, pc):
        pc.appdata = None  # the registry sets none: Windows' default
        handoff.run(_args(), 300, pc)
        assert pc.read_from == (PROFILE, ("AppData", "Roaming", "fuzzydroid", "fusion.toml"))
        assert f" task {APPDATA} --json" in pc.action()[1]

    @pytest.mark.parametrize("setting", ["%USERPROFILE%\\Roaming Data",
                                         "%userprofile%\\Roaming Data",
                                         "C:\\Users\\%USERNAME%\\Roaming Data",
                                         "c:\\users\\ALICE\\Roaming Data"],
                             ids=["variable", "variable in any case", "user name", "written out"])
    def test_redirected_in_the_profile_it_is_read_there_not_where_appdata_usually_is(self, pc,
                                                                                    setting):
        """The default folder holds another state file, which is not read."""
        moved = PROFILE + "\\Roaming Data"
        pc.name_venv("D:\\stale\\venv")
        self.put_state(pc, moved, "D:\\redirected\\venv")
        pc.appdata = setting
        handoff.run(_args(), 300, pc)
        assert pc.action()[0] == "D:\\redirected\\venv\\Scripts\\pythonw.exe"
        assert pc.read_from[1] == ("Roaming Data", "fuzzydroid", "fusion.toml")
        assert pc.read_from[0].lower() == PROFILE.lower()
        assert f' task "{moved.lower()}" --json' in pc.action()[1].lower()

    def test_redirected_to_a_local_drive_it_is_read_beneath_that_drives_root(self, pc):
        moved = "D:\\Profiles\\alice\\AppData"
        self.put_state(pc, moved)
        pc.appdata = "D:\\Profiles\\%USERNAME%\\AppData"
        handoff.run(_args(), 300, pc)
        assert pc.read_from == ("D:\\", ("Profiles", "alice", "AppData", "fuzzydroid",
                                          "fusion.toml"))
        assert f" task {moved} --json" in pc.action()[1]

    def test_the_callers_own_environment_is_never_used(self, pc, monkeypatch):
        monkeypatch.setenv("USERPROFILE", "C:\\Users\\admin")
        monkeypatch.setenv("USERNAME", "admin")
        monkeypatch.setenv("APPDATA", "C:\\Users\\admin\\AppData\\Roaming")
        pc.appdata = "C:\\Users\\%USERNAME%\\AppData\\Roaming"
        handoff.run(_args(), 300, pc)
        assert f" task {APPDATA} --json" in pc.action()[1]

    @pytest.mark.parametrize("setting", ["\\\\fs01\\users\\%USERNAME%\\AppData\\Roaming",
                                         "//fs01/users/alice/AppData/Roaming",
                                         "\\\\?\\UNC\\fs01\\users\\alice"],
                             ids=["share", "share with slashes", "long share"])
    def test_redirected_to_a_network_share_it_is_never_read(self, pc, setting):
        pc.appdata = setting
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_not_local" and "network share" in e.value.message
        assert "EXAMPLE\\alice's desktop" in e.value.remedy
        assert pc.read_from is None and pc.calls == [] and pc.folder is None

    @pytest.mark.parametrize("kind, why", [(4, "a network drive"),
                                           (1, "which no drive of this computer is")],
                             ids=["network drive", "a letter only their session maps"])
    def test_redirected_to_a_drive_not_of_this_pc_it_is_never_read(self, pc, kind, why):
        pc.drives["H"] = kind
        pc.appdata = "H:\\AppData\\Roaming"
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_not_local" and why in e.value.message
        assert pc.read_from is None and pc.calls == []

    @pytest.mark.parametrize("setting, why", [
        ("%HOMESHARE%\\AppData", "names %HOMESHARE%, which only EXAMPLE\\alice's own session"),
        ("%USERPROFILE%\\..\\bob\\AppData\\Roaming", "not a plain path"),
        ("%USERPROFILE%/../bob/AppData/Roaming", "not a plain path"),
        ("AppData\\Roaming", "not a folder on a drive"),
        ("C:\\Users\\alice\\100%\\AppData", "holds a character"),
    ], ids=["another variable", "dot dot", "slash dot dot", "relative", "lone percent"])
    def test_one_the_caller_cannot_tell_from_their_registry_is_refused(self, pc, setting, why):
        pc.appdata = setting
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and why in e.value.message
        assert e.value.remedy == handoff.DESKTOP_REMEDY
        assert pc.read_from is None and pc.calls == []

    def test_a_registry_not_loaded_is_a_typed_error_before_anything_is_read(self, pc):
        pc.appdata = FileNotFoundError(f"the registry of {USER_SID} is not loaded")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "is not loaded" in e.value.message
        assert e.value.remedy == handoff.DESKTOP_REMEDY
        assert pc.read_from is None and pc.calls == []

    def test_an_appdata_of_their_session_elsewhere_runs_nothing_and_says_so(self, tmp_path):
        pc = FakeSystem(tmp_path, task="appdata elsewhere")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "not where this account read it" in e.value.message
        assert "\\\\fs01" in e.value.message and e.value.remedy == handoff.DESKTOP_REMEDY
        assert not pc.folder.exists() and pc.registered == set()


class TestNoInstallOfTheirOwn:
    def test_no_install_is_reported_by_the_users_task_typed(self, tmp_path):
        pc = FakeSystem(tmp_path, task="no install")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"
        assert "EXAMPLE\\alice" in e.value.message and "there is no C:\\Users\\alice" in e.value.message
        assert "setup signed in as EXAMPLE\\alice" in e.value.remedy
        assert pc.registered == set() and not pc.folder.exists()

    def test_no_pythonw_to_run_is_no_install_without_waiting_for_the_start(self, tmp_path):
        """Task Scheduler could not start the venv's pythonw.exe: its last
        result says so, and the caller, which never opens the venv, asks."""
        pc = FakeSystem(tmp_path, task="no pythonw")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"
        assert PYTHONW in e.value.message and "0x80070002" in e.value.message
        assert "setup signed in as EXAMPLE\\alice" in e.value.remedy
        assert pc.clock <= 1000.0 + 2 * handoff.STATUS_EVERY
        assert "/End" in pc.verbs() and pc.registered == set() and not pc.folder.exists()

    def test_a_venv_the_users_session_maps_to_a_share_is_not_local(self, tmp_path):
        """The user's session may map a letter this account sees as a drive
        of this PC to a share: child.py, as the user, refuses it."""
        pc = FakeSystem(tmp_path, task="not local")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_not_local" and "a network drive" in e.value.message
        assert "EXAMPLE\\alice's desktop" in e.value.remedy

    def test_a_task_windows_may_not_run_is_a_typed_failure(self, tmp_path):
        pc = FakeSystem(tmp_path, task="blocked")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and "0x800704EC" in e.value.message
        assert e.value.remedy == handoff.START_REMEDY
        assert pc.clock <= 1000.0 + 2 * handoff.STATUS_EVERY

    def test_a_task_that_finished_between_two_looks_comes_back(self, tmp_path):
        """Task Scheduler says the task ended (0) just as its result is written."""
        pc = FakeSystem(tmp_path, task="never starts")

        def status():
            if pc.folder.exists() and not (pc.folder / handoff.RESULT).stat().st_size:
                pc.task = "ok"
                pc._run_task()
                pc.last_result = 0
        pc.status = status
        result, code = handoff.run(_args(), 300, pc)
        assert code == 0 and result["status"] == "ok"

    def test_a_python_that_does_not_run_is_no_install(self, tmp_path):
        pc = FakeSystem(tmp_path, task="python fails")
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_no_user_install"
        assert "No Python at" in e.value.message and VENV in e.value.message

    def test_a_failing_child_is_a_typed_failure(self, tmp_path):
        pc = FakeSystem(tmp_path, task="child fails")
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

    @pytest.mark.parametrize("stops", ["reports", "ends"])
    def test_a_timeout_ends_the_task_and_says_the_command_stopped(self, tmp_path, stops):
        """Ending the task ends child.py's process, and the command's job with
        it; or child.py, seeing what started it gone, ends the job and says so."""
        pc = FakeSystem(tmp_path, task="hangs")
        pc.stops = stops
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_timeout"
        assert "within 300s, so its task was ended" in e.value.message
        assert "with it the command's Python" in e.value.message
        assert "never stops Fusion itself" in e.value.message
        assert e.value.remedy == handoff.TIMEOUT_REMEDY
        assert pc.verbs().index("/End") < pc.verbs().index("/Delete")

    def test_a_timeout_the_session_does_not_confirm_says_it_may_still_run(self, tmp_path):
        pc = FakeSystem(tmp_path, task="hangs")
        pc.stops = None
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

    @pytest.mark.parametrize("task", ["never starts", "crashes", "child fails"])
    def test_a_child_that_does_not_run_points_to_the_users_setup(self, tmp_path, task):
        pc = FakeSystem(tmp_path, task=task)
        with pytest.raises(PlatformError) as e:
            handoff.run(_args(), 300, pc)
        assert e.value.code == "handoff_failed" and e.value.remedy == handoff.START_REMEDY
        assert "setup signed in as themselves" in e.value.remedy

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
        assert "did not start" in e.value.message and "/End" in pc.verbs()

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
    """handoff_child.py's command, which its task runs with the user's Python."""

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
        """As its task runs the command: a copy outside the package, `python
        -I`, printing its record as one line of ASCII."""
        (tmp_path / handoff.CHILD).write_bytes(handoff.child_program())
        p = subprocess.run([sys.executable, "-I", str(tmp_path / handoff.CHILD), "command",
                            "--json", "nope"], capture_output=True, timeout=120)
        line = p.stdout.decode("ascii").strip().splitlines()[-1]
        record = json.loads(line)
        assert p.returncode == 2 and record["failure"] == "usage" and "nope" in record["stderr"]

    @pytest.mark.parametrize("argv", [["--json", "ping"], ["task"]], ids=["no mode", "no appdata"])
    def test_without_a_mode_or_its_appdata_it_runs_nothing(self, tmp_path, argv):
        (tmp_path / handoff.CHILD).write_bytes(handoff.child_program())
        p = subprocess.run([sys.executable, "-I", str(tmp_path / handoff.CHILD), *argv],
                           capture_output=True, timeout=120)
        assert p.returncode == 2 and b"usage" in p.stderr and not p.stdout


class TestTheInstallLookup:
    """How the task finds the user's install, as the user: the same rules
    the caller applies to name the Python it runs."""

    @pytest.fixture
    def appdata(self, tmp_path, monkeypatch):
        monkeypatch.setenv("APPDATA", str(tmp_path / "Roaming"))
        (tmp_path / "Roaming" / "fuzzydroid").mkdir(parents=True)
        return tmp_path / "Roaming"

    def _state(self, appdata, text):
        (appdata / "fuzzydroid" / "fusion.toml").write_text(text)

    @pytest.mark.parametrize("text, venv", [
        ('venv_path = "C:\\\\Users\\\\a\\\\venv"\n', "C:\\Users\\a\\venv"),
        ('addin_mode = "copy"\r\n  venv_path\t=  "D:\\\\v"  \r\n', "D:\\v"),
        ('venv_path = \'C:\\v\'\n', None),
        ('# venv_path = "C:\\\\v"\n', None),
        ('venv_path = "C:\\\\v\\"x"\n', None),
        ('other_venv_path = "C:\\\\v"\n', None),
    ], ids=["as setup writes it", "crlf and spacing", "literal string", "a comment", "a quote",
            "another key"])
    def test_venv_path_is_read_as_the_setup_writes_it(self, text, venv):
        assert handoff_child.venv_from_state(text) == venv

    @pytest.mark.parametrize("venv", ["C:\\Users\\alice\\AppData\\Local\\fuzzydroid\\fusion\\venv",
                                      "D:\\a b\\[x]\\v.env", "c:\\v"])
    def test_a_plain_folder_on_a_drive_is_fine(self, venv):
        assert handoff_child.venv_problem(venv) is None

    def test_no_appdata_is_no_install(self, monkeypatch):
        monkeypatch.delenv("APPDATA", raising=False)
        result = {}
        assert handoff_child.find_install(result, APPDATA, _FIXED) is None
        assert result["failure"] == "no_install" and "APPDATA" in result["detail"]

    def test_no_state_file_is_no_install(self, appdata):
        result = {}
        assert handoff_child.find_install(result, str(appdata), _FIXED) is None
        assert result["failure"] == "no_install" and result["detail"].startswith("there is no ")

    def test_no_venv_path_is_no_install(self, appdata):
        self._state(appdata, 'addin_mode = "copy"\n')
        result = {}
        assert handoff_child.find_install(result, str(appdata), _FIXED) is None
        assert "names no venv_path" in result["detail"]

    def test_a_venv_that_is_not_plain_is_no_install(self, appdata):
        self._state(appdata, 'venv_path = "\\\\\\\\server\\\\share\\\\venv"\n')
        result = {}
        assert handoff_child.find_install(result, str(appdata), _FIXED) is None
        assert result["venv"] == "\\\\server\\share\\venv"
        assert "not a folder on a drive of this computer" in result["detail"]

    @pytest.mark.parametrize("kind, why", [(4, "a network drive"),
                                           (1, "which no drive of this computer is")],
                             ids=["network drive", "no such drive"])
    def test_a_venv_on_a_drive_its_session_maps_is_not_local(self, appdata, kind, why):
        """As the user, child.py sees the drive letters their own session
        maps, which the caller may not."""
        self._state(appdata, 'venv_path = "C:\\\\tools\\\\venv"\n')
        roots, result = [], {}
        assert handoff_child.find_install(result, str(appdata),
                                          lambda root: roots.append(root) or kind) is None
        assert roots == ["C:\\"] and result["failure"] == "not_local" and why in result["detail"]

    def test_an_appdata_other_than_the_callers_runs_nothing(self, appdata, tmp_path):
        """The caller read the state file in another folder than this
        account's own %APPDATA%: two state files could name two venvs."""
        self._state(appdata, 'venv_path = "C:\\\\tools\\\\venv"\n')
        result = {}
        assert handoff_child.find_install(result, str(tmp_path / "elsewhere"), _FIXED) is None
        assert result["failure"] == "appdata" and str(appdata) in result["detail"]
        assert "venv" not in result

    def test_the_same_appdata_in_another_case_or_with_a_closing_separator_is_the_same(
            self, appdata):
        self._state(appdata, 'venv_path = "C:\\\\nowhere\\\\venv"\n')
        result = {}
        assert handoff_child.find_install(result, str(appdata).upper() + "\\", _FIXED) is None
        assert result["failure"] == "no_install" and result["venv"] == "C:\\nowhere\\venv"

    def test_a_venv_without_its_python_is_no_install(self, appdata):
        self._state(appdata, 'venv_path = "C:\\\\nowhere\\\\venv"\n')
        result = {}
        assert handoff_child.find_install(result, str(appdata), _FIXED) is None
        assert result["venv"] == "C:\\nowhere\\venv" and "is missing" in result["detail"]


class _FakeWin:
    """handoff_child's kernel32 calls, on any OS: files written in place, a
    job that records what it holds and kills it when ended, and the process
    that started the task, which ends once `starter_ends` says so."""

    def __init__(self, starter="watched"):
        self.starter_state, self.starter_ends = starter, lambda: False
        self.held, self.ended_jobs, self.closed = [], [], []
        self.refuse_add = False

    def write_in_place(self, path, data):
        before = os.stat(path).st_ino
        with open(path, "r+b") as f:
            f.truncate(0)
            f.write(json.dumps(data).encode())
        assert os.stat(path).st_ino == before

    def starter(self):
        return {"gone": handoff_child._GONE, "unwatched": None}.get(self.starter_state, "starter")

    def ended(self, process):
        assert process == "starter"
        return self.starter_ends()

    def drive_type(self, root):
        return 3

    def job(self):
        return "job"

    def add(self, job, pid):
        if self.refuse_add:
            raise PermissionError(5, "AssignProcessToJobObject: Access is denied")
        self.held.append(pid)

    def end(self, job):
        self.ended_jobs.append(job)
        for pid in self.held:
            os.kill(pid, 9)

    def close(self, handle):
        self.closed.append(handle)


class TestTheTaskHalf:
    """child.py's task, on any OS, with _FakeWin for its Windows calls and
    this test's Python as the user's: it reports itself, runs the command in
    its job, and writes the result in place."""

    @pytest.fixture
    def call(self, tmp_path, monkeypatch):
        folder = tmp_path / "call"
        folder.mkdir()
        for name in (handoff.STARTED, handoff.RESULT):
            (folder / name).write_bytes(b"")
        (folder / handoff.CHILD).write_bytes(handoff.child_program())
        monkeypatch.setattr(handoff_child, "__file__", str(folder / handoff.CHILD))
        win = _FakeWin()
        monkeypatch.setattr(handoff_child, "_Win", lambda: win)

        def find_install(result, expected, drive_type):
            assert expected == APPDATA and drive_type == win.drive_type
            result["venv"] = sys.prefix
            return Path(sys.executable)
        monkeypatch.setattr(handoff_child, "find_install", find_install)
        return types.SimpleNamespace(folder=folder, win=win)

    def result(self, call):
        return json.loads((call.folder / handoff.RESULT).read_bytes())

    def test_it_reports_itself_and_writes_the_commands_record(self, call):
        assert handoff_child.task(APPDATA, ["--json", "nope"]) == 0
        assert json.loads((call.folder / handoff.STARTED).read_bytes()) == {"pid": os.getpid()}
        result = self.result(call)
        assert result["failure"] is None and result["venv"] == sys.prefix
        assert result["python_exit"] == 2 and len(call.win.held) == 1
        record = json.loads(result["record"])
        assert record["failure"] == "usage" and "nope" in record["stderr"]
        assert call.win.closed == ["job", "starter"] and call.win.ended_jobs == []

    def test_once_what_started_it_is_gone_it_ends_the_job_and_says_so(self, call):
        (call.folder / handoff.CHILD).write_bytes(_with_command(
            "def command(args):\n    import time\n    time.sleep(300)\n"))
        polls = []
        call.win.starter_ends = lambda: polls.append(1) or len(polls) > 2
        start = time.monotonic()
        assert handoff_child.task(APPDATA, ["--json", "launch"]) == 0
        result = self.result(call)
        assert result["failure"] == "stopped" and "ended" in result["detail"]
        assert call.win.ended_jobs == ["job"] and time.monotonic() - start < 60

    def test_when_what_started_it_is_already_gone_it_runs_nothing(self, call):
        call.win.starter_state = "gone"
        handoff_child.task(APPDATA, ["--json", "launch"])
        result = self.result(call)
        assert result["failure"] == "stopped" and "before the command started" in result["detail"]
        assert call.win.held == [] and call.win.closed == []

    def test_a_starter_it_may_not_watch_leaves_the_command_to_run(self, call):
        call.win.starter_state = "unwatched"
        handoff_child.task(APPDATA, ["--json", "nope"])
        assert self.result(call)["failure"] is None and call.win.closed == ["job"]

    def test_a_command_it_cannot_put_in_its_job_is_stopped_and_reported(self, call):
        (call.folder / handoff.CHILD).write_bytes(_with_command(
            "def command(args):\n    import time\n    time.sleep(300)\n"))
        call.win.refuse_add = True
        start = time.monotonic()
        handoff_child.task(APPDATA, ["--json", "launch"])
        result = self.result(call)
        assert result["failure"] == "child" and "Access is denied" in result["detail"]
        assert time.monotonic() - start < 60

    def test_no_install_is_reported_without_running_anything(self, call, monkeypatch):
        def find_install(result, expected, drive_type):
            result.update(failure="no_install", detail="there is no C:\\x\\fusion.toml")
        monkeypatch.setattr(handoff_child, "find_install", find_install)
        handoff_child.task(APPDATA, ["--json", "launch"])
        assert self.result(call)["failure"] == "no_install" and call.win.held == []


def _FIXED(root):
    """GetDriveTypeW for a drive of this computer: DRIVE_FIXED."""
    return 3


def _venv():
    """This test's own Python environment, as the user's install: its venv,
    whose pythonw.exe the task runs and whose python.exe runs the command."""
    venv = Path(sys.prefix)
    assert sys.prefix != sys.base_prefix, "the Fusion suite runs in a venv"
    assert (venv / "Scripts" / "pythonw.exe").is_file() and (venv / "Scripts" / "python.exe").is_file()
    return venv


def _task(folder, args):
    """The task's command line for child.py in `folder`, as Task Scheduler runs it."""
    command, arguments = handoff.action(str(_venv()), folder / handoff.CHILD,
                                        os.environ["APPDATA"], args)
    return [command, *arguments]


def _call(folder, child=None):
    """A call folder as the handoff makes it, with the rights it grants the
    user, here this account: child.py (or `child`), which it may only read,
    and the empty results, whose data alone it may write (and read back)."""
    from fuzzydroid_fusion.core import winfs

    me = handoff.process_sid(os.getpid())
    folder.mkdir()
    files = {handoff.CHILD: handoff.child_program() if child is None else child,
             handoff.STARTED: b"", handoff.RESULT: b""}
    for name, data in files.items():
        grant = winfs.READ if name == handoff.CHILD else winfs.READ | winfs.WRITE_DATA
        winfs.create_file(folder / name, data, [handoff.SYSTEM_SID], [(me, grant)])
    return files


def _install(tmp_path, monkeypatch):
    """This test's own Python environment as the user's install."""
    appdata = tmp_path / "Roaming"
    (appdata / "fuzzydroid").mkdir(parents=True)
    venv = _venv()
    (appdata / "fuzzydroid" / "fusion.toml").write_text(
        'addin_mode = "copy"\nvenv_path = "' + str(venv).replace("\\", "\\\\") + '"\n')
    monkeypatch.setenv("APPDATA", str(appdata))
    return venv


def _with_command(body: str) -> bytes:
    """child.py with its command replaced by `body`, its task as shipped."""
    source = handoff.child_program().decode("utf-8")
    guard = '\nif __name__ == "__main__":'
    assert source.count(guard) == 1
    return source.replace(guard, "\n" + body + guard).encode("utf-8")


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


# A stand-in for the command: starts a "Fusion" as `launch` starts Fusion (a
# detached process of its own), says who is who in REPORT, then waits or ends.
_STARTS_FUSION = """
def command(args):
    import json, os, subprocess, sys, time
    fusion = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"],
                              creationflags=subprocess.DETACHED_PROCESS
                              | subprocess.CREATE_NEW_PROCESS_GROUP,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
    with open(REPORT + ".tmp", "w") as f:
        json.dump({"python": os.getpid(), "fusion": fusion.pid}, f)
    os.replace(REPORT + ".tmp", REPORT)
    if WAIT:
        time.sleep(300)
    print(json.dumps({"exit_code": 0, "stdout": "{}", "stderr": "", "failure": None}))
    return 0
"""


def _stop_fusion(report):
    if report.exists():
        subprocess.run([str(handoff.system_folder() / "taskkill.exe"), "/F", "/PID",
                        str(json.loads(report.read_text())["fusion"])], capture_output=True)


@pytest.mark.skipif(os.name != "nt", reason="the task runs on Windows only")
class TestTheTaskOnWindows:
    """child.py run as its task runs it, by the venv's pythonw.exe, as this
    account, with only the rights the handoff grants the user."""

    def test_it_finds_the_install_and_writes_its_result_in_place(self, tmp_path, monkeypatch):
        venv = _install(tmp_path, monkeypatch)
        folder = tmp_path / "call"
        files = _call(folder)
        ids = {name: os.stat(folder / name).st_ino for name in files}
        p = subprocess.run(_task(folder, ["--json", "nope"]), capture_output=True, timeout=180)
        assert p.returncode == 0, p.stderr
        started = json.loads((folder / handoff.STARTED).read_bytes())
        result = json.loads((folder / handoff.RESULT).read_bytes())
        assert isinstance(started["pid"], int)
        assert result["failure"] is None and result["venv"] == str(venv), result
        record = json.loads(result["record"])
        assert record["failure"] == "usage" and "nope" in record["stderr"]
        assert sorted(os.listdir(folder)) == sorted(files)  # nothing replaced or added
        assert {name: os.stat(folder / name).st_ino for name in files} == ids

    def test_from_a_folder_with_spaces_brackets_and_quotes_it_runs_its_own_file(self, tmp_path,
                                                                               monkeypatch):
        _install(tmp_path, monkeypatch)
        decoy = tmp_path / "a1"
        decoy.mkdir()
        (decoy / handoff.CHILD).write_text("open(__file__ + '.ran', 'w').close()")
        folder = tmp_path / "a[1] b'c"
        _call(folder)
        subprocess.run(_task(folder, ["--json", "nope"]), capture_output=True, timeout=180)
        result = json.loads((folder / handoff.RESULT).read_bytes())
        assert json.loads(result["record"])["failure"] == "usage"
        assert not list(decoy.glob("*.ran"))

    def test_without_an_install_it_says_so(self, tmp_path, monkeypatch):
        monkeypatch.setenv("APPDATA", str(tmp_path / "nobody"))
        folder = tmp_path / "call"
        _call(folder)
        subprocess.run(_task(folder, ["--json", "ping"]), capture_output=True, timeout=180)
        result = json.loads((folder / handoff.RESULT).read_bytes())
        assert result["failure"] == "no_install" and "there is no" in result["detail"]

    def test_once_what_the_task_started_ends_the_command_stops_but_not_what_it_started(
            self, tmp_path, monkeypatch):
        """Task Scheduler ends a task by ending the program it started. The
        command's Python then ends, and the "Fusion" it started runs on."""
        _install(tmp_path, monkeypatch)
        report = tmp_path / "report.json"
        folder = tmp_path / "call"
        _call(folder, _with_command(f"REPORT, WAIT = {str(report)!r}, True\n" + _STARTS_FUSION))
        task = subprocess.Popen(_task(folder, ["--json", "launch"]), stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            _until(report.exists, 120)
            pids = json.loads(report.read_text())
            child = json.loads((folder / handoff.STARTED).read_bytes())["pid"]
            assert _alive(pids["python"]) and _alive(pids["fusion"]) and _alive(child)
            task.kill()  # as Task Scheduler ends the task
            _until(lambda: not _alive(pids["python"]), 30)
            _until(lambda: not _alive(child) or (folder / handoff.RESULT).stat().st_size, 30)
            if (folder / handoff.RESULT).stat().st_size:
                assert json.loads((folder / handoff.RESULT).read_bytes())["failure"] == "stopped"
            assert _alive(pids["fusion"])
        finally:
            task.kill()
            _stop_fusion(report)

    def test_a_command_that_ends_leaves_what_it_started_running(self, tmp_path, monkeypatch):
        """The job ends with the task, and the "Fusion" the command started
        is not in it."""
        _install(tmp_path, monkeypatch)
        report = tmp_path / "report.json"
        folder = tmp_path / "call"
        _call(folder, _with_command(f"REPORT, WAIT = {str(report)!r}, False\n" + _STARTS_FUSION))
        try:
            p = subprocess.run(_task(folder, ["--json", "launch"]), capture_output=True,
                               timeout=180)
            assert p.returncode == 0, p.stderr
            result = json.loads((folder / handoff.RESULT).read_bytes())
            assert result["failure"] is None and json.loads(result["record"])["exit_code"] == 0
            pids = json.loads(report.read_text())
            time.sleep(1)
            assert not _alive(pids["python"]) and _alive(pids["fusion"])
        finally:
            _stop_fusion(report)


class TestTheCli:
    @pytest.fixture
    def handing_off(self, monkeypatch, pc):
        monkeypatch.setattr(handoff, "needed", lambda: True)
        monkeypatch.setattr(handoff, "WindowsSystem", lambda: pc)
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
        assert handing_off.action()[1].endswith(f" task {APPDATA} --json launch --timeout 120.0")

    def test_quit_hands_off_with_its_flags(self, handing_off):
        code, out = self.run("quit", "--discard-unsaved")
        assert code == 0 and " --discard-unsaved" in handing_off.action()[1]
        assert "--wait-uploads" not in handing_off.action()[1]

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
