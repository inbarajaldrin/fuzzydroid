#!/usr/bin/env python3
"""STEP to GLB through OCP, each triangle carrying the B-rep face it was cut from.

The STEP's assembly becomes the GLB's node tree: an occurrence is a node named by its instance
(else its product), with its placement in the parent as a matrix. A part becomes one mesh named
by its product, shared by every occurrence with the same style, and one TRIANGLES primitive per
surface colour. Coordinates stay in the file's axes, in metres.

Face identity is exact by construction: each face is meshed, its triangles are written in one
run, and the run is tagged with the face's index in the part. A part's faces are numbered in
`TopExp_Explorer(part, TopAbs_FACE)` order across all its solids, the order the measurement
layer numbers them in (`measured_explainer.geometry.OCPBackend.parts`), so face N is the same
face in the viewer and in a measurement, whichever colour's primitive draws it. A primitive's
`TM_brep_faces.faces` is indexed by that part-wide number: it holds the analytic record of each
face the primitive draws and null at every other place.

Reference: https://github.com/trimesh/cascadio/tree/main/extensions/TM_brep_faces (the record format)
Reference: https://github.com/trimesh/cascadio/blob/0e8668de01bb3659c753d49efbe2395e4299e6b7/src/primitives.hpp (ported in _analytic;
MIT, licenses/cascadio-MIT.txt)
Reference: https://dev.opencascade.org/doc/refman/html/class_x_c_a_f_prs___document_explorer.html
Reference: https://dev.opencascade.org/doc/refman/html/class_r_w_mesh___face_iterator.html
"""

from __future__ import annotations

import importlib
import math
from array import array
from pathlib import Path
from typing import Any

import glb
import pins
from errors import refuse
from frames import to_gltf

STAGE = "step-adapter"
PACKAGE = "cadquery-ocp"
VERSION = pins.PINS[PACKAGE]
# Each part is meshed at a chord height that is this share of its own bounding-box diagonal, so
# its triangle count does not grow with its size, and no curve turns more than the angle per
# segment (20 degrees), so small round features of a large part stay round.
RELATIVE_DEFLECTION = 1e-3
ANGULAR_DEFLECTION = 0.35      # radians
UNSTYLED = (0.8, 0.8, 0.8, 1.0)  # the colour of a face the STEP gives none


_OCP_NAMES = {
    "STEPCAFControl": ["STEPCAFControl_Reader"], "TDocStd": ["TDocStd_Document"],
    "TCollection": ["TCollection_ExtendedString", "TCollection_AsciiString"], "TDF": ["TDF_Tool"],
    "XCAFApp": ["XCAFApp_Application"], "IFSelect": ["IFSelect_RetDone"],
    "XCAFPrs": ["XCAFPrs_DocumentExplorer", "XCAFPrs_DocumentExplorerFlags_None"],
    "BRepMesh": ["BRepMesh_IncrementalMesh"], "RWMesh": ["RWMesh_FaceIterator"],
    "TDataStd": ["TDataStd_Name"], "TopLoc": ["TopLoc_Location"], "TopExp": ["TopExp_Explorer"],
    "Bnd": ["Bnd_Box"], "BRepBndLib": ["BRepBndLib"], "XCAFDoc": ["XCAFDoc_ShapeTool"],
    "TopAbs": ["TopAbs_FACE", "TopAbs_SOLID"], "TopoDS": ["TopoDS"], "BRepAdaptor": ["BRepAdaptor_Surface"],
    "GProp": ["GProp_GProps"], "BRepGProp": ["BRepGProp"],
    "BRepTools": ["BRepTools"], "GeomAbs": ["GeomAbs_Plane", "GeomAbs_Cylinder", "GeomAbs_Cone",
                                         "GeomAbs_Sphere", "GeomAbs_Torus"],
}


class _Ocp:
    """The OCP names the converter uses, imported once, or DEPENDENCY_MISSING."""

    def __init__(self) -> None:
        for module, names in _OCP_NAMES.items():
            try:
                loaded = importlib.import_module(f"OCP.{module}")
            except ImportError:
                refuse("DEPENDENCY_MISSING", STAGE, f"STEP conversion requires {PACKAGE}=={VERSION} (OCP).",
                       f"Install it with: {pins.install(PACKAGE)}")
            for name in names:
                setattr(self, name, getattr(loaded, name))
        # The tessellation, so every STEP asset's triangles, is OCCT's: another release can mesh the
        # same file differently. Only the pinned release converts.
        pins.check_version(PACKAGE, STAGE)
        # OCCT prints transfer statistics and parse messages on stdout, where they would corrupt a
        # CLI's JSON; every failure the converter acts on is a return value it checks.
        from OCP.Message import Message, Message_PrinterOStream
        Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())


def _name(ocp: _Ocp, label: Any) -> str | None:
    attribute = ocp.TDataStd_Name()
    if label.IsNull() or not label.FindAttribute(ocp.TDataStd_Name.GetID_s(), attribute):
        return None
    return attribute.Get().ToExtString() or None


def _colour(style: Any) -> tuple[float, float, float, float]:
    if not style.IsSetColorSurf():
        return UNSTYLED
    rgba = style.GetColorSurfRGBA()
    rgb = rgba.GetRGB()
    return (float(rgb.Red()), float(rgb.Green()), float(rgb.Blue()), float(rgba.Alpha()))


def _vec(point: Any, scale: float = 1.0) -> list[float]:
    return [point.X() * scale, point.Y() * scale, point.Z() * scale]


def _analytic(ocp: _Ocp, face: Any, index: int, metres: float) -> dict[str, Any] | None:
    """The face's analytic surface as a TM_brep_faces record in the part's frame, or None.

    Ported field for field from cascadio 0.1.1's extractFacePrimitive (src/primitives.hpp):
    lengths in metres, angles in radians, UV extents from the face's bounds.
    """
    surface = ocp.BRepAdaptor_Surface(face, True)
    kind = surface.GetType()
    u0, u1, v0, v1 = ocp.BRepTools.UVBounds_s(face)
    if kind == ocp.GeomAbs_Plane:
        position = surface.Plane().Position()
        return {"face_index": index, "type": "plane", "origin": _vec(position.Location(), metres),
                "normal": _vec(position.Direction()), "x_dir": _vec(position.XDirection()),
                "extent_x": [u0 * metres, u1 * metres], "extent_y": [v0 * metres, v1 * metres]}
    if kind == ocp.GeomAbs_Cylinder:
        cylinder = surface.Cylinder()
        position = cylinder.Position()
        return {"face_index": index, "type": "cylinder", "origin": _vec(position.Location(), metres),
                "axis": _vec(position.Direction()), "radius": cylinder.Radius() * metres,
                "extent_angle": [u0, u1], "extent_height": [v0 * metres, v1 * metres]}
    if kind == ocp.GeomAbs_Cone:
        cone = surface.Cone()
        return {"face_index": index, "type": "cone", "apex": _vec(cone.Apex(), metres),
                "axis": _vec(cone.Position().Direction()), "semi_angle": cone.SemiAngle(),
                "ref_radius": cone.RefRadius() * metres,
                "extent_angle": [u0, u1], "extent_distance": [v0 * metres, v1 * metres]}
    if kind == ocp.GeomAbs_Sphere:
        sphere = surface.Sphere()
        return {"face_index": index, "type": "sphere", "center": _vec(sphere.Location(), metres),
                "radius": sphere.Radius() * metres, "extent_longitude": [u0, u1], "extent_latitude": [v0, v1]}
    if kind == ocp.GeomAbs_Torus:
        torus = surface.Torus()
        position = torus.Position()
        return {"face_index": index, "type": "torus", "center": _vec(position.Location(), metres),
                "axis": _vec(position.Direction()), "major_radius": torus.MajorRadius() * metres,
                "minor_radius": torus.MinorRadius() * metres,
                "extent_major_angle": [u0, u1], "extent_minor_angle": [v0, v1]}
    return None


def _matrix(location: Any, metres: float) -> list[float] | None:
    """A TopLoc_Location as a glTF column-major matrix with its translation in metres; None for identity."""
    trsf = location.Transformation()
    rows = [[trsf.Value(r, c) * (metres if c == 4 else 1.0) for c in range(1, 5)] for r in range(1, 4)]
    rows.append([0.0, 0.0, 0.0, 1.0])
    if all(math.isclose(rows[r][c], float(r == c), abs_tol=1e-15) for r in range(4) for c in range(4)):
        return None
    return to_gltf(rows)


class _Writer:
    """Collects nodes, meshes, materials and accessor blocks, then packs one GLB."""

    def __init__(self) -> None:
        self.nodes: list[dict[str, Any]] = []
        self.meshes: list[dict[str, Any]] = []
        self.materials: list[dict[str, Any]] = []
        self.material_of: dict[tuple[float, ...], int] = {}
        self.accessors: list[dict[str, Any]] = []
        self.blocks: list[bytes] = []

    def material(self, rgba: tuple[float, float, float, float]) -> int:
        if rgba not in self.material_of:
            self.material_of[rgba] = len(self.materials)
            self.materials.append({
                "name": f"mat_{len(self.materials)}", "doubleSided": True,
                "pbrMetallicRoughness": {"baseColorFactor": list(rgba)},
                **({"alphaMode": "BLEND"} if rgba[3] < 1.0 else {}),
            })
        return self.material_of[rgba]

    def accessor(self, values: array, kind: str, component: int, count: int, **extra: Any) -> int:
        self.accessors.append({"bufferView": len(self.blocks), "componentType": component,
                               "count": count, "type": kind, **extra})
        self.blocks.append(values.tobytes())
        return len(self.accessors) - 1

    def integers(self, values: array, largest: int) -> int:
        """A SCALAR accessor of unsigned integers, 16-bit when `largest` fits, else 32-bit."""
        if largest < 0xFFFF:
            return self.accessor(array("H", values), "SCALAR", 5123, len(values))
        return self.accessor(values, "SCALAR", 5125, len(values))

    def primitive(self, group: dict[str, Any], faces: list[dict[str, Any] | None]) -> dict[str, Any]:
        positions, count = group["positions"], len(group["positions"]) // 3
        lows = [min(positions[axis::3]) for axis in range(3)]
        highs = [max(positions[axis::3]) for axis in range(3)]
        return {
            "attributes": {
                "POSITION": self.accessor(positions, "VEC3", 5126, count, min=lows, max=highs),
                "NORMAL": self.accessor(group["normals"], "VEC3", 5126, count),
            },
            "indices": self.integers(group["indices"], count - 1),
            "material": self.material(group["rgba"]),
            "mode": 4,
            "extensions": {"TM_brep_faces": {
                "faceIndices": self.integers(group["faces"], len(faces) - 1),
                "faces": faces,
            }},
        }

    def encode(self, roots: list[int], tessellation: dict[str, float]) -> bytes:
        document = {
            "asset": {"version": "2.0", "generator": "robo-render step_glb (OCP)", "extras": {"tessellation": tessellation}},
            "extensionsUsed": ["TM_brep_faces"],
            "scene": 0, "scenes": [{"nodes": roots}],
            "nodes": self.nodes, "meshes": self.meshes, "materials": self.materials,
            "accessors": self.accessors,
        }
        return glb.pack(document, self.blocks)


def _volume(ocp: _Ocp, shape: Any, metres: float) -> float | None:
    """The exact volume of a part's solids in cubic metres (BRepGProp), or None for a part that is
    not a closed solid (a sheet or surface body has no volume to state)."""
    if shape is None or not ocp.TopExp_Explorer(shape, ocp.TopAbs_SOLID).More():
        return None
    properties = ocp.GProp_GProps()
    ocp.BRepGProp.VolumeProperties_s(shape, properties)
    volume = properties.Mass() * metres ** 3
    return volume if volume > 0 else None


def _mesh_part(ocp: _Ocp, label: Any) -> float:
    """Mesh a part's shape at RELATIVE_DEFLECTION of its bounding-box diagonal; return that chord
    height in the STEP's system unit. Every occurrence of the part shares the triangulation."""
    shape = ocp.XCAFDoc_ShapeTool.GetShape_s(label)
    box = ocp.Bnd_Box()
    ocp.BRepBndLib.Add_s(shape, box, False)
    if box.IsVoid():
        return 0.0
    deflection = RELATIVE_DEFLECTION * box.CornerMin().Distance(box.CornerMax())
    if deflection > 0:
        ocp.BRepMesh_IncrementalMesh(shape, deflection, False, ANGULAR_DEFLECTION, True)
    return deflection


def _part_mesh(ocp: _Ocp, writer: _Writer, label: Any, style: Any, name: str | None, metres: float
               ) -> tuple[int | None, float | None]:
    """One part as a mesh: a primitive per surface colour, every triangle tagged with its face;
    with the part's solid volume."""
    groups: dict[tuple[float, ...], dict[str, Any]] = {}
    shape = None
    explorer = None
    position = 0                    # the place in the part's face order the explorer stands on
    iterator = ocp.RWMesh_FaceIterator(label, ocp.TopLoc_Location(), True, style)
    while iterator.More():
        if shape is None:
            shape = iterator.ExploredShape()
            explorer = ocp.TopExp_Explorer(shape, ocp.TopAbs_FACE)
        face = iterator.Face()
        # The iterator walks the same face explorer, skipping faces without a mesh: advance ours
        # to the face it stands on, so `index` is the face's place in the part's explorer order.
        while explorer.More() and not explorer.Current().IsSame(face):
            explorer.Next()
            position += 1
        if not explorer.More():
            refuse("CONVERSION_FAILED", STAGE, f"Part {name or '(unnamed)'}: a meshed face is not in the part's face order.")
        index = position
        explorer.Next()
        position += 1
        if iterator.IsEmptyMesh():
            iterator.Next()
            continue
        rgba = _colour(iterator.FaceStyle())
        group = groups.setdefault(rgba, {"rgba": rgba, "positions": array("f"), "normals": array("f"),
                                         "indices": array("I"), "faces": array("I")})
        base = len(group["positions"]) // 3
        lower = iterator.NodeLower()
        for node in range(lower, iterator.NodeUpper() + 1):
            group["positions"].extend(_vec(iterator.NodeTransformed(node), metres))
            normal = iterator.NormalTransformed(node)
            group["normals"].extend((normal.X(), normal.Y(), normal.Z()))
        triangles = 0
        for element in range(iterator.ElemLower(), iterator.ElemUpper() + 1):
            triangle = iterator.TriangleOriented(element)
            group["indices"].extend(base + triangle.Value(corner) - lower for corner in (1, 2, 3))
            triangles += 1
        group["faces"].extend([index] * triangles)
        iterator.Next()
    if not groups:
        return None, None
    faces = []
    explorer = ocp.TopExp_Explorer(shape, ocp.TopAbs_FACE)
    while explorer.More():
        faces.append(_analytic(ocp, ocp.TopoDS.Face(explorer.Current()), len(faces), metres))
        explorer.Next()
    primitives = []
    for group in groups.values():
        drawn = set(group["faces"])
        own = [record if index in drawn else None for index, record in enumerate(faces[:max(drawn) + 1])]
        primitives.append(writer.primitive(group, own))
    mesh = {"primitives": primitives}
    if name:
        mesh["name"] = name
    writer.meshes.append(mesh)
    return len(writer.meshes) - 1, _volume(ocp, shape, metres)


def convert(source: Path) -> bytes:
    """The STEP file as a GLB in metres and the file's axes, with TM_brep_faces on every primitive.

    Each part is meshed at a chord height relative to its own size (RELATIVE_DEFLECTION) and an
    angular bound (ANGULAR_DEFLECTION). The GLB also records what the viewer states about it: the
    tessellation's bounds in the asset's extras (`tessellation`: `linearDeflectionM`, the largest
    chord height of any part, a bound every triangle keeps; `relativeDeflection`;
    `angularDeflectionRad`), and on each occurrence node of a closed solid part its exact volume
    (extras `volumeM3`, BRepGProp). Conversion moves them into the asset's metadata before the
    privacy scrub drops every extras.

    Refuses DEPENDENCY_MISSING without OCP and CONVERSION_FAILED when the file does not read,
    transfer or mesh into any triangles.
    """
    ocp = _Ocp()
    document = ocp.TDocStd_Document(ocp.TCollection_ExtendedString("BinXCAF"))
    ocp.XCAFApp_Application.GetApplication_s().InitDocument(document)
    reader = ocp.STEPCAFControl_Reader()
    reader.SetColorMode(True)
    reader.SetNameMode(True)
    reader.SetLayerMode(True)
    if reader.ReadFile(str(source)) != ocp.IFSelect_RetDone:
        refuse("CONVERSION_FAILED", STAGE, f"OCP could not read {source.name} as STEP.",
               "Check that the file is a complete ISO 10303-21 STEP file.")
    if not reader.Transfer(document):
        refuse("CONVERSION_FAILED", STAGE, f"OCP could not transfer the shapes of {source.name}.")
    # The reader hands back shapes in its system length unit, given in millimetres per unit.
    metres = reader.Reader().SystemLengthUnit() * 0.001

    writer = _Writer()
    deflections: dict[str, float] = {}      # part label entry -> the chord height it was meshed at
    parts: dict[tuple[str, tuple[float, ...]], tuple[int | None, float | None]] = {}
    roots: list[int] = []
    parents: list[int] = []         # glTF node of the occurrence at each depth above the current one
    explorer = ocp.XCAFPrs_DocumentExplorer(document, ocp.XCAFPrs_DocumentExplorerFlags_None)
    while explorer.More():
        occurrence = explorer.Current()
        depth = explorer.CurrentDepth()
        del parents[depth:]
        product = _name(ocp, occurrence.RefLabel)
        node: dict[str, Any] = {}
        name = _name(ocp, occurrence.Label) or product
        if name:
            node["name"] = name
        matrix = _matrix(occurrence.LocalTrsf, metres)
        if matrix is not None:
            node["matrix"] = matrix
        if not occurrence.IsAssembly:
            entry = _label_entry(ocp, occurrence.RefLabel)
            if entry not in deflections:
                deflections[entry] = _mesh_part(ocp, occurrence.RefLabel)
            key = (entry, _colour(occurrence.Style))
            if key not in parts:
                parts[key] = _part_mesh(ocp, writer, occurrence.RefLabel, occurrence.Style, product, metres)
            mesh_index, volume = parts[key]
            if mesh_index is not None:
                node["mesh"] = mesh_index
                if volume is not None:
                    node["extras"] = {"volumeM3": volume}
        writer.nodes.append(node)
        index = len(writer.nodes) - 1
        if parents:
            writer.nodes[parents[-1]].setdefault("children", []).append(index)
        else:
            roots.append(index)
        parents.append(index)
        explorer.Next()
    if not writer.meshes:
        refuse("CONVERSION_FAILED", STAGE, f"{source.name} meshed into no triangles.",
               "Check that the STEP file holds solid or surface geometry, not only curves or points.")
    return writer.encode(roots, {"linearDeflectionM": max(deflections.values(), default=0.0) * metres,
                                 "relativeDeflection": RELATIVE_DEFLECTION, "angularDeflectionRad": ANGULAR_DEFLECTION})


def _label_entry(ocp: _Ocp, label: Any) -> str:
    entry = ocp.TCollection_AsciiString()
    ocp.TDF_Tool.Entry_s(label, entry)
    return entry.ToCString()
