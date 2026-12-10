#!/usr/bin/env python3
"""Assert standalone purity and absence of shipped model/catalog files."""

from __future__ import annotations

import os
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
FORBIDDEN = tuple(
    token.strip().lower()
    for token in os.environ.get("ROBO_RENDER_FORBIDDEN_TOKENS", "").split(",")
    if token.strip()
)
MODEL_SUFFIXES = {".glb", ".gltf", ".stl", ".obj", ".dae", ".step", ".stp", ".urdf", ".usd", ".usda", ".usdc", ".usdz"}


def main() -> int:
    checked = 0
    for path in ROOT.rglob("*"):
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        if path.suffix.lower() in MODEL_SUFFIXES:
            raise AssertionError(f"Shipped model/catalog asset is forbidden: {path.relative_to(ROOT)}")
        data = path.read_bytes().lower()
        for token in FORBIDDEN:
            if token.encode() in data:
                raise AssertionError(f"Forbidden project token {token!r} in {path.relative_to(ROOT)}")
        checked += 1
    template = (ROOT / "assets" / "viewer-template.html").read_text(encoding="utf-8")
    if 'src="http://' in template or 'src="https://' in template:
        raise AssertionError("Viewer template contains a network script dependency")
    print(f"purity: PASS ({checked} shipped files scanned, 0 models/catalog assets)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
