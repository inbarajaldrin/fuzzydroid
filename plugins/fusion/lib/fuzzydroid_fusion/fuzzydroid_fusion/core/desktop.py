"""What `launch` and `quit` see of Fusion's desktop, on any platform.

`macos` and `windows` each implement the same interface over their own
system calls; `lifecycle` drives the one this machine needs and never asks
which. They share the types below:

- `Event`: one thing that happened (the process exited, a watched path
  changed, Fusion opened a window, a bridge probe answered), put on the
  queue the lifecycle flow waits on;
- `Dialog`: one Fusion window as the accessibility layer (macOS
  Accessibility, Windows UI Automation) sees it.

Fusion's dialogs are Qt widgets, and Qt names their accessible elements on
both platforms by the chain of widget object names, e.g.
``QTApplication.QTFileRecovery.Content.Footer.CloseButton2`` for the Close
button of "Recovered Documents". Buttons are found and pressed by that
identifier, never by screen position.

The platform interface, as `lifecycle` uses it:

- ``resolve_app()``, ``not_installed_message()``: the installed Fusion;
- ``running_pids()``, ``launch_date(pid)``, ``parent_pid(pid)``: running
  Fusion processes;
- ``open_in_background(app, timeout)``: start Fusion without activating it;
- ``activate(pid)``, ``window_titles(pid)``;
- ``focus_mark()``, ``focus_restore(mark, pid)``: give the foreground back
  if Fusion took it during `launch`;
- ``ui_access(pid)``, ``ui_access_error(pid)``: whether this process may
  read and press Fusion's dialogs, and the typed error when it may not;
- ``dialogs(pid)``, ``press(pid, identifier)``, ``select_row(pid, identifier,
  text)``, which selects the table row showing `text` inside that element,
  and ``is_selected(pid, identifier)``, which reads back whether a radio
  button is chosen;
- ``computer_names()``: the names Fusion may list this computer under (see
  `computer_names_from`);
- ``Watcher(events)``: ``watch_exit(pid)``, ``watch_path(path, tag)``, and
  ``stop(pid, step)``, which force-stops a process it watches;
- ``watch_new_windows(pid, events)``;
- ``STOP_STEPS``: the force-stop sequence;
- ``HOME_TAB_IS_READY``: whether Fusion's Home tab, with no document, is how
  a fresh start ends;
- ``QUIT_BY_HAND``: how the user quits Fusion from its menu.

A platform call that fails in a way the caller should hear about raises
`PlatformError`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable


@dataclass(frozen=True)
class Event:
    source: str        # "proc_exit" | "path" | "window" | "probe"
    tag: str = ""
    payload: object = None


@dataclass
class Dialog:
    """One window of the app as the accessibility layer sees it."""
    kind: str                 # widget path prefix, e.g. "QTFileRecovery", "uploadShutdownDialog"
    texts: list[str] = field(default_factory=list)
    buttons: dict[str, str] = field(default_factory=dict)  # identifier -> title
    cells: list[str] = field(default_factory=list)         # table cells, row by row
    headers: list[str] = field(default_factory=list)       # table column titles, when exposed
    options: dict[str, str] = field(default_factory=dict)  # radio button identifier -> label

    def rows(self, columns: int) -> list[list[str]]:
        """The table cells as rows of `columns` cells (the header count when exposed)."""
        n = len(self.headers) or columns
        return [self.cells[i:i + n] for i in range(0, len(self.cells) - n + 1, n)]

    def to_dict(self) -> dict:
        out = {"kind": self.kind, "texts": self.texts,
               "buttons": [t or i.rsplit(".", 1)[-1] for i, t in self.buttons.items()]}
        if self.options:
            out["options"] = list(self.options.values())
        return out


def kind_of(identifier: str) -> str:
    """The dialog an accessibility identifier belongs to.

    "QTApplication.QTFileRecovery.Content.Footer.CloseButton2" -> "QTFileRecovery"
    "QTApplication.QTToolFrame:Browser.QTMaskedFrame..."      -> "QTToolFrame:Browser"
    """
    parts = identifier.split(".")
    return parts[1] if len(parts) > 1 and parts[0] == "QTApplication" else identifier


class PlatformError(Exception):
    """A platform call failed in a way `lifecycle` reports as a typed error."""

    def __init__(self, code: str, message: str, remedy: str = ""):
        super().__init__(message)
        self.code = code
        self.message = message
        self.remedy = remedy


# A DNS host name: dot-separated labels of letters, digits and inner hyphens.
_DNS_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)*$")


def computer_names_from(display: Iterable[str] = (), hosts: Iterable[str] = ()) -> set[str]:
    """This computer's names, each exactly as Fusion may list it.

    A display name (macOS's computer name, e.g. "Jo's MacBook Pro") counts as
    written. A DNS host name ("ws01.dept.example.com") counts in full and as
    its first label ("ws01"), since Fusion may list either; a domain is never
    stripped from anything but a host name this computer reports as its own.
    """
    names = {n.strip() for n in display if n and n.strip()}
    for host in hosts:
        host = (host or "").strip().rstrip(".")
        if not host:
            continue
        names.add(host)
        if _DNS_NAME.match(host):
            names.add(host.split(".")[0])
    return names
