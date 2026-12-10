#!/usr/bin/env python3
"""Assemble the explainer page, in both variants, and ship it.

TWO variants, always, because they fail in opposite directions:

  folder      index.html with out/ beside it. Clips are real files, so <video> plays everywhere.
              This is the one to open for the reader.
  single file everything base64-inlined. Survives being emailed or dropped anywhere, but Safari
              will not reliably play a video from a `data:` URI -- it cannot range-request one,
              so the clip may show a dead frame while every image renders fine.

Ship both and say which is which. Shipping only the single file looks tidier and silently loses
the clips for a Safari reader; shipping only the folder loses portability.

The page is deliberately plain semantic HTML with one inline stylesheet: no network at view
time, no build step, readable in ten years. A figure is placed by the reference its builder
returned (a path under the page folder, made relative when the page is written), so no caller
writes a figure path twice. A page that cannot be written honestly refuses with `PAGE_INVALID`.
Reference: references/measured-explainer.md.
"""

from __future__ import annotations

import base64
import html as _html
import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from errors import refuse

MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".svg": "image/svg+xml", ".mp4": "video/mp4", ".webm": "video/webm"}
VIDEO_SUFFIXES = {".mp4", ".webm"}
STAGE = "explainer-page"


def _refuse(reason: str, remedy: str = "") -> None:
    refuse("PAGE_INVALID", STAGE, reason, remedy)


# --------------------------------------------------------------------------- blocks
@dataclass
class Section:
    kicker: str
    heading: str
    blocks: list = field(default_factory=list)

    def p(self, text: str) -> "Section":
        self.blocks.append(("p", text)); return self

    def figure(self, media: str | os.PathLike[str], caption: str, alt: str = "", video: bool | None = None,
               loop: bool = True) -> "Section":
        """Show a figure. `media` is the reference a figure builder returned (a panel's PNG, a
        clip, a viewer shot): a path under the page folder, placed relative to the page when it
        is written. A string is used as the src exactly as written. `video` follows the suffix
        (.mp4, .webm) unless given.

        `loop=False` for a recorded PLAYBACK.

        A looping clip of a deterministic record reads as an illustrative animation rather than
        a replay of measured data, and it also snatches the conclusion away the instant the
        reader reaches it. Staged clips may loop; recordings should not.
        """
        if video is None:
            video = Path(os.fspath(media)).suffix.lower() in VIDEO_SUFFIXES
        self.blocks.append(("video" if video else "img", (media, caption, alt, loop)))
        return self

    def table(self, spec: dict, heading: str = "") -> "Section":
        self.blocks.append(("table", (spec, heading))); return self

    def callout(self, heading: str, text: str, tone: str = "key") -> "Section":
        self.blocks.append(("callout", (heading, text, tone))); return self

    def question(self, heading: str, text: str) -> "Section":
        self.blocks.append(("question", (heading, text))); return self

    def note(self, text: str) -> "Section":
        self.blocks.append(("note", text)); return self


@dataclass
class Page:
    """The whole document. `title` is the browser tab; `headline` is the argument's claim."""
    title: str
    headline: str
    standfirst: str
    meta: str = ""
    analogy: str = ""
    sections: list[Section] = field(default_factory=list)

    def section(self, kicker: str, heading: str) -> Section:
        s = Section(kicker, heading)
        self.sections.append(s)
        return s


_CSS = """
:root{--ink:#1b1f24;--muted:#6b7480;--faint:#9aa3ad;--paper:#fff;--wash:#f6f8fa;
--rule:#e2e6ea;--axial:#0e7f57;--radial:#c81f52;--band:#5457c9}
*{box-sizing:border-box}
body{margin:0;background:var(--wash);color:var(--ink);
font:16px/1.68 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif;
-webkit-font-smoothing:antialiased}
.page{max-width:1080px;margin:0 auto;padding:0 28px 120px}
header{padding:72px 0 40px;border-bottom:1px solid var(--rule)}
h1{font-size:38px;line-height:1.18;margin:0 0 18px;letter-spacing:-.018em}
.standfirst{font-size:19px;line-height:1.62;color:var(--muted);max-width:74ch;margin:0}
.analogy{margin:26px 0 0;padding:16px 22px;background:var(--paper);border:1px solid var(--rule);
border-left:4px solid var(--ink);border-radius:8px;font-size:18px;line-height:1.55;max-width:74ch}
.meta{margin-top:24px;font-size:13px;color:var(--faint);letter-spacing:.02em}
h2{font-size:26px;line-height:1.3;margin:66px 0 8px;letter-spacing:-.012em}
h2 .num{display:block;font-size:12px;letter-spacing:.16em;text-transform:uppercase;
color:var(--faint);margin-bottom:10px;font-weight:600}
h3{font-size:17px;margin:34px 0 8px}
p{margin:0 0 18px;max-width:74ch}
figure{margin:32px 0 34px;background:var(--paper);border:1px solid var(--rule);
border-radius:10px;overflow:hidden}
figure img,figure video{display:block;width:100%;height:auto;background:#fff}
figcaption{padding:16px 22px 18px;font-size:14px;line-height:1.62;color:var(--muted);
border-top:1px solid var(--rule);background:var(--paper)}
figcaption b{color:var(--ink)}
.tscroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;margin:24px 0 12px;font-size:14.5px;
background:var(--paper);border:1px solid var(--rule);border-radius:10px;overflow:hidden}
th,td{text-align:left;padding:10px 15px;border-bottom:1px solid var(--rule);vertical-align:top}
th{background:var(--wash);font-weight:600;font-size:12.5px;letter-spacing:.05em;
text-transform:uppercase;color:var(--muted)}
tr:last-child td{border-bottom:none}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;
font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13.5px;white-space:nowrap}
.callout{background:var(--paper);border:1px solid var(--rule);border-left:4px solid var(--ink);
border-radius:8px;padding:20px 24px;margin:30px 0}
.callout.key{border-left-color:var(--radial)}
.callout.ok{border-left-color:var(--axial)}
.callout h4{margin:0 0 10px;font-size:16px}
.callout p:last-child{margin-bottom:0}
.q{background:var(--paper);border:1px solid var(--rule);border-radius:10px;
padding:22px 26px;margin:20px 0}
.q .qh{font-size:17px;font-weight:650;margin:0 0 8px}
.q p{margin:0;color:var(--muted);font-size:15px}
.note{font-size:13px;color:var(--faint);margin:0 0 30px;max-width:74ch}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:13.5px;
background:#eef1f4;padding:1.5px 5px;border-radius:4px}
hr{border:none;border-top:1px solid var(--rule);margin:56px 0}
"""


def _table_html(spec: dict, heading: str) -> str:
    num = set(spec.get("numeric_columns", []))
    numeric = ' class="num"'
    head = "".join(
        f'<th{numeric if i in num else ""}>{_html.escape(str(h))}</th>'
        for i, h in enumerate(spec["head"]))
    rows = []
    for r in spec["rows"]:
        cells = "".join(
            f'<td{numeric if i in num else ""}>{_html.escape(str(c))}</td>'
            for i, c in enumerate(r))
        rows.append(f"<tr>{cells}</tr>")
    h3 = f"<h3>{_html.escape(heading)}</h3>" if heading else ""
    return (f'{h3}<div class="tscroll"><table><thead><tr>{head}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def _src(media: str | os.PathLike[str], root: Path | None) -> str:
    """A figure's src: a string as written, a path relative to the page's folder `root`."""
    if isinstance(media, str):
        return media
    path = Path(os.fspath(media)).resolve()
    if root is None:
        _refuse(f"figure {path.name} is a path, and the page has no folder to place it relative to",
                "write the page with write_folder or write_single_file")
    root = Path(root).resolve()
    if root not in path.parents:
        _refuse(f"figure {path.name} is outside the page's folder", "write figures under the page folder")
    return path.relative_to(root).as_posix()


def render(page: Page, root: Path | None = None) -> str:
    """Emit the page; `root` is the folder the page is written in, which figure paths are made
    relative to. Prose, headings and captions pass through as authored HTML; table heads and
    cells are data (usually a FactSheet's labels, values and sources) and are escaped."""
    out = [
        "<!DOCTYPE html>", '<html lang="en">', "<head>", '<meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_html.escape(page.title)}</title>", f"<style>{_CSS}</style>",
        "</head>", "<body>", '<div class="page">', "<header>",
        f"<h1>{page.headline}</h1>",
        f'<p class="standfirst">{page.standfirst}</p>',
    ]
    if page.analogy:
        out.append(f'<p class="analogy">{page.analogy}</p>')
    if page.meta:
        out.append(f'<p class="meta">{_html.escape(page.meta)}</p>')
    out.append("</header>")

    for s in page.sections:
        kicker = f'<span class="num">{_html.escape(s.kicker)}</span>' if s.kicker else ""
        out.append(f"<h2>{kicker}{s.heading}</h2>")
        for kind, payload in s.blocks:
            if kind == "p":
                out.append(f"<p>{payload}</p>")
            elif kind == "note":
                out.append(f'<p class="note">{payload}</p>')
            elif kind in ("img", "video"):
                reference, caption, alt, loop = payload
                src = _src(reference, root)
                media = (f'<img src="{_html.escape(src)}" alt="{_html.escape(alt)}">'
                         if kind == "img" else
                         f'<video src="{_html.escape(src)}" controls muted'
                         f'{" loop" if loop else ""} playsinline '
                         f'preload="metadata"></video>')
                out.append(f"<figure>{media}<figcaption>{caption}</figcaption></figure>")
            elif kind == "table":
                spec, heading = payload
                out.append(_table_html(spec, heading))
            elif kind == "callout":
                heading, text, tone = payload
                out.append(f'<div class="callout {tone}"><h4>{heading}</h4><p>{text}</p></div>')
            elif kind == "question":
                heading, text = payload
                out.append(f'<div class="q"><p class="qh">{heading}</p><p>{text}</p></div>')
    out += ["</div>", "</body>", "</html>"]
    return "\n".join(out)


# --------------------------------------------------------------------------- variants
def write_folder(page: Page, *, root: Path, assets: Path) -> Path:
    """index.html with the asset directory beside it. The variant to open."""
    root.mkdir(parents=True, exist_ok=True)
    dest = root / assets.name
    if dest.resolve() != assets.resolve():
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(assets, dest)
    index = root / "index.html"
    index.write_text(render(page, root))
    _verify(index, root)
    return index


def write_single_file(page: Page, *, out: Path, base: Path) -> Path:
    """Everything base64-inlined. Portable; video may not play in Safari."""
    doc = render(page, base)

    def inline(m: re.Match) -> str:
        attr, rel = m.group(1), m.group(2)
        p = (base / rel).resolve()
        if not p.is_file():
            _refuse(f"missing asset referenced by the page: {rel}")
        mime = MIME.get(p.suffix.lower())
        if mime is None:
            _refuse(f"no MIME type known for {p.suffix!r} ({rel})")
        return (f'{attr}="data:{mime};base64,'
                f'{base64.b64encode(p.read_bytes()).decode()}"')

    doc = re.sub(r'(src)="((?!data:|https?:)[^"]+)"', inline, doc)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc)
    return out


def _verify(index: Path, root: Path) -> None:
    missing = [rel for rel in re.findall(r'src="((?!data:|https?:)[^"]+)"', index.read_text())
               if not (root / rel).is_file()]
    if missing:
        _refuse(f"the page references assets that do not exist: {missing}.",
                "Fix the build before shipping; never ship a page with dead figures.")


# --------------------------------------------------------------------------- ship
_REMOTE_OPENERS = {"Darwin": "open", "Linux": "xdg-open"}


def _remote_path(path: str) -> str:
    """Quote a path for the remote shell, keeping a leading ~/ pointing at the remote home."""
    if path == "~":
        return '"$HOME"'
    if path.startswith("~/"):
        return '"$HOME"/' + shlex.quote(path[2:])
    return shlex.quote(path)


def ship(paths: Sequence[Path], *, host: str, remote_dir: str = "~/Downloads",
         open_path: str | None = None, opener: str | None = None) -> list[str]:
    """Copy to a host over ssh and optionally open one file there.

    Opening a file on someone's screen is an outward-facing act. Do it when the work was asked
    for and the destination named; otherwise hand back the local path and let them open it.

    `opener` is the remote command that opens a file. Left out, the host's `uname -s` picks
    `open` (macOS) or `xdg-open` (Linux); any other host is refused rather than guessed at.
    """
    sent = []
    for p in paths:
        flag = ["-r"] if p.is_dir() else []
        subprocess.run(["scp", "-q", *flag, str(p), f"{host}:{remote_dir}/"], check=True)
        sent.append(f"{host}:{remote_dir}/{p.name}")
    if open_path:
        if opener is None:
            probe = subprocess.run(["ssh", host, "uname -s"], capture_output=True, text=True)
            system = (probe.stdout or "").strip()
            opener = _REMOTE_OPENERS.get(system)
            if opener is None:
                _refuse(f"no known way to open a file on {host} (uname -s gave {system or 'nothing'!r}).",
                        "Pass opener= with the command that opens a file there, or hand back the copied path instead.")
        result = subprocess.run(["ssh", host, f"{shlex.quote(opener)} {_remote_path(open_path)}"],
                                capture_output=True, text=True)
        if result.returncode:
            _refuse(f"{opener} could not open {open_path} on {host}: "
                    f"{(result.stderr or '').strip() or f'exit {result.returncode}'}")
    return sent
