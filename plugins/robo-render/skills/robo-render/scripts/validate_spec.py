#!/usr/bin/env python3
"""Validate authoring or emitted robo-render scene-spec JSON.

An authoring spec is checked exactly as a build checks it: its mods resolved, every compare panel
loaded. An emitted spec is checked against the mod stack it lists, and for privacy.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from errors import run_guarded
from privacy import assert_no_source_paths
from scene_spec import load_json, prepare, validate_spec


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path)
    parser.add_argument("--emitted", action="store_true", help="Require compiled, path-free output form")
    args = parser.parse_args(argv)

    def action() -> int:
        path = args.spec.expanduser().resolve()
        if args.emitted:
            normalized = validate_spec(load_json(path), emitted=True)
            assert_no_source_paths(normalized)
            panels = len(normalized.get("panels", []))
        else:
            prepared = prepare(path)
            normalized, panels = prepared.root.spec, len(prepared.panels)
        print(json.dumps({
            "status": "valid",
            "schemaVersion": normalized["schemaVersion"],
            "lens": normalized["lens"],
            "assets": len(normalized.get("assets", [])),
            "panels": panels,
        }, ensure_ascii=False))
        return 0

    return run_guarded(action)


if __name__ == "__main__":
    raise SystemExit(main())
