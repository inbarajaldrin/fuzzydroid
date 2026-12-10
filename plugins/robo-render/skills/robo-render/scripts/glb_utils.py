#!/usr/bin/env python3
"""The edits the build makes to a GLB, and its B-rep face records, all through the GLB codec.

Reference: https://github.com/trimesh/cascadio/tree/main/extensions/TM_brep_faces
Reference: https://github.com/KhronosGroup/glTF/tree/main/specification/2.0
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Any, NoReturn

import frames
import glb
import privacy
from errors import refuse


def apply_root_transform(blob: bytes, matrix: list[list[float]]) -> bytes:
    """Wrap every GLB scene in one root node carrying ``matrix``, leaving mesh data untouched.

    ``matrix`` is row-major like the normalization record. Binary chunks stay byte for byte,
    and accessor and extension records (notably TM_brep_faces) stay structurally unchanged:
    only the scene graph gains parents.
    """
    if len(matrix) != 4 or any(len(row) != 4 for row in matrix):
        refuse("CONVERSION_FAILED", "glb-root", "Root transform must be a 4 x 4 matrix.")
    gltf_matrix = frames.to_gltf(matrix)

    def edit(document: dict[str, Any]) -> None:
        nodes = document.setdefault("nodes", [])
        scenes = document.get("scenes")
        if not isinstance(nodes, list) or not isinstance(scenes, list) or not scenes:
            refuse("CONVERSION_FAILED", "glb-root", "GLB has no scene graph to normalize.")
        for scene_index, scene in enumerate(scenes):
            roots = scene.get("nodes") if isinstance(scene, dict) else None
            if not isinstance(roots, list) or not roots:
                refuse("CONVERSION_FAILED", "glb-root", f"GLB scene {scene_index} has no root nodes.")
            nodes.append({
                "name": f"robo-render-normalization-{scene_index}",
                "matrix": gltf_matrix,
                "children": list(roots),
            })
            scene["nodes"] = [len(nodes) - 1]

    return glb.rewrite(blob, edit, stage="glb-root")


def strip_source_strings(blob: bytes) -> bytes:
    """The GLB with nothing in its JSON that names the source machine (`privacy.scrub_glb_strings`).

    Mesh bytes, accessors and extensions such as TM_brep_faces are kept unchanged.
    """
    return glb.rewrite(blob, privacy.scrub_glb_strings, stage="glb-privacy")


# Roughness for a material whose source declared none. Measured against the approved
# paper renders (CAD parts at roughness 0.55, metalness 0, no environment map).
DEFAULT_ROUGHNESS = 0.55
_TRIANGLE_MODES = {None, 4, 5, 6}


def normalize_materials(blob: bytes, default_roughness: float = DEFAULT_ROUGHNESS) -> tuple[bytes, dict[str, int]]:
    """Make every GLB material render as lit, non-metallic surface colour in the viewer.

    The viewer has no environment map, so emission washes a part out and any metalness
    renders it dark. For each material: a constant emissive colour (times
    KHR_materials_emissive_strength) is folded into the base colour as a per-channel
    maximum and then removed; metalness becomes 0; a missing roughness (with no
    metallic-roughness texture) becomes ``default_roughness``. A material with an
    emissive texture keeps its emission. A triangle primitive without a material gets
    a shared white default rather than glTF's fully metallic one. Textures, vertex
    colours, binary chunks and primitive extensions such as TM_brep_faces are untouched.

    Returns the rewritten GLB and counts: ``emissiveFolded``, ``emissiveTextureKept``,
    ``metalnessZeroed`` (explicit non-zero source metalness), ``defaultMaterialAdded``.
    """
    counts = {"emissiveFolded": 0, "emissiveTextureKept": 0, "metalnessZeroed": 0, "defaultMaterialAdded": 0}

    def edit(document: dict[str, Any]) -> None:
        materials = document.get("materials")
        if materials is None:
            materials = []
        if not isinstance(materials, list):
            refuse("CONVERSION_FAILED", "glb-materials", "GLB materials is not a list.")
        for material in materials:
            if not isinstance(material, dict):
                refuse("CONVERSION_FAILED", "glb-materials", "GLB material is not an object.")
            pbr = material.setdefault("pbrMetallicRoughness", {})
            extensions = material.get("extensions") or {}
            strength = float((extensions.get("KHR_materials_emissive_strength") or {}).get("emissiveStrength", 1.0))
            emissive = [float(value) * strength for value in material.get("emissiveFactor", [0.0, 0.0, 0.0])[:3]]
            if "emissiveTexture" in material:
                if any(value > 0 for value in emissive):
                    counts["emissiveTextureKept"] += 1
            else:
                if any(value > 0 for value in emissive):
                    base = [float(value) for value in pbr.get("baseColorFactor", [1.0, 1.0, 1.0, 1.0])]
                    pbr["baseColorFactor"] = [max(base[i], min(1.0, emissive[i])) for i in range(3)] + [base[3]]
                    counts["emissiveFolded"] += 1
                material.pop("emissiveFactor", None)
                if "KHR_materials_emissive_strength" in extensions:
                    extensions.pop("KHR_materials_emissive_strength")
                    if not extensions:
                        material.pop("extensions", None)
            if "metallicFactor" in pbr and float(pbr["metallicFactor"]) > 0:
                counts["metalnessZeroed"] += 1
            pbr["metallicFactor"] = 0.0
            if "roughnessFactor" not in pbr and "metallicRoughnessTexture" not in pbr:
                pbr["roughnessFactor"] = float(default_roughness)
        default_index = None
        for mesh in document.get("meshes", []) or []:
            for primitive in mesh.get("primitives", []) or []:
                if "material" in primitive or primitive.get("mode") not in _TRIANGLE_MODES:
                    continue
                if default_index is None:
                    materials.append({
                        "name": "robo-render-default",
                        "pbrMetallicRoughness": {
                            "baseColorFactor": [1.0, 1.0, 1.0, 1.0],
                            "metallicFactor": 0.0,
                            "roughnessFactor": float(default_roughness),
                        },
                    })
                    default_index = len(materials) - 1
                primitive["material"] = default_index
                counts["defaultMaterialAdded"] += 1
        if materials:
            document["materials"] = materials
        if not any("KHR_materials_emissive_strength" in (material.get("extensions") or {}) for material in materials):
            for key in ("extensionsUsed", "extensionsRequired"):
                if key in document:
                    document[key] = [name for name in document[key] if name != "KHR_materials_emissive_strength"]
                    if not document[key]:
                        document.pop(key)

    return glb.rewrite(blob, edit, stage="glb-materials"), counts


def declares_brep(document: dict[str, Any]) -> bool:
    """Whether a glTF document says it carries TM_brep_faces."""
    return "TM_brep_faces" in (document.get("extensionsUsed") or [])


NO_FACE = 0xFFFFFFFF
# A GLB whose TM_brep_faces does not describe its triangles one to one. cascadio 0.1.1 writes such
# GLBs for any STEP part drawn in more than one colour: it pairs its per-primitive face data with
# meshes by mesh order, so the data lands on the wrong primitives and most of it is lost.
_INVALID_REMEDY = ("Give the asset the STEP source instead of this GLB: robo-render converts STEP with face identity "
                   "on every triangle. Or remove TM_brep_faces from the GLB, and it renders without faces.")


def _invalid(where: str, problem: str) -> NoReturn:
    refuse("BREP_FACES_INVALID", "faces-adapter", f"{where}: {problem}", _INVALID_REMEDY)


def _face_indices(parsed: glb.Glb, index: Any, where: str) -> list[int]:
    try:
        if parsed.document["accessors"][int(index)].get("type") != "SCALAR":
            raise ValueError("accessor is not SCALAR")
        return [int(value) for value in glb.accessor(parsed, int(index))]
    except (KeyError, IndexError, TypeError, ValueError, struct.error) as exc:
        _invalid(where, f"faceIndices accessor {index} is unreadable ({exc}).")


def _triangle_count(document: dict[str, Any], primitive: dict[str, Any], where: str) -> int:
    try:
        if "indices" in primitive:
            return int(document["accessors"][primitive["indices"]]["count"]) // 3
        return int(document["accessors"][primitive["attributes"]["POSITION"]]["count"]) // 3
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        _invalid(where, f"its triangle count is unreadable ({exc}).")


def extract_brep_records(path: Path, source: str | None = None) -> list[dict[str, Any]]:
    """Each primitive's B-rep face record, its per-triangle face indices checked one to one.

    A GLB that does not declare TM_brep_faces is BREP_METADATA_MISSING. One that declares it must
    carry it on every TRIANGLES primitive, with one face index per triangle, each naming an entry
    of `faces` (or 0xFFFFFFFF, no face), and every analytic entry at the place its `face_index`
    says; anything else is BREP_FACES_INVALID. Each record names its primitive (`meshIndex`,
    `primitiveIndex`), its `faceIndices` accessor (`accessor`: the viewer binds the drawn mesh by
    it and reads each triangle's face from it) and the analytic `faces`. The per-triangle face
    numbers stay in the GLB alone; `face_indices` reads them. A refusal names the GLB by `source`
    (the asset's own file name) when given.
    """
    label = source or Path(path).name
    parsed = glb.read(path)
    document = parsed.document
    if not declares_brep(document):
        refuse("BREP_METADATA_MISSING", "faces-adapter", f"{label} does not declare TM_brep_faces.",
               "Use a STEP source: robo-render converts it with face identity.")
    mesh_nodes: dict[int, list[str]] = {}
    for index, node in enumerate(document.get("nodes", [])):
        if "mesh" in node:
            name = str(node.get("name") or f"node-{index}")
            mesh_nodes.setdefault(int(node["mesh"]), []).append(name)
    generator = str((document.get("asset") or {}).get("generator") or "an unnamed exporter")
    records: list[dict[str, Any]] = []
    for mesh_index, mesh in enumerate(document.get("meshes", [])):
        for primitive_index, primitive in enumerate(mesh.get("primitives", [])):
            where = (f"{label} (written by {generator}), mesh {mesh_index} "
                     f"({mesh.get('name') or 'unnamed'}, drawn by node {', '.join(mesh_nodes.get(mesh_index, [])) or 'none'}) "
                     f"primitive {primitive_index}")
            extension = (primitive.get("extensions") or {}).get("TM_brep_faces")
            if primitive.get("mode", 4) != 4:
                if extension is not None:
                    _invalid(where, "carries TM_brep_faces but does not draw triangles.")
                continue
            if extension is None:
                _invalid(where, "carries no TM_brep_faces although the GLB declares it, so its triangles have no face "
                        "(cascadio 0.1.1 leaves every primitive after a part's first colour without it, and "
                        "attaches its face data to other parts' primitives).")
            if not isinstance(extension, dict) or "faceIndices" not in extension or "faces" not in extension:
                _invalid(where, "its TM_brep_faces lacks faceIndices or faces.")
            indices = _face_indices(parsed, extension["faceIndices"], where)
            triangle_count = _triangle_count(document, primitive, where)
            if len(indices) != triangle_count:
                _invalid(where, f"faceIndices count {len(indices)} does not match triangle count {triangle_count}.")
            faces = extension["faces"]
            if not isinstance(faces, list) or not faces:
                _invalid(where, "its TM_brep_faces has no faces.")
            named = {value for value in indices if value != NO_FACE}
            if named and max(named) >= len(faces):
                _invalid(where, f"a triangle names face {max(named)}, past the {len(faces)} entries of faces.")
            for place, face in enumerate(faces):
                if face is not None and (not isinstance(face, dict) or face.get("face_index", place) != place):
                    _invalid(where, f"faces entry {place} is not the record of face {place}.")
            records.append({
                "meshIndex": mesh_index,
                "primitiveIndex": primitive_index,
                "accessor": int(extension["faceIndices"]),
                "meshName": str(mesh.get("name") or f"mesh-{mesh_index}"),
                "nodeNames": mesh_nodes.get(mesh_index, []),
                "faces": faces,
            })
    if not records:
        _invalid(f"{label} (written by {generator})", "declares TM_brep_faces but has no triangle primitive.")
    return records


def face_indices(parsed: glb.Glb, record: dict[str, Any]) -> list[int]:
    """The B-rep face of each triangle of a face record's primitive (extract_brep_records), from its GLB."""
    return _face_indices(parsed, record["accessor"], f"mesh {record['meshIndex']} primitive {record['primitiveIndex']}")
