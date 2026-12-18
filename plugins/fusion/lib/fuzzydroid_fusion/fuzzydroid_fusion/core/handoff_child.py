r"""The handed-off half of core.handoff, run in the signed-in user's session.

core.handoff writes this file, as child.py, into a call folder it owns,
beside two empty files it made, started.json and result.json, whose data
alone the user may write. A one-off task runs it as the user, with the
Python of the venv their state file names, which opens no console:

    <venv>\Scripts\pythonw.exe -I child.py task <appdata> <fzd-fusion arguments>

As the task, it writes {pid} into started.json, then finds the user's own
install of the plugin itself (`find_install`): the venv that venv_path names
in their state file, %APPDATA%\fuzzydroid\fusion.toml. <appdata> is the
Roaming AppData in which the caller read that file, as the user's registry
says; should their own %APPDATA% be another folder, it runs nothing
("appdata"), so the caller and the task never read two different state
files. It runs the command with that venv's Python, in a console with no
window, in a job object of its own:

    <venv>\Scripts\python.exe -I child.py command <fzd-fusion arguments>

which imports the user's own `fuzzydroid_fusion.cli`, runs the command, and
prints one line of JSON: {exit_code, stdout, stderr, failure}. `failure` is
None when the command ran; "import" when the user's environment cannot load
the plugin's CLI; "usage" when their CLI does not take the arguments (an
older plugin); "crash" when it raised. The line is ASCII, whatever the
console's code page.

The task then writes into result.json:

    {venv, failure, detail, python_exit, record, stderr}

`failure` is "no_install" (no state file, no venv_path, one that is not a
plain folder on a drive of this computer, or no Python in that venv:
`detail` says which), "appdata" (%APPDATA% is not <appdata>), "not_local"
(a venv on a network drive, as this account's own session maps its
drives), "stopped" (the task was ended first, and this process
stopped the command), "child" (this process failed: `detail`), or None;
`record` is the command's line. Each file is truncated and written in place,
asking for no right but writing its data; neither is ever replaced. Because
the caller ships this file, both layouts are always the caller's, whatever
version the user's plugin is.

The job ends the command's Python once it is closed or ended, with what runs
in the job (the interpreter a venv's python.exe starts lives in a job of that
launcher's, which ends with it); each process the command starts, Fusion
among them, leaves the job as it starts, so ending the job never ends it.
Task Scheduler ends a task by ending the process it started. When that is a
venv's pythonw.exe, a launcher that runs this file's Python in a job that
ends with it, this process ends then, and its job with it. Otherwise this
process watches the process that started it, if it may: once that is gone,
it ends the job and reports "stopped".

Until the command loads the user's CLI, it imports only the standard library.
"""
from __future__ import annotations

import contextlib
import io
import json
import ntpath
import os
import re
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Optional

# Set in the handed-off command's environment, so it never hands off again.
HANDED_OFF_ENV = "FZD_FUSION_HANDED_OFF"
STARTED, RESULT = "started.json", "result.json"
# The most of a state file read; a setup writes a few hundred bytes.
STATE_LIMIT = 1 << 16
STDERR_TAIL = 4000
# The longest venv path run: its Scripts\pythonw.exe stays within Windows' MAX_PATH.
VENV_LIMIT = 200

# venv_path as the plugin's setup writes it: a basic string, each backslash doubled.
_VENV_PATH = re.compile(r'^[ \t]*venv_path[ \t]*=[ \t]*"((?:[^"\\\r\n]|\\\\)*)"[ \t]*\r?$', re.M)
# What no path the task runs may hold: control characters, the quote that would end it on a
# command line, the % Task Scheduler reads as an environment variable, and wildcards.
_NOT_IN_PATH = re.compile(r'[\x00-\x1f"%*<>?|]')
# A step Windows reads as a device, not a file or folder: CON, NUL.txt, COM1 ...
_DEVICE = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9\u00b9\u00b2\u00b3]|LPT[0-9\u00b9\u00b2\u00b3]|CONIN\$|CONOUT\$)"
                     r" *(\..*)?", re.I | re.S)
# GetDriveTypeW: what a drive letter is.
DRIVE_UNKNOWN, DRIVE_NO_ROOT_DIR, DRIVE_REMOTE = 0, 1, 4


# ── The user's install ──────────────────────────────────────────────────────


def venv_from_state(text: str) -> Optional[str]:
    """The venv that venv_path names in a state file's `text`, as the
    plugin's setup writes it; None if it names none."""
    found = _VENV_PATH.search(text)
    return found.group(1).replace("\\\\", "\\") if found else None


def path_problem(path: str) -> Optional[str]:
    r"""Why `path` is not a plain folder on a drive of this computer, said
    of it ("is ..."); None if it is. Plain means drive-absolute (C:\...),
    never a share on another computer, a device path or a device name; with
    no empty, `.` or `..` step, nor one ending in a dot or space, whichever
    separator divides them; with nothing a command line or Task Scheduler
    reads as other than itself, nor a stream (:); and every separator a
    backslash, as the setup writes it. It says nothing of where the drive
    is: see drive_problem."""
    flat = path.replace("/", "\\")
    if flat.startswith("\\\\"):
        return ("is a share on another computer or a device path (\\\\...), not a folder on a "
                "drive of this computer")
    if not re.fullmatch(r"[A-Za-z]:\\.*", flat, re.S):
        return "is not a folder on a drive of this computer"
    if _NOT_IN_PATH.search(flat) or ":" in flat[2:]:
        return ("holds a character a program's path may not (a control character, or one of "
                "\" % * < > ? | :)")
    steps = flat[3:].split("\\")
    if len(steps) > 1 and steps[-1] == "":
        steps.pop()  # one closing backslash
    if any(step in ("", ".", "..") or step != step.rstrip(" .") for step in steps):
        return ("is not a plain path (it has an empty, `.` or `..` step, or one ending in a dot "
                "or space)")
    if any(_DEVICE.fullmatch(step) for step in steps):
        return "names a device (CON, NUL, COM1 ...), not a folder"
    if "/" in path:
        return "uses / as a separator, where the setup writes \\"
    return None


def venv_problem(venv: str) -> Optional[str]:
    """Why the venv path `venv` cannot be run, said of it ("is ..."); None
    if it is a plain folder on a drive of this computer (path_problem),
    short enough that its pythonw.exe stays within MAX_PATH."""
    problem = path_problem(venv)
    if problem is None and len(venv) > VENV_LIMIT:
        problem = f"is longer than {VENV_LIMIT} characters"
    return problem


def drive_problem(path: str, drive_type) -> Optional[str]:
    """Why the drive of `path`, a plain path (path_problem), is not one of
    this computer, said of the path ("is ..."); None if it is.
    `drive_type(root)` is GetDriveTypeW of the drive's root (C:\\): a
    network drive, or a letter this computer has no drive for (one a
    session maps on its own, to a share or with subst), is refused."""
    root = path[:2].upper() + "\\"
    kind = drive_type(root)
    if kind == DRIVE_REMOTE:
        return f"is on {root[:2]}, a network drive, not a drive of this computer"
    if kind in (DRIVE_UNKNOWN, DRIVE_NO_ROOT_DIR):
        return (f"is on {root[:2]}, which no drive of this computer is (a letter a session "
                "maps on its own, to a network share or a folder)")
    return None


def find_install(result: dict, expected: str, drive_type) -> Optional[Path]:
    """The Python of this account's own install of the plugin, as its own
    %APPDATA% says; None, with `result`'s failure and its detail, if there
    is none: "appdata" if that %APPDATA% is not `expected`, the Roaming
    AppData in which the caller read the state file; "no_install"; or
    "not_local" for a venv on a drive that is not one of this computer, as
    this account sees its drives (`drive_type`, GetDriveTypeW: a letter its
    own session maps to a share shows here)."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        result.update(failure="no_install", detail="this account's APPDATA is not set")
        return None
    if ntpath.normcase(appdata.rstrip("\\/")) != ntpath.normcase(expected.rstrip("\\/")):
        result.update(failure="appdata",
                      detail=f"there, %APPDATA% is {appdata}, not {expected}")
        return None
    state = Path(appdata) / "fuzzydroid" / "fusion.toml"
    try:
        with open(state, "rb") as f:
            text = f.read(STATE_LIMIT).decode("utf-8", "replace")
    except FileNotFoundError:
        result.update(failure="no_install", detail=f"there is no {state}")
        return None
    except OSError as e:
        result.update(failure="no_install", detail=f"{state} could not be read: {e}")
        return None
    venv = venv_from_state(text)
    if venv is None:
        result.update(failure="no_install", detail=f"{state} names no venv_path")
        return None
    result["venv"] = venv
    problem = venv_problem(venv)
    if problem:
        result.update(failure="no_install", detail=f"the venv_path in {state}, {venv}, {problem}")
        return None
    problem = drive_problem(venv, drive_type)
    if problem:
        result.update(failure="not_local", detail=f"the venv_path in {state}, {venv}, {problem}")
        return None
    python = Path(venv) / "Scripts" / "python.exe"
    if not python.is_file():
        result.update(failure="no_install",
                      detail=f"its Python environment, {venv}, is missing (the state file is {state})")
        return None
    return python


# ── The command ─────────────────────────────────────────────────────────────


def child(args: list) -> dict:
    """Run fzd-fusion `args` here; its output, exit code and failure, if any."""
    os.environ[HANDED_OFF_ENV] = "1"
    out, err = io.StringIO(), io.StringIO()
    code, failure = 1, None
    try:
        import click
        from fuzzydroid_fusion.cli import cli
    except BaseException:  # noqa: BLE001 - reported to the caller, which is waiting
        err.write(traceback.format_exc())
        failure = "import"
    else:
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rv = cli.main(args=list(args), prog_name="fzd-fusion", standalone_mode=False)
            code = rv if isinstance(rv, int) else 0
        except click.UsageError as e:
            err.write(e.format_message())
            code, failure = e.exit_code, "usage"
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
        except BaseException:  # noqa: BLE001 - reported to the caller, which is waiting
            err.write(traceback.format_exc())
            failure = "crash"
    return {"exit_code": code, "stdout": out.getvalue(), "stderr": err.getvalue(),
            "failure": failure}


def command(args: list) -> int:
    """Run the command and print its record as one line of ASCII JSON."""
    record = child(args)
    sys.stdout.write(json.dumps(record) + "\n")  # ensure_ascii: plain ASCII
    sys.stdout.flush()
    return record["exit_code"]


# ── The task ────────────────────────────────────────────────────────────────


def task(appdata: str, args: list) -> int:
    """As the task: report this process, find the install in `appdata`, the
    Roaming AppData in which the caller read the state file, run the command
    in a job, and write the result in place (see the module's docstring)."""
    here = Path(os.path.abspath(__file__)).parent
    result = {"venv": None, "failure": None, "detail": None, "python_exit": None,
              "record": None, "stderr": None}
    win = job = starter = None
    try:
        win = _Win()
        win.write_in_place(here / STARTED, {"pid": os.getpid()})
        starter = win.starter()
        python = find_install(result, appdata, win.drive_type)
        if python and starter is _GONE:
            result.update(failure="stopped", detail="the task was ended before the command started")
        elif python:
            job = win.job()
            _run(win, job, starter, python, here, args, result)
    except BaseException:  # noqa: BLE001 - reported to the caller, which is waiting
        result.update(failure="child", detail=traceback.format_exc()[-2000:])
    try:
        if win is None:
            return 1
        win.write_in_place(here / RESULT, result)
    finally:
        if job is not None:
            win.close(job)
        if starter not in (None, _GONE):
            win.close(starter)
    return 0


def _run(win: "_Win", job, starter, python: Path, here: Path, args: list, result: dict) -> None:
    """Run the command with `python` in `job`, reading its output, until it
    ends or what started this process does."""
    process = subprocess.Popen(
        [str(python), "-I", str(here / Path(__file__).name), "command", *args],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=os.environ.get("USERPROFILE") or None,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    try:
        win.add(job, process.pid)
    except BaseException:
        if process.poll() is None:  # one that ended already needs no job
            process.kill()
            raise
    out: list = []
    err: list = []
    readers = [threading.Thread(target=lambda s=stream, into=into: into.append(s.read()),
                                daemon=True)
               for stream, into in ((process.stdout, out), (process.stderr, err))]
    for reader in readers:
        reader.start()
    while True:
        try:
            process.wait(0.25)
            break
        except subprocess.TimeoutExpired:
            if starter is not None and win.ended(starter):
                win.end(job)
                with contextlib.suppress(subprocess.TimeoutExpired):
                    process.wait(5)
                result.update(failure="stopped",
                              detail="the task was ended, so this process stopped the command")
                return
    result["python_exit"] = process.returncode
    # A process the command started could hold the pipes open: wait for them only a while.
    readers[0].join(10)
    if out:
        lines = [line for line in out[0].decode("utf-8", "replace").splitlines() if line.strip()]
        if lines:
            result["record"] = lines[-1]
    readers[1].join(1)
    if err:
        result["stderr"] = err[0].decode("utf-8", "replace")[-STDERR_TAIL:]


# The process that started this one has ended.
_GONE = object()


class _Win:
    """The kernel32 calls of the task: files written in place, the job, and
    the process that started this one."""

    _GENERIC_WRITE_DATA = 0x2 | 0x4 | 0x100000  # write and append data, SYNCHRONIZE
    _SHARE_ALL, _OPEN_EXISTING, _OPEN_REPARSE_POINT = 0x7, 3, 0x00200000
    _SYNCHRONIZE, _QUERY_LIMITED = 0x100000, 0x1000
    _SET_QUOTA, _TERMINATE = 0x0100, 0x0001
    _KILL_ON_JOB_CLOSE, _SILENT_BREAKAWAY_OK = 0x2000, 0x1000
    _EXTENDED_LIMIT_INFORMATION = 9
    _ERROR_INVALID_PARAMETER = 87
    _WAIT_OBJECT_0 = 0

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w

        self.c, self.w = ctypes, w
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k = k

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                        ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", w.DWORD),
                        ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t),
                        ("ActiveProcessLimit", w.DWORD), ("Affinity", ctypes.c_size_t),
                        ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", ctypes.c_uint64 * 6),
                        ("ProcessMemoryLimit", ctypes.c_size_t),
                        ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t),
                        ("PeakJobMemoryUsed", ctypes.c_size_t)]

        self.EXTENDED = EXTENDED
        P = ctypes.POINTER

        def sig(fn, restype, *argtypes):
            fn.restype, fn.argtypes = restype, list(argtypes)

        sig(k.CreateFileW, w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD,
            w.HANDLE)
        sig(k.SetEndOfFile, w.BOOL, w.HANDLE)
        sig(k.WriteFile, w.BOOL, w.HANDLE, w.LPCVOID, w.DWORD, P(w.DWORD), w.LPVOID)
        sig(k.CloseHandle, w.BOOL, w.HANDLE)
        sig(k.CreateJobObjectW, w.HANDLE, w.LPVOID, w.LPCWSTR)
        sig(k.SetInformationJobObject, w.BOOL, w.HANDLE, ctypes.c_int, w.LPVOID, w.DWORD)
        sig(k.AssignProcessToJobObject, w.BOOL, w.HANDLE, w.HANDLE)
        sig(k.TerminateJobObject, w.BOOL, w.HANDLE, w.UINT)
        sig(k.OpenProcess, w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
        sig(k.WaitForSingleObject, w.DWORD, w.HANDLE, w.DWORD)
        sig(k.GetCurrentProcess, w.HANDLE)
        sig(k.GetProcessTimes, w.BOOL, w.HANDLE, P(w.FILETIME), P(w.FILETIME), P(w.FILETIME),
            P(w.FILETIME))
        sig(k.GetDriveTypeW, w.UINT, w.LPCWSTR)
        self.invalid = (None, ctypes.c_void_p(-1).value)

    def _error(self, what: str) -> OSError:
        code = self.c.get_last_error()
        return self.c.WinError(code, f"{what}: {self.c.FormatError(code).strip()}")

    def close(self, handle) -> None:
        self.k.CloseHandle(handle)

    def write_in_place(self, path: Path, data: dict) -> None:
        """Truncate the file `path` and write `data` into it as JSON, asking
        only for the right to write its data."""
        payload = json.dumps(data).encode("utf-8")
        handle = self.k.CreateFileW(str(path), self._GENERIC_WRITE_DATA, self._SHARE_ALL, None,
                                    self._OPEN_EXISTING, self._OPEN_REPARSE_POINT, None)
        if handle in self.invalid:
            raise self._error(f"opening {path}")
        try:
            if not self.k.SetEndOfFile(handle):
                raise self._error(f"emptying {path}")
            written, view = self.w.DWORD(), memoryview(payload)
            while view:
                if not self.k.WriteFile(handle, bytes(view), len(view), self.c.byref(written), None):
                    raise self._error(f"writing {path}")
                view = view[written.value:]
        finally:
            self.k.CloseHandle(handle)

    def job(self):
        """A job that ends its processes once closed, and lets each process
        they start leave it."""
        job = self.k.CreateJobObjectW(None, None)
        if not job:
            raise self._error("CreateJobObjectW")
        info = self.EXTENDED()
        info.BasicLimitInformation.LimitFlags = self._KILL_ON_JOB_CLOSE | self._SILENT_BREAKAWAY_OK
        if not self.k.SetInformationJobObject(job, self._EXTENDED_LIMIT_INFORMATION,
                                              self.c.byref(info), self.c.sizeof(info)):
            error = self._error("SetInformationJobObject")
            self.k.CloseHandle(job)
            raise error
        return job

    def add(self, job, pid: int) -> None:
        """Put the process `pid`, a child this process still holds, in `job`."""
        process = self.k.OpenProcess(self._SET_QUOTA | self._TERMINATE, False, pid)
        if not process:
            raise self._error(f"opening process {pid}")
        try:
            if not self.k.AssignProcessToJobObject(job, process):
                raise self._error("AssignProcessToJobObject")
        finally:
            self.k.CloseHandle(process)

    def end(self, job) -> None:
        if not self.k.TerminateJobObject(job, 1):
            raise self._error("TerminateJobObject")

    def _created(self, process) -> int:
        times = [self.w.FILETIME() for _ in range(4)]
        if not self.k.GetProcessTimes(process, *(self.c.byref(t) for t in times)):
            raise self._error("GetProcessTimes")
        return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime

    def starter(self):
        """A handle on the process that started this one, to watch; _GONE if
        it has ended (a process now of its id, started after this one, is
        another); None if this process may not watch it (Task Scheduler's
        own, when this process is the one the task started)."""
        process = self.k.OpenProcess(self._SYNCHRONIZE | self._QUERY_LIMITED, False, os.getppid())
        if not process:
            return _GONE if self.c.get_last_error() == self._ERROR_INVALID_PARAMETER else None
        if (self.ended(process)
                or self._created(process) > self._created(self.k.GetCurrentProcess())):
            self.k.CloseHandle(process)
            return _GONE
        return process

    def drive_type(self, root: str) -> int:
        """GetDriveTypeW of the drive root `root` (C:\\), as this account sees it."""
        return self.k.GetDriveTypeW(root)

    def ended(self, process) -> bool:
        return self.k.WaitForSingleObject(process, 0) == self._WAIT_OBJECT_0


def main(argv: list) -> int:
    mode, args = (argv[0], argv[1:]) if argv else (None, [])
    if mode == "command":
        return command(args)
    if mode == "task" and args:
        return task(args[0], args[1:])
    if sys.stderr is not None:
        sys.stderr.write("usage: child.py task <appdata> <fzd-fusion arguments>\n"
                         "       child.py command <fzd-fusion arguments>\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
