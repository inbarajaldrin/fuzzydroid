#!/usr/bin/env python3
"""Build an offline viewer directory from an authoring scene-spec.

The spec compiler (`scene_spec.prepare` / `compile_spec`) turns the spec into its emitted form;
this module writes the page around it: the viewer scripts, `index.html` and
`assets/scene-spec.json`, replacing the output folder in one step.

Reference: https://github.com/mikedh/trimesh
Reference: https://github.com/gkjohnson/urdf-loaders
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import mods as viewer_mods
from errors import refuse, run_guarded
from scene_spec import Prepared, compile_spec, prepare


SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = SKILL_ROOT / "assets" / "viewer-template.html"
CORE_JS = SKILL_ROOT / "assets" / "robo-render-core.js"
VIEWER_JS = SKILL_ROOT / "assets" / "robo-render-viewer.js"
TRACK_JS = SKILL_ROOT / "assets" / "robo-render-track.js"
VENDOR_JS = SKILL_ROOT / "assets" / "robo-render-vendor.iife.js"
FONT_JS = SKILL_ROOT / "assets" / "robo-render-font.js"   # the bundled typeface, so every machine draws the same letters
LICENSES = SKILL_ROOT / "assets" / "licenses"


def slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:64] or "robo-render"


def project_root(cwd: Path) -> Path:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            check=True,
            capture_output=True,
            text=True,
        )
        return Path(result.stdout.strip()).resolve()
    except (FileNotFoundError, subprocess.CalledProcessError):
        return cwd.resolve()


def default_output(title: str, cwd: Path) -> Path:
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return project_root(cwd) / ".local" / "html" / f"{slugify(title)}-{timestamp}"


def _check_replaceable(output: Path, source_path: Path) -> None:
    """--force may only replace an earlier robo-render output, never a folder holding other work."""
    if not output.is_dir():
        refuse("SPEC_INVALID", "output", f"Output exists and is not a directory: {output}")
    if source_path == output or output in source_path.parents:
        refuse("SPEC_INVALID", "output", "The output folder contains the source spec; --force would delete it.", "Choose a separate output directory.")
    if Path.cwd().resolve() == output or output in Path.cwd().resolve().parents:
        refuse("SPEC_INVALID", "output", "The output folder contains the current directory.", "Choose a separate output directory.")
    if any(output.iterdir()) and not ((output / "index.html").is_file() and (output / "assets" / "scene-spec.json").is_file()):
        refuse(
            "SPEC_INVALID",
            "output",
            f"--force only replaces an earlier robo-render output, and {output} is not one.",
            "Choose a new directory, or remove that folder yourself if it is really disposable.",
        )


def write_viewer(prepared: Prepared, output: Path, *, force: bool = False) -> dict[str, Any]:
    """Compile `prepared` and write the viewer into `output`; return the emitted spec."""
    output = output.expanduser().resolve()
    for required in (TEMPLATE, CORE_JS, VIEWER_JS, TRACK_JS, VENDOR_JS, FONT_JS):
        if not required.is_file():
            refuse("SOURCE_MISSING", "skill-assets", f"Required skill asset is missing: {required.name}")
    if not LICENSES.is_dir():
        refuse("SOURCE_MISSING", "skill-assets", f"Required skill asset is missing: {LICENSES.name}/")
    if output.exists() and not force:
        refuse("SPEC_INVALID", "output", f"Output already exists: {output}", "Choose a new directory or pass --force.")
    if output.exists():
        _check_replaceable(output, prepared.root.path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}.build-", dir=output.parent))
    try:
        assets = temporary / "assets"
        assets.mkdir()
        emitted = compile_spec(prepared, assets)
        shutil.copy2(VENDOR_JS, assets / VENDOR_JS.name)
        shutil.copy2(FONT_JS, assets / FONT_JS.name)
        shutil.copy2(TRACK_JS, assets / TRACK_JS.name)
        shutil.copy2(CORE_JS, assets / CORE_JS.name)
        shutil.copy2(VIEWER_JS, assets / VIEWER_JS.name)
        shutil.copytree(LICENSES, assets / "licenses")
        # Escape every markup-significant character: escaping only "</" lets "<!--<script" in a
        # title or label keep the HTML parser inside this script block and blank the page.
        serialized = (
            json.dumps(emitted, ensure_ascii=False, separators=(",", ":"))
            .replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
        )
        page = TEMPLATE.read_text(encoding="utf-8")
        page = page.replace("<!--__ROBO_RENDER_MOD_SCRIPTS__-->", viewer_mods.script_tags(emitted["mods"]), 1)
        page = page.replace("__ROBO_RENDER_TITLE__", html.escape(emitted["title"], quote=True), 1)
        page = page.replace("/*__SCENE_SPEC__*/", serialized, 1)
        if "/*__SCENE_SPEC__*/" in page or "__ROBO_RENDER_TITLE__" in page or "__ROBO_RENDER_MOD_SCRIPTS__" in page:
            refuse("CONVERSION_FAILED", "html-builder", "Viewer template markers were not filled exactly once.")
        (temporary / "index.html").write_text(page, encoding="utf-8")
        (assets / "scene-spec.json").write_text(json.dumps(emitted, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if output.exists():
            shutil.rmtree(output)
        os.replace(temporary, output)
        return emitted
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary)
        raise


def build(source_path: Path, output: Path, *, force: bool = False, lens_override: str | None = None) -> dict[str, Any]:
    """Build the viewer for the source spec at `source_path`; `lens_override` fixes an `auto` lens."""
    return write_viewer(prepare(source_path, lens_override), output, force=force)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build an interactive offline 3D showing.")
    parser.add_argument("spec", type=Path, help="Authoring scene-spec JSON")
    parser.add_argument("--out", type=Path, help="Output directory (contains index.html + assets/)")
    parser.add_argument("--force", action="store_true", help="Replace the output directory if it is an earlier robo-render output")
    parser.add_argument("--lens", choices=["scene", "articulated", "faces", "compare"],
                        help="Require this lens; the spec's own lens must be auto or the same")
    return parser.parse_args(argv)


def cli(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    def action() -> int:
        prepared = prepare(args.spec, args.lens)
        output = args.out or default_output(prepared.title, Path.cwd())
        emitted = write_viewer(prepared, output, force=args.force)
        output = output.expanduser().resolve()
        tree = sorted(str(path.relative_to(output)) for path in output.rglob("*") if path.is_file())
        print(json.dumps({
            "status": "built",
            "lens": emitted["lens"],
            "output": str(output),
            "index": str(output / "index.html"),
            "files": tree,
            "serve": f"cd {shlex.quote(str(output))} && python3 -m http.server 8000 --bind 127.0.0.1",
        }, ensure_ascii=False, indent=2))
        return 0

    return run_guarded(action)


def main(argv: list[str] | None = None) -> int:
    return cli(argv)


if __name__ == "__main__":
    raise SystemExit(main())
