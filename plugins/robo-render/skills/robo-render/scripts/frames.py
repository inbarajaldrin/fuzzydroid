#!/usr/bin/env python3
"""Frames: units, up axes, poses and 4 x 4 matrices, as the viewer composes them.

The viewer's world is metres, Y up, right-handed. Every matrix here is row-major
(`matrix[row][column]`), like the normalization record's `rootMatrix`; glTF stores node
matrices column-major, and `to_gltf` / `from_gltf` are the only places that order changes.

Reference: https://registry.khronos.org/glTF/specs/2.0/glTF-2.0.html#transformations
Reference: https://threejs.org/docs/#api/en/math/Euler
"""

from __future__ import annotations

import math
from typing import Any

from errors import refuse

Matrix = list[list[float]]

UNIT_SCALE = {"m": 1.0, "cm": 0.01, "mm": 0.001, "um": 1e-6, "µm": 1e-6, "in": 0.0254, "ft": 0.3048}
UP_AXES = ("X", "Y", "Z")
# The rotation that takes each source up axis to +Y, keeping the frame right-handed.
_UP_ROTATION = {
    "Y": [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
    "Z": [[1, 0, 0], [0, 0, 1], [0, -1, 0]],
    "X": [[0, -1, 0], [1, 0, 0], [0, 0, 1]],
}


def identity() -> Matrix:
    return [[1.0 if row == column else 0.0 for column in range(4)] for row in range(4)]


def unit_name(meters_per_unit: float) -> str | None:
    """The unit name whose scale is `meters_per_unit`, or None when it is not a supported unit."""
    return next((name for name, scale in UNIT_SCALE.items()
                 if abs(scale - meters_per_unit) <= 1e-9 + 1e-6 * scale), None)


def normalization_matrix(units: str, up_axis: str) -> Matrix:
    """Source units and up axis to the viewer's metres, Y up, right-handed."""
    if units not in UNIT_SCALE:
        refuse("SPEC_INVALID", "normalization", f"Unsupported units {units!r}.")
    if up_axis not in _UP_ROTATION:
        refuse("SPEC_INVALID", "normalization", f"Unsupported up-axis {up_axis!r}.")
    scale = UNIT_SCALE[units]
    rotation = _UP_ROTATION[up_axis]
    return [[rotation[row][column] * scale for column in range(3)] + [0] for row in range(3)] + [[0, 0, 0, 1]]


def flat(matrix: Any) -> list[float]:
    """Row-major 16 floats, the normalization record's `rootMatrix`."""
    return [float(matrix[row][column]) for row in range(4) for column in range(4)]


def to_gltf(matrix: Any) -> list[float]:
    """A row-major matrix as a glTF node `matrix` (column-major)."""
    return [float(matrix[row][column]) for column in range(4) for row in range(4)]


def from_gltf(values: list[Any]) -> Matrix:
    """A glTF node `matrix` (column-major) as a row-major matrix."""
    return [[float(values[column * 4 + row]) for column in range(4)] for row in range(4)]


def matmul(a: Matrix, b: Matrix) -> Matrix:
    return [[sum(a[row][k] * b[k][column] for k in range(4)) for column in range(4)] for row in range(4)]


def transform_point(matrix: Matrix, point: Any) -> list[float]:
    x, y, z = (float(value) for value in point)
    return [matrix[row][0] * x + matrix[row][1] * y + matrix[row][2] * z + matrix[row][3] for row in range(3)]


def transform_direction(matrix: Matrix, vector: Any) -> list[float]:
    """`vector` through the matrix's linear part, normalized."""
    x, y, z = (float(value) for value in vector)
    out = [matrix[row][0] * x + matrix[row][1] * y + matrix[row][2] * z for row in range(3)]
    length = math.sqrt(sum(value * value for value in out)) or 1.0
    return [value / length for value in out]


def pose_matrix(pose: dict[str, Any] | None) -> Matrix:
    """A pose as the viewer applies it: translation · rotation · scale.

    `quaternion` is `[x, y, z, w]`; `euler` is radians in three.js's XYZ order; `scale` is a
    number or three numbers.
    """
    pose = pose or {}
    tx, ty, tz = (float(value) for value in pose.get("position", [0, 0, 0]))
    if "euler" in pose:
        ax, ay, az = (float(value) for value in pose["euler"])
        cx, sx, cy, sy, cz, sz = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay), math.cos(az), math.sin(az)
        rotation = [  # three.js Euler order XYZ: R = Rx · Ry · Rz
            [cy * cz, -cy * sz, sy],
            [cx * sz + sx * sy * cz, cx * cz - sx * sy * sz, -sx * cy],
            [sx * sz - cx * sy * cz, sx * cz + cx * sy * sz, cx * cy],
        ]
    else:
        x, y, z, w = (float(value) for value in pose.get("quaternion", [0, 0, 0, 1]))
        norm = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
        x, y, z, w = x / norm, y / norm, z / norm, w / norm
        rotation = [
            [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
            [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
            [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
        ]
    scale = pose.get("scale", [1, 1, 1])
    if isinstance(scale, (int, float)):
        scale = [scale] * 3
    sx_, sy_, sz_ = (float(value) for value in scale)
    return [
        [rotation[0][0] * sx_, rotation[0][1] * sy_, rotation[0][2] * sz_, tx],
        [rotation[1][0] * sx_, rotation[1][1] * sy_, rotation[1][2] * sz_, ty],
        [rotation[2][0] * sx_, rotation[2][1] * sy_, rotation[2][2] * sz_, tz],
        [0.0, 0.0, 0.0, 1.0],
    ]


def gltf_node_matrix(node: dict[str, Any]) -> Matrix:
    """A glTF node's local matrix: its `matrix`, else translation · rotation · scale."""
    if "matrix" in node:
        return from_gltf(node["matrix"])
    return pose_matrix({"position": node.get("translation", [0, 0, 0]),
                        "quaternion": node.get("rotation", [0, 0, 0, 1]),
                        "scale": node.get("scale", [1, 1, 1])})


def gltf_world_matrices(document: dict[str, Any]) -> dict[int, Matrix]:
    """Each node's matrix to the glTF scene root, for the nodes the default scene reaches."""
    nodes = document.get("nodes", [])
    scenes = document.get("scenes") or [{"nodes": []}]
    scene = scenes[document.get("scene", 0)]
    out: dict[int, Matrix] = {}
    stack = [(index, identity()) for index in scene.get("nodes", [])]
    while stack:
        index, parent = stack.pop()
        if index in out:
            continue
        out[index] = matmul(parent, gltf_node_matrix(nodes[index]))
        stack.extend((child, out[index]) for child in nodes[index].get("children", []))
    return out
