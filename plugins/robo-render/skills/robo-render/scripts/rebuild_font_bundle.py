"""Rebuild assets/robo-render-font.js: Inter, subset, as a script that registers it offline.

Reference: https://github.com/rsms/inter (Inter 4.1, SIL Open Font License 1.1)

Usage (authoring time only), with the fonttools and brotli releases TOOLS pins:
    uv run --no-project --with 'fonttools==<pin>' --with 'brotli==<pin>' \\
        python scripts/rebuild_font_bundle.py [--check] <Inter-4.1.zip>

<Inter-4.1.zip> is the release archive from https://github.com/rsms/inter/releases/tag/v4.1; the
script refuses any other file by its SHA-256 and reads InterVariable.ttf from it. It pins the
optical-size axis at its text size, keeps the weight axis, keeps Latin, punctuation and the few
symbols robo-render draws, and writes the woff2 bytes as base64 into a script that adds the face
to document.fonts. The font keeps the release's own timestamp, so the same archive and tool
versions give the same bytes; --check rebuilds in memory and fails unless the committed file
matches. A script, not an @font-face file URL: a viewer opened from disk (file://) may load
scripts beside it, never fonts.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import sys
import zipfile
from pathlib import Path

import brotli
import fontTools
from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "robo-render-font.js"
FAMILY = "Inter"
SOURCE_SHA256 = "9883fdd4a49d4fb66bd8177ba6625ef9a64aa45899767dde3d36aa425756b11e"  # Inter-4.1.zip
SOURCE_MEMBER = "InterVariable.ttf"
TOOLS = {"fonttools": ("4.69.1", fontTools.version), "brotli": ("1.2.1", brotli.__version__)}
# Basic Latin, Latin-1, Latin Extended-A, general punctuation, degree, minus, multiply, arrows.
UNICODES = "U+0020-007E,U+00A0-017F,U+2000-206F,U+2190-21FF,U+2212,U+00B0,U+00D7,U+2022,U+20AC"


def font_script(archive: Path) -> str:
    for name, (pinned, found) in TOOLS.items():
        if found != pinned:
            sys.exit(f"{name} {found} is installed; this build is pinned to {name}=={pinned}")
    raw = archive.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != SOURCE_SHA256:
        sys.exit(f"{archive} has SHA-256 {digest}; expected Inter-4.1.zip ({SOURCE_SHA256})")
    with zipfile.ZipFile(io.BytesIO(raw)) as zipped:
        font = TTFont(io.BytesIO(zipped.read(SOURCE_MEMBER)))
    options = subset.Options()
    options.layout_features = ["*"]
    options.name_IDs = ["*"]
    options.notdef_outline = True
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=subset.parse_unicodes(UNICODES))
    subsetter.subset(font)
    font = instancer.instantiateVariableFont(font, {"opsz": 14})
    font.recalcTimestamp = False
    buffer = io.BytesIO()
    font.flavor = "woff2"
    font.save(buffer)
    data = buffer.getvalue()
    encoded = base64.b64encode(data).decode("ascii")
    return (
        "/*\n"
        " * Inter 4.1 (https://github.com/rsms/inter), SIL Open Font License 1.1: assets/licenses/Inter-OFL.txt.\n"
        f" * A subset (Latin, punctuation, arrows), weight axis 100-900, optical size 14; woff2 SHA-256 {hashlib.sha256(data).hexdigest()}.\n"
        " * Rebuilt by scripts/rebuild_font_bundle.py. It adds the face to document.fonts and starts its load, so\n"
        " * the page and every canvas robo-render draws use the same letters on every machine, offline.\n"
        " */\n"
        "(() => {\n"
        f"  const bytes = Uint8Array.from(atob('{encoded}'), c => c.charCodeAt(0));\n"
        f"  const face = new FontFace({FAMILY!r}, bytes, {{ weight: '100 900', style: 'normal' }});\n"
        "  document.fonts.add(face);\n"
        "  face.load();\n"
        "})();\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("archive", type=Path, help="Inter-4.1.zip")
    parser.add_argument("--check", action="store_true", help="fail unless the committed file rebuilds byte for byte")
    args = parser.parse_args()
    script = font_script(args.archive)
    if args.check:
        if OUT.read_text(encoding="utf-8") != script:
            sys.exit(f"{OUT.name} differs from a rebuild of {args.archive.name}; run without --check")
        print(f"{OUT.name} rebuilds byte for byte.")
        return
    OUT.write_text(script, encoding="utf-8")
    print(f"{OUT.name}: script {OUT.stat().st_size} bytes")


if __name__ == "__main__":
    main()
