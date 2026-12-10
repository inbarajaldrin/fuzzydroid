#!/usr/bin/env python3
"""The measurement document: one fact sheet that both the explainer page and the viewer read.

This module owns the document: its model (`Fact`, `Measurement`), the
validation, the rule tying a measurement's assertion to its fact's origin, the units a value is
shown in, and the staleness rule. `measured_explainer/factsheet.py` authors documents on top.

A fact sheet holds facts and `measurements`: for some facts, how the number
was obtained (operation, basis, tolerance, assertion), what it was measured on (subjects:
assets, occurrences, primitives, faces), when it stays true (a geometry digest and each
subject's placement), and how to draw it in the viewer's normalized world (metres, Y up,
right-handed).

The schema is `measurements.schema.json`; `validate` adds the rules a schema cannot state and
refuses with `MEASUREMENTS_INVALID`. The frame helpers here are the viewer's own transforms:
`frames.normalization_matrix` for units and up axis, then the asset pose as three.js
composes it (translation, rotation, scale; Euler angles in XYZ order).

    python3 measurements.py validate FACTSHEET.json

Reference: references/measurements.md
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import config_schema
import glb
import privacy
from frames import UNIT_SCALE, Matrix, gltf_world_matrices, matmul, normalization_matrix, pose_matrix, transform_direction, transform_point
from errors import refuse, run_guarded
from glb_utils import face_indices

SCHEMA_VERSION = 1
SCHEMA_PATH = Path(__file__).with_name("measurements.schema.json")
STAGE = "measurements-contract"

# Which drawings an operation may use (each drawing kind's own fields are in the schema).
DRAWINGS_FOR = {
    "minimum-distance": {"dimension", "arrow"},
    "common-volume": {"overlap-region"},
    "section": {"section-polyline"},
}
SIGNATURE_FIELDS = {
    "plane": {"origin", "normal"},
    "cylinder": {"origin", "axis", "radius"},
    "cone": {"apex", "axis", "semiAngle"},
    "sphere": {"center", "radius"},
    "torus": {"center", "axis", "majorRadius", "minorRadius"},
}

# Two placements (or world matrices) agree when each of the 12 numbers of their top three rows,
# compared in row-major order, differs by at most this: dimensionless for the rotation-scale
# part, metres for the translation. The viewer applies the same rule to the matrices it draws.
PLACEMENT_TOLERANCE = 1e-6

# A STEP asset is measured in Open CASCADE's reader unit, millimetres, whatever length unit the
# file states; the converter turns the same reading into the viewer's metres.
STEP_READER_UNITS = "mm"

# What `package` writes in place of the fact-sheet field: the emitted shape of the measurements
# config (scripts/packagers.py derives the emitted schema from it, so a source spec that sets any of
# these keys is refused by the schema). `resolved` is what the viewer's measurement mods read.
EMITTED_PROPERTIES: dict[str, Any] = {
    "document": {
        "type": "string",
        "pattern": "^assets/measurements/[A-Za-z0-9_.-]+/factsheet\\.json$"
    },
    "sha256": {
        "type": "string",
        "pattern": "^[0-9a-f]{64}$"
    },
    "schemaVersion": {
        "const": 1
    },
    "placementTolerance": {
        "description": "The staleness rule's tolerance: a bound object has moved when any of the 12 numbers of the top three rows of its world matrix (row-major) differs from its resolved `world` by more than this.",
        "type": "number",
        "exclusiveMinimum": 0
    },
    "resolved": {
        "description": "Measurement id to one record per subject, in subject order: what the subject bound to in the converted scene.",
        "type": "object",
        "additionalProperties": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "asset",
                    "binding",
                    "world"
                ],
                "properties": {
                    "asset": {
                        "type": "string",
                        "format": "id"
                    },
                    "binding": {
                        "enum": [
                            "asset",
                            "occurrence",
                            "face"
                        ]
                    },
                    "world": {
                        "description": "World matrix of the bound object at build time (the asset's root for an asset binding, the occurrence's GLB node otherwise), 16 numbers row by row.",
                        "type": "array",
                        "items": {
                            "type": "number"
                        },
                        "minItems": 16,
                        "maxItems": 16
                    },
                    "node": {
                        "type": "string"
                    },
                    "nodeIndex": {
                        "type": "integer",
                        "minimum": 0
                    },
                    "mesh": {
                        "type": "integer",
                        "minimum": 0
                    },
                    "primitive": {
                        "type": "integer",
                        "minimum": 0
                    },
                    "face": {
                        "type": "integer",
                        "minimum": 0
                    },
                    "faceType": {
                        "type": [
                            "string",
                            "null"
                        ]
                    },
                    "triangles": {
                        "type": "integer",
                        "minimum": 1
                    },
                    "signature": {
                        "enum": [
                            "verified",
                            "unchecked"
                        ]
                    },
                    "geometry": {
                        "enum": [
                            "verified",
                            "unverified"
                        ]
                    }
                }
            }
        }
    }
}

_schema_cache: dict[str, Any] | None = None


def schema() -> dict[str, Any]:
    """The contract's JSON Schema, checked against the supported subset once."""
    global _schema_cache
    if _schema_cache is None:
        loaded = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        config_schema.check_schema(loaded, SCHEMA_PATH.name)
        _schema_cache = loaded
    return _schema_cache


def _fact_schema() -> dict[str, Any]:
    return schema()["properties"]["facts"]["items"]


def _invalid(reason: str, remedy: str = "", stage: str = STAGE) -> None:
    refuse("MEASUREMENTS_INVALID", stage, reason, remedy or "See references/measurements.md.")


# ---------------------------------------------------------------------------- the model

# How a number came to be known, loosely from strongest to weakest: a query this run performed
# against exact geometry; read verbatim from a published artifact; read from a human-authored
# source file; arithmetic over other facts of the sheet; a policy value someone chose.
ORIGINS: tuple[str, ...] = tuple(_fact_schema()["properties"]["origin"]["enum"])

# The origins a fact may have, by the assertion of the measurement that explains it. A fact
# recorded from a measurement takes the first: measured and bound values are measured; an
# assumed value is declared.
FACT_ORIGINS: dict[str, tuple[str, ...]] = {
    "measured": ("measured",),
    "bound": ORIGINS,
    "assumed": ("declared", "record", "source", "derived"),
}


def fact_origin(assertion: str) -> str:
    """The origin of a fact recorded from a measurement that makes `assertion`."""
    return FACT_ORIGINS[assertion][0]


# A volume unit is a length unit cubed: mm3, mm^3 or mm³.
VOLUME_SUFFIXES = ("^3", "³", "3")


def unit_factor(dimension: str, units: str) -> float:
    """SI value of one `units` of a `length` (metres) or a `volume` (cubic metres)."""
    factor = None
    if dimension == "length":
        factor = UNIT_SCALE.get(units)
    elif dimension == "volume":
        base = next((units[:-len(suffix)] for suffix in VOLUME_SUFFIXES if units.endswith(suffix)), None)
        factor = UNIT_SCALE[base] ** 3 if base in UNIT_SCALE else None
    if factor is None:
        shown = sorted(UNIT_SCALE) if dimension == "length" else [f"{name}3" for name in sorted(UNIT_SCALE)]
        _invalid(f"A {dimension} is not shown in {units!r}.", f"Use one of {', '.join(shown)}.", "factsheet")
    return factor


@dataclass(frozen=True)
class Fact:
    """One number, its units, and the reason anyone should believe it.

    `display` is what the reader sees. `exact` is the full-precision form, kept only when the
    precision changes the conclusion. A fact that breaks the contract (no source, an unknown
    origin) cannot be constructed.
    """

    key: str
    label: str
    value: float | None
    units: str
    origin: str
    source: str
    display: str | None = None
    exact: str | None = None
    note: str = ""

    def __post_init__(self) -> None:
        found = config_schema.errors(asdict(self), _fact_schema(), f"fact {self.key!r}")
        if found:
            _invalid("; ".join(found) + ".",
                     f"A fact's origin is one of {', '.join(ORIGINS)}, and every fact names its source: if you "
                     "cannot name one, the number does not belong on the page.", "factsheet")

    def shown(self) -> str:
        if self.display is not None:
            return self.display
        if self.value is None:
            return "—"
        return f"{self.value:g} {self.units}".strip()


@dataclass
class Measurement:
    """How one fact was obtained and where it sits in the viewer's world.

    `resource` holds a drawing's binary payload (an overlap region's GLB) until the document is
    written; `drawing["resource"]` then names the file beside it.
    """

    id: str
    fact: str
    operation: str
    quality: dict[str, Any]
    subjects: list[dict[str, Any]]
    validity: dict[str, Any]
    drawing: dict[str, Any]
    resource: bytes | Path | None = field(default=None, repr=False, compare=False)

    def as_dict(self) -> dict[str, Any]:
        return {key: copy.deepcopy(getattr(self, key))
                for key in ("id", "fact", "operation", "quality", "subjects", "validity", "drawing")}


def document(subject: str, facts: list[Fact], measurements: list[Measurement]) -> dict[str, Any]:
    """The document of a subject's facts and measurements."""
    return {"schemaVersion": SCHEMA_VERSION, "subject": subject, "facts": [asdict(fact) for fact in facts],
            "measurements": [measurement.as_dict() for measurement in measurements]}


def model(document: dict[str, Any], *, base: Path | None = None) -> tuple[list[Fact], list[Measurement]]:
    """A validated document's facts and measurements; a resource is the file of that name in `base`."""
    facts = [Fact(**fact) for fact in document["facts"]]
    measurements = []
    for item in document["measurements"]:
        resource = item["drawing"].get("resource")
        measurements.append(Measurement(**copy.deepcopy(item),
                                        resource=(base / resource) if resource and base is not None else None))
    return facts, measurements


# ---------------------------------------------------------------------------- validation


def _finite_points(points: list[Any], where: str) -> None:
    for index, point in enumerate(points):
        if not all(math.isfinite(value) for value in point):
            _invalid(f"{where}[{index}] is not a finite point.")


def _unit(vector: list[float], where: str) -> None:
    if math.sqrt(sum(value * value for value in vector)) < 1e-12:
        _invalid(f"{where} is the zero vector.")


def validate(document: Any, *, base: Path | None = None) -> dict[str, Any]:
    """Check a fact sheet against the contract and return it.

    `base` is the folder the sheet lives in; when given, every drawing resource must exist
    inside it and be a GLB.
    """
    if not isinstance(document, dict):
        _invalid("A fact sheet must be a JSON object.")
    version = document.get("schemaVersion")
    if type(version) is not int or version != SCHEMA_VERSION:
        refuse("MEASUREMENTS_VERSION", STAGE, f"Fact sheet schemaVersion {version!r} is not {SCHEMA_VERSION}, the one version this robo-render reads.",
               f'Set "schemaVersion": {SCHEMA_VERSION}, or write the sheet with measured_explainer/factsheet.py.')
    found = config_schema.errors(document, schema(), "factsheet")
    if found:
        _invalid("The fact sheet breaks its schema: " + "; ".join(found[:6]) + (" …" if len(found) > 6 else "") + ".")
    facts = {fact["key"]: fact for fact in document["facts"]}
    for index, item in enumerate(document["measurements"]):
        where = f"measurements[{index}] ({item['id']})"
        fact = facts.get(item["fact"])
        if fact is None:
            _invalid(f"{where} names fact {item['fact']!r}, which the sheet does not hold.",
                     "Every measurement explains one fact of the same sheet; add the fact first.")
        quality, drawing = item["quality"], item["drawing"]
        allowed = FACT_ORIGINS[quality["assertion"]]
        if fact["origin"] not in allowed:
            _invalid(f"{where} asserts {quality['assertion']} for fact {fact['key']!r}, whose origin is {fact['origin']!r}.",
                     f"A {quality['assertion']} measurement explains a fact whose origin is {' or '.join(allowed)}.")
        if quality["basis"] == "brep" and quality["toleranceM"] is None:
            _invalid(f"{where} has a B-rep basis but states no toleranceM.",
                     "An exact query states the tolerance it ran at.")
        if (quality["basis"] == "mesh" and quality["toleranceM"] is not None and "deflectionM" in drawing
                and quality["toleranceM"] < drawing["deflectionM"]):
            _invalid(f"{where} claims a mesh-based tolerance tighter than the mesh's own deflection.",
                     "A value read off a tessellation is no better than its deflection.")
        kind = drawing["kind"]
        if kind not in DRAWINGS_FOR[item["operation"]]:
            _invalid(f"{where}: operation {item['operation']} is drawn as "
                     f"{' or '.join(sorted(DRAWINGS_FOR[item['operation']]))}, not {kind}.")
        if "witnesses" in drawing:
            _finite_points(drawing["witnesses"], f"{where}.drawing.witnesses")
        for line_index, line in enumerate(drawing.get("polylines", [])):
            _finite_points(line, f"{where}.drawing.polylines[{line_index}]")
        if "plane" in drawing:
            _unit(drawing["plane"]["normal"], f"{where}.drawing.plane.normal")
        if "resource" in drawing and base is not None:
            resource = privacy.contained(base, drawing["resource"])
            if resource is None or not resource.is_file():
                _invalid(f"{where}: drawing resource {drawing['resource']} is not a file beside the sheet.")
            if not glb.is_glb(resource.read_bytes()):
                _invalid(f"{where}: drawing resource {drawing['resource']} is not a GLB.")
        placements = item["validity"]["placements"]
        if len(placements) != len(item["subjects"]):
            _invalid(f"{where} has {len(item['subjects'])} subject(s) but {len(placements)} placement(s).",
                     "validity.placements holds one placement per subject, in subject order.")
        if len(item["validity"]["unitScales"]) != len(item["subjects"]):
            _invalid(f"{where} has {len(item['subjects'])} subject(s) but {len(item['validity']['unitScales'])} unit scale(s).",
                     "validity.unitScales holds one scale per subject, in subject order.")
        for placement_index, matrix in enumerate(placements):
            if not all(math.isfinite(value) for value in matrix) or matrix[12:] != [0, 0, 0, 1]:
                _invalid(f"{where}.validity.placements[{placement_index}] is not a placement "
                         "(16 finite numbers row by row, bottom row 0, 0, 0, 1).")
        for subject_index, subject in enumerate(item["subjects"]):
            signature = subject.get("signature")
            swhere = f"{where}.subjects[{subject_index}]"
            if signature is None:
                continue
            if "face" not in subject:
                _invalid(f"{swhere} carries a face signature but names no face.")
            needed = SIGNATURE_FIELDS[signature["type"]]
            fields = set(signature) - {"type"}
            if fields != needed:
                _invalid(f"{swhere}: a {signature['type']} signature carries exactly {', '.join(sorted(needed))}.")
            for key in ("normal", "axis"):
                if key in signature:
                    _unit(signature[key], f"{swhere}.signature.{key}")
    return document


def load(path: Path) -> tuple[dict[str, Any], bytes]:
    """Read and validate a fact sheet file; return it and its exact bytes."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        refuse("SOURCE_MISSING", STAGE, f"Fact sheet does not exist: {path.name}")
    try:
        document = json.loads(data)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        _invalid(f"{path.name} is not JSON: {exc}.")
    return validate(document, base=path.parent), data


# ---------------------------------------------------------------------------- frames


def linear_scale(matrix: Matrix, *, what: str) -> float:
    """The uniform scale of a similarity transform; refuses a matrix that stretches unevenly.

    Distances, radii and closest-point pairs carry through a uniform scale. Under a non-uniform
    one a minimum-distance pair is no longer the closest pair and a cylinder is no longer round,
    so analytic evaluation in that frame would be wrong.
    """
    columns = [math.sqrt(sum(matrix[row][column] ** 2 for row in range(3))) for column in range(3)]
    dots = [sum(matrix[row][i] * matrix[row][j] for row in range(3)) for i, j in ((0, 1), (0, 2), (1, 2))]
    scale = max(columns)
    if scale == 0 or max(columns) - min(columns) > 1e-9 * scale or max(abs(d) for d in dots) > 1e-9 * scale * scale:
        refuse("MEASUREMENT_FRAME_UNSUPPORTED", "measurements-frame",
               f"{what} scales unevenly (axis scales {', '.join(f'{c:.6g}' for c in columns)}), so exact distances, "
               "radii and witness pairs do not carry into the viewer's world.",
               "Use a uniform pose scale for measured assets.")
    return scale


def frame_matrix(units: str, up_axis: str, pose: dict[str, Any] | None = None) -> Matrix:
    """Source coordinates (in `units`, `up_axis` up) to the viewer's normalized world."""
    if units not in UNIT_SCALE:
        refuse("MEASUREMENT_FRAME_UNSUPPORTED", "measurements-frame", f"Unknown units {units!r}.",
               f"Use one of {', '.join(sorted(UNIT_SCALE))}.")
    matrix = matmul(pose_matrix(pose), normalization_matrix(units, up_axis))
    linear_scale(matrix, what="The measurement frame")
    return matrix


def flat(matrix: Matrix) -> list[float]:
    """A 4 x 4 matrix as 16 numbers, row by row."""
    return [float(value) + 0.0 for row in matrix for value in row]


def placement(up_axis: str, pose: dict[str, Any] | None = None) -> list[float]:
    """Where an asset sits in the world, independent of its source units: pose · up-axis rotation,
    as 16 numbers row by row (a measurement's `validity.placements` entry)."""
    return flat(matmul(pose_matrix(pose), normalization_matrix("m", up_axis)))


def measured_unit_scale(asset: dict[str, Any]) -> float:
    """Metres per unit of the coordinates a measurement of the emitted `asset` is taken in: its
    source units, or for a STEP asset the STEP reader's (STEP_READER_UNITS)."""
    if (asset.get("metadata") or {}).get("sourceFormat") == "step":
        return UNIT_SCALE[STEP_READER_UNITS]
    return UNIT_SCALE[(asset.get("normalization") or {}).get("sourceUnits", "m")]


def _unit_name(scale: float) -> str:
    return next((name for name, value in UNIT_SCALE.items() if math.isclose(value, scale, rel_tol=1e-12)), f"{scale:g} m")


def placements_agree(a: list[float], b: list[float]) -> bool:
    """The staleness rule: each of the 12 numbers of the top three rows within PLACEMENT_TOLERANCE."""
    return all(abs(x - y) <= PLACEMENT_TOLERANCE for x, y in zip(a[:12], b[:12]))


def digest_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def combined_digest(parts: list[str]) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


# ---------------------------------------------------------------------------- packaging


PRIVATE_REMEDY = "Name sources without machine paths (a file name, a part name) before packaging the sheet."


def _asset_placement(asset: dict[str, Any]) -> list[float]:
    up_axis = (asset.get("normalization") or {}).get("sourceUpAxis", "Y")
    linear_scale(pose_matrix(asset.get("pose")), what=f"Asset {asset['id']}'s pose")
    return placement(up_axis, asset.get("pose"))


POSITION_TOLERANCE_M = 1e-6     # GLB node matrices are float32; analytic records are rounded
DIRECTION_TOLERANCE = 1e-9      # 1 - |cos| between two directions that must be parallel


def _parallel(a: list[float], b: list[float]) -> bool:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a) * sum(y * y for y in b)) or 1.0
    return 1.0 - abs(dot) / norm <= DIRECTION_TOLERANCE


def _distance(a: list[float], b: list[float]) -> float:
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def _off_line(point: list[float], origin: list[float], axis: list[float]) -> float:
    d = [p - o for p, o in zip(point, origin)]
    along = sum(x * y for x, y in zip(d, axis))
    return math.sqrt(max(sum(x * x for x in d) - along * along, 0.0))


def signature_mismatch(record: dict[str, Any], signature: dict[str, Any], world: Matrix) -> str | None:
    """Why a converted face's analytic record (GLB-local) is not the measured face, or None."""
    if record.get("type") != signature["type"]:
        return f"its surface is a {record.get('type')}, the measured face's a {signature['type']}"
    scale = linear_scale(world, what="The face's placement")
    point = lambda key: transform_point(world, record[key])  # noqa: E731
    direction = lambda key: transform_direction(world, record[key])  # noqa: E731
    tol = POSITION_TOLERANCE_M
    kind = signature["type"]
    checks: list[tuple[bool, str]] = []
    if kind == "plane":
        normal = direction("normal")
        gap = abs(sum(n * (s - o) for n, s, o in zip(normal, signature["origin"], point("origin"))))
        checks = [(_parallel(normal, signature["normal"]), "the plane normals differ"),
                  (gap <= tol, f"the planes lie {gap:.3g} m apart")]
    elif kind == "cylinder":
        axis = direction("axis")
        checks = [(_parallel(axis, signature["axis"]), "the axes differ"),
                  (abs(record["radius"] * scale - signature["radius"]) <= tol, "the radii differ"),
                  (_off_line(signature["origin"], point("origin"), axis) <= tol, "the axes are offset")]
    elif kind == "cone":
        checks = [(_parallel(direction("axis"), signature["axis"]), "the axes differ"),
                  (_distance(point("apex"), signature["apex"]) <= tol, "the apexes differ"),
                  (abs(abs(record["semi_angle"]) - abs(signature["semiAngle"])) <= 1e-9, "the half-angles differ")]
    elif kind == "sphere":
        checks = [(_distance(point("center"), signature["center"]) <= tol, "the centres differ"),
                  (abs(record["radius"] * scale - signature["radius"]) <= tol, "the radii differ")]
    elif kind == "torus":
        checks = [(_distance(point("center"), signature["center"]) <= tol, "the centres differ"),
                  (_parallel(direction("axis"), signature["axis"]), "the axes differ"),
                  (abs(record["major_radius"] * scale - signature["majorRadius"]) <= tol, "the major radii differ"),
                  (abs(record["minor_radius"] * scale - signature["minorRadius"]) <= tol, "the minor radii differ")]
    return next((why for ok, why in checks if not ok), None)


def _unresolved(reason: str, remedy: str) -> None:
    refuse("MEASUREMENT_SUBJECT_UNRESOLVED", "measurements-identity", reason, remedy)


NO_FACE_IDENTITY_REMEDY = (
    "Two ways on: measure the part as a whole, by writing this subject without `face` and `signature` (an explicit "
    "choice in the sheet; geometry.Subject(..., faces=False) makes the producers write it so), and the measurement "
    "binds to the occurrence; or give the asset a source that carries face identity, such as the part's STEP file, "
    "which robo-render converts through OCP with every triangle tagged with its B-rep face.")


def _no_face_identity(where: str, subject: dict[str, Any], asset: dict[str, Any], why: str) -> None:
    """A face named on an asset that cannot say which triangles are that face: always refused."""
    _unresolved(f"{where} names face {subject['face']} on asset {asset['id']!r}, but {why}, so no drawn triangle can "
                "be tied to that face.", NO_FACE_IDENTITY_REMEDY)


def _bind_occurrence(subject: dict[str, Any], asset: dict[str, Any], where: str, output_assets: Path,
                     glbs: dict[str, Any], record: dict[str, Any]) -> None:
    """Resolve a subject's node, primitive and face inside a converted GLB, filling `record`."""

    if asset.get("kind") != "glb" and "face" in subject:
        _no_face_identity(where, subject, asset, f"it is a {asset.get('kind')} asset, which carries no B-rep faces")
    if asset.get("kind") != "glb":
        _unresolved(f"{where} names a node, primitive or face, but asset {asset['id']!r} is a {asset.get('kind')} asset.",
                    "Occurrences and faces resolve inside GLB and STEP assets; bind a primitive or URDF subject to its asset.")
    if asset["id"] not in glbs:
        parsed = glb.read(output_assets / Path(asset["uri"]).relative_to("assets"))
        glbs[asset["id"]] = (parsed, gltf_world_matrices(parsed.document))
    parsed, worlds = glbs[asset["id"]]
    document = parsed.document
    nodes = document.get("nodes", [])
    candidates = [index for index in sorted(worlds) if "mesh" in nodes[index]]
    wanted = []
    if "node" in subject:
        candidates = [index for index in candidates if nodes[index].get("name") == subject["node"]]
        wanted.append(f"node {subject['node']!r}")
    if "mesh" in subject:
        candidates = [index for index in candidates if nodes[index]["mesh"] == subject["mesh"]]
        wanted.append(f"mesh {subject['mesh']}")
    names = sorted({str(nodes[index].get("name", index)) for index in worlds if "mesh" in nodes[index]})
    if not candidates:
        _unresolved(f"{where}: asset {asset['id']!r} has no occurrence with {' and '.join(wanted) or 'a mesh'}.",
                    f"Its occurrences: {', '.join(names[:12]) or 'none'}{' …' if len(names) > 12 else ''}.")
    if len(candidates) > 1:
        _unresolved(f"{where}: {len(candidates)} occurrences of asset {asset['id']!r} match "
                    f"{' and '.join(wanted) or 'a mesh'}, so the subject is ambiguous.",
                    "Name one occurrence with node (and mesh, when node names repeat).")
    node_index = candidates[0]
    mesh_index = nodes[node_index]["mesh"]
    primitives = document["meshes"][mesh_index].get("primitives", [])
    primitive = subject.get("primitive", 0 if len(primitives) == 1 else None)
    if primitive is not None and primitive >= len(primitives):
        _unresolved(f"{where}: mesh {mesh_index} has {len(primitives)} primitive(s), not {primitive + 1}.", "Name an existing primitive.")
    if primitive is None and "face" in subject:
        _unresolved(f"{where}: mesh {mesh_index} has {len(primitives)} primitives; a face needs one named.", "Add primitive.")
    record.update({"binding": "occurrence", "node": str(nodes[node_index].get("name", "")), "nodeIndex": node_index,
                   "mesh": mesh_index, "world": flat(matmul(pose_matrix(asset.get("pose")), worlds[node_index]))})
    if primitive is not None:
        record["primitive"] = primitive
    if "face" not in subject:
        return
    face = subject["face"]
    brep = (asset.get("brep") or {}).get("records") or []
    faces = next((r for r in brep if r["meshIndex"] == mesh_index and r["primitiveIndex"] == primitive), None)
    if faces is None:
        source = (asset.get("metadata") or {}).get("sourceFormat")
        _no_face_identity(where, subject, asset, (
            f"it has no face identity: its {source + ' ' if source else ''}source converted to triangles without "
            "B-rep faces (no TM_brep_faces)" if not brep else
            f"mesh {mesh_index} primitive {primitive} of occurrence {record['node']!r} carries no B-rep faces"))
    triangles = face_indices(parsed, faces).count(face)
    if face >= len(faces["faces"]) or triangles == 0:
        _unresolved(f"{where}: face {face} has no triangles in occurrence {record['node']!r}.",
                    f"Its faces are 0 to {len(faces['faces']) - 1}.")
    analytic = faces["faces"][face]
    signature = subject.get("signature")
    if signature is not None:
        if analytic is None:
            refuse("MEASUREMENT_SUBJECT_MISMATCH", "measurements-identity",
                   f"{where}: face {face} of occurrence {record['node']!r} has no analytic record to check its "
                   f"{signature['type']} signature against.",
                   "The face order of the measured shape and the converted asset differ; measure each part's whole shape "
                   "(OCPBackend.parts).")
        world = matmul(pose_matrix(asset.get("pose")), worlds[node_index])
        problem = signature_mismatch(analytic, signature, world)
        if problem:
            refuse("MEASUREMENT_SUBJECT_MISMATCH", "measurements-identity",
                   f"{where}: face {face} of occurrence {record['node']!r} is not the measured face: {problem}.",
                   "The face order of the measured shape and the converted asset differ; measure each part's whole "
                   "shape (OCPBackend.parts), read from the same file the scene converts.")
    record.update({"binding": "face", "face": face, "faceType": analytic["type"] if analytic else None,
                   "triangles": triangles, "signature": "verified" if signature is not None else "unchecked"})


def resolve(document: dict[str, Any], assets: list[dict[str, Any]], *, output_assets: Path | None = None,
            sources: dict[str, Path] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Bind every measurement's subjects to this scene's converted assets, or refuse.

    A subject resolves when its asset is in the scene, the asset sits where it sat when it was
    measured (its placement agrees with the measurement's within PLACEMENT_TOLERANCE) at the
    scale it was measured at (its `measured_unit_scale` is the subject's unit scale), and any
    node, primitive and face it names exists in the converted GLB, unambiguously. A face with a
    signature must match its converted analytic record in the world. Nothing is guessed:
    `MEASUREMENT_SUBJECT_UNRESOLVED`, `MEASUREMENT_SUBJECT_MISMATCH` or `MEASUREMENT_STALE`.
    A face on an asset without face identity is always refused: the sheet either names no face
    for that subject (it is measured as a whole part) or the asset's source carries faces.

    Each record says what the subject became (the `resolved` items of
    EMITTED_PROPERTIES): `binding` (`asset`, `occurrence` or `face`); `world`, the
    world matrix of the object it binds to (the asset's root, or the occurrence's node) as 16
    numbers row by row; the node, its index, mesh, primitive, face, face type and triangle
    count; whether a signature was `verified`; and whether the subject's geometry digest matched
    the asset's source file.
    """
    by_id = {asset["id"]: asset for asset in assets}
    sources = sources or {}
    glbs: dict[str, Any] = {}
    resolved: dict[str, list[dict[str, Any]]] = {}
    for item in document["measurements"]:
        records, moved = [], []
        rescaled: tuple[str, float, float] | None = None
        for index, subject in enumerate(item["subjects"]):
            where = f"measurement {item['id']}, subject {index}"
            asset = by_id.get(subject["asset"])
            if asset is None:
                _unresolved(f"{where} names asset {subject['asset']!r}, which this scene does not have.",
                            f"Assets: {', '.join(sorted(by_id)) or 'none'}. Measure the scene's own assets, or add the asset.")
            if not placements_agree(_asset_placement(asset), item["validity"]["placements"][index]):
                moved.append(asset["id"])
            measured, scene = item["validity"]["unitScales"][index], measured_unit_scale(asset)
            if not math.isclose(measured, scene, rel_tol=1e-9) and rescaled is None:
                rescaled = (asset["id"], measured, scene)
            record: dict[str, Any] = {"asset": asset["id"], "binding": "asset", "world": flat(pose_matrix(asset.get("pose")))}
            if any(key in subject for key in ("node", "mesh", "primitive", "face")):
                if output_assets is None:
                    _unresolved(f"{where} names an occurrence, but no converted assets were given to resolve it.",
                                "Resolve through build_viewer.py.")
                _bind_occurrence(subject, asset, where, output_assets, glbs, record)
            source = sources.get(asset["id"])
            if "geometryDigest" in subject:
                matched = source is not None and source.is_file() and digest_bytes(source.read_bytes()) == subject["geometryDigest"]
                record["geometry"] = "verified" if matched else "unverified"
            records.append(record)
        if rescaled:
            asset_id, measured, scene = rescaled
            refuse("MEASUREMENT_STALE", "measurements-identity",
                   f"Measurement {item['id']}: asset {asset_id} was measured in {_unit_name(measured)} but the scene "
                   f"reads it in {_unit_name(scene)}, so the drawing would be {max(measured, scene) / min(measured, scene):g} times "
                   f"{'too small' if measured < scene else 'too large'}.",
                   "Measure with Frame(units=...) set to the asset's units in the scene spec (millimetres for a STEP "
                   "asset, as Open CASCADE reads it), or declare the units the asset was measured in.")
        if moved:
            refuse("MEASUREMENT_STALE", "measurements-identity",
                   f"Measurement {item['id']}: asset {', '.join(dict.fromkeys(moved))} does not sit where it was measured "
                   "(a pose or an up axis differs).",
                   "Measure again with the assets' poses and up axes, or place the assets as they were measured.")
        resolved[item["id"]] = records
    return resolved


def package(config: dict[str, Any], *, spec_dir: Path, output_assets: Path, assets: list[dict[str, Any]],
            prefix: str, sources: dict[str, Path] | None = None, field: str = "factsheet"
            ) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Package the fact sheet `config[field]` names and its resources, byte for byte, into the viewer output.

    Returns the emitted config (`document`, the
    `sha256` of the packaged bytes, `schemaVersion`, `resolved` and `placementTolerance`; the source
    path in `field` is dropped) and its build notes (none: every problem is a refusal). The sheet must pass the contract and the privacy
    check, and every subject must resolve. A mod's manifest asks for this with
    `"package": {field: "measurement-document"}` (scripts/packagers.py).
    """
    if field not in config:
        return dict(config), []
    path = Path(config[field]).expanduser()
    if not path.is_absolute():
        path = spec_dir / path
    path = path.resolve()
    document, data = load(path)
    privacy.assert_private(document, where="factsheet", remedy=PRIVATE_REMEDY)
    folder_name = "".join(c if c.isalnum() or c in "_.-" else "-" for c in prefix) or "scene"
    folder = output_assets / "measurements" / folder_name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "factsheet.json").write_bytes(data)
    for item in document["measurements"]:
        resource = item["drawing"].get("resource")
        if resource is None:
            continue
        source = path.parent / resource
        resource_document = glb.read(source).document
        privacy.assert_private(resource_document, where=f"factsheet resource {resource}", remedy=PRIVATE_REMEDY)
        target = folder / resource
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
    resolved = resolve(document, assets, output_assets=output_assets, sources=sources)
    emitted = {key: value for key, value in config.items() if key != field}
    emitted.update({
        "document": f"assets/measurements/{folder_name}/factsheet.json",
        "sha256": hashlib.sha256(data).hexdigest(),
        "schemaVersion": SCHEMA_VERSION,
        "resolved": resolved,
        "placementTolerance": PLACEMENT_TOLERANCE,
    })
    return emitted, []


# ---------------------------------------------------------------------------- CLI


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a fact sheet against the measurement contract.")
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("validate", help="validate a fact sheet")
    check.add_argument("factsheet", type=Path)
    args = parser.parse_args(argv)

    def run() -> int:
        document, data = load(args.factsheet)
        print(json.dumps({"status": "valid", "schemaVersion": SCHEMA_VERSION, "facts": len(document["facts"]),
                          "measurements": len(document["measurements"]), "sha256": hashlib.sha256(data).hexdigest()}))
        return 0

    return run_guarded(run)


if __name__ == "__main__":
    raise SystemExit(main())
