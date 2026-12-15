"""Shared log formatting for fuzzydroid plugins.

Keeps output consistent across every plugin's /setup and /doctor commands.
Minimal for v0 — just prefixed prints with severity markers.
"""
from __future__ import annotations

import sys
from typing import TextIO

__all__ = ["Logger", "utf8_output"]


def utf8_output() -> None:
    """Write stdout and stderr as UTF-8 when Python picked another encoding.

    On Windows, output to a pipe or file defaults to the system's ANSI code
    page (cp1252 on most Western systems), which has no ✅ or ❌, so the
    markers and doctor's table would raise UnicodeEncodeError. A console already writes UTF-8 and is left alone.
    """
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", None) or "").lower().replace("-", "")
        if encoding != "utf8" and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


class Logger:
    """A small prefixed logger that writes to a stream.

    Usage:
        log = Logger("fusion")
        log.info("Starting setup")
        log.success("Venv ready")
        log.warning("New deps detected")
        log.error("mklink failed")
    """

    def __init__(
        self,
        plugin: str,
        stream: TextIO | None = None,
    ) -> None:
        self.plugin = plugin
        self.stream = stream if stream is not None else sys.stdout

    def _write(self, marker: str, message: str) -> None:
        self.stream.write(f"[{self.plugin}] {marker} {message}\n")

    def info(self, message: str) -> None:
        self._write("·", message)

    def success(self, message: str) -> None:
        self._write("✅", message)

    def warning(self, message: str) -> None:
        self._write("⚠  WARNING", message)

    def error(self, message: str) -> None:
        self._write("❌ ERROR", message)
