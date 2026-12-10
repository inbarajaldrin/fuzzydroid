"""The small URDF that examples/articulated-joint-animation.json names, written when needed.

The skill ships no model files, so tests and the acceptance run write this primitive-only robot
beside a copy of the example spec.
"""

from __future__ import annotations

import shutil
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "articulated-joint-animation.json"

URDF = """<?xml version="1.0"?>
<robot name="joint_animation_example">
  <link name="base">
    <visual><geometry><cylinder radius="0.04" length="0.02"/></geometry></visual>
  </link>
  <link name="carriage">
    <visual><origin xyz="0 0 0.01"/><geometry><box size="0.03 0.03 0.02"/></geometry></visual>
  </link>
  <link name="output">
    <visual><origin xyz="0.025 0 0.006"/><geometry><box size="0.05 0.012 0.012"/></geometry></visual>
  </link>
  <joint name="carriage_slide" type="prismatic">
    <parent link="base"/>
    <child link="carriage"/>
    <origin xyz="0 0 0.01"/>
    <axis xyz="1 0 0"/>
    <limit lower="0" upper="0.05" effort="10" velocity="0.1"/>
  </joint>
  <joint name="output_spin" type="continuous">
    <parent link="carriage"/>
    <child link="output"/>
    <origin xyz="0 0 0.02"/>
    <axis xyz="0 0 1"/>
  </joint>
</robot>
"""


def write_example(directory: Path) -> Path:
    """Copy the example spec into `directory` with its URDF beside it; return the spec path."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "articulated-joint-animation.urdf").write_text(URDF, encoding="utf-8")
    return Path(shutil.copy2(EXAMPLE, directory / EXAMPLE.name))
