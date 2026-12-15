"""Readers for the state Autodesk Fusion keeps on disk.

Pure functions over files, so `launch` and `quit` can tell what Fusion is
doing without asking it, and tests can run without Fusion:

- the app log (``<user>/logs/AppLogFile*.log``): startup, add-in, shutdown and
  cloud-upload events, one line each;
- the cloud upload queue (``<user>/W.login/UploadQueuedFileList.xml``): saves
  waiting to upload, which Fusion resumes on its next launch;
- the crash-recovery list (``<user>/CrashRecovery/AutoSavedFileList.xml``):
  unsaved documents Fusion offers in its "Recovered Documents" window;
- Autodesk's crash reporter (``Autodesk/CER``): ``senddmp.log`` records each
  dump with the crashed process's pid and its report folder, and a new report
  folder or sandbox entry means a crash report was written.

A file Fusion is still writing, or one deleted while it is read, raises
`StateFileError`, never a parser traceback.

Fusion keeps the same files, with the same names and formats, under
``~/Library/Application Support/Autodesk`` on macOS and under
``%LOCALAPPDATA%\\Autodesk`` on Windows.
"""
from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional


def autodesk_support(platform: str = sys.platform) -> Path:
    """The folder holding Fusion's per-user state and the crash reporter's."""
    if platform == "win32":
        local = os.environ.get("LOCALAPPDATA")
        return (Path(local) if local else Path.home() / "AppData" / "Local") / "Autodesk"
    return Path.home() / "Library" / "Application Support" / "Autodesk"


AUTODESK_SUPPORT = autodesk_support()
FUSION_SUPPORT = AUTODESK_SUPPORT / "Autodesk Fusion 360"
CER_DIR = AUTODESK_SUPPORT / "CER"

LOG_GLOB = "AppLogFile*.log"


class StateFileError(Exception):
    """A Fusion state file could not be read: half-written, malformed or gone."""

    def __init__(self, path: Path, reason: str):
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


# ── App log events ──────────────────────────────────────────────────────────

# (kind, substrings that must all appear in the line). First match wins, so
# more specific patterns come first. Every pattern is copied from a real log.
_LOG_PATTERNS: list[tuple[str, tuple[str, ...]]] = [
    # Signing in, logged before Fusion knows the user (see `pre_sign_in_log_dir`).
    # A signed-in start ends the login at once; a signed-out one shows the
    # sign-in window, whose thread is logged, and ends the login only once
    # the user has signed in.
    ("signed_in", ("Ns::BaseAuth::globalInstance()->login", " END")),
    ("sign_in_started", ("Ns::BaseAuth::globalInstance()->login START",)),
    ("sign_in_shown", ("QTSignInDialog::",)),
    ("addins_start", ("runScriptsOnStartup() START",)),
    ("addins_end", ("runScriptsOnStartup()", " END")),
    ("bridge_addin_running", ("Running Add-In Name:fusion_bridge ",)),
    # A copy of the add-in that is not the installed one (or cannot tell) says why it stays idle.
    ("bridge_addin_idle", ("Fusion Bridge: idle: ",)),
    ("recovery_dialog_pending", ("set show recovery document",)),
    ("startup_complete", ("PERF: StartupCompleteTask", " END")),
    # After startup Fusion opens its default "Untitled" design in this task.
    ("default_document_ready", ("PERF: CreateNewDocTask ", " END")),
    # On Windows it opens its Home tab instead and no document. On macOS the
    # Home tab logs this a few seconds before the default document exists.
    ("home_tab_opened", ("[SingleBrowserHomeTabController] End of Launch",)),
    ("exit_requested", ("UIApplication::executeExit",)),
    ("exit_requested", ("execute_raw: ExitApplicationCommand",)),
    ("upload_dialog_paused", ("Pause jobs in UploadShutdownDialog",)),
    ("upload_dialog_closed", ("UploadShutdownDialog closed",)),
    ("shutdown_cancelled", ("Cancel shut down process",)),
    ("exit_now", ("Exit now",)),
    ("log_closed", ("AppLogMgr::get()->shutdown()",)),
    ("crashed", ("when program got crashed",)),
    # The "Autodesk Assistant" panel, a web view Fusion's ADP component builds
    # once the UI is ready. Exiting while its web content still loads
    # deadlocks Fusion's process exit, so `quit` waits for panelReady.
    ("assistant_ready", ("[AA] React app reported panelReady",)),
    ("assistant_created", ("[ADP] PanelCreateAssistant window:",)),
    ("assistant_scheduled", ("[AAInsights] showDockableAutodeskAssistant",)),
    ("assistant_scheduled", ("[AAInsights] applicationUIReady idle task", "=true")),
    ("assistant_not_scheduled", ("[AAInsights] applicationUIReady idle task",)),
    ("assistant_ui_ready", ("[AAInsights] applicationUIReady callback",)),
    ("ui_ready", ("applicationUIReady",)),
    ("upload_on_delay", ("[CFS] Cannot pick up item", "because it is on delay")),
    ("upload_failed", ("[CFS] Upload failed for:",)),
    ("upload_not_reserved", ("[CFSUploader] Cannot reserve",)),
    ("upload_activity", ("[CFS]",)),
]

_TIME_RE = re.compile(r"^(\d{8}T\d{6}) ")


@dataclass(frozen=True)
class LogEvent:
    kind: str
    time: str  # Fusion's own stamp, e.g. 20260101T120000
    line: str


def classify_line(line: str) -> Optional[LogEvent]:
    """Return the event a log line records, or None for an ordinary line."""
    for kind, needles in _LOG_PATTERNS:
        if all(n in line for n in needles):
            m = _TIME_RE.match(line)
            return LogEvent(kind, m.group(1) if m else "", line.rstrip("\n"))
    return None


def scan_log(lines: Iterable[str]) -> list[LogEvent]:
    return [ev for ev in (classify_line(ln) for ln in lines) if ev is not None]


# Where the Assistant panel is in its life, from the strongest evidence seen.
# Fusion logs, on its main thread: applicationUIReady -> [AAInsights] callback ->
# idle task (=true schedules the panel) -> showDockable -> PanelCreateAssistant
# -> (web content loads) -> panelReady.
ASSISTANT_STATES = (
    ("ready", "assistant_ready"),                  # web content loaded
    ("loading", "assistant_created"),              # panel exists, content loading
    ("scheduled", "assistant_scheduled"),          # panel about to be created
    ("not_scheduled", "assistant_not_scheduled"),  # this session builds no panel
    ("deciding", "assistant_ui_ready"),            # the idle task that decides is queued
    ("absent", "ui_ready"),                        # UI ready, this Fusion has no Assistant
)
# States in which exiting may still meet a loading panel.
ASSISTANT_PENDING = ("loading", "scheduled", "deciding", "ui_not_ready")


def assistant_panel_state(events: Iterable[LogEvent]) -> str:
    """The Assistant panel's state in one session log; "ui_not_ready" before
    Fusion's UI-ready callbacks ran."""
    kinds = {e.kind for e in events}
    for state, kind in ASSISTANT_STATES:
        if kind in kinds:
            return state
    return "ui_not_ready"


class LogFollower:
    """Reads a growing log from a byte offset, one complete line at a time.

    Lines come without their ending, LF or CRLF. `from_start=False` starts
    at the current end. A log that does not exist, or disappears while
    followed, raises `StateFileError`.
    """

    def __init__(self, path: Path, from_start: bool = True):
        self.path = path
        try:
            self.offset = 0 if from_start else path.stat().st_size
        except FileNotFoundError:
            raise StateFileError(path, "the log does not exist")
        self._partial = ""

    def read_new_lines(self) -> list[str]:
        try:
            with open(self.path, "rb") as fh:
                fh.seek(self.offset)
                data = fh.read()
        except FileNotFoundError:
            raise StateFileError(self.path, "the log was deleted while it was being followed")
        self.offset += len(data)
        text = self._partial + data.decode("utf-8", errors="replace")
        lines = text.split("\n")
        self._partial = lines.pop()
        return [ln[:-1] if ln.endswith("\r") else ln for ln in lines]  # Windows logs end lines CRLF

    def read_new_events(self) -> list[LogEvent]:
        return scan_log(self.read_new_lines())


def log_dirs(support: Optional[Path] = None) -> list[Path]:
    """Every per-user ``logs`` folder (Fusion keeps one per signed-in user id)."""
    support = FUSION_SUPPORT if support is None else support
    return sorted(p for p in support.glob("*/logs") if p.is_dir())


def pre_sign_in_log_dir(support: Optional[Path] = None) -> Path:
    """Where Fusion logs a start until the user is known: ``Neutron Platform/logs``
    beside its support folder. Once signed in, it goes on in a new log in the
    user's ``logs`` folder."""
    support = FUSION_SUPPORT if support is None else support
    return support.parent / "Neutron Platform" / "logs"


def newest_pre_sign_in_log(support: Optional[Path] = None,
                           born_after: Optional[float] = None) -> Optional[Path]:
    """The newest log of a start's sign-in phase, as `newest_log` picks one."""
    folder = pre_sign_in_log_dir(support)
    return _newest([folder] if folder.is_dir() else [], born_after)


def newest_log(support: Optional[Path] = None, born_after: Optional[float] = None) -> Optional[Path]:
    """The most recently written app log, optionally only one created after a time.

    Fusion opens a fresh AppLogFile per launch, so while one Fusion process
    runs, the newest log born after it started is its log (`launch` and
    `quit` refuse to go on while more than one runs). A log deleted while
    the folder is listed is no candidate.
    """
    return _newest(log_dirs(support), born_after)


def _newest(folders: list[Path], born_after: Optional[float]) -> Optional[Path]:
    best: Optional[tuple[float, Path]] = None
    for d in folders:
        for p in d.glob(LOG_GLOB):
            try:
                st = p.stat()
            except FileNotFoundError:
                continue
            born = getattr(st, "st_birthtime", st.st_ctime)
            if born_after is not None and born < born_after:
                continue
            if best is None or st.st_mtime > best[0]:
                best = (st.st_mtime, p)
    return best[1] if best else None


def last_log_write_before(when: float, support: Optional[Path] = None) -> Optional[float]:
    """When an earlier Fusion on this computer last wrote its app log: the
    newest modification time before `when` among the logs, or None if none is
    older. A Fusion that ended without a clean exit stopped writing then."""
    latest: Optional[float] = None
    for d in log_dirs(support):
        for p in d.glob(LOG_GLOB):
            try:
                mtime = p.stat().st_mtime
            except FileNotFoundError:
                continue
            if mtime < when and (latest is None or mtime > latest):
                latest = mtime
    return latest


def user_dir_of_log(log: Path) -> Path:
    return log.parent.parent


# ── Upload queue ────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class QueuedUpload:
    queue_id: str
    original_file: str
    queued_file: str
    queued_time: str
    queued_file_exists: bool

    def to_dict(self) -> dict:
        return asdict(self)


def _read_utf16_xml(path: Path) -> Optional[ET.Element]:
    """Fusion writes these XML files as UTF-16 with a BOM. None if the file is absent."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    for enc in ("utf-16", "utf-8"):
        try:
            text = raw.decode(enc)
        except UnicodeDecodeError:
            continue
        text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text.lstrip("﻿"))
        try:
            return ET.fromstring(text)
        except ET.ParseError as e:
            raise StateFileError(path, f"not well-formed XML, perhaps half-written ({e})")
    raise StateFileError(path, "neither UTF-16 nor UTF-8")


def upload_queue_path(user_dir: Path) -> Path:
    return user_dir / "W.login" / "UploadQueuedFileList.xml"


def read_upload_queue(path: Path) -> list[QueuedUpload]:
    """Entries in Fusion's cloud upload queue. Missing file means an empty queue."""
    root = _read_utf16_xml(path)
    if root is None:
        return []
    out = []
    for el in root:
        queued = (el.text or "").strip()
        out.append(QueuedUpload(
            queue_id=el.get("QueueID", ""),
            original_file=Path(el.get("OriginalFile", "")).name,
            queued_file=queued,
            queued_time=el.get("QueuedTime", ""),
            queued_file_exists=bool(queued) and Path(queued).exists(),
        ))
    return out


# ── Crash recovery list ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class RecoveredDocument:
    name: str
    saved_time: str
    hub: str
    backup_exists: bool

    def to_dict(self) -> dict:
        return asdict(self)


def recovery_list_path(user_dir: Path) -> Path:
    return user_dir / "CrashRecovery" / "AutoSavedFileList.xml"


def read_recovery_list(path: Path) -> list[RecoveredDocument]:
    """Unsaved documents Fusion can recover, newest first."""
    root = _read_utf16_xml(path)
    if root is None:
        return []
    out = []
    for el in root:
        rp = el.findtext("RecoveryPath") or ""
        out.append(RecoveredDocument(
            name=el.get("Name", ""),
            saved_time=el.get("SavedTime", ""),
            hub=el.get("DocHubName", ""),
            backup_exists=bool(rp) and Path(rp.strip()).exists(),
        ))
    out.sort(key=lambda d: d.saved_time, reverse=True)
    return out


# ── Crash reporter (CER) ────────────────────────────────────────────────────

_REPORT_DIR_RE = re.compile(r"^[0-9a-f]{40}$")


def _subdirs(p: Path) -> list[Path]:
    """Child folders of `p`; the crash reporter prunes old ones while it runs."""
    try:
        return [c for c in p.iterdir() if c.is_dir()]
    except FileNotFoundError:
        return []


def cer_snapshot(cer_dir: Optional[Path] = None) -> set[str]:
    """Names of crash-report folders and sandbox entries that exist now.

    CER writes one 40-hex folder per product and one ``<folder>/<report id>``
    folder plus one ``sandbox/<report id>`` entry per report, so a name that
    was not there before the quit is a new report.
    """
    cer_dir = CER_DIR if cer_dir is None else cer_dir
    names: set[str] = set()
    if not cer_dir.is_dir():
        return names
    for p in _subdirs(cer_dir):
        if _REPORT_DIR_RE.match(p.name):
            names.add(p.name)
            names.update(f"{p.name}/{c.name}" for c in _subdirs(p))
    names.update(f"sandbox/{c.name}" for c in _subdirs(cer_dir / "sandbox"))
    return names


def cer_new_entries(before: set[str], after: set[str]) -> list[str]:
    return sorted(after - before)


@dataclass
class CrashDump:
    """One run of Autodesk's crash dumper (senddmp), as its log records it."""
    pid: Optional[int] = None
    report_folder: Optional[str] = None
    finished: bool = False

    @property
    def report_id(self) -> Optional[str]:
        return Path(self.report_folder).name if self.report_folder else None


_DUMP_START = "================= senddmp started ================="
_DUMP_STOP = "================= senddmp stopped ================="
_DUMP_PID_RE = re.compile(r"Setting key SP/PID, value (\d+)")
_DUMP_FOLDER_RE = re.compile(r"generating crash log in folder (.+?)\s*$")


def parse_senddmp(lines: Iterable[str], runs: Optional[list[CrashDump]] = None) -> list[CrashDump]:
    """Fold senddmp log lines into dump runs, continuing the last open run."""
    runs = [] if runs is None else runs
    for line in lines:
        if _DUMP_START in line:
            runs.append(CrashDump())
            continue
        if not runs or runs[-1].finished:
            continue
        run = runs[-1]
        if _DUMP_STOP in line:
            run.finished = True
        elif run.pid is None and (m := _DUMP_PID_RE.search(line)):
            run.pid = int(m.group(1))
        elif run.report_folder is None and (m := _DUMP_FOLDER_RE.search(line)):
            run.report_folder = m.group(1)
    return runs


@dataclass
class CrashWatch:
    """Crash reports written after a point in time, attributed to one process.

    Start it before the process may crash. `dumps_for(pid)` reads the
    senddmp log written since; a dump whose run has not logged "stopped" is
    still being written. `reports_for` keeps only the new report folders and
    sandbox entries of that process: those named by its dumps, or holding its
    app log.
    """
    cer_dir: Path
    before: set[str]
    dump_log: LogFollower
    runs: list[CrashDump] = field(default_factory=list)

    @classmethod
    def start(cls, cer_dir: Optional[Path] = None) -> "CrashWatch":
        cer_dir = CER_DIR if cer_dir is None else cer_dir
        log = cer_dir / "senddmp.log"
        return cls(cer_dir, cer_snapshot(cer_dir), _DumpLog(log))

    @property
    def dump_log_path(self) -> Path:
        return self.dump_log.path

    def dumps_for(self, pid: int) -> list[CrashDump]:
        parse_senddmp(self.dump_log.read_new_lines(), self.runs)
        return [r for r in self.runs if r.pid == pid]

    def reports_for(self, pid: int, app_log: Optional[Path]) -> list[str]:
        new = cer_new_entries(self.before, cer_snapshot(self.cer_dir))
        ids = {r.report_id for r in self.dumps_for(pid) if r.report_id}
        if app_log is not None:
            marker = f"{app_log.name}.extra.zip"
            ids.update(n.split("/", 1)[1] for n in new
                       if n.count("/") == 1 and not n.startswith("sandbox/")
                       and (self.cer_dir / n / marker).exists())
        return [n for n in new if n.rsplit("/", 1)[-1] in ids]


class _DumpLog(LogFollower):
    """senddmp.log from its current end; a log that does not exist yet starts empty."""

    def __init__(self, path: Path):
        self.path = path
        self.offset = path.stat().st_size if path.exists() else 0
        self._partial = ""

    def read_new_lines(self) -> list[str]:
        if not self.path.exists():
            return []
        return super().read_new_lines()
