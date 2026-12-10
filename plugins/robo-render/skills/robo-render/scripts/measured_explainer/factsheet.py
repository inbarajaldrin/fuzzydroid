#!/usr/bin/env python3
"""The fact sheet: every number on the page carries where it came from.

The measured explainer is an ARGUMENT, so its failure mode is not an ugly picture -- it is a
confident wrong number. This module makes provenance structural rather than remembered: a Fact
cannot be created without a source, and the HTML assembler renders the source column from the
same objects the figures were drawn from. One list of Facts feeds both, so a figure and its
table cannot silently disagree.

The sheet is the authoring side of the measurement document that scripts/measurements.py owns
(the model, its validation, the origin a measurement's assertion gives its fact, and the units a
value is shown in; references/measurements.md). A sheet may carry MEASUREMENTS: for a fact, how
it was obtained, what it was measured on, and how to draw it in the viewer's normalized world.
Producers in geometry.py return `Measured` results; `FactSheet.record` turns one into a fact and
its measurement together, so the number on the page and the drawing in the viewer come from the
same query. Every inconsistency is a `MEASUREMENTS_INVALID` refusal.

Reference: the method is written up in references/measured-explainer.md.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import measurements as contract
from errors import refuse
from measurements import Fact, Measurement

__all__ = ["Fact", "FactSheet", "Measured", "Measurement", "sheet_from_rows"]


def _invalid(reason: str, remedy: str = "") -> None:
    refuse("MEASUREMENTS_INVALID", "factsheet", reason, remedy)


@dataclass
class Measured:
    """A producer's result: the value in SI units and the measurement that explains it.

    `measurement.id` and `.fact` stay empty until `FactSheet.record` names them.
    """

    value_si: float
    dimension: str            # "length" (metres) or "volume" (cubic metres)
    measurement: Measurement

    def value_in(self, units: str) -> float:
        return self.value_si / contract.unit_factor(self.dimension, units)


@dataclass
class FactSheet:
    """The single place numbers live for one explainer."""

    subject: str
    facts: list[Fact] = field(default_factory=list)
    measurements: list[Measurement] = field(default_factory=list)

    def add(self, *facts: Fact) -> "FactSheet":
        seen = {f.key for f in self.facts}
        for f in facts:
            if f.key in seen:
                _invalid(f"duplicate fact key {f.key!r}")
            seen.add(f.key)
            self.facts.append(f)
        return self

    def __getitem__(self, key: str) -> Fact:
        for f in self.facts:
            if f.key == key:
                return f
        _invalid(f"no fact {key!r} in the sheet for {self.subject!r}")

    def value(self, key: str) -> float:
        v = self[key].value
        if v is None:
            _invalid(f"fact {key!r} has no numeric value")
        return v

    def scaled(self, key: str, factor: float) -> float:
        """Read a fact in different units, e.g. metres -> millimetres."""
        return self.value(key) * factor

    # ---- measurements ----------------------------------------------------
    def add_measurement(self, measurement: Measurement) -> Measurement:
        self[measurement.fact]  # the fact must already be in the sheet
        if any(m.id == measurement.id for m in self.measurements):
            _invalid(f"duplicate measurement id {measurement.id!r}")
        self.measurements.append(measurement)
        return measurement

    def record(self, measured: Measured, *, key: str, label: str, units: str, source: str,
               display: str | None = None, exact: str | None = None, note: str = "",
               id: str | None = None) -> Fact:
        """Add the fact a producer measured, and its measurement, in one step.

        The fact's value is the producer's own number converted to `units`, so the table and the
        viewer's drawing cannot disagree. Its origin is the one the measurement's assertion gives
        (`measurements.fact_origin`): a measured or bound value is measured, an assumed one declared.
        """
        fact = Fact(key=key, label=label, value=measured.value_in(units), units=units,
                    origin=contract.fact_origin(measured.measurement.quality["assertion"]), source=source,
                    display=display, exact=exact, note=note)
        self.add(fact)
        measurement = Measurement(**{**measured.measurement.as_dict(), "id": id or key, "fact": key},
                                  resource=measured.measurement.resource)
        self.add_measurement(measurement)
        return fact

    def derive(self, key: str, label: str, value: float, units: str,
               source: str, **kw: Any) -> Fact:
        """Add a derived fact. `source` should name the facts it came from."""
        f = Fact(key=key, label=label, value=value, units=units,
                 origin="derived", source=source, **kw)
        self.add(f)
        return f

    def check_derived(self, key: str, expected: float, tol: float) -> None:
        """Assert a derived fact still agrees with its inputs. Call before publishing."""
        got = self.value(key)
        if abs(got - expected) > tol:
            _invalid(f"fact {key!r} is {got!r} but its inputs now give {expected!r} (tolerance {tol!r}).",
                     "Re-derive or fix the inputs; do not widen the tolerance.")
    # ---- rendering -------------------------------------------------------
    def table(self, keys: Sequence[str], *, exact_column: bool | None = None,
              notes: bool | None = None, evidence: bool = True) -> dict:
        """A table spec the HTML assembler can render.

        `exact_column` defaults to True only when at least one selected fact actually carries an
        exact form, so a table never grows an empty column. `notes` behaves the same way.

        `evidence` prints each fact's ORIGIN beside its source. It is on by default because a
        reader scanning a table cannot otherwise tell a measurement from a policy value from a
        bound, and those carry very different weight in an argument. The distinction is the one
        thing an explainer's tables exist to preserve.

        The note column matters more than it looks. A `note` is usually where a fact says what
        it is NOT -- that a "clearance" is really a remaining travel, that a constant nothing
        derives from was nevertheless nearly honoured, that a bound is a bound and not an
        observation. Dropping it leaves a number on the page with its qualification only in the
        prose, which is exactly how a careful figure ends up supporting a careless reading.
        """
        rows = [self[k] for k in keys]
        if exact_column is None:
            exact_column = any(r.exact for r in rows)
        if notes is None:
            notes = any(r.note for r in rows)
        head = (["Measurement", "Value"] + (["Exact record"] if exact_column else [])
                + (["Evidence"] if evidence else []) + ["Source"]
                + (["Note"] if notes else []))
        body = []
        for r in rows:
            cells = [r.label, r.shown()]
            if exact_column:
                cells.append(r.exact or "")
            if evidence:
                cells.append(r.origin)
            cells.append(r.source)
            if notes:
                cells.append(r.note)
            body.append(cells)
        return {"head": head, "rows": body,
                "numeric_columns": [1, 2] if exact_column else [1]}

    def document(self) -> dict[str, Any]:
        """The measurement document, without writing anything."""
        return contract.document(self.subject, self.facts, self.measurements)

    def to_json(self, path: str | Path) -> Path:
        """Write the sheet and its drawing resources beside it, then validate.

        Resources go into `<stem>.resources/` next to the sheet, one file per measurement that
        has one, named after the measurement id.
        """
        p = Path(path)
        folder = p.with_name(f"{p.stem}.resources")
        for m in self.measurements:
            if m.resource is None:
                continue
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / f"{m.id}.glb"
            if isinstance(m.resource, Path):
                if m.resource.resolve() != target.resolve():
                    shutil.copyfile(m.resource, target)
            else:
                target.write_bytes(m.resource)
            m.drawing["resource"] = f"{folder.name}/{target.name}"
        document = self.document()
        contract.validate(document, base=p.parent)
        p.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        return p

    @classmethod
    def from_json(cls, path: str | Path) -> "FactSheet":
        """Read and validate a sheet."""
        p = Path(path)
        document, _ = contract.load(p)
        facts, measurements = contract.model(document, base=p.parent)
        return cls(subject=document["subject"], facts=facts, measurements=measurements)


def sheet_from_rows(subject: str, rows: Iterable[dict]) -> FactSheet:
    """Build a sheet from plain dicts, e.g. loaded from a driver script's literals."""
    return FactSheet(subject=subject).add(*(Fact(**r) for r in rows))
