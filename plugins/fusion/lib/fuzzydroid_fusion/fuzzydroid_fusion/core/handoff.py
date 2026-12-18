r"""Windows: run `launch` and `quit` in the signed-in user's desktop session.

Windows runs every ssh login and every service in session 0, which cannot see
or answer the windows of a user's desktop, nor start Fusion there. When
fzd-fusion runs outside the desktop session that holds Fusion (or, with no
Fusion running, the console's), `launch` and `quit` hand the command off:

1. The target is the session holding Fusion, else the console session, and
   the user signed in there; with no one signed in there is nothing to hand
   off to (`no_desktop_session`). Fusion in several sessions none of which is
   the console's, or a Fusion running as an account other than its session's
   user, leaves no one target: the command is refused, naming them
   (`handoff_ambiguous`). Of the target, the caller knows only what Windows
   says: their session, name and SID, the profile folder it records for
   that SID, and their own registry, loaded while they are signed in.
2. The caller finds the user's own install of the plugin: the venv that
   venv_path names in their state file, %APPDATA%\fuzzydroid\fusion.toml.
   Their %APPDATA% is where their registry says (the AppData of their User
   Shell Folders, which folder redirection and policies set; Windows'
   %USERPROFILE%\AppData\Roaming if it sets none), expanded as their session
   expands it: %USERPROFILE% as that profile folder and %USERNAME% as their
   name, never with the caller's environment; any other variable is
   refused (`handoff_failed`). Nothing runs as the user to find it.
   AppData redirected to a network share, or to a drive that is not one of
   this computer, is never read across the network as the caller
   (`handoff_not_local`). The state file is the one thing of the user's the
   caller opens: from the profile folder down if AppData is in it, else
   from its drive's root, each folder held open and refused if it is a
   link, the file refused if it is a link or has another name, by handle,
   no more than STATE_LIMIT bytes, and given up within winfs.STALL_LIMIT
   should the user's oplock hold it up (`handoff_failed`). Read from
   elsewhere than the profile, it is still only ever a fuzzydroid\fusion.toml,
   whose venv_path the caller reads and the task then runs only as the
   user, with their rights. The venv must be a
   plain folder on a drive of this computer (handoff_child.venv_problem),
   whatever separator its steps use; a network drive, or a letter this
   computer has no drive for (one the user's session maps on its own), is
   refused (`handoff_not_local`), and child.py checks the letter again as
   the user, whose session may map it otherwise. Nothing in the venv is
   opened: a link (a junction) on its path is the user's to make, since the
   task runs only as them, with their rights. With no state file, no
   venv_path or an unusable one, the command is refused before any task
   (`handoff_no_user_install`).
3. The caller makes a folder for the call in its own temporary folder, which
   the user cannot change, with its final access list from the start: full
   control for the caller and SYSTEM, and for the user only passing through
   it. In it the caller writes handoff_child.py (as child.py), which the
   user may only read, and the empty files started.json and result.json,
   whose data alone the user may write: never delete, rename or relink them,
   nor change their attributes, access list or owner.
4. A one-off Task Scheduler task is registered as that user, by SID, with an
   interactive token: it runs only in the user's own signed-in session, and
   no password is stored or needed. Registering a task for another user
   takes an administrator (`handoff_not_permitted`). Its action runs a
   program directly, with plain arguments: the venv's own pythonw.exe, which
   opens no console, so nothing shows on the user's desktop, on child.py:
   `pythonw.exe -I child.py task <appdata> <arguments>`, where <appdata> is
   the Roaming AppData the caller read the state file in. No shell, script
   host or console host runs, and nothing is encoded. schtasks is run by its
   full path in System32, never by a name Windows would look up in the
   current folder first.
5. As the user, child.py finds their install again, as their own %APPDATA%
   says, which must be <appdata>: one state file, the one the caller read,
   names the venv (`handoff_failed` otherwise, and nothing runs). It runs
   their fzd-fusion command with that venv's Python, in a job object (see
   handoff_child). It writes the result into result.json in place. With no install there, or its environment gone, the result says so
   (`handoff_no_user_install`); a user's CLI too old for the command fails
   typed (`handoff_user_install_outdated`). Since the caller ships child.py,
   the result's layout never depends on the version of the user's plugin.
   Should Task Scheduler not start the venv's pythonw.exe, the task's last
   result says why: a missing program is `handoff_no_user_install`, anything
   else `handoff_failed`.
6. The caller waits for that result and for child.py's process, up to the
   command's own deadline, reading no more than RESULT_LIMIT bytes and
   trusting nothing in them. It holds started.json and result.json open
   from the moment it makes them, and reads them through those handles, so
   the user cannot stall it with an oplock. Then it deletes the task and, by
   handle and without following any link, the files it made and the folder,
   whatever happened; it returns the result as if the command had run here,
   with `handed_off: {session, user, venv}`.
7. Past the deadline it ends the task. Task Scheduler then ends the program
   it started, and child.py's process ends with it or, seeing it gone, ends
   its job: either way the command's Python and what runs in its job end.
   Fusion and anything else the command started leave the job as they
   start, so the handoff never stops Fusion itself. The caller never stops a
   process the user's side names: it only watches child.py's process, and
   the timeout says whether that then ended or reported the command stopped
   (`handoff_timeout`).

So, of what the user controls, the caller reads their state file alone, as
above, and never writes or deletes anything of theirs. The caller's folder
for the handoffs must be one only it, SYSTEM and administrators own or may
write, reached through no link (`handoff_unsafe_folder` otherwise); it is
held open while in use, so it cannot be swapped for a link. The task's
definition is written into the caller's own temporary folder too.

Task names carry their deadline, so each handoff also removes the tasks, and
the call folders in its own handoff folder, an earlier one left past theirs;
the task itself also expires then, and Task Scheduler deletes it, should the
caller be killed first. Commands that only talk to the bridge need no
handoff: the add-in's named pipe admits the user, SYSTEM and administrators
from any session of the computer, and core.bridge finds the pipe of the
account running Fusion (see bridge-protocol.md).
"""
from __future__ import annotations

import contextlib
import csv
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
from typing import Optional
from xml.sax.saxutils import escape

from fuzzydroid_fusion.core import winfs
from fuzzydroid_fusion.core.desktop import PlatformError
from fuzzydroid_fusion.core.handoff_child import (HANDED_OFF_ENV, RESULT, STARTED, STATE_LIMIT,
                                                  drive_problem, path_problem, venv_from_state,
                                                  venv_problem)

TASK_PREFIX = "fzd-fusion-handoff-"
FOLDER = "fzd-fusion-handoff"  # in the caller's temporary folder
CHILD = "child.py"
# The user's state file, in their Roaming AppData.
STATE = ("fuzzydroid", "fusion.toml")
# A user's Roaming AppData when their User Shell Folders set none, as Windows has it.
DEFAULT_APPDATA = "%USERPROFILE%\\AppData\\Roaming"
SYSTEM_SID = "S-1-5-18"
ADMINISTRATORS_SID = "S-1-5-32-544"
# The most of result.json the caller reads; a larger one is refused.
RESULT_LIMIT = 1 << 20
# How long the task may take to start the command (Python starting).
START_TIMEOUT = 60.0
# How often, until child.py reports it started, the caller asks Task Scheduler how the task fares.
STATUS_EVERY = 2.0
# Beyond the command's own timeout: Python starting, and the command's last steps.
MARGIN = 120.0
# The longest wait between two reads of the result.
POLL = 0.5
# How long, once the task is ended, its script has to report the command stopped.
STOP_GRACE = 15.0
# An fzd-fusion argument on the task's command line: a plain word.
_ARGUMENT = re.compile(r"-{0,2}[A-Za-z0-9][A-Za-z0-9._]*(-[A-Za-z0-9._]+)*")

NO_SESSION_REMEDY = ("Ask the user to sign in on the PC (or to set up automatic sign-in), "
                     "then run the command again.")
NOT_PERMITTED_REMEDY = ("Connect with an account that is an administrator of the PC, or as the "
                        "signed-in user; or run the command from a terminal on the user's desktop.")
DESKTOP_REMEDY = "Run the command from a terminal on the desktop where Fusion runs."
START_REMEDY = ("Run the command again. If it fails the same way, ask the user to run the Fusion "
                "plugin's setup signed in as themselves, which repairs its Python environment; "
                "or run the command from a terminal on their desktop.")
TIMEOUT_REMEDY = "Run `fzd-fusion --json launch` to see Fusion's state."
UNSTOPPED_REMEDY = ("Wait a minute for the command to end in the user's session; then run "
                    "`fzd-fusion --json launch` to see Fusion's state.")


def not_local_remedy(user: str) -> str:
    """Run it as the user, who reads their own files with their own rights."""
    return (f"Run the command from a terminal on {user}'s desktop, signed in as {user}: there it "
            "runs as them, with no handoff. Or ask them to keep the Fusion plugin's files on a "
            "drive of this PC.")


def setup_remedy(user: str, update: bool = False) -> str:
    """Set up (or update, then set up) the plugin in `user`'s own account."""
    first = f"Update the Fusion plugin in {user}'s own account, then run" if update else "Run"
    return (f"{first} the Fusion plugin's setup signed in as {user}; then run the command "
            "again.")


def unsafe_remedy(path) -> str:
    return (f"Delete {path}, which is in your own temporary folder; the next command makes it "
            "again, open only to you, SYSTEM and administrators. Then run the command again.")


@dataclass
class Target:
    session: int
    user: str   # DOMAIN\name
    sid: str


# ── When to hand off ─────────────────────────────────────────────────────────


def needed() -> bool:
    """True on Windows when this process cannot reach the desktop that holds
    Fusion, or, with no Fusion running, its own session's desktop: an ssh
    login or a service. Never inside a handed-off command."""
    if sys.platform != "win32" or os.environ.get(HANDED_OFF_ENV):
        return False
    from fuzzydroid_fusion.core import windows

    pids = windows.running_pids()
    return not windows.ui_access(pids[0] if pids else None)


def find_target(system) -> Target:
    """The session to hand off to and its user. PlatformError
    `no_desktop_session` if no one is signed in there, `handoff_ambiguous` if
    no one session or user is the one: Fusion in several sessions, none the
    console's, or a Fusion of another account than its session's user."""
    fusions = system.fusion_processes()  # (pid, session, account SID or None)
    sessions = sorted({session for _, session, _ in fusions if session})
    console = system.console_session()
    if len(sessions) > 1:
        if console not in sessions:
            held = ", ".join(f"session {s} ({system.session_user(s) or 'no one signed in'})"
                             for s in sessions)
            raise PlatformError(
                "handoff_ambiguous",
                f"Fusion runs in several desktop sessions ({held}), none of them this PC's "
                "screen, so there is no telling which one the command is for.",
                DESKTOP_REMEDY)
        sessions = [console]
    session = sessions[0] if sessions else console
    user = system.session_user(session) if session else None
    if not user:
        raise PlatformError(
            "no_desktop_session",
            "fzd-fusion runs outside the user's desktop (over ssh, or as a service), and no user "
            "is signed in on this PC's screen to start or quit Fusion for.",
            NO_SESSION_REMEDY)
    sid = system.session_sid(session)
    if not sid:
        raise PlatformError(
            "handoff_failed",
            f"The account of {user}, signed in on this PC's screen (session {session}), could not "
            "be read.", NOT_PERMITTED_REMEDY)
    strangers = [(pid, account) for pid, s, account in fusions if s == session and account != sid]
    if strangers:
        named = ", ".join(f"pid {pid} as {account or 'an account this one may not read'}"
                          for pid, account in strangers)
        raise PlatformError(
            "handoff_ambiguous",
            f"Fusion in session {session} runs as another account than {user}, who is signed in "
            f"there ({named}), so the command cannot run as the account that runs Fusion.",
            DESKTOP_REMEDY)
    return Target(session=session, user=user, sid=sid)


# ── What the task runs ───────────────────────────────────────────────────────


def check_arguments(args: list[str]) -> None:
    """ValueError unless each fzd-fusion argument is a plain word, which no
    command line, Task Scheduler or Python reads as anything but itself."""
    for arg in args:
        if not isinstance(arg, str) or not _ARGUMENT.fullmatch(arg):
            raise ValueError(f"not a plain fzd-fusion argument: {arg!r}")


def child_program() -> bytes:
    """handoff_child.py, which the task runs with the user's Python."""
    return Path(__file__).with_name("handoff_child.py").read_bytes()


def system_folder() -> Path:
    """Windows' System32 folder, from Windows itself."""
    import ctypes

    buf = ctypes.create_unicode_buffer(260)
    n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, len(buf))
    if not 0 < n < len(buf):
        raise OSError("GetSystemDirectoryW failed")
    return Path(buf.value)


def pythonw(venv: str) -> str:
    """The venv's pythonw.exe: its Python, which opens no console."""
    return str(PureWindowsPath(venv) / "Scripts" / "pythonw.exe")


def action(venv: str, child: Path, appdata: str, args: list[str]) -> tuple[str, list[str]]:
    """The program the task runs and its arguments: the user's venv's
    pythonw.exe, isolated from its environment and the user's site folder
    (-I), on `child` in its task mode, with the user's Roaming AppData as
    this account found it (which child.py checks against its own) and the
    fzd-fusion `args`."""
    return pythonw(venv), ["-I", str(child), "task", appdata, *args]


def expand_appdata(setting: str, profile, user: str) -> str:
    """`setting`, the AppData of a user's User Shell Folders, expanded as
    their own session expands it, never with this account's environment:
    %USERPROFILE% is `profile`, the profile folder Windows records for
    them, and %USERNAME% the name of `user` (DOMAIN\\name). ValueError for
    any other variable, whose value for them this account cannot know."""
    known = {"USERPROFILE": str(profile), "USERNAME": user.rsplit("\\", 1)[-1]}

    def value(found):
        name = found.group(1)
        if name.upper() not in known:
            raise ValueError(f"names %{name}%, which only {user}'s own session expands")
        return known[name.upper()]
    return re.sub(r"%([^%]*)%", value, setting)  # a lone % stays, for path_problem to refuse


def beneath(path: str, profile) -> tuple[str, tuple[str, ...]]:
    """Where to read `path` from (winfs.read_beneath): its folder and the
    names below it. The profile folder Windows records for the user, which
    only administrators may move, if `path` is in it; else the root of its
    drive, so that every folder on the way is held and refused if a link."""
    parts, home = PureWindowsPath(path).parts, PureWindowsPath(profile).parts
    if [p.lower() for p in parts[:len(home)]] == [p.lower() for p in home]:
        return str(profile), parts[len(home):]
    return parts[0], parts[1:]


def user_appdata(system, target: Target) -> tuple[str, str, tuple[str, ...]]:
    """The user's Roaming AppData, as their own registry says (the AppData
    of their User Shell Folders, DEFAULT_APPDATA if it sets none), expanded
    as their session expands it; and where to read beneath it from
    (`beneath`). Nothing is run as the user. A PlatformError if it cannot be
    told from this account, or it is not on a drive of this computer: AppData
    redirected to a network share is never read across the network as this
    account (`handoff_not_local`)."""
    try:
        profile = system.profile_folder(target.sid)
    except FileNotFoundError as e:
        raise PlatformError(
            "handoff_no_user_install",
            f"The command runs {target.user}'s own Fusion plugin, but {e}.",
            setup_remedy(target.user)) from None
    except winfs.UnsafeFolder as e:
        raise PlatformError(
            "handoff_failed",
            f"The state file of {target.user}'s Fusion plugin was not read: {e}",
            DESKTOP_REMEDY) from None
    try:
        setting = system.appdata_setting(target.sid)
    except OSError as e:
        raise PlatformError(
            "handoff_failed",
            f"Where {target.user}'s AppData is, which holds the state file of their Fusion "
            f"plugin, could not be read from their registry: {e}", DESKTOP_REMEDY) from None
    setting = DEFAULT_APPDATA if setting is None else setting
    try:
        appdata = expand_appdata(setting, profile, target.user)
    except ValueError as e:
        raise PlatformError(
            "handoff_failed",
            f"{target.user}'s AppData, as their registry records it ({setting[:300]}), {e}, so "
            "this account cannot tell where the state file of their Fusion plugin is.",
            DESKTOP_REMEDY) from None
    problem = path_problem(appdata)
    if problem and appdata.replace("/", "\\").startswith("\\\\"):
        raise PlatformError(
            "handoff_not_local",
            f"{target.user}'s AppData, which holds the state file of their Fusion plugin, is "
            f"redirected to {appdata[:300]}, a network share: this account does not read it "
            "across the network as itself.", not_local_remedy(target.user))
    if problem:
        raise PlatformError(
            "handoff_failed",
            f"{target.user}'s AppData, which holds the state file of their Fusion plugin, "
            f"{appdata[:300]}, {problem}, so it was not read.", DESKTOP_REMEDY)
    problem = drive_problem(appdata, system.drive_type)
    if problem:
        raise PlatformError(
            "handoff_not_local",
            f"{target.user}'s AppData, which holds the state file of their Fusion plugin, "
            f"{appdata}, {problem}: this account does not read it across the network as itself.",
            not_local_remedy(target.user))
    return (appdata, *beneath(appdata, profile))


def user_install(system, target: Target) -> tuple[str, str]:
    """The venv of the user's own install, which their state file names, and
    their Roaming AppData, which holds it (user_appdata); a PlatformError
    before anything else, if there is none to run."""
    appdata, folder, names = user_appdata(system, target)
    where = str(PureWindowsPath(appdata, *STATE))
    try:
        data = system.read_beneath(folder, (*names, *STATE), STATE_LIMIT)
    except FileNotFoundError:
        raise PlatformError(
            "handoff_no_user_install",
            f"The command runs {target.user}'s own Fusion plugin, but there is no {where}.",
            setup_remedy(target.user)) from None
    except winfs.UnsafeFolder as e:
        raise PlatformError(
            "handoff_failed",
            f"The state file of {target.user}'s Fusion plugin was not read, since it is not safe "
            f"to read: {e}", DESKTOP_REMEDY) from None
    except OSError as e:
        raise PlatformError(
            "handoff_failed",
            f"The state file of {target.user}'s Fusion plugin could not be read: {e}",
            "Run the command again.") from None
    if len(data) > STATE_LIMIT:
        raise PlatformError(
            "handoff_no_user_install",
            f"The state file of {target.user}'s Fusion plugin, {where}, is larger than "
            f"{STATE_LIMIT} bytes, so it was not read.", setup_remedy(target.user))
    venv = venv_from_state(data.decode("utf-8", "replace"))
    if venv is None:
        raise PlatformError(
            "handoff_no_user_install",
            f"The command runs {target.user}'s own Fusion plugin, but {where} names no venv_path.",
            setup_remedy(target.user))
    problem = venv_problem(venv)
    if problem:
        raise PlatformError(
            "handoff_no_user_install",
            f"The command runs {target.user}'s own Fusion plugin, but the venv_path in {where}, "
            f"{venv[:300]}, {problem}.", setup_remedy(target.user))
    problem = drive_problem(venv, system.drive_type)
    if problem:
        raise PlatformError(
            "handoff_not_local",
            f"The command runs {target.user}'s own Fusion plugin, but the venv_path in {where}, "
            f"{venv}, {problem}, so the handoff does not run a program from it.",
            not_local_remedy(target.user))
    return venv, appdata


# ── The task ─────────────────────────────────────────────────────────────────


def task_name(deadline: float) -> str:
    """A name unique to this call, carrying the moment it expires."""
    return f"{TASK_PREFIX}{int(deadline)}-{uuid.uuid4().hex[:12]}"


def expired(name: str, now: float) -> bool:
    """True if `name` is a handoff task or folder past its deadline."""
    if not name.startswith(TASK_PREFIX):
        return False
    stamp = name[len(TASK_PREFIX):].split("-", 1)[0]
    return stamp.isdigit() and int(stamp) < now


def task_xml(sid: str, command: str, arguments: list[str], limit_s: int, expires: float) -> str:
    """Task Scheduler XML: run `command arguments` once as the user `sid`,
    only in their signed-in session (InteractiveToken: no password), without
    elevation, at normal priority, stopped after `limit_s` seconds. It runs
    only when started (its one trigger lies in the past), expires at
    `expires` (a Unix time) and is then deleted by Task Scheduler itself. It
    is not hidden, and says what made it."""
    args = subprocess.list2cmdline(arguments)

    def stamp(t: float) -> str:
        return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>fzd-fusion</Author>
    <Description>fzd-fusion: runs one launch or quit in the signed-in user's session, then is deleted.</Description>
  </RegistrationInfo>
  <Triggers>
    <TimeTrigger>
      <StartBoundary>{stamp(expires - limit_s - 3600)}</StartBoundary>
      <EndBoundary>{stamp(expires)}</EndBoundary>
      <Enabled>true</Enabled>
    </TimeTrigger>
  </Triggers>
  <Principals>
    <Principal id="User">
      <UserId>{escape(sid)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>false</StartWhenAvailable>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <DeleteExpiredTaskAfter>PT0S</DeleteExpiredTaskAfter>
    <ExecutionTimeLimit>PT{int(limit_s)}S</ExecutionTimeLimit>
    <Priority>4</Priority>
  </Settings>
  <Actions Context="User">
    <Exec>
      <Command>{escape(command)}</Command>
      <Arguments>{escape(args)}</Arguments>
    </Exec>
  </Actions>
</Task>
"""


# ── Handing off ──────────────────────────────────────────────────────────────


def _schtasks(system, *args: str) -> tuple[int, str]:
    """schtasks, by its full path: a bare name is looked up in the current
    folder first."""
    return system.run([str(system.system32() / "schtasks.exe"), *args])


def sweep(system, now: Optional[float] = None) -> list[str]:
    """Remove the handoff tasks, and the call folders in this account's own
    handoff folder, past their deadline; their names. A folder is removed
    never through a link."""
    now = time.time() if now is None else now
    gone = []
    code, out = _schtasks(system, "/Query", "/FO", "CSV", "/NH")
    if code == 0:
        for line in out.splitlines():
            name = line.split(",", 1)[0].strip().strip('"').lstrip("\\")
            if expired(name, now):
                _schtasks(system, "/End", "/TN", name)
                _schtasks(system, "/Delete", "/TN", name, "/F")
                gone.append(name)
    for name in system.leftovers():
        if expired(name, now) and system.remove_leftover(name) and name not in gone:
            gone.append(name)
    return gone


def run(args: list[str], budget: float, system=None) -> tuple[dict, int]:
    """Run fzd-fusion `args` (which include --json) in the user's desktop
    session, with the user's own install; return its result, with
    `handed_off`, and its exit code.

    Raises PlatformError: `no_desktop_session`, `handoff_ambiguous`,
    `handoff_not_permitted`, `handoff_no_user_install`, `handoff_not_local`,
    `handoff_user_install_outdated`, `handoff_unsafe_folder`,
    `handoff_failed`, or `handoff_timeout` once `budget` seconds pass;
    ValueError for an argument that is not a plain word.
    """
    system = system or WindowsSystem()
    target = find_target(system)
    me = system.my_sid()
    if me != target.sid and not system.is_admin():
        raise PlatformError(
            "handoff_not_permitted",
            f"fzd-fusion runs outside the user's desktop, and this account may not run a command "
            f"in {target.user}'s session (session {target.session}): that takes an administrator.",
            NOT_PERMITTED_REMEDY)
    check_arguments(args)
    venv, appdata = user_install(system, target)
    start = system.now()
    deadline = start + budget
    expires = time.time() + budget + START_TIMEOUT
    name = task_name(expires)
    _check_folder(system.handoff_folder() / name)  # before anything is made, run or swept
    try:
        result = _in_folder(system, name, args, venv, appdata, budget, target, start, deadline,
                            expires)
    finally:
        with contextlib.suppress(OSError):
            sweep(system)
    return _unpack(result, target, venv)


def _check_folder(folder) -> None:
    """PlatformError `handoff_failed` if the path of the handoff's folder
    holds a character the task's command line cannot carry as itself: a
    control character, the quote that would end it, or the % Task Scheduler
    reads as an environment variable."""
    if re.search(r'[\x00-\x1f"%]', str(folder)):
        raise PlatformError(
            "handoff_failed",
            f"The handoff's folder, {folder}, holds a character a task's command line cannot "
            "carry as itself (a control character, \" or %).",
            "Set TEMP and TMP to a folder whose path holds none, then run the command again.")


def _in_folder(system, name: str, args: list[str], venv: str, appdata: str, budget: float,
               target: Target, start: float, deadline: float, expires: float) -> dict:
    """Register, run and await the task, working in a call folder of its
    own; the task and the folder are gone afterwards, whatever happened."""
    folder = system.call_folder(name, target.sid)
    registered = False
    try:
        child = system.path(folder) / CHILD
        _check_folder(child.parent)  # as Windows spells it, every short name spelled out
        system.write(folder, CHILD, child_program(), "read")
        for empty in (STARTED, RESULT):
            system.write(folder, empty, b"", "write data")
        command, arguments = action(venv, child, appdata, args)
        xml = task_xml(target.sid, command, arguments, int(budget + START_TIMEOUT), expires)
        code, out = _register(system, name, xml)
        if code != 0:
            denied = "denied" in out.lower()
            raise PlatformError(
                "handoff_not_permitted" if denied else "handoff_failed",
                f"A task to run the command in {target.user}'s session could not be registered: "
                f"{out.strip()[:500]}",
                NOT_PERMITTED_REMEDY if denied else "Run the command again.")
        registered = True
        code, out = _schtasks(system, "/Run", "/TN", name)
        if code != 0:
            raise PlatformError("handoff_failed",
                                f"The task in {target.user}'s session could not be started: "
                                f"{out.strip()[:500]}", "Run the command again.")
        return _await_result(system, folder, target, min(deadline, start + START_TIMEOUT),
                             deadline, budget, lambda: _schtasks(system, "/End", "/TN", name),
                             lambda: _start_failure(system, name, target, venv))
    except OSError as e:
        raise PlatformError("handoff_failed",
                            f"The command could not be handed off to {target.user}'s session: {e}",
                            "Run the command again.") from e
    finally:
        if registered:
            _schtasks(system, "/End", "/TN", name)
            _schtasks(system, "/Delete", "/TN", name, "/F")
        system.discard(folder)


def _register(system, name: str, xml: str) -> tuple[int, str]:
    """Register the task `name` from `xml`, written for schtasks into a file
    of this account's own temporary folder, made anew and deleted after."""
    fd, path = tempfile.mkstemp(prefix="fzd-fusion-task-", suffix=".xml")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(xml.encode("utf-16"))
        return _schtasks(system, "/Create", "/TN", name, "/XML", path, "/F")
    finally:
        with contextlib.suppress(OSError):
            os.remove(path)


def _read_json(system, folder, name: str, target: Target) -> Optional[dict]:
    """The JSON object the user's task wrote into `name`, or None while there
    is none; untrusted, and never more than RESULT_LIMIT bytes."""
    data = system.read(folder, name, RESULT_LIMIT)
    if len(data) > RESULT_LIMIT:
        raise PlatformError(
            "handoff_failed",
            f"The command handed off to {target.user}'s session wrote a result larger than "
            f"{RESULT_LIMIT} bytes into {name}, so it was not read.", "Run the command again.")
    found = _json(data.decode("utf-8-sig", "replace"))
    return found if isinstance(found, dict) else None


def _json(text: str):
    """`text` as JSON, or None: not JSON, or nested deeper than Python parses."""
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        return None


def _await_result(system, folder, target: Target, start_by: float, deadline: float,
                  budget: float, end, start_failure) -> dict:
    """Wait for the task's result, child.py's process ending, or the
    deadline; past it, `end` the task. Until child.py reports it started,
    every STATUS_EVERY seconds `start_failure()` says why the task ended
    without starting it, if it did."""
    pid = None
    status_at = system.now() + STATUS_EVERY
    while True:
        result = _read_json(system, folder, RESULT, target)
        if result is not None:
            return result
        if pid is None:
            started = _read_json(system, folder, STARTED, target)
            if started is not None:
                pid = started.get("pid")
                if not system.watch_exit(pid):
                    result = _read_json(system, folder, RESULT, target)
                    if result is not None:
                        return result
                    raise _ended_without_result(target)
            elif system.now() >= status_at:
                failure = start_failure()
                if failure is not None:
                    result = _read_json(system, folder, RESULT, target)
                    if result is not None:
                        return result
                    if _read_json(system, folder, STARTED, target) is None:
                        raise failure
                    continue  # it started after all: watch it
                status_at = system.now() + STATUS_EVERY
        now = system.now()
        until = deadline if pid is not None else start_by
        if now >= until:
            end()
            if pid is None:
                raise PlatformError(
                    "handoff_failed",
                    f"The task in {target.user}'s session did not start the command in time, "
                    "so it was ended.", START_REMEDY)
            result, ended = _after_end(system, folder, target)
            if result is not None and result.get("failure") != "stopped":
                return result  # it finished after all
            raise _timed_out(target, budget, stopped=result is not None or ended)
        if pid is None:
            until = min(until, status_at)
        if system.wait(max(min(until - now, POLL), 0)) == "exit":
            result = _read_json(system, folder, RESULT, target)
            if result is None:
                raise _ended_without_result(target)
            return result


def _after_end(system, folder, target: Target) -> tuple[Optional[dict], bool]:
    """The result child.py writes once its task is ended, if it writes one
    within STOP_GRACE seconds, and whether its process ended by then."""
    until = system.now() + STOP_GRACE
    while True:
        result = _read_json(system, folder, RESULT, target)
        now = system.now()
        if result is not None or now >= until:
            return result, False
        if system.wait(min(until - now, POLL)) == "exit":
            return _read_json(system, folder, RESULT, target), True


# Task Scheduler's last result for a task not yet run, running, or queued to run.
_PENDING = {0x41300, 0x41301, 0x41303, 0x41325}
# A program, or a folder of its path, that is not there.
_MISSING = {0x80070002, 0x80070003}


def _last_result(system, name: str) -> Optional[int]:
    """The task's last result, as Task Scheduler reports it; None if it
    cannot be read."""
    code, out = _schtasks(system, "/Query", "/TN", name, "/V", "/FO", "CSV", "/NH")
    if code != 0:
        return None
    for row in csv.reader(out.splitlines()):
        if len(row) > 6 and row[1].strip().lstrip("\\") == name:
            try:
                return int(row[6].strip()) & 0xFFFFFFFF
            except ValueError:
                return None
    return None


def _start_failure(system, name: str, target: Target, venv: str) -> Optional[PlatformError]:
    """Why the task ended before child.py reported it started, as its last
    result says; None while it has not ended."""
    code = _last_result(system, name)
    if code is None or code in _PENDING:
        return None
    if code in _MISSING:
        return PlatformError(
            "handoff_no_user_install",
            f"Task Scheduler could not start {pythonw(venv)}, the Python of {target.user}'s Fusion "
            f"plugin (0x{code:08X}): it, or its folder, is missing.", setup_remedy(target.user))
    return PlatformError(
        "handoff_failed",
        f"The task in {target.user}'s session ended before it started the command: Task "
        f"Scheduler reports 0x{code:08X} for running {pythonw(venv)}.", START_REMEDY)


def _timed_out(target: Target, budget: float, stopped: bool) -> PlatformError:
    """`handoff_timeout`, saying whether the task's process there ended or
    reported that it stopped the command."""
    after = ("the handoff's process there then ended, and with it the command's Python and what "
             "it ran in its job" if stopped else
             f"nothing in that session confirmed within {STOP_GRACE:.0f}s that the command "
             "stopped, so it may still be running there")
    return PlatformError(
        "handoff_timeout",
        f"The command handed off to {target.user}'s session did not finish within {budget:.0f}s, "
        f"so its task was ended; {after}. The handoff never stops Fusion itself: what the command "
        "did to Fusion before then stands.",
        TIMEOUT_REMEDY if stopped else UNSTOPPED_REMEDY)


def _ended_without_result(target: Target) -> PlatformError:
    return PlatformError("handoff_failed",
                         f"The command handed off to {target.user}'s session ended without a "
                         "result.", START_REMEDY)


def _text(value, limit: int = 2000) -> str:
    """An untrusted value as text, at most `limit` characters."""
    return value[:limit] if isinstance(value, str) else ""


def _unpack(result: dict, target: Target, venv: Optional[str] = None) -> tuple[dict, int]:
    """The handed-off command's JSON result and exit code, whatever version of
    the plugin the user runs; a typed error when it gave none. Everything in
    `result` comes from the user's session, so nothing in it is trusted; the
    venv is the one it names, else `venv`, the one its task ran."""
    venv = _text(result.get("venv"), 1000) or venv
    handed = {"session": target.session, "user": target.user, "venv": venv}
    failure, detail = result.get("failure"), _text(result.get("detail"))
    if failure == "no_install":
        raise PlatformError(
            "handoff_no_user_install",
            f"The command runs {target.user}'s own Fusion plugin, the install matching the add-in "
            f"their Fusion runs, but {detail or 'it could not be found'}.",
            setup_remedy(target.user))
    if failure == "appdata":
        raise PlatformError(
            "handoff_failed",
            f"In {target.user}'s session, the Fusion plugin's state file is not where this account "
            f"read it: {detail or 'their AppData differs'}. So nothing was run.", DESKTOP_REMEDY)
    if failure == "not_local":
        raise PlatformError(
            "handoff_not_local",
            f"The command runs {target.user}'s own Fusion plugin, but in their session "
            f"{detail or 'its venv is not on a drive of this computer'}, so it was not run.",
            not_local_remedy(target.user))
    if failure is not None:
        raise PlatformError("handoff_failed",
                            f"The command could not run in {target.user}'s session: "
                            f"{detail or 'no reason given'}", START_REMEDY)
    record = _json(_text(result.get("record"), RESULT_LIMIT))
    if not isinstance(record, dict):
        stderr = _text(result.get("stderr"), 4000).strip()
        raise PlatformError(
            "handoff_no_user_install",
            f"The Python environment of {target.user}'s Fusion plugin, {venv or 'unnamed'}, could "
            f"not run the command (exit code {result.get('python_exit')}): "
            f"{stderr.splitlines()[-1] if stderr else 'no reason given'}.",
            setup_remedy(target.user))
    return _unpack_record(record, handed, target)


def _unpack_record(record: dict, handed: dict, target: Target) -> tuple[dict, int]:
    code, failure = record.get("exit_code"), record.get("failure")
    detail = (_text(record.get("stderr"), RESULT_LIMIT) or _text(record.get("stdout"), RESULT_LIMIT)).strip()
    if failure == "import":
        raise PlatformError(
            "handoff_no_user_install",
            f"The Python environment of {target.user}'s Fusion plugin, {handed['venv']}, could not "
            f"load the plugin: {detail.splitlines()[-1] if detail else 'no reason given'}.",
            setup_remedy(target.user))
    out = _json(_text(record.get("stdout"), RESULT_LIMIT))
    if isinstance(out, dict) and isinstance(code, int) and not isinstance(code, bool):
        out["handed_off"] = handed
        return out, code
    if failure == "usage":
        raise PlatformError(
            "handoff_user_install_outdated",
            f"The command runs {target.user}'s own Fusion plugin, a version that does not take "
            f"this command as given: {detail[-500:]}",
            setup_remedy(target.user, update=True))
    raise PlatformError("handoff_failed",
                        f"The command handed off to {target.user}'s session printed no result: "
                        f"{detail[-1500:] or 'nothing'}", "Run the command again.")


# ── The Windows calls ────────────────────────────────────────────────────────


@dataclass
class CallFolder:
    """A call's folder, held open with the folders it is in."""
    path: Path
    target_sid: str
    pins: list
    made: list  # the files the caller made in it
    held: dict = field(default_factory=dict)  # name -> winfs.HeldFile, for the files the target writes


# What `write` grants the target account on a file.
_GRANTS = {"read": "READ", "write data": "WRITE_DATA"}


class WindowsSystem:
    """What a handoff needs of Windows: sessions and their users, the
    accounts' SIDs, the user's state file, this account's handoff folders
    (core.winfs), schtasks, and waits on a process."""

    def __init__(self):
        from fuzzydroid_fusion.core import windows

        self._windows = windows
        self._events: "queue.Queue" = queue.Queue()
        self._watcher = windows.Watcher(self._events)
        self._me = None

    # Sessions and accounts

    def fusion_processes(self) -> list[tuple[int, Optional[int], Optional[str]]]:
        """(pid, session, account SID or None if unreadable) of each Fusion."""
        w = self._windows
        return [(pid, w._session_of(pid), process_sid(pid)) for pid in w.running_pids()]

    def console_session(self) -> Optional[int]:
        return console_session()

    def session_user(self, session: int) -> Optional[str]:
        a = _wts()
        user, domain = a.query(session, 5), a.query(session, 7)  # WTSUserName, WTSDomainName
        if not user:
            return None
        return f"{domain}\\{user}" if domain else user

    def session_sid(self, session: int) -> Optional[str]:
        return session_sid(session)

    def my_sid(self) -> str:
        if self._me is None:
            self._me = _wts().process_sid(os.getpid()) or ""
        return self._me

    def is_admin(self) -> bool:
        import ctypes
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except (AttributeError, OSError):
            return False

    def system32(self) -> Path:
        return system_folder()

    def drive_type(self, root: str) -> int:
        return winfs.drive_type(root)

    def profile_folder(self, sid: str) -> Path:
        return profile_folder(sid)

    def appdata_setting(self, sid: str) -> Optional[str]:
        return appdata_setting(sid)

    def read_beneath(self, folder, names, limit: int) -> bytes:
        """The first `limit` + 1 bytes at most of folder\\names..., read
        through no link (winfs.read_beneath). FileNotFoundError if it is
        missing; winfs.UnsafeFolder, TimeoutError or another OSError if it
        cannot be read safely."""
        return winfs.read_beneath(folder, names, limit)

    # This account's handoff folders

    def _trusted(self) -> set:
        return {SYSTEM_SID, ADMINISTRATORS_SID, self.my_sid()}

    def handoff_folder(self) -> Path:
        """This account's handoff folder, <temporary folder>\\fzd-fusion-handoff,
        by its path alone: nothing is opened or made."""
        return Path(tempfile.gettempdir()) / FOLDER

    def _base(self) -> list:
        """This account's handoff folder, <temporary folder>\\fzd-fusion-handoff,
        and the temporary folder, held open; the folder made if missing, with
        its final access list (SYSTEM, administrators and this account).
        PlatformError `handoff_unsafe_folder` if either is a link or reached
        through one, or if an account outside those owns or may write the
        handoff folder."""
        from fuzzydroid_fusion.core import winfs

        base = self.handoff_folder()
        temp = base.parent
        pins = []
        try:
            if not winfs.is_local(temp):
                raise winfs.UnsafeFolder(f"{temp}, this account's temporary folder, is not on a "
                                         "drive of this computer", base)
            pins.append(winfs.Pinned(temp))
            with contextlib.suppress(FileExistsError):
                winfs.make_private_folder(base, [SYSTEM_SID, ADMINISTRATORS_SID, self.my_sid()])
            pinned = winfs.Pinned(base, delete=False)
            pins.append(pinned)
            pinned.check(self._trusted())
        except winfs.UnsafeFolder as e:
            for pin in reversed(pins):
                pin.close()
            raise PlatformError("handoff_unsafe_folder", str(e), unsafe_remedy(base)) from None
        except OSError as e:
            for pin in reversed(pins):
                pin.close()
            raise PlatformError("handoff_failed",
                                f"This account's handoff folder, {base}, could not be opened or "
                                f"made: {e}", "Run the command again.") from None
        return pins

    def call_folder(self, name: str, target_sid: str) -> CallFolder:
        """Make the call folder `name` in this account's handoff folder, with
        its final access list (full control for this account and SYSTEM; for
        `target_sid` passing through only), and hold both open."""
        from fuzzydroid_fusion.core import winfs

        pins = self._base()
        try:
            path = Path(pins[-1].path) / name
            winfs.make_private_folder(path, [SYSTEM_SID, self.my_sid()],
                                      [(target_sid, winfs.TRAVERSE)])
            pins.append(winfs.Pinned(path, delete=True))
        except OSError as e:
            for pin in reversed(pins):
                pin.close()
            raise PlatformError("handoff_failed",
                                f"The folder for the command, {path}, could not be made: {e}",
                                "Run the command again.") from None
        return CallFolder(path=_long(pins[-1]), target_sid=target_sid, pins=pins, made=[])

    def path(self, folder: CallFolder) -> Path:
        return folder.path

    def write(self, folder: CallFolder, name: str, data: bytes, grant: str) -> None:
        """Create the file `name` in `folder` holding `data`, open to this
        account and SYSTEM, and to the target as `grant` says: "read", or
        "write data" (its data only). A file the target writes stays open
        until discard(): it is read and deleted through that handle."""
        from fuzzydroid_fusion.core import winfs

        held = winfs.create_file(folder.path / name, data, [SYSTEM_SID, self.my_sid()],
                                 [(folder.target_sid, getattr(winfs, _GRANTS[grant]))],
                                 hold=grant == "write data")
        folder.made.append(name)
        if held is not None:
            folder.held[name] = held

    def read(self, folder: CallFolder, name: str, limit: int) -> bytes:
        """What the target wrote into `name`, read through the handle held on it."""
        return folder.held[name].read(limit)

    def discard(self, folder: CallFolder) -> None:
        """Delete the files this account made in the call folder, then the
        folder, each by handle and never following a link; let go of the
        files and folders held. What another process holds past
        winfs.STALL_LIMIT stays, for a later sweep."""
        from fuzzydroid_fusion.core import winfs

        try:
            for name in folder.made:
                held = folder.held.pop(name, None)
                if held is None:
                    winfs.remove(folder.path / name)
                    continue
                try:
                    with contextlib.suppress(OSError):
                        held.delete()
                finally:
                    held.close()
            with contextlib.suppress(OSError):
                folder.pins[-1].delete()
        finally:
            for held in folder.held.values():
                held.close()
            for pin in reversed(folder.pins):
                pin.close()

    def leftovers(self) -> list[str]:
        """The names in this account's handoff folder."""
        base = self.handoff_folder()
        try:
            return os.listdir(base)
        except OSError:
            return []

    def remove_leftover(self, name: str) -> bool:
        """Delete the leftover call folder `name` of this account's handoff
        folder, never following a link; True if it is gone."""
        from fuzzydroid_fusion.core import winfs

        try:
            pins = self._base()
        except PlatformError:
            return False
        try:
            return not winfs.remove(Path(pins[-1].path) / name)
        finally:
            for pin in reversed(pins):
                pin.close()

    # Tasks and waits

    def now(self) -> float:
        return time.monotonic()

    def run(self, argv: list[str]) -> tuple[int, str]:
        p = subprocess.run(argv, capture_output=True, text=True, errors="replace",
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return p.returncode, (p.stdout or "") + (p.stderr or "")

    def watch_exit(self, pid) -> bool:
        """Watch the handed-off script's process; False if it is gone."""
        return isinstance(pid, int) and not isinstance(pid, bool) and self._watcher.watch_exit(pid)

    def wait(self, timeout: float) -> Optional[str]:
        """"exit" once the watched process ends, or None after `timeout` seconds."""
        try:
            event = self._events.get(timeout=max(timeout, 0))
        except queue.Empty:
            return None
        return "exit" if event.source == "proc_exit" else event.source


def _long(pinned) -> Path:
    """The folder a Pinned holds, by its final path: every short name spelled
    out (the target may not read the folders above to expand one), no \\\\?\\."""
    final = pinned.final_path()
    if final.startswith("\\\\?\\") and not final.startswith("\\\\?\\UNC\\"):
        final = final[4:]
    return Path(final)


_PROFILES = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList"


def profile_folder(sid: str) -> Path:
    """The profile folder Windows records for the account `sid`, which only
    administrators may change. FileNotFoundError if it records none;
    winfs.UnsafeFolder if it is not on a drive of this computer."""
    import winreg

    if not re.fullmatch(r"S-1-\d+(-\d+)+", sid):
        raise ValueError(f"not a SID: {sid!r}")
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{_PROFILES}\\{sid}") as key:
            value, _ = winreg.QueryValueEx(key, "ProfileImagePath")
    except FileNotFoundError:
        raise FileNotFoundError(f"Windows records no profile folder for {sid}") from None
    path = winreg.ExpandEnvironmentStrings(value) if isinstance(value, str) else ""
    if not winfs.is_local(path):
        raise winfs.UnsafeFolder(f"the profile folder of {sid}, {path!r}, is not on a drive of "
                                 "this computer", path)
    return Path(path)


_SHELL_FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"


def appdata_setting(sid: str) -> Optional[str]:
    """The AppData of the User Shell Folders of the account `sid`, as its
    own registry holds it (HKEY_USERS\\<sid>, loaded while it is signed in),
    unexpanded: where folder redirection or a policy puts its Roaming
    AppData. None if it sets none. OSError if its registry is not loaded or
    the value is not text."""
    import winreg

    if not re.fullmatch(r"S-1-\d+(-\d+)+", sid):
        raise ValueError(f"not a SID: {sid!r}")
    try:
        hive = winreg.OpenKey(winreg.HKEY_USERS, sid)
    except FileNotFoundError:
        raise FileNotFoundError(f"the registry of {sid} is not loaded (HKEY_USERS\\{sid})") from None
    with hive:
        try:
            with winreg.OpenKey(hive, _SHELL_FOLDERS) as key:
                value, kind = winreg.QueryValueEx(key, "AppData")
        except FileNotFoundError:
            return None
    if kind not in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) or not isinstance(value, str):
        raise OSError(f"HKEY_USERS\\{sid}\\{_SHELL_FOLDERS}\\AppData is not text")
    return value


def console_session() -> Optional[int]:
    """The session of this PC's screen, or None."""
    session = _wts().k.WTSGetActiveConsoleSessionId()
    return None if session == 0xFFFFFFFF else int(session)


def session_sid(session: int) -> Optional[str]:
    """The SID of the user of a session: the owner of its desktop shell, else
    of Fusion there."""
    from fuzzydroid_fusion.core import windows as w

    procs = w._processes()
    for exe in ("explorer.exe", w.FUSION_EXE):
        for pid, _, name in procs:
            if name.lower() == exe.lower() and w._session_of(pid) == session:
                sid = process_sid(pid)
                if sid:
                    return sid
    return None


def console_sid() -> Optional[str]:
    """The SID of the user signed in on this PC's screen, or None."""
    session = console_session()
    return session_sid(session) if session else None


def account_name(sid: str) -> Optional[str]:
    """DOMAIN\\name of the account `sid`, or None where Windows cannot say."""
    return _wts().account_name(sid)


def process_sid(pid: int) -> Optional[str]:
    """The string SID of the account the process `pid` runs as; None if it
    cannot be read (another account's process, unless an administrator asks)."""
    return _wts().process_sid(pid)


class _Wts:
    """wtsapi32, kernel32 and advapi32 calls for sessions and SIDs."""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        self.ctypes, self.w = ctypes, w
        self.k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
        self.adv = ctypes.WinDLL("advapi32", use_last_error=True)
        self.k.WTSGetActiveConsoleSessionId.restype = w.DWORD
        self.k.WTSGetActiveConsoleSessionId.argtypes = []
        self.k.OpenProcess.restype = w.HANDLE
        self.k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        self.k.CloseHandle.argtypes = [w.HANDLE]
        self.k.LocalFree.argtypes = [w.HLOCAL]
        self.wts.WTSQuerySessionInformationW.restype = w.BOOL
        self.wts.WTSQuerySessionInformationW.argtypes = [
            w.HANDLE, w.DWORD, ctypes.c_int, ctypes.POINTER(w.LPWSTR), ctypes.POINTER(w.DWORD)]
        self.wts.WTSFreeMemory.argtypes = [w.LPVOID]
        self.adv.OpenProcessToken.restype = w.BOOL
        self.adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
        self.adv.GetTokenInformation.restype = w.BOOL
        self.adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD,
                                                 ctypes.POINTER(w.DWORD)]
        self.adv.ConvertSidToStringSidW.restype = w.BOOL
        self.adv.ConvertSidToStringSidW.argtypes = [w.LPVOID, ctypes.POINTER(w.LPWSTR)]
        self.adv.ConvertStringSidToSidW.restype = w.BOOL
        self.adv.ConvertStringSidToSidW.argtypes = [w.LPCWSTR, ctypes.POINTER(w.LPVOID)]
        self.adv.LookupAccountSidW.restype = w.BOOL
        self.adv.LookupAccountSidW.argtypes = [w.LPCWSTR, w.LPVOID, w.LPWSTR, ctypes.POINTER(w.DWORD),
                                               w.LPWSTR, ctypes.POINTER(w.DWORD),
                                               ctypes.POINTER(ctypes.c_int)]

    def query(self, session: int, info: int) -> str:
        buf, size = self.w.LPWSTR(), self.w.DWORD()
        if not self.wts.WTSQuerySessionInformationW(None, session, info, self.ctypes.byref(buf),
                                                    self.ctypes.byref(size)):
            return ""
        try:
            return buf.value or ""
        finally:
            self.wts.WTSFreeMemory(buf)

    def account_name(self, sid: str) -> Optional[str]:
        """DOMAIN\\name of the account `sid`, or None."""
        c, w = self.ctypes, self.w
        binary = w.LPVOID()
        if not self.adv.ConvertStringSidToSidW(sid, c.byref(binary)):
            return None
        try:
            name, domain = c.create_unicode_buffer(256), c.create_unicode_buffer(256)
            n, d, use = w.DWORD(256), w.DWORD(256), c.c_int()
            if not self.adv.LookupAccountSidW(None, binary, name, c.byref(n), domain, c.byref(d),
                                              c.byref(use)):
                return None
            return f"{domain.value}\\{name.value}" if domain.value else name.value
        finally:
            self.k.LocalFree(binary)

    def process_sid(self, pid: int) -> Optional[str]:
        """The string SID of the account a process runs as, or None."""
        c, w = self.ctypes, self.w
        process = self.k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return None
        token = w.HANDLE()
        try:
            if not self.adv.OpenProcessToken(process, 0x0008, c.byref(token)):  # TOKEN_QUERY
                return None
            try:
                needed = w.DWORD()
                self.adv.GetTokenInformation(token, 1, None, 0, c.byref(needed))  # TokenUser
                buf = c.create_string_buffer(needed.value or 256)
                if not self.adv.GetTokenInformation(token, 1, buf, len(buf), c.byref(needed)):
                    return None
                sid_ptr = c.cast(buf, c.POINTER(c.c_void_p))[0]  # TOKEN_USER.User.Sid
                text = w.LPWSTR()
                if not self.adv.ConvertSidToStringSidW(sid_ptr, c.byref(text)):
                    return None
                try:
                    return text.value
                finally:
                    self.k.LocalFree(text)
            finally:
                self.k.CloseHandle(token)
        finally:
            self.k.CloseHandle(process)


_wts_api: Optional[_Wts] = None


def _wts() -> _Wts:
    global _wts_api
    if _wts_api is None:
        _wts_api = _Wts()
    return _wts_api
