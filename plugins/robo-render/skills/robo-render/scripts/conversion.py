#!/usr/bin/env python3
"""Format adapters: every source format becomes one emitted asset record through one seam.

An adapter turns one source asset into a `Converted`: a GLB written to the output (or rewritten
URDF text, or a primitive), the frame it came in (source units and up axis), where that frame's
transform was applied, and its own diagnostics. Each adapter states its frame policy:

- `conversion`: the transform is applied while the source is re-exported as GLB (mesh, DAE, USD);
- `glb-root`: the GLB is kept byte for byte under one added root node carrying it (GLB, STEP),
  so extensions such as TM_brep_faces survive;
- `viewer-root`: the viewer applies it at the asset root (URDF);
- `source`: the asset is already in the viewer's frame (primitives, a metre Y-up GLB).

`convert_asset` picks the adapter by format and runs the shared emit tail: the asset record,
its normalization, the spec's `color` and `opacity`, B-rep face records and the diagnostics.

References:
- https://github.com/mikedh/trimesh
- https://github.com/gkjohnson/urdf-loaders
- https://github.com/CadQuery/OCP (STEP, through step_glb)
- https://github.com/PixarAnimationStudios/OpenUSD
"""

from __future__ import annotations

import copy
import hashlib
import importlib
import io
import math
import re
import shutil
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import glb
import pins
import step_glb
import step_units
from errors import refuse
from frames import UNIT_SCALE, flat, identity, normalization_matrix, unit_name
from glb_utils import apply_root_transform, declares_brep, extract_brep_records, normalize_materials, strip_source_strings


Note = dict[str, str]


@dataclass(frozen=True)
class Context:
    """Where a conversion reads relative references from and writes its files to."""

    base_dir: Path
    output_assets: Path
    prefix: str

    def stem(self, asset: dict[str, Any], suffix: str = "") -> str:
        return f"{self.prefix}-{asset['id']}{suffix}"


@dataclass
class Converted:
    """What an adapter hands the emit tail."""

    kind: str                       # "glb", "urdf" or "primitive"
    payload: dict[str, Any]         # {"uri"}, {"urdf", "metadata"} or {"primitive"}
    units: str                      # the frame the source came in
    up_axis: str
    applied_at: str                 # the adapter's frame policy, or "source" when nothing was applied
    matrix: Any = None              # that frame to the viewer's (row-major); identity when None
    metadata: dict[str, Any] | None = None
    brep: list[dict[str, Any]] | None = None
    diagnostics: list[Note] = field(default_factory=list)


@dataclass(frozen=True)
class Adapter:
    stage: str
    formats: frozenset[str]
    frame_policy: str
    convert: Callable[[dict[str, Any], Path, Context], Converted]


def _dependency(module: str, stage: str, package: str, install: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError:
        refuse("DEPENDENCY_MISSING", stage, f"{package} is required for this input.", f"Install it with: {install}")


def _trimesh() -> tuple[Any, Any]:
    trimesh = _dependency("trimesh", "mesh-conversion", "trimesh", "python3 -m pip install trimesh numpy")
    numpy = _dependency("numpy", "mesh-conversion", "numpy", "python3 -m pip install trimesh numpy")
    return trimesh, numpy


def normalization(units: str, up_axis: str, applied_at: str, matrix: Any | None = None) -> dict[str, Any]:
    return {
        "sourceUnits": units,
        "sourceUpAxis": up_axis,
        "internalUnits": "m",
        "internalUpAxis": "Y",
        "handedness": "right",
        "appliedAt": applied_at,
        "rootMatrix": flat(matrix if matrix is not None else identity()),
    }


def _digest(path: Path, options: str = "") -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
    hasher.update(options.encode("utf-8"))
    return hasher.hexdigest()[:16]


def _safe_prefix(prefix: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", prefix).strip("-.")


def _material_diagnostics(counts: dict[str, int], label: str) -> list[Note]:
    notes = []
    if counts["emissiveFolded"]:
        notes.append({
            "code": "MATERIAL_EMISSIVE_FOLDED",
            "message": f"{label}: {counts['emissiveFolded']} material(s) carried an emissive colour; it was folded into the base colour and emission set to zero.",
        })
    if counts["emissiveTextureKept"]:
        notes.append({
            "code": "MATERIAL_EMISSIVE_TEXTURE_KEPT",
            "message": f"{label}: {counts['emissiveTextureKept']} material(s) use an emissive texture, which is kept and will glow regardless of lighting.",
        })
    if counts["metalnessZeroed"]:
        notes.append({
            "code": "MATERIAL_METALNESS_ZEROED",
            "message": f"{label}: {counts['metalnessZeroed']} material(s) declared metalness; it was set to 0 because the viewer has no environment map to reflect.",
        })
    return notes


def _write_blob(blob: bytes, output_assets: Path, stem: str) -> tuple[str, Path, list[Note]]:
    blob = strip_source_strings(blob)
    blob, counts = normalize_materials(blob)
    digest = hashlib.sha256(blob).hexdigest()[:16]
    name = f"{_safe_prefix(stem)}-{digest}.glb"
    path = output_assets / name
    if not path.exists():
        path.write_bytes(blob)
    return f"assets/{name}", path, _material_diagnostics(counts, name)


def _where(asset: dict[str, Any]) -> tuple[str, str]:
    """Where an asset sits in its spec, for a refusal to point at: (`assets[2]`, ` of scene.json`)."""
    location = asset.get("location")
    if not location:
        return f"the asset {asset['id']!r}", ""
    return location[0], f" of {location[1]}"


def _named_unit(asset: dict[str, Any], meters_per_unit: float | None, label: str, stage: str) -> str | None:
    """A unit a file states, in metres per unit, as its unit name (None when the file states none)."""
    if meters_per_unit is None:
        return None
    name = unit_name(meters_per_unit)
    if name is None:
        field, spec = _where(asset)
        refuse("FRAME_UNSUPPORTED", stage,
               f"{field}{spec} ({asset['id']!r}): {label} states a unit of {meters_per_unit:g} m, which is not one of {', '.join(UNIT_SCALE)}.",
               f"The unit is the file's own metadata; {field}.units in the spec cannot replace it.")
    return name


def raw_extents(path: Path, format_name: str) -> str:
    """A frame refusal's evidence: the geometry's extents along the file's own axes, in file units."""
    try:
        trimesh, _ = _trimesh()
        if format_name == "dae":
            pins.require("collada", "pycollada", "dae-adapter")
        extents = trimesh.load(path, force="scene", process=False).extents
    except Exception as exc:  # the refusal it is evidence for stands either way, and says this
        return f"Its extents could not be read ({exc})."
    return extents_note(extents)


def extents_note(extents: Any) -> str:
    x, y, z = (float(value) for value in extents)
    return f"Its geometry spans {x:.6g} x {y:.6g} x {z:.6g} file units along the file's X, Y and Z axes."


def stated_frame(asset: dict[str, Any], key: str, stated: str | None, label: str, stage: str,
                 evidence: Callable[[], str] | None = None) -> str:
    """One frame field (`units` or `upAxis`) of a file that may state its own.

    The file's statement stands, and a spec that declares the field must agree with it; where the
    file states nothing the spec's declaration is the frame, and without one the asset is refused
    with `evidence()` (the geometry's raw extents) to choose by.
    """
    field_name = {"units": "units", "upAxis": "up axis"}[key]
    choices = ", ".join(UNIT_SCALE) if key == "units" else "X, Y or Z"
    field, spec = _where(asset)
    declared = asset.get(key)
    if stated is None:
        if declared is None:
            note = f" {evidence()}" if evidence else ""
            refuse("FRAME_UNDECLARED", stage, f"{field}{spec} ({asset['id']!r}): {label} does not state its {field_name}.{note}",
                   f"Set {field}.{key} ({choices}) in the spec{spec}.")
        return declared
    if declared is not None and declared != stated:
        refuse("FRAME_CONFLICT", stage, f"{field}{spec} ({asset['id']!r}) declares {key} {declared!r}, but {label} states {stated!r}.",
               f"{field}.{key} in the spec{spec} disagrees with the file, whose value is {stated!r}.")
    return stated


def _brep(path: Path, source: Path) -> list[dict[str, Any]] | None:
    """A converted GLB's B-rep face records; None when it does not declare TM_brep_faces.

    A GLB that declares them holds them for every triangle, or the build refuses
    BREP_FACES_INVALID: face identity is never dropped to let the geometry through.
    """
    if not declares_brep(glb.read(path).document):
        return None
    return extract_brep_records(path, source.name)


_DAE_UP = {"X_UP": "X", "Y_UP": "Y", "Z_UP": "Z"}


def _dae_frame(path: Path) -> tuple[float | None, str | None]:
    """Read COLLADA <asset><unit meter>/<up_axis>: None for an element the file leaves out, and a
    refusal for one it writes malformed."""
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as exc:
        refuse("CONVERSION_FAILED", "dae-adapter", f"Could not read DAE metadata: {exc}")
    asset = next((child for child in root if child.tag.rsplit("}", 1)[-1] == "asset"), None)
    meters = axis = None
    if asset is not None:
        for child in asset:
            tag = child.tag.rsplit("}", 1)[-1]
            if tag == "unit" and child.get("meter") is not None:
                text = child.get("meter")
                try:
                    meters = float(text)
                except ValueError:
                    meters = math.nan
                if not (math.isfinite(meters) and meters > 0):
                    refuse("CONVERSION_FAILED", "dae-adapter", f"{path.name} has a malformed <unit meter={text!r}>: not a positive number of metres.",
                           f"The value is the file's own <asset><unit meter> element in {path.name}.")
            elif tag == "up_axis":
                text = (child.text or "").strip()
                if text not in _DAE_UP:
                    refuse("CONVERSION_FAILED", "dae-adapter", f"{path.name} has a malformed <up_axis>{text}</up_axis>: not X_UP, Y_UP or Z_UP.",
                           f"The value is the file's own <asset><up_axis> element in {path.name}.")
                axis = _DAE_UP[text]
    return meters, axis


def _load_scene(path: Path, *, format_name: str) -> Any:
    trimesh, _ = _trimesh()
    if format_name == "dae":
        pins.require("collada", "pycollada", "dae-adapter")
    try:
        loaded = trimesh.load(path, force="scene", process=False)
    except Exception as exc:
        refuse("CONVERSION_FAILED", f"{format_name}-adapter", f"Could not load {format_name.upper()} geometry: {exc}")
    if isinstance(loaded, trimesh.Trimesh):
        loaded = trimesh.Scene(loaded)
    if not isinstance(loaded, trimesh.Scene) or not loaded.geometry:
        refuse("CONVERSION_FAILED", f"{format_name}-adapter", "Converter produced an empty scene.")
    loaded.metadata = {}
    for name, geometry in list(loaded.geometry.items()):
        if hasattr(geometry, "metadata"):
            geometry.metadata = {}
        if isinstance(geometry, trimesh.Trimesh):
            _unset_invented_roughness(geometry, format_name)
            if _needs_smooth_normals(geometry):
                loaded.geometry[name] = smooth_normals(geometry)
    return loaded


def _unset_invented_roughness(geometry: Any, format_name: str) -> None:
    """Drop the roughness trimesh invents when the source declared none.

    OBJ without ``Ns`` reports roughness 0.904 and DAE without ``<shininess>`` reports 1.0;
    clearing it lets the GLB material pass apply the shared default instead.
    """
    trimesh, _ = _trimesh()
    material = getattr(geometry.visual, "material", None)
    if isinstance(material, trimesh.visual.material.SimpleMaterial) and not hasattr(material, "_glossiness"):
        pbr = material.to_pbr()
        pbr.roughnessFactor = None
        geometry.visual.material = pbr
    elif format_name == "dae" and isinstance(material, trimesh.visual.material.PBRMaterial):
        if material.roughnessFactor is not None and float(material.roughnessFactor) == 1.0:
            material.roughnessFactor = None


CREASE_ANGLE_DEGREES = 35.0


def _face_geometry(np: Any, vertices: Any, faces: Any) -> tuple[Any, Any]:
    """Unit face normals (zero for degenerate faces) and the interior angle at each corner."""
    corners = vertices[faces]
    cross = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    length = np.linalg.norm(cross, axis=1)
    unit = np.divide(cross, length[:, None], out=np.zeros_like(cross), where=length[:, None] > 0)
    angles = np.zeros(faces.shape, dtype=float)
    for corner in range(3):
        a = corners[:, (corner + 1) % 3] - corners[:, corner]
        b = corners[:, (corner + 2) % 3] - corners[:, corner]
        angles[:, corner] = np.arctan2(np.linalg.norm(np.cross(a, b), axis=1), np.einsum("ij,ij->i", a, b))
    return unit, np.nan_to_num(angles)


def _needs_smooth_normals(geometry: Any) -> bool:
    """True when a mesh arrived with no vertex normals or with only per-face (flat) ones."""
    _, np = _trimesh()
    # The same test trimesh's glTF exporter uses to decide whether to write NORMAL.
    cached = geometry._cache.cache.get("vertex_normals")
    if cached is None or len(geometry.faces) == 0:
        return len(geometry.faces) > 0
    normals = np.asarray(cached, dtype=float)
    if normals.shape != np.asarray(geometry.vertices).shape:
        return True
    unit, _ = _face_geometry(np, np.asarray(geometry.vertices, dtype=float), np.asarray(geometry.faces))
    valid = np.linalg.norm(unit, axis=1) > 0.5
    lengths = np.linalg.norm(normals, axis=1, keepdims=True)
    normals = np.divide(normals, lengths, out=np.zeros_like(normals), where=lengths > 0)
    dots = np.einsum("fcj,fj->fc", normals[geometry.faces][valid], unit[valid])
    return bool(np.all(dots > 0.9999))


def smooth_normals(geometry: Any, crease_degrees: float = CREASE_ANGLE_DEGREES) -> Any:
    """Return ``geometry`` with crease-angle vertex normals and unchanged positions and visuals.

    Each face corner gets the angle-weighted mean normal of the faces meeting at its
    position whose normals lie within ``crease_degrees`` of its own face, so curved
    tessellation shades smooth and sharper edges stay sharp. Corners are then re-merged
    only where position, normal, UV and colour all agree. Face order, vertex positions,
    UVs, vertex colours and materials are kept; face colours become per-corner vertex
    colours so no colour bleeds across a shared vertex. Needs numpy only.
    Reference: https://github.com/mrdoob/three.js/blob/dev/examples/jsm/utils/BufferGeometryUtils.js (toCreasedNormals)
    """
    trimesh, np = _trimesh()
    vertices = np.asarray(geometry.vertices, dtype=np.float64)
    faces = np.asarray(geometry.faces, dtype=np.int64)
    face_count = len(faces)
    if face_count == 0:
        return geometry
    unit, angles = _face_geometry(np, vertices, faces)
    corner_vertex = faces.reshape(-1)
    positions = vertices[corner_vertex]
    scale = float(np.ptp(vertices, axis=0).max()) or 1.0
    _, position_id = np.unique(np.round(positions / scale, 9), axis=0, return_inverse=True)
    position_id = position_id.reshape(-1)
    corner_count = len(position_id)
    order = np.argsort(position_id, kind="stable")
    sorted_id = position_id[order]
    starts = np.flatnonzero(np.r_[True, sorted_id[1:] != sorted_id[:-1]])
    sizes = np.diff(np.r_[starts, corner_count])
    threshold = math.cos(math.radians(crease_degrees))
    weights = angles.reshape(-1)
    summed = np.zeros((corner_count, 3))
    fallback = np.zeros((corner_count, 3))
    for size in np.unique(sizes):
        group_starts = starts[sizes == size]
        step = max(1, 4_000_000 // int(size * size))
        for first in range(0, len(group_starts), step):
            members = order[group_starts[first:first + step, None] + np.arange(size)[None, :]]
            normal = unit[members // 3]
            weight = weights[members]
            mask = np.einsum("gik,gjk->gij", normal, normal) >= threshold
            summed[members] = np.einsum("gij,gj,gjk->gik", mask, weight, normal)
            fallback[members] = np.einsum("gj,gjk->gk", weight, normal)[:, None, :]
    for candidate in (fallback, np.repeat(unit, 3, axis=0)):
        empty = np.linalg.norm(summed, axis=1) <= 1e-12
        summed[empty] = candidate[empty]
    empty = np.linalg.norm(summed, axis=1) <= 1e-12
    summed[empty] = [0.0, 0.0, 1.0]
    normals = summed / np.linalg.norm(summed, axis=1, keepdims=True)

    visual = geometry.visual
    columns = [positions, np.round(normals, 6)]
    uv = colors = None
    if visual.kind == "texture" and getattr(visual, "uv", None) is not None and len(visual.uv) == len(vertices):
        uv = np.asarray(visual.uv, dtype=np.float64)[corner_vertex]
        columns.append(uv)
    elif visual.kind == "vertex":
        colors = np.asarray(visual.vertex_colors)[corner_vertex]
    elif visual.kind == "face":
        colors = np.repeat(np.asarray(visual.face_colors), 3, axis=0)
    if colors is not None:
        columns.append(colors.astype(np.float64))
    _, first_index, inverse = np.unique(np.hstack(columns), axis=0, return_index=True, return_inverse=True)
    rank = np.argsort(first_index, kind="stable")
    renumber = np.empty(len(first_index), dtype=np.int64)
    renumber[rank] = np.arange(len(first_index))
    keep = first_index[rank]
    new_faces = renumber[inverse.reshape(-1)].reshape(face_count, 3)
    if visual.kind == "texture":
        new_visual = trimesh.visual.TextureVisuals(uv=uv[keep] if uv is not None else None, material=visual.material)
    elif colors is not None:
        new_visual = trimesh.visual.ColorVisuals(vertex_colors=colors[keep])
    else:
        new_visual = None
    return trimesh.Trimesh(
        vertices=positions[keep],
        faces=new_faces,
        vertex_normals=normals[keep],
        visual=new_visual,
        process=False,
    )


def _scene_to_glb(scene: Any, stage: str) -> bytes:
    try:
        blob = scene.export(file_type="glb")
    except Exception as exc:
        refuse("CONVERSION_FAILED", stage, f"GLB export failed: {exc}")
    if not isinstance(blob, (bytes, bytearray)) or not glb.is_glb(bytes(blob)):
        refuse("CONVERSION_FAILED", stage, "GLB export did not produce a valid binary glTF container.")
    return bytes(blob)


def _mesh_glb(path: Path, format_name: str, matrix: Any | None) -> bytes:
    """A mesh file re-exported as GLB through trimesh, with `matrix` applied to its scene root."""
    stage = f"{format_name}-adapter"
    scene = _load_scene(path, format_name=format_name)
    if matrix is not None:
        try:
            scene.apply_transform(matrix)
        except Exception as exc:
            refuse("CONVERSION_FAILED", stage, f"Coordinate normalization failed: {exc}")
    return _scene_to_glb(scene, stage)


def _baked(asset: dict[str, Any], source: Path, ctx: Context, units: str, up_axis: str) -> Converted:
    matrix = normalization_matrix(units, up_axis)
    uri, _, material_notes = _write_blob(_mesh_glb(source, asset["format"], matrix), ctx.output_assets, ctx.stem(asset))
    return Converted("glb", {"uri": uri}, units, up_axis, "conversion", matrix,
                     metadata={"sourceFormat": asset["format"]}, diagnostics=material_notes)


def _convert_mesh(asset: dict[str, Any], source: Path, ctx: Context) -> Converted:
    """STL and OBJ in the frame the spec declares; glTF in its standard frame or a declared one."""
    return _baked(asset, source, ctx, asset["units"], asset["upAxis"])


def _convert_dae(asset: dict[str, Any], source: Path, ctx: Context) -> Converted:
    meters, file_axis = _dae_frame(source)
    label = f"DAE file {source.name}"
    evidence = lambda: raw_extents(source, "dae")  # noqa: E731
    units = stated_frame(asset, "units", _named_unit(asset, meters, label, "dae-adapter"), label, "dae-adapter", evidence)
    up_axis = stated_frame(asset, "upAxis", file_axis, label, "dae-adapter", evidence)
    return _baked(asset, source, ctx, units, up_axis)


def _convert_glb(asset: dict[str, Any], source: Path, ctx: Context) -> Converted:
    """glTF is metres and Y up; a declared other frame goes on a root node, keeping every byte else."""
    units, up_axis = asset["units"], asset["upAxis"]
    data = source.read_bytes()
    glb.parse(data, stage="glb-inspect", name=source.name)
    if (units, up_axis) == ("m", "Y"):
        applied, matrix = "source", None
    else:
        applied, matrix = "glb-root", normalization_matrix(units, up_axis)
        data = apply_root_transform(data, matrix)
    # Not a raw copy: _write_blob strips exporter extras and machine paths and normalizes
    # materials in the JSON chunk; the binary chunk is kept byte for byte.
    uri, path, material_notes = _write_blob(data, ctx.output_assets, ctx.stem(asset))
    return Converted("glb", {"uri": uri}, units, up_axis, applied, matrix, metadata={"sourceFormat": "glb"},
                     brep=_brep(path, source), diagnostics=material_notes)


def _urdf_mesh(path: Path, format_name: str, ctx: Context, stem: str) -> tuple[str, list[Note]]:
    """A mesh a URDF names, in link coordinates (the robot root carries the frame).

    A DAE mesh is scaled by its own `<unit meter>` (1 when absent, as COLLADA defines) and its
    `<up_axis>` is not applied, as ROS's RViz loads URDF meshes: the geometry is already in link
    coordinates.
    """
    matrix = None
    if format_name == "dae":
        meters, _ = _dae_frame(path)
        if meters is not None and meters != 1.0:
            matrix = [[meters, 0.0, 0.0, 0.0], [0.0, meters, 0.0, 0.0], [0.0, 0.0, meters, 0.0], [0.0, 0.0, 0.0, 1.0]]
    uri, _, material_notes = _write_blob(_mesh_glb(path, format_name, matrix), ctx.output_assets, stem)
    return uri, material_notes


def _resolve_reference(reference: str, urdf_path: Path, package_roots: dict[str, str], base_dir: Path) -> Path:
    if reference.startswith("package://"):
        remainder = reference[len("package://"):]
        package, separator, relative = remainder.partition("/")
        if not separator or package not in package_roots:
            refuse(
                "URDF_PACKAGE_UNRESOLVED",
                "urdf-adapter",
                f"Cannot resolve {reference!r}; package {package!r} has no packageRoots entry.",
                f"Add assets[...].packageRoots.{package} to the authoring spec.",
            )
        root = Path(package_roots[package]).expanduser()
        if not root.is_absolute():
            root = (base_dir / root).resolve()
        candidate = root / relative
    elif reference.lower().startswith("file:"):
        # ROS tools write file:///abs/path, percent-encoded; it resolves only on the machine that wrote it.
        parsed = urllib.parse.urlsplit(reference)
        if parsed.netloc not in {"", "localhost"}:
            refuse(
                "URDF_PACKAGE_UNRESOLVED",
                "urdf-adapter",
                f"Cannot resolve {reference!r}; a file:// URI naming another host is not readable here.",
                "Copy the resource to this machine and reference it relatively or through package://.",
            )
        candidate = Path(urllib.request.url2pathname(parsed.path))
        if not candidate.is_file():
            refuse(
                "URDF_PACKAGE_UNRESOLVED",
                "urdf-adapter",
                f"The file:// resource {reference!r} does not exist on this machine.",
                "Copy the resource here and reference it relatively or through package:// with packageRoots.",
            )
    elif re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", reference):
        refuse(
            "URDF_PACKAGE_UNRESOLVED",
            "urdf-adapter",
            f"Cannot resolve {reference!r}; only package://, file:// and relative or absolute paths are supported.",
            "Download the resource and reference it relatively or through package://.",
        )
    else:
        candidate = Path(reference).expanduser()
        if not candidate.is_absolute():
            candidate = urdf_path.parent / candidate
    candidate = candidate.resolve()
    if not candidate.is_file():
        refuse("URDF_PACKAGE_UNRESOLVED", "urdf-adapter", f"Resolved URDF resource does not exist: {reference!r}.")
    return candidate


def _origin_tuple(node: ET.Element | None, name: str, default: list[float]) -> list[float]:
    if node is None or node.get(name) is None:
        return list(default)
    try:
        values = [float(value) for value in node.get(name, "").split()]
    except ValueError:
        refuse("URDF_INVALID", "urdf-adapter", f"Invalid {name} tuple in URDF.")
    if len(values) != len(default) or not all(math.isfinite(value) for value in values):
        refuse("URDF_INVALID", "urdf-adapter", f"Invalid {name} tuple in URDF.")
    return values


def _urdf_metadata(root: ET.Element) -> dict[str, Any]:
    links = []
    for link in root.findall("link"):
        name = link.get("name")
        if not name:
            refuse("URDF_INVALID", "urdf-adapter", "Every URDF link requires a name.")
        links.append(name)
    joints = []
    for joint in root.findall("joint"):
        name = joint.get("name")
        kind = joint.get("type")
        parent = joint.find("parent")
        child = joint.find("child")
        if not name or not kind or parent is None or child is None or not parent.get("link") or not child.get("link"):
            refuse("URDF_INVALID", "urdf-adapter", "Every URDF joint requires name, type, parent, and child.")
        limit_node = joint.find("limit")
        mimic_node = joint.find("mimic")
        item: dict[str, Any] = {
            "name": name,
            "type": kind,
            "parent": parent.get("link"),
            "child": child.get("link"),
            "axis": _origin_tuple(joint.find("axis"), "xyz", [1, 0, 0]),
        }
        if limit_node is None and kind in ("revolute", "prismatic"):
            refuse("URDF_INVALID", "urdf-adapter",
                   f"Joint {name!r} is {kind} but has no <limit>; the URDF specification requires one, and its "
                   "lower and upper bounds set the joint's range.",
                   f"Add <limit lower=... upper=... effort=... velocity=.../> to joint {name!r}.")
        if limit_node is not None:
            # lower and upper default to 0 by the URDF specification; effort and velocity are
            # recorded only when the file states them.
            item["limit"] = {}
            for key in ("lower", "upper", "effort", "velocity"):
                text = limit_node.get(key)
                if text is None and key in ("effort", "velocity"):
                    continue
                try:
                    value = float("0" if text is None else text)
                except ValueError:
                    value = math.nan
                if not math.isfinite(value):
                    refuse("URDF_INVALID", "urdf-adapter", f"Joint {name!r} has <limit {key}={text!r}>, which is not a finite number.",
                           f"Give joint {name!r} a numeric {key}.")
                item["limit"][key] = value
            if item["limit"]["lower"] > item["limit"]["upper"]:
                refuse("URDF_INVALID", "urdf-adapter",
                       f"Joint {name!r} has <limit lower={item['limit']['lower']:g} upper={item['limit']['upper']:g}>: lower is above upper, so the joint has no range.",
                       f"Give joint {name!r} a lower bound at or below its upper bound.")
        if mimic_node is not None:
            item["mimic"] = {
                "joint": mimic_node.get("joint"),
                "multiplier": float(mimic_node.get("multiplier", "1")),
                "offset": float(mimic_node.get("offset", "0")),
            }
        joints.append(item)
    if not links:
        refuse("URDF_INVALID", "urdf-adapter", "URDF contains no links.")
    link_set = set(links)
    for joint in joints:
        if joint["parent"] not in link_set or joint["child"] not in link_set:
            refuse("URDF_INVALID", "urdf-adapter", f"Joint {joint['name']!r} refers to an unknown link.")
    return {"robotName": root.get("name", "robot"), "links": links, "joints": joints}


def _convert_urdf(asset: dict[str, Any], source: Path, ctx: Context) -> Converted:
    try:
        text = source.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        refuse("URDF_INVALID", "urdf-adapter", "URDF must be UTF-8 XML.")
    # Check for unexpanded xacro on the CODE only, not inside XML comments: an
    # xacro-expanded URDF keeps an autogenerated "<!-- ... xacro ... -->" header and may
    # retain commented-out "<!--<xacro:...>-->" macro lines and ${...} references, none of
    # which are live syntax. Substring-matching the raw text false-positives on those.
    code = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
    if "xacro:" in code or "${" in code or "$(find" in code or "$(arg" in code:
        refuse("XACRO_UNEXPANDED", "urdf-adapter", "URDF contains unexpanded xacro syntax.", "Expand the file with xacro before rendering.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        refuse("URDF_INVALID", "urdf-adapter", f"XML parse failed: {exc}")
    if root.tag.split("}")[-1].lower() != "robot":
        refuse("URDF_INVALID", "urdf-adapter", "The XML root must be <robot>.")
    if any(node.tag.split("}")[-1].lower() in {"macro", "include", "property"} for node in root.iter()):
        refuse("XACRO_UNEXPANDED", "urdf-adapter", "URDF contains unexpanded xacro elements.")
    metadata = _urdf_metadata(root)
    package_roots = asset.get("packageRoots", {})
    converted: dict[Path, str] = {}
    diagnostics: list[Note] = []
    for mesh in root.iter("mesh"):
        reference = mesh.get("filename")
        if not reference:
            refuse("URDF_INVALID", "urdf-adapter", "A URDF <mesh> is missing filename.")
        resolved = _resolve_reference(reference, source, package_roots, ctx.base_dir)
        if resolved not in converted:
            fmt = resolved.suffix.lower().lstrip(".")
            if fmt not in {"glb", "gltf", "stl", "obj", "dae"}:
                refuse("FORMAT_UNSUPPORTED", "urdf-adapter", f"URDF mesh format {fmt!r} is not supported.")
            uri, notes = _urdf_mesh(resolved, fmt, ctx, ctx.stem(asset, "-mesh"))
            converted[resolved] = uri
            diagnostics.extend(notes)
        mesh.set("filename", converted[resolved])
    for texture in root.iter("texture"):
        reference = texture.get("filename")
        if not reference:
            continue
        resolved = _resolve_reference(reference, source, package_roots, ctx.base_dir)
        suffix = resolved.suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            refuse("FORMAT_UNSUPPORTED", "urdf-adapter", f"URDF texture format {suffix!r} is not supported.")
        name = f"{_safe_prefix(ctx.prefix)}-{asset['id']}-texture-{_digest(resolved)}{suffix}"
        destination = ctx.output_assets / name
        if not destination.exists():
            shutil.copy2(resolved, destination)
        texture.set("filename", f"assets/{name}")
    xml = ET.tostring(root, encoding="unicode", short_empty_elements=True)
    # URDF is metres and Z-up by specification (scene_spec.STANDARD_FRAME). A declaration on the
    # asset says the whole robot was authored otherwise (some CAD exporters write millimetres or
    # Y-up). One viewer-root matrix scales and turns link origins and meshes together; joint angles
    # are unaffected, and prismatic values stay in the file's own units.
    units, up_axis = asset["units"], asset["upAxis"]
    return Converted("urdf", {"urdf": xml, "metadata": metadata}, units, up_axis, "viewer-root",
                     normalization_matrix(units, up_axis), diagnostics=diagnostics)


def _convert_step(asset: dict[str, Any], source: Path, ctx: Context) -> Converted:
    stated_frame(asset, "units", step_units.length_unit(source), f"STEP file {source.name}", "step-adapter")
    blob = step_glb.convert(source)
    # What the viewer states about the asset travels in its metadata (the privacy scrub drops
    # every GLB extras): the tessellation's bounds, so a value read off its triangles says how far
    # it may be from the surface, and each closed solid part's exact volume by GLB node index.
    written = glb.parse(blob, stage="step-adapter").document
    measured = {"tessellation": ((written.get("asset") or {}).get("extras") or {}).get("tessellation"),
                "volumes": {str(index): node["extras"]["volumeM3"] for index, node in enumerate(written.get("nodes", []))
                            if "volumeM3" in (node.get("extras") or {})}}
    # step_glb writes metres in the STEP's own axes. Rotate the declared source up-axis through
    # one GLB root node so mesh bytes and TM_brep_faces stay intact.
    root_matrix = normalization_matrix("m", asset["upAxis"])
    normalized = apply_root_transform(blob, root_matrix)
    uri, destination, material_notes = _write_blob(normalized, ctx.output_assets, ctx.stem(asset))
    records = extract_brep_records(destination, source.name)
    diagnostics: list[Note] = []
    return Converted("glb", {"uri": uri}, "m", asset["upAxis"], "glb-root", root_matrix,
                     metadata={"sourceFormat": "step", **measured}, brep=records, diagnostics=diagnostics + material_notes)


# UsdPreviewSurface -> glTF. Reference: https://openusd.org/release/spec_usdpreviewsurface.html
_USD = "usd-adapter"
_USD_IGNORED_INPUTS = ("occlusion", "clearcoat", "clearcoatRoughness", "displacement", "ior", "specularColor")
_CHANNELS = {"r": 0, "g": 1, "b": 2, "a": 3}


def _usd_value(shader: Any, name: str) -> tuple[str, Any]:
    """Resolve a shader input through any connections: ("unset" | "value" | "texture", payload)."""
    from pxr import UsdShade  # type: ignore

    shader_input = shader.GetInput(name)
    if not shader_input:
        return "unset", None
    attributes = UsdShade.Utils.GetValueProducingAttributes(shader_input)
    if not attributes:
        return "unset", None
    if len(attributes) != 1:
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"Shader input {name} of {shader.GetPath()} has {len(attributes)} sources.")
    attribute = attributes[0]
    if UsdShade.Utils.GetType(attribute.GetName()) == UsdShade.AttributeType.Output:
        output = UsdShade.Utils.GetBaseNameAndType(attribute.GetName())[0]
        return "texture", (UsdShade.Shader(attribute.GetPrim()), str(output))
    value = attribute.Get()
    return ("unset", None) if value is None else ("value", value)


def _usd_image(asset_path: Any, images: dict[str, Any]) -> Any:
    """Read an image through USD's resolver, including a member of a USDZ archive."""
    _dependency("PIL", _USD, "pillow", "python3 -m pip install pillow")
    from PIL import Image
    from pxr import Ar  # type: ignore

    resolved = str(getattr(asset_path, "resolvedPath", "") or "")
    if not resolved:
        refuse("SOURCE_MISSING", _USD, f"USD texture does not resolve: {Path(str(asset_path.path)).name}")
    if resolved not in images:
        asset = Ar.GetResolver().OpenAsset(Ar.ResolvedPath(resolved))
        if asset is None:
            refuse("CONVERSION_FAILED", _USD, f"USD resolver could not open texture {Path(resolved).name}.")
        try:
            image = Image.open(io.BytesIO(bytes(asset.GetBuffer())))
            image.load()
        except Exception as exc:
            refuse("CONVERSION_FAILED", _USD, f"USD texture decode failed: {exc}")
        images[resolved] = image.convert("RGBA")
    return images[resolved]


def _usd_texture(texture: Any, output: str, name: str, outputs: set[str], images: dict[str, Any]) -> dict[str, Any]:
    """Validate one UsdUVTexture feeding ``name`` and return its image, channel and UV primvar."""
    label = f"UsdPreviewSurface {name} ({texture.GetPath()})"
    if str(texture.GetIdAttr().Get()) != "UsdUVTexture":
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} is not sourced by UsdUVTexture.")
    if output not in outputs:
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} reads unsupported texture output {output!r}.")
    kind, file_value = _usd_value(texture, "file")
    if kind != "value" or not str(getattr(file_value, "path", "")):
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} has no texture file.")
    transfer = {}
    for key, default in (("scale", (1, 1, 1, 1)), ("bias", (0, 0, 0, 0))):
        kind, value = _usd_value(texture, key)
        if kind == "texture":
            refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} drives its texture {key} from another shader.")
        transfer[key] = tuple(float(v) for v in (value if kind == "value" else default))
    scale, bias = transfer["scale"], transfer["bias"]
    identity = scale == (1, 1, 1, 1) and bias == (0, 0, 0, 0)
    # glTF normal maps carry the [0,1] -> [-1,1] decode implicitly; USD may spell it out.
    normal_decode = name == "normal" and scale[:3] == (2, 2, 2) and bias[:3] == (-1, -1, -1)
    if not identity and not normal_decode:
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} uses texture scale/bias that glTF cannot express.")
    wraps = all(str(_usd_value(texture, axis)[1] or "useMetadata") in {"useMetadata", "repeat"} for axis in ("wrapS", "wrapT"))
    kind, reader = _usd_value(texture, "st")
    if kind != "texture":
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} has no primvar reader on its st input.")
    reader_shader, _ = reader
    if not str(reader_shader.GetIdAttr().Get()).startswith("UsdPrimvarReader_float2"):
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} reads texture coordinates from {reader_shader.GetIdAttr().Get()}.")
    kind, varname = _usd_value(reader_shader, "varname")
    if kind != "value" or not str(varname):
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"{label} primvar reader has no varname.")
    return {
        "image": _usd_image(file_value, images),
        "resolved": str(file_value.resolvedPath),
        "channel": output,
        "primvar": str(varname),
        "repeat": wraps,
    }


def _usd_material(bound: Any, images: dict[str, Any], diagnostics: list[dict[str, str]]) -> dict[str, Any] | None:
    """Translate a bound UsdPreviewSurface into a trimesh PBR material and its UV requirements."""
    trimesh, _ = _trimesh()
    shader = bound.ComputeSurfaceSource()[0]
    if not shader:
        # An authored material with nothing plugged in: the mesh's displayColor is USD's look for it.
        return {"empty": str(bound.GetPath())}
    if str(shader.GetIdAttr().Get()) != "UsdPreviewSurface":
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"Material {bound.GetPath()} is {shader.GetIdAttr().Get()}, not UsdPreviewSurface.", "Bake it to UsdPreviewSurface or export GLB upstream.")
    kind, specular = _usd_value(shader, "useSpecularWorkflow")
    if kind == "texture" or (kind == "value" and int(specular) != 0):
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"Material {bound.GetPath()} uses the specular workflow, which glTF metallic-roughness cannot express.")
    ignored = [name for name in _USD_IGNORED_INPUTS if _usd_value(shader, name)[0] != "unset"]
    if ignored:
        diagnostics.append({
            "code": "USD_INPUT_IGNORED",
            "message": f"USD material {bound.GetPrim().GetName()}: {', '.join(ignored)} not converted.",
        })
    textures: dict[str, dict[str, Any]] = {}

    def resolve(name: str, outputs: set[str], default: Any) -> Any:
        kind, value = _usd_value(shader, name)
        if kind == "texture":
            textures[name] = _usd_texture(*value, name, outputs, images)
            return None
        return value if kind == "value" else default

    diffuse = resolve("diffuseColor", {"rgb"}, (0.18, 0.18, 0.18))
    emissive = resolve("emissiveColor", {"rgb"}, (0.0, 0.0, 0.0))
    resolve("normal", {"rgb"}, None)
    roughness = resolve("roughness", set(_CHANNELS), 0.5)
    metallic = resolve("metallic", set(_CHANNELS), 0.0)
    opacity = resolve("opacity", set(_CHANNELS), 1.0)
    kind, threshold = _usd_value(shader, "opacityThreshold")
    if kind == "texture":
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"Material {bound.GetPath()} textures opacityThreshold.")
    threshold = float(threshold or 0.0)
    primvars = {texture["primvar"] for texture in textures.values()}
    if len(primvars) > 1:
        refuse("USD_FEATURE_UNSUPPORTED", _USD, f"Material {bound.GetPath()} reads several UV sets ({', '.join(sorted(primvars))}); glTF output carries one.")

    from_texture = "diffuseColor" in textures
    base_image = textures["diffuseColor"]["image"] if from_texture else None
    base_rgb = (1.0, 1.0, 1.0) if from_texture else tuple(float(v) for v in diffuse)
    if "opacity" in textures:
        cutout = textures["opacity"]
        if from_texture and cutout["resolved"] == textures["diffuseColor"]["resolved"] and cutout["channel"] == "a":
            pass
        elif not from_texture:
            from PIL import Image

            alpha = cutout["image"].getchannel(_CHANNELS[cutout["channel"]])
            base_image = Image.new("RGB", alpha.size, tuple(int(round(255 * min(1.0, max(0.0, v)))) for v in base_rgb))
            base_image.putalpha(alpha)
            base_rgb = (1.0, 1.0, 1.0)
        else:
            refuse("USD_FEATURE_UNSUPPORTED", _USD, f"Material {bound.GetPath()} reads opacity from a texture other than the diffuse alpha.")
        opacity_factor, translucent = 1.0, True
    else:
        opacity_factor = float(opacity)
        translucent = opacity_factor < 1.0
        if base_image is not None:
            base_image = base_image.convert("RGB")
    alpha_mode = alpha_cutoff = None
    if translucent:
        alpha_mode = "MASK" if threshold > 0 else "BLEND"
        alpha_cutoff = threshold if threshold > 0 else None

    metallic_textured = "metallic" in textures
    packed = None
    roughness_factor = 1.0 if "roughness" in textures else float(roughness)
    metallic_factor = 1.0 if metallic_textured else float(metallic)
    if "roughness" in textures or metallic_textured:
        from PIL import Image

        size = (textures.get("roughness") or textures["metallic"])["image"].size

        def channel(name: str, constant: float) -> Any:
            if name in textures:
                return textures[name]["image"].getchannel(_CHANNELS[textures[name]["channel"]]).resize(size)
            return Image.new("L", size, int(round(255 * min(1.0, max(0.0, constant)))))

        packed = Image.merge("RGB", (Image.new("L", size, 255), channel("roughness", roughness_factor), channel("metallic", metallic_factor)))
        roughness_factor = 1.0
        metallic_factor = 1.0 if metallic_textured or float(metallic) > 0 else 0.0
    emissive_texture = textures["emissiveColor"]["image"].convert("RGB") if "emissiveColor" in textures else None
    material = trimesh.visual.material.PBRMaterial(
        name=str(bound.GetPrim().GetName()),
        baseColorFactor=[int(round(255 * min(1.0, max(0.0, v)))) for v in base_rgb] + [int(round(255 * min(1.0, max(0.0, opacity_factor))))],
        baseColorTexture=base_image,
        emissiveFactor=[1.0, 1.0, 1.0] if emissive_texture is not None else [float(v) for v in emissive],
        emissiveTexture=emissive_texture,
        metallicFactor=metallic_factor,
        roughnessFactor=roughness_factor,
        metallicRoughnessTexture=packed,
        normalTexture=textures["normal"]["image"].convert("RGB") if "normal" in textures else None,
        alphaMode=alpha_mode,
        alphaCutoff=alpha_cutoff,
    )
    return {
        "material": material,
        "primvar": next(iter(primvars)) if primvars else None,
        "repeat": all(texture["repeat"] for texture in textures.values()),
    }


def _usd_corner_values(primvar: Any, name: str, corners: dict[str, Any]) -> Any | None:
    """Expand an authored primvar to one value per triangle corner, or None if unauthored."""
    if not primvar or not primvar.HasAuthoredValue():
        return None
    return _usd_expand(primvar.ComputeFlattened(), str(primvar.GetInterpolation()), name, corners)


def _usd_expand(values: Any, interpolation: str, name: str, corners: dict[str, Any]) -> Any | None:
    _, np = _trimesh()
    if values is None or len(values) == 0:
        return None
    values = np.asarray(values, dtype=float)
    index = {
        "faceVarying": corners["corner"],
        "vertex": corners["point"],
        "varying": corners["point"],
        "uniform": corners["face"],
        "constant": np.zeros_like(corners["corner"]),
    }.get(interpolation)
    if index is None or (len(index) and int(index.max()) >= len(values)):
        refuse("CONVERSION_FAILED", _USD, f"USD primvar {name} has {len(values)} values for {interpolation} interpolation.")
    return values.reshape(len(values), -1)[index]


def _usd_mesh(prim: Any, time: Any) -> dict[str, Any]:
    """Triangulate one USD mesh into world-space corner arrays (one vertex per corner)."""
    from pxr import UsdGeom  # type: ignore

    _, np = _trimesh()
    mesh = UsdGeom.Mesh(prim)
    points = mesh.GetPointsAttr().Get(time)
    counts = mesh.GetFaceVertexCountsAttr().Get(time)
    indices = mesh.GetFaceVertexIndicesAttr().Get(time)
    if points is None or counts is None or indices is None:
        refuse("CONVERSION_FAILED", _USD, f"USD mesh has incomplete topology: {prim.GetPath()}.")
    points = np.asarray(points, dtype=float).reshape(-1, 3)
    counts = np.asarray(counts, dtype=np.int64)
    indices = np.asarray(indices, dtype=np.int64)
    if int(counts.sum()) != len(indices) or (len(indices) and (indices.min() < 0 or indices.max() >= len(points))):
        refuse("CONVERSION_FAILED", _USD, f"USD mesh has inconsistent topology: {prim.GetPath()}.")
    starts = np.r_[0, np.cumsum(counts)[:-1]].astype(np.int64)
    usable = counts >= 3
    holes = np.asarray(mesh.GetHoleIndicesAttr().Get(time) or [], dtype=np.int64)
    if len(holes):
        usable[holes[(holes >= 0) & (holes < len(counts))]] = False
    triangle_counts = counts[usable] - 2
    face = np.repeat(np.flatnonzero(usable), triangle_counts)
    offset = np.arange(len(face)) - np.repeat(np.cumsum(triangle_counts) - triangle_counts, triangle_counts) + 1
    corner = np.stack([starts[face], starts[face] + offset, starts[face] + offset + 1], axis=1)
    world = np.asarray(UsdGeom.Xformable(prim).ComputeLocalToWorldTransform(time), dtype=float)
    linear = world[:3, :3]
    if (str(mesh.GetOrientationAttr().Get() or "rightHanded") == "leftHanded") != (np.linalg.det(linear) < 0):
        corner = corner[:, [0, 2, 1]]
    corner = corner.reshape(-1)
    point = indices[corner]
    corners = {"corner": corner, "point": point, "face": np.repeat(face, 3)}
    primvars = UsdGeom.PrimvarsAPI(prim)
    normal_primvar = primvars.GetPrimvar("normals")
    if normal_primvar and normal_primvar.HasAuthoredValue():
        normals = _usd_corner_values(normal_primvar, "normals", corners)
    else:
        normals = _usd_expand(mesh.GetNormalsAttr().Get(time), str(mesh.GetNormalsInterpolation()), "normals", corners)
    if normals is not None:
        normals = normals @ np.linalg.pinv(linear).T
        length = np.linalg.norm(normals, axis=1, keepdims=True)
        normals = np.divide(normals, length, out=np.zeros_like(normals), where=length > 0)
    return {
        "positions": points[point] @ linear + world[3, :3],
        "normals": normals,
        "triangleFace": face,
        "faceCount": len(counts),
        "corners": corners,
        "primvars": primvars,
        "doubleSided": bool(mesh.GetDoubleSidedAttr().Get(time)),
    }


def _usd_geometry(data: dict[str, Any], triangles: Any, material: dict[str, Any] | None, path: Any) -> Any:
    trimesh, np = _trimesh()
    corner_mask = np.repeat(triangles, 3)
    corners = {key: value[corner_mask] for key, value in data["corners"].items()}
    positions = data["positions"][corner_mask]
    faces = np.arange(len(positions)).reshape(-1, 3)
    visual = None
    if material is not None and "empty" in material:
        display = data["primvars"].GetPrimvar("displayColor")
        if not display or not display.HasAuthoredValue():
            refuse("USD_MATERIAL_UNDEFINED", _USD,
                   f"USD mesh {path} is bound to material {material['empty']}, which has no surface shader, and the mesh "
                   "authors no primvars:displayColor, so nothing in the stage says how it looks.",
                   f"Give {material['empty']} a UsdPreviewSurface surface shader, author primvars:displayColor on {path}, "
                   "or unbind the material so the style colours the mesh.")
        material = None
    if material is not None:
        pbr = material["material"]
        if data["doubleSided"]:
            pbr = pbr.copy()
            pbr.doubleSided = True
        uv = None
        if material["primvar"]:
            uv = _usd_corner_values(data["primvars"].GetPrimvar(material["primvar"]), material["primvar"], corners)
            if uv is None:
                refuse("USD_FEATURE_UNSUPPORTED", _USD, f"USD mesh {path} has no {material['primvar']} primvar for its textures.")
            uv = uv[:, :2]
            if not material["repeat"] and (uv.min() < 0 or uv.max() > 1):
                refuse("USD_FEATURE_UNSUPPORTED", _USD, f"USD mesh {path} needs a non-repeat texture wrap outside 0..1.")
        visual = trimesh.visual.TextureVisuals(uv=uv, material=pbr)
    else:
        color = _usd_corner_values(data["primvars"].GetPrimvar("displayColor"), "displayColor", corners)
        opacity = _usd_corner_values(data["primvars"].GetPrimvar("displayOpacity"), "displayOpacity", corners)
        if color is not None or opacity is not None:
            rgb = color[:, :3] if color is not None else np.full((len(positions), 3), 0.18)
            alpha = opacity[:, :1] if opacity is not None else np.ones((len(positions), 1))
            rgba = np.clip(np.round(np.hstack([rgb, alpha]) * 255), 0, 255).astype(np.uint8)
            visual = trimesh.visual.ColorVisuals(vertex_colors=rgba)
    normals = data["normals"][corner_mask] if data["normals"] is not None else None
    geometry = trimesh.Trimesh(vertices=positions, faces=faces, vertex_normals=normals, visual=visual, process=False)
    return smooth_normals(geometry) if normals is None else geometry


def _usd_node_names(document: dict[str, Any]) -> None:
    """Name each GLB node by its prim's (or GeomSubset's) own name, not its stage path."""
    for node in document.get("nodes", []):
        if isinstance(node.get("name"), str) and node["name"].startswith("/"):
            node["name"] = node["name"].rsplit("/", 1)[-1] or "unnamed"


def _convert_usd(asset: dict[str, Any], source: Path, ctx: Context) -> Converted:
    pins.require("pxr", "usd-core", _USD)
    try:
        from pxr import Usd, UsdGeom, UsdShade  # type: ignore
    except ImportError:
        refuse("DEPENDENCY_MISSING", _USD, "usd-core Python modules are unavailable.", f"Install it with: {pins.install('usd-core')}")
    trimesh, np = _trimesh()
    try:
        stage = Usd.Stage.Open(str(source))
    except Exception as exc:
        refuse("CONVERSION_FAILED", _USD, f"OpenUSD could not open the stage: {exc}")
    if stage is None:
        refuse("CONVERSION_FAILED", _USD, "OpenUSD could not open the stage.")
    scene = trimesh.Scene()
    diagnostics: list[Note] = []
    materials: dict[str, dict[str, Any] | None] = {}
    images: dict[str, Any] = {}
    skipped = 0
    time = Usd.TimeCode.Default()
    unsupported_types = {"PointInstancer", "NurbsCurves", "BasisCurves", "Points", "SkelRoot"}

    def material_for(bound: Any) -> dict[str, Any] | None:
        if not bound:
            return None
        key = str(bound.GetPath())
        if key not in materials:
            materials[key] = _usd_material(bound, images, diagnostics)
        return materials[key]

    for prim in stage.Traverse(Usd.TraverseInstanceProxies(Usd.PrimDefaultPredicate)):
        if prim.GetTypeName() in unsupported_types:
            refuse("USD_FEATURE_UNSUPPORTED", _USD, f"USD prim {prim.GetPath()} uses unsupported type {prim.GetTypeName()}.")
        if not prim.IsA(UsdGeom.Mesh):
            continue
        imageable = UsdGeom.Imageable(prim)
        if imageable.ComputeVisibility(time) == UsdGeom.Tokens.invisible or imageable.ComputePurpose() == UsdGeom.Tokens.guide:
            skipped += 1
            continue
        mesh = UsdGeom.Mesh(prim)
        if mesh.GetPointsAttr().GetNumTimeSamples() > 0:
            refuse("USD_FEATURE_UNSUPPORTED", _USD, f"Animated USD mesh points are not supported: {prim.GetPath()}.")
        data = _usd_mesh(prim, time)
        if not len(data["triangleFace"]):
            refuse("CONVERSION_FAILED", _USD, f"USD mesh triangulated to zero faces: {prim.GetPath()}.")
        binding = UsdShade.MaterialBindingAPI(prim)
        assigned = np.zeros(data["faceCount"], dtype=bool)
        groups = []
        for subset in binding.GetMaterialBindSubsets():
            if str(subset.GetElementTypeAttr().Get()) != "face":
                refuse("USD_FEATURE_UNSUPPORTED", _USD, f"GeomSubset {subset.GetPath()} binds a material to non-face elements.")
            selected = np.zeros(data["faceCount"], dtype=bool)
            subset_indices = np.asarray(subset.GetIndicesAttr().Get(time) or [], dtype=np.int64)
            selected[subset_indices[(subset_indices >= 0) & (subset_indices < data["faceCount"])]] = True
            selected &= ~assigned
            assigned |= selected
            bound = UsdShade.MaterialBindingAPI(subset.GetPrim()).ComputeBoundMaterial()[0]
            groups.append((f"{prim.GetPath()}/{subset.GetPrim().GetName()}", selected, bound))
        groups.append((str(prim.GetPath()), ~assigned, binding.ComputeBoundMaterial()[0]))
        for node_name, selected, bound in groups:
            triangles = selected[data["triangleFace"]]
            if not triangles.any():
                continue
            geometry = _usd_geometry(data, triangles, material_for(bound), prim.GetPath())
            scene.add_geometry(geometry, node_name=node_name, geom_name=node_name.rsplit("/", 1)[-1])
    if not scene.geometry:
        refuse("CONVERSION_FAILED", _USD, "USD stage contains no supported Mesh prims.")
    if skipped:
        diagnostics.append({
            "code": "USD_PRIMS_SKIPPED",
            "message": f"{skipped} invisible or guide-purpose USD mesh prim(s) were not rendered.",
        })
    # The stage's authored metersPerUnit and upAxis are its own frame statement; what it leaves
    # unauthored the spec declares (OpenUSD's fallbacks are not the author's statement).
    meters = float(UsdGeom.GetStageMetersPerUnit(stage)) if stage.HasAuthoredMetadata("metersPerUnit") else None
    axis = str(UsdGeom.GetStageUpAxis(stage)).upper() if stage.HasAuthoredMetadata("upAxis") else None
    label = f"USD stage {source.name}"
    evidence = lambda: extents_note(scene.extents)  # noqa: E731
    units = stated_frame(asset, "units", _named_unit(asset, meters, label, _USD), label, _USD, evidence)
    up_axis = stated_frame(asset, "upAxis", axis, label, _USD, evidence)
    matrix = normalization_matrix(units, up_axis)
    scene.apply_transform(matrix)
    blob = glb.rewrite(_scene_to_glb(scene, _USD), _usd_node_names, stage=_USD)
    uri, _, material_notes = _write_blob(blob, ctx.output_assets, ctx.stem(asset))
    return Converted("glb", {"uri": uri}, units, up_axis, "conversion", matrix, metadata={"sourceFormat": "usd"},
                     diagnostics=diagnostics + material_notes)


def _convert_primitive(asset: dict[str, Any], source: Path | None, ctx: Context) -> Converted:
    return Converted("primitive", {"primitive": copy.deepcopy(asset["primitive"])}, "m", "Y", "source")


PRIMITIVE = Adapter("primitive-builder", frozenset(), "source", _convert_primitive)
ADAPTERS = (
    Adapter("mesh-adapter", frozenset({"stl", "obj", "gltf"}), "conversion", _convert_mesh),
    Adapter("dae-adapter", frozenset({"dae"}), "conversion", _convert_dae),
    Adapter("glb-adapter", frozenset({"glb"}), "glb-root", _convert_glb),
    Adapter("urdf-adapter", frozenset({"urdf"}), "viewer-root", _convert_urdf),
    Adapter("step-adapter", frozenset({"step", "stp"}), "glb-root", _convert_step),
    Adapter(_USD, frozenset({"usd", "usda", "usdc", "usdz"}), "conversion", _convert_usd),
)
FORMATS = frozenset().union(*(adapter.formats for adapter in ADAPTERS))


def _emit(asset: dict[str, Any], adapter: Adapter, converted: Converted) -> tuple[dict[str, Any], list[Note]]:
    """The emit tail every adapter shares: one asset record and its diagnostics."""
    if converted.applied_at not in {adapter.frame_policy, "source"}:
        raise AssertionError(f"{adapter.stage} applied its frame at {converted.applied_at}, not {adapter.frame_policy}")
    record = {
        "id": asset["id"], "kind": converted.kind, "format": converted.kind, **converted.payload,
        "pose": asset["pose"], "layer": asset["layer"], "visible": asset["visible"],
        "normalization": normalization(converted.units, converted.up_axis, converted.applied_at, converted.matrix),
    }
    if converted.metadata is not None:
        record["metadata"] = converted.metadata
    for key in ("color", "opacity"):
        if key in asset:
            record[key] = asset[key]
    if converted.brep is not None:
        record["brep"] = {"extension": "TM_brep_faces", "records": converted.brep}
    return record, converted.diagnostics


def convert_asset(asset: dict[str, Any], base_dir: Path, output_assets: Path, prefix: str = "scene",
                  location: tuple[str, str] | None = None) -> tuple[dict[str, Any], list[Note]]:
    """A validated source asset as its emitted record, with the conversion's diagnostics.

    `location` is where the asset sits in its spec, `("assets[2]", "scene.json")`, for a refusal
    to point its fix at; it is build-time only and never emitted.
    """
    ctx = Context(base_dir, output_assets, prefix)
    if location:
        asset = {**asset, "location": location}
    if "primitive" in asset:
        return _emit(asset, PRIMITIVE, PRIMITIVE.convert(asset, None, ctx))
    source = Path(asset["path"]).expanduser()
    if not source.is_absolute():
        source = base_dir / source
    source = source.resolve()
    if not source.is_file():
        refuse("SOURCE_MISSING", "asset-load", f"Source asset does not exist: {asset['path']}")
    adapter = next((adapter for adapter in ADAPTERS if asset["format"] in adapter.formats), None)
    if adapter is None:
        refuse("FORMAT_UNSUPPORTED", "asset-load", f"No converter is provided for {asset['format']!r}.")
    return _emit(asset, adapter, adapter.convert(asset, source, ctx))
