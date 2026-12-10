#!/usr/bin/env python3
"""Typed refusals shared by robo-render command-line tools."""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from typing import Any, Callable, NoReturn


@dataclass
class RenderRefusal(Exception):
    code: str
    stage: str
    reason: str
    remedy: str = ""
    detail: Any = None

    def __str__(self) -> str:
        return f"{self.code} at {self.stage}: {self.reason}"

    def as_dict(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "code": self.code,
            "stage": self.stage,
            "reason": self.reason,
        }
        if self.remedy:
            value["remedy"] = self.remedy
        if self.detail is not None:
            value["detail"] = self.detail
        return value


def refuse(code: str, stage: str, reason: str, remedy: str = "", detail: Any = None) -> NoReturn:
    raise RenderRefusal(code, stage, reason, remedy, detail)


def emit_refusal(exc: RenderRefusal) -> int:
    print(
        json.dumps({"status": "refused", "refusal": exc.as_dict()}, ensure_ascii=False),
        file=sys.stderr,
    )
    return 2


def run_guarded(function: Callable[[], int | None]) -> int:
    try:
        return int(function() or 0)
    except RenderRefusal as exc:
        return emit_refusal(exc)

