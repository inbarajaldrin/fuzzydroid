#!/usr/bin/env python3
"""The length unit a STEP file states for its geometry.

A STEP file names its length unit in the geometric representation context's
GLOBAL_UNIT_ASSIGNED_CONTEXT: an SI_UNIT (metre with an optional prefix) or a
CONVERSION_BASED_UNIT (inch, foot). `length_unit` returns that unit's name, or refuses with
FRAME_UNDECLARED when the file names none or several, and with FRAME_UNSUPPORTED when it names one
the viewer has no name for.

Reference: ISO 10303-21 (clear text encoding), ISO 10303-41 (units: si_unit, conversion_based_unit)
"""

from __future__ import annotations

import re
from pathlib import Path

from errors import refuse

_STAGE = "step-units"
_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_ENTITY = re.compile(r"#(\d+)\s*=\s*((?:'(?:[^']|'')*'|[^';])*);")
_CONTEXT = re.compile(r"GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(([^)]*)\)")
_SI = re.compile(r"SI_UNIT\s*\(\s*(\$|\.(\w+)\.)\s*,\s*\.METRE\.\s*\)")
_CONVERTED = re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'((?:[^']|'')*)'")
_SI_PREFIX = {None: "m", "CENTI": "cm", "MILLI": "mm", "MICRO": "um"}
_CONVERTED_NAME = {"inch": "in", "in": "in", "foot": "ft", "feet": "ft", "ft": "ft"}


def _unit(body: str) -> str | None:
    """One LENGTH_UNIT entity's unit name, or None when the viewer has no name for it."""
    si = _SI.search(body)
    if si:
        return _SI_PREFIX.get(si.group(2))
    converted = _CONVERTED.search(body)
    if converted:
        return _CONVERTED_NAME.get(converted.group(1).strip().lower())
    return None


def length_unit(path: Path) -> str:
    """The unit name (frames.UNIT_SCALE) of the length unit `path` states for its geometry."""
    text = _COMMENT.sub("", Path(path).read_bytes().decode("latin-1"))
    entities = {int(match.group(1)): match.group(2) for match in _ENTITY.finditer(text)
                if "LENGTH_UNIT" in match.group(2) or "GLOBAL_UNIT_ASSIGNED_CONTEXT" in match.group(2)}
    name = Path(path).name
    # The unit is the file's own: a spec's `units` can only agree with it, never supply it.
    remedy = (f"The length unit is the one {name}'s GLOBAL_UNIT_ASSIGNED_CONTEXT names (m, cm, mm, um, in or ft); "
              "the spec's units cannot replace it.")
    stated: dict[str, list[str]] = {}
    contexts = 0
    for body in entities.values():
        for context in _CONTEXT.finditer(body):
            contexts += 1
            for reference in re.findall(r"#(\d+)", context.group(1)):
                unit_body = entities.get(int(reference), "")
                if "LENGTH_UNIT" not in unit_body:
                    continue
                unit = _unit(unit_body)
                if unit is None:
                    refuse("FRAME_UNSUPPORTED", _STAGE,
                           f"{name} states a length unit the viewer has no name for: #{reference} = {' '.join(unit_body.split())}.", remedy)
                stated.setdefault(unit, []).append(f"#{reference}")
    if not stated:
        refuse("FRAME_UNDECLARED", _STAGE,
               f"{name} states no length unit: {contexts} GLOBAL_UNIT_ASSIGNED_CONTEXT entities, none naming a LENGTH_UNIT.", remedy)
    if len(stated) > 1:
        found = "; ".join(f"{unit} ({', '.join(references)})" for unit, references in sorted(stated.items()))
        refuse("FRAME_UNDECLARED", _STAGE, f"{name} states several length units for its geometry contexts: {found}.", remedy)
    return next(iter(stated))
