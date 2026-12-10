#!/usr/bin/env python3
"""Check an emitted viewer tree, relative references, scripts, and normalized spec."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
from privacy import assert_no_source_paths  # noqa: E402
from scene_spec import load_json, validate_spec  # noqa: E402


class Scripts(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sources: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script":
            source = dict(attrs).get("src")
            if source:
                self.sources.append(source)


def asset_uris(spec: object) -> list[str]:
    result = []
    if isinstance(spec, dict):
        if spec.get("kind") == "urdf" and isinstance(spec.get("urdf"), str):
            root = ET.fromstring(spec["urdf"])
            result.extend(
                mesh.attrib["filename"]
                for mesh in root.iter("mesh")
                if "filename" in mesh.attrib
            )
        for key, value in spec.items():
            if key == "uri" and isinstance(value, str):
                result.append(value)
            result.extend(asset_uris(value))
    elif isinstance(spec, list):
        for value in spec:
            result.extend(asset_uris(value))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    page = output / "index.html"
    emitted_path = output / "assets" / "scene-spec.json"
    if not page.is_file() or not emitted_path.is_file():
        raise AssertionError("output must contain index.html and assets/scene-spec.json")
    emitted = validate_spec(load_json(emitted_path), emitted=True)
    assert_no_source_paths(emitted)
    parser_html = Scripts()
    parser_html.feed(page.read_text(encoding="utf-8"))
    for source in parser_html.sources:
        if "://" in source or source.startswith("/") or ".." in Path(source).parts:
            raise AssertionError(f"script source is not a safe relative path: {source}")
        if not (output / source).is_file():
            raise AssertionError(f"missing script asset: {source}")
    model_uris = sorted(set(asset_uris(emitted)))
    for uri in model_uris:
        if "://" in uri or uri.startswith("/") or ".." in Path(uri).parts:
            raise AssertionError(f"model URI is not a safe relative path: {uri}")
        if not (output / uri).is_file():
            raise AssertionError(f"missing model asset: {uri}")
    node_runtime = shutil.which("node")
    if node_runtime:
        for script in parser_html.sources:
            result = subprocess.run([node_runtime, "--check", str(output / script)], capture_output=True, text=True, timeout=120)
            if result.returncode:
                raise AssertionError(result.stderr)
    print(json.dumps({
        "outputCheck": "PASS",
        "lens": emitted["lens"],
        "scripts": len(parser_html.sources),
        "models": len(model_uris),
        "files": len([path for path in output.rglob("*") if path.is_file()]),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
