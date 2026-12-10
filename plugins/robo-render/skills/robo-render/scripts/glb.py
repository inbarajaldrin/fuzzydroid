#!/usr/bin/env python3
"""The GLB codec: parse and write binary glTF 2.0, rewrite its JSON, read typed accessors.

One strictness everywhere: the 12-byte header (magic, version 2, a declared length equal to the
data's), complete chunks that end exactly at the end of the data, and one JSON chunk holding an
object. `rewrite` changes only the JSON chunk; every other chunk is kept byte for byte.

Reference: https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html#glb-file-format-specification
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Sequence

from errors import refuse

MAGIC = b"glTF"
JSON_CHUNK = 0x4E4F534A
BIN_CHUNK = 0x004E4942
COMPONENTS = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
WIDTHS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}


@dataclass
class Glb:
    """A parsed GLB: the JSON document, the binary chunk, and the chunks in file order after the JSON."""

    document: dict[str, Any]
    chunks: list[tuple[int, bytes]] = field(default_factory=list)

    @property
    def binary(self) -> bytes:
        return next((chunk for kind, chunk in self.chunks if kind == BIN_CHUNK), b"")


def is_glb(data: bytes) -> bool:
    """True when `data` starts with the GLB magic (a cheap sniff; `parse` is the check)."""
    return data[:4] == MAGIC


def parse(data: bytes, *, stage: str, name: str = "Input") -> Glb:
    """Parse a GLB or refuse with CONVERSION_FAILED at `stage`, naming the input `name`."""
    if len(data) < 20 or data[:4] != MAGIC:
        refuse("CONVERSION_FAILED", stage, f"{name} is not a GLB 2.0 file.")
    _, version, declared = struct.unpack_from("<III", data, 0)
    if version != 2 or declared != len(data):
        refuse("CONVERSION_FAILED", stage, f"{name} has an invalid GLB header.")
    document: dict[str, Any] | None = None
    chunks: list[tuple[int, bytes]] = []
    offset = 12
    while offset + 8 <= len(data):
        length, kind = struct.unpack_from("<II", data, offset)
        offset += 8
        chunk = data[offset:offset + length]
        offset += length
        if len(chunk) != length:
            refuse("CONVERSION_FAILED", stage, f"{name} has a truncated GLB chunk.")
        if kind == JSON_CHUNK and document is None:
            try:
                document = json.loads(chunk.rstrip(b" \t\r\n\0").decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                refuse("CONVERSION_FAILED", stage, f"{name} has invalid GLB JSON: {exc}")
        else:
            chunks.append((kind, bytes(chunk)))
    if offset != len(data) or not isinstance(document, dict):
        refuse("CONVERSION_FAILED", stage, f"{name} has no complete GLB JSON chunk.")
    return Glb(document, chunks)


def read(path: Path, *, stage: str = "glb-inspect") -> Glb:
    return parse(Path(path).read_bytes(), stage=stage, name=Path(path).name)


def encode(glb: Glb) -> bytes:
    """The GLB bytes: the JSON chunk (compact, space-padded), then every other chunk in order."""
    text = json.dumps(glb.document, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    text += b" " * (-len(text) % 4)
    chunks = [(JSON_CHUNK, text), *glb.chunks]
    total = 12 + sum(8 + len(chunk) for _, chunk in chunks)
    out = bytearray(MAGIC + struct.pack("<II", 2, total))
    for kind, chunk in chunks:
        out += struct.pack("<II", len(chunk), kind) + chunk
    return bytes(out)


def rewrite(data: bytes, edit: Callable[[dict[str, Any]], None], *, stage: str) -> bytes:
    """Apply `edit` to a GLB's JSON document in place; every other chunk is kept byte for byte."""
    glb = parse(data, stage=stage)
    edit(glb.document)
    return encode(glb)


def pack(document: dict[str, Any], blocks: Sequence[bytes]) -> bytes:
    """A GLB whose one buffer holds `blocks`, each 4-byte aligned behind bufferView i of the same index.

    `document` supplies everything else (accessors name the buffer views by block index);
    `buffers` and `bufferViews` are written here.
    """
    views, binary = [], bytearray()     # grows in place: linear in the total size
    for block in blocks:
        data = memoryview(block).cast("B")
        views.append({"buffer": 0, "byteOffset": len(binary), "byteLength": len(data)})
        binary += data
        binary += b"\0" * (-len(data) % 4)
    document = {**document, "buffers": [{"byteLength": len(binary)}], "bufferViews": views}
    return encode(Glb(document, [(BIN_CHUNK, bytes(binary))]))


def accessor(glb: Glb, index: int) -> list[Any]:
    """Accessor `index`'s values from the embedded buffer: numbers for SCALAR, tuples otherwise.

    Raises ValueError (or KeyError / IndexError / TypeError for a malformed document) when the
    accessor is sparse, names another buffer, or runs past the binary chunk.
    """
    document, binary = glb.document, glb.binary
    item = document["accessors"][index]
    if "bufferView" not in item:
        raise ValueError("accessor has no buffer view")
    view = document["bufferViews"][item["bufferView"]]
    fmt, size = COMPONENTS[item["componentType"]]
    width = WIDTHS[item.get("type")]
    count = int(item["count"])
    if view.get("buffer", 0) != 0:
        raise ValueError("accessor does not use the embedded GLB buffer")
    stride = int(view.get("byteStride", width * size))
    start = int(view.get("byteOffset", 0)) + int(item.get("byteOffset", 0))
    if start < 0 or (count and start + (count - 1) * stride + width * size > len(binary)):
        raise ValueError("accessor exceeds the binary chunk")
    element = struct.Struct(f"<{width}{fmt}")
    values = [element.unpack_from(binary, start + i * stride) for i in range(count)]
    return [value[0] for value in values] if width == 1 else values


def mesh_glb(verts: Any, tris: Any, *, rgba: Sequence[float] = (0.7, 0.7, 0.7, 1.0), name: str = "part") -> bytes:
    """One triangle mesh as a GLB: positions, area-weighted vertex normals, one double-sided material."""
    import numpy as np

    v = np.asarray(verts, np.float32)
    t = np.asarray(tris, np.uint32).reshape(-1, 3)
    corners = v[t].astype(np.float64)
    face_normals = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    normals = np.zeros((len(v), 3))
    for k in range(3):
        np.add.at(normals, t[:, k], face_normals)
    lengths = np.linalg.norm(normals, axis=1)
    normals[lengths == 0] = (0.0, 1.0, 0.0)
    normals[lengths > 0] /= lengths[lengths > 0, None]
    rgba = [float(c) for c in rgba]
    document = {
        "asset": {"version": "2.0", "generator": "robo-render"},
        "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": name}],
        "meshes": [{"name": name, "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1}, "indices": 2,
                                                  "material": 0, "mode": 4}]}],
        "materials": [{"name": name, "doubleSided": True, "alphaMode": "BLEND" if rgba[3] < 1 else "OPAQUE",
                       "pbrMetallicRoughness": {"baseColorFactor": rgba, "metallicFactor": 0.0, "roughnessFactor": 0.6}}],
        "accessors": [
            {"bufferView": 0, "componentType": 5126, "count": len(v), "type": "VEC3",
             "min": v.min(axis=0).tolist(), "max": v.max(axis=0).tolist()},
            {"bufferView": 1, "componentType": 5126, "count": len(v), "type": "VEC3"},
            {"bufferView": 2, "componentType": 5125, "count": int(t.size), "type": "SCALAR"},
        ],
    }
    return pack(document, [v.tobytes(), normals.astype(np.float32).tobytes(), t.reshape(-1).tobytes()])
