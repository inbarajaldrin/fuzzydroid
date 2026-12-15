"""Model fingerprints: tell a real model change from a view change.

Fusion's own `Document.isModified` turns true for a camera pan, so `quit`
decides on the model instead. A fingerprint summarises what a design is:

- ``timeline``: item count, marker position, and each item's name, entity
  type, health and suppression;
- ``parameters``: each user parameter's name, expression and value;
- ``geometry``: per component, each body's name, volume, area, bounding box
  and face and edge counts;
- ``sketches``: per component, each sketch's name, curve count and dimension
  values;
- ``placement``: each occurrence's path and transform.

Camera, visibility, selection and appearance are not read, so changing them
leaves the fingerprint as it was. Lengths are in Fusion's internal
centimetres; floats are rounded so a recompute of the same model gives the same
fingerprint.

A baseline is the fingerprint recorded when fzd-fusion last knew the
document's content was kept or seen as it is: when `launch` or `open` first
sees it in a Fusion session, when Fusion saves it to the cloud, and when
fzd-fusion exports it. Baselines live in one JSON file keyed by the
document's `creationId`, which Fusion keeps for the life of the document.

A document Fusion already reports modified when it is first seen holds
unsaved work from before fzd-fusion, most likely the user's own. Its
baseline is marked so, and it counts as changed until it is saved: an .f3d
export or a cloud save clears the mark. An STL, STEP or URDF export cannot be
reopened as the design, so it records the fingerprint and keeps the mark. A
document first recorded by such an export is first seen then.

This module reads the Fusion API only through the objects it is given, so it
runs without Fusion in tests.
"""

import datetime
import hashlib
import json
import os
from pathlib import Path

SECTIONS = ("timeline", "parameters", "geometry", "sketches", "placement")
# Fusion's design product type, as `Products.itemByProductType` names it.
DESIGN_PRODUCT_TYPE = "DesignProductType"
# Records kept in the store; the oldest go first.
MAX_RECORDS = 500

# Document verdicts at quit.
UNCHANGED = "unchanged"            # fingerprint equals the baseline
CHANGED = "changed"                # fingerprint differs from the baseline
# First seen already modified: the unsaved work predates fzd-fusion (likely the
# user's own), so it counts as a change until the document is saved as .f3d or to the cloud.
UNSAVED_WHEN_FIRST_SEEN = "unsaved_when_first_seen"
# Reasons that record a document's first sight rather than a save of it.
FIRST_SIGHT_REASONS = ("launch", "open")
# Reasons that keep the design in a form Fusion reopens, so they clear the
# modified-when-first-seen mark. Every other reason keeps the mark.
SAVE_REASONS = ("export_f3d", "cloud_save")
NO_BASELINE = "no_baseline"        # never recorded; Fusion's modified flag decides
NOT_A_DESIGN = "not_a_design"      # no design product (e.g. a drawing); the modified flag decides
UNREADABLE = "unreadable"          # the fingerprint raised; the modified flag decides


def _num(x, digits=7):
    """`x` rounded to `digits` significant figures, as a float."""
    x = float(x)
    return 0.0 if x == 0 else float(f"{x:.{digits}g}")


def _length(x):
    """A length in cm, rounded to 1e-6 cm (10 nm)."""
    return round(float(x), 6) + 0.0


def _point(p):
    return [_length(p.x), _length(p.y), _length(p.z)]


def _safe(fn, default=None):
    try:
        return fn()
    except Exception:
        return default


def _items(collection):
    """The items of a Fusion collection (`count` and `item(i)`)."""
    return [collection.item(i) for i in range(collection.count)]


def _timeline(design):
    # Direct-modelling designs have no timeline.
    if _safe(lambda: design.designType) == 0:
        return None
    tl = design.timeline
    items = []
    for it in _items(tl):
        entity = _safe(lambda: it.entity)
        items.append([
            _safe(lambda: it.name, ""),
            _safe(lambda: entity.objectType, "") if entity is not None else "",
            int(_safe(lambda: it.healthState, -1)),
            bool(_safe(lambda: it.isSuppressed, False)),
        ])
    return {"count": tl.count, "marker": tl.markerPosition, "items": items}


def _parameters(design):
    return sorted([p.name, p.expression, _num(p.value)] for p in _items(design.userParameters))


def _body(b):
    bb = b.boundingBox
    return [b.name, _num(b.volume), _num(b.area), _point(bb.minPoint), _point(bb.maxPoint),
            b.faces.count, b.edges.count]


def _sketch(s):
    dims = [_num(_safe(lambda d=d: d.parameter.value if d.parameter is not None else d.value, 0.0))
            for d in _items(s.sketchDimensions)]
    return [s.name, s.sketchCurves.count, dims]


def fingerprint(design):
    """The fingerprint of a Fusion design: {section: data}."""
    comps = sorted(_items(design.allComponents), key=lambda c: c.name)
    return {
        "timeline": _timeline(design),
        "parameters": _parameters(design),
        "geometry": [[c.name, [_body(b) for b in _items(c.bRepBodies)]] for c in comps],
        "sketches": [[c.name, [_sketch(s) for s in _items(c.sketches)]] for c in comps],
        "placement": sorted(
            [o.fullPathName, [_num(v, 9) for v in o.transform2.asArray()]]
            for o in _items(design.rootComponent.allOccurrences)),
    }


def _digest(data) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def summary(fp) -> dict:
    """Counts an agent can read to see which part of a design changed."""
    tl = fp["timeline"]
    return {
        "timeline_items": tl["count"] if tl else None,
        "timeline_marker": tl["marker"] if tl else None,
        "parameters": len(fp["parameters"]),
        "bodies": sum(len(bodies) for _, bodies in fp["geometry"]),
        "sketches": sum(len(sk) for _, sk in fp["sketches"]),
        "occurrences": len(fp["placement"]),
    }


def record_of(fp) -> dict:
    """What the store keeps of a fingerprint: one digest per section, and a summary."""
    return {"sections": {k: _digest(fp[k]) for k in SECTIONS}, "summary": summary(fp)}


def changed_sections(baseline: dict, current: dict) -> list:
    return [k for k in SECTIONS if baseline["sections"].get(k) != current["sections"].get(k)]


def design_of(doc, cast):
    """The design of a document, or None for a document that has none (e.g. a drawing)."""
    product = _safe(lambda: doc.products.itemByProductType(DESIGN_PRODUCT_TYPE))
    return cast(product) if product is not None else None


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


class BaselineStore:
    """The recorded baselines, one JSON file, written atomically by the add-in."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        if not isinstance(data, dict) or not isinstance(data.get("documents"), dict):
            raise ValueError(f"{self.path} is not a fzd-fusion baseline store")
        return data["documents"]

    def get(self, key: str):
        return self.load().get(key)

    def put(self, key: str, record: dict) -> None:
        docs = self.load()
        docs[key] = record
        if len(docs) > MAX_RECORDS:
            keep = sorted(docs.items(), key=lambda kv: kv[1].get("recorded_at", ""))[-MAX_RECORDS:]
            docs = dict(keep)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"documents": docs}, indent=1, sort_keys=True) + "\n")
        os.replace(tmp, self.path)


def document_key(doc) -> str:
    return doc.creationId


def describe(doc) -> dict:
    return {"name": doc.name, "id": doc.creationId, "modified": bool(doc.isModified),
            "saved": bool(doc.isSaved)}


def _modified_when_first_seen(old, doc, reason: str) -> bool:
    if reason in SAVE_REASONS:
        return False
    if reason in FIRST_SIGHT_REASONS or old is None:
        return bool(doc.isModified)
    return bool(old.get("modified_when_first_seen"))


def record(store: BaselineStore, doc, cast, reason: str, session: int, only_new_in_session=False) -> dict:
    """Record a document's fingerprint as its baseline; return what was recorded.

    With `only_new_in_session`, a document already recorded in this Fusion
    session keeps its baseline, so a later `launch` cannot hide a change made
    since the first one.
    """
    out = describe(doc)
    key = document_key(doc)
    old = store.get(key)
    if only_new_in_session:
        if old is not None and old.get("session") == session:
            out["recorded"] = False
            out["baseline_reason"] = old.get("reason")
            return out
    design = design_of(doc, cast)
    if design is None:
        out.update(recorded=False, verdict=NOT_A_DESIGN)
        return out
    try:
        fp = fingerprint(design)
    except Exception as e:
        out.update(recorded=False, verdict=UNREADABLE, error=f"{type(e).__name__}: {e}")
        return out
    rec = record_of(fp)
    rec.update(name=doc.name, reason=reason, session=session, recorded_at=now_iso(),
               modified_when_first_seen=_modified_when_first_seen(old, doc, reason))
    store.put(key, rec)
    out["recorded"] = True
    return out


def assess(store: BaselineStore, doc, cast) -> dict:
    """Decide whether closing a document without saving would lose a model change.

    `verdict` is one of UNCHANGED, CHANGED, UNSAVED_WHEN_FIRST_SEEN,
    NO_BASELINE, NOT_A_DESIGN, UNREADABLE; `would_lose_changes` is the decision. Without a usable
    fingerprint the decision falls to Fusion's modified flag, which fails safe.
    """
    out = describe(doc)
    design = design_of(doc, cast)
    if design is None:
        out["verdict"] = NOT_A_DESIGN
    else:
        try:
            current = record_of(fingerprint(design))
        except Exception as e:
            out.update(verdict=UNREADABLE, error=f"{type(e).__name__}: {e}")
        else:
            out["current"] = current["summary"]
            base = store.get(document_key(doc))
            if base is None:
                out["verdict"] = NO_BASELINE
            else:
                changed = changed_sections(base, current)
                if base.get("modified_when_first_seen"):
                    v = UNSAVED_WHEN_FIRST_SEEN
                else:
                    v = CHANGED if changed else UNCHANGED
                out.update(verdict=v, changed=changed,
                           baseline=base["summary"], baseline_reason=base.get("reason"),
                           baseline_recorded_at=base.get("recorded_at"))
    if out["verdict"] == UNCHANGED:
        out["would_lose_changes"] = False
    elif out["verdict"] in (CHANGED, UNSAVED_WHEN_FIRST_SEEN):
        out["would_lose_changes"] = True
    else:
        out["would_lose_changes"] = out["modified"]
    return out
