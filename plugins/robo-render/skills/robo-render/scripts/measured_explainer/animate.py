#!/usr/bin/env python3
"""Short looping clips for the measured explainer: PNG frames plus ffmpeg.

Two clip shapes cover most measured arguments:

  Stages   -- a claim built in held steps. Each stage draws, then FREEZES long enough to read
              before the next appears. A continuously-morphing animation of a set-theoretic
              argument is unreadable; a slideshow with motion between stages is not.
  Playback -- a recorded motion replayed. Replay it at the timing the RECORD says, never eased
              for looks: easing a fixed-step drive misrepresents the mechanism, and the
              divergence between commanded and actual is often the point of the clip.

Both hold the final frame, because a looping clip that snaps back the instant it resolves never
lets the reader read the conclusion.

Everything is headless: matplotlib Agg frames, stitched by the system ffmpeg. No display, no
window, no GPU. Reference: references/measured-explainer.md.
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from errors import refuse


@dataclass
class Stage:
    """One held step of a staged argument.

    `build` gets (fig, t) where t runs 0->1 across the stage's motion frames and stays 1.0
    through its hold, so the same function draws both without a separate branch.
    """
    name: str
    frames: int
    hold: int
    build: Callable
    caption: str = ""


@dataclass
class Clip:
    """A sequence of stages rendered to an mp4."""
    out: Path
    fps: int = 30
    frame_dir: Path | None = None
    stages: list[Stage] = field(default_factory=list)

    def add(self, *stages: Stage) -> "Clip":
        self.stages.extend(stages)
        return self

    def total_frames(self) -> int:
        return sum(s.frames + s.hold for s in self.stages)


def _ffmpeg() -> str:
    exe = shutil.which("ffmpeg")
    if not exe:
        refuse("DEPENDENCY_MISSING", "explainer-clip", "ffmpeg is not on PATH.",
               "Install ffmpeg, or emit the figures without clips and say so on the page. Do not substitute an "
               "animated GIF silently -- its colour quantisation destroys thin annotation lines.")
    return exe


def encode(frame_dir: Path, out: Path, fps: int = 30, crf: int = 20) -> Path:
    """Stitch f%04d.png into a web-playable mp4.

    yuv420p and even dimensions are required by Safari and most embedded players; libx264 at
    crf 20 keeps thin dimension lines and small type legible.
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        _ffmpeg(), "-y", "-loglevel", "error", "-framerate", str(fps),
        "-i", str(frame_dir / "f%04d.png"),
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", str(crf),
        "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", str(out)], check=True)
    return out


def render_stages(clip: Clip, *, figsize=(11.2, 5.9), dpi: int = 115,
                  chrome: Callable | None = None, verbose: bool = True) -> Path:
    """Render every stage to frames and encode.

    `chrome` draws whatever is constant across the clip -- title, provenance line -- and gets
    (fig, stage, t).
    """
    import matplotlib.pyplot as plt

    frame_dir = clip.frame_dir or clip.out.parent / f"_frames_{clip.out.stem}"
    frame_dir.mkdir(parents=True, exist_ok=True)
    for f in frame_dir.glob("*.png"):
        f.unlink()

    i = 0
    for stage in clip.stages:
        for n in range(stage.frames + stage.hold):
            t = 1.0 if n >= max(stage.frames - 1, 1) else n / max(stage.frames - 1, 1)
            fig = plt.figure(figsize=figsize, dpi=dpi)
            stage.build(fig, t)
            if chrome is not None:
                chrome(fig, stage, t)
            fig.savefig(frame_dir / f"f{i:04d}.png", facecolor="white")
            plt.close(fig)
            i += 1
        if verbose:
            print(f"  stage {stage.name}: {stage.frames}+{stage.hold} frames")
    return encode(frame_dir, clip.out, clip.fps)


def render_playback(*, out: Path, build: Callable, frames: int, fps: int = 30,
                    hold: int = 45, figsize=(10.4, 5.4), dpi: int = 120,
                    frame_dir: Path | None = None, verbose: bool = True) -> Path:
    """Replay a recorded motion. `build(fig, i, frames)` draws one frame.

    Drive `build` from the RECORD's own clock -- step count, commanded speed, timestep -- so the
    clip inherits the mechanism's real timing rather than a pleasing one.
    """
    import matplotlib.pyplot as plt

    frame_dir = frame_dir or out.parent / f"_frames_{out.stem}"
    frame_dir.mkdir(parents=True, exist_ok=True)
    for f in frame_dir.glob("*.png"):
        f.unlink()

    for i in range(frames):
        fig = plt.figure(figsize=figsize, dpi=dpi)
        build(fig, i, frames)
        fig.savefig(frame_dir / f"f{i:04d}.png", facecolor="white")
        plt.close(fig)
        if verbose and i % 30 == 0:
            print(f"  frame {i}/{frames}")

    last = frame_dir / f"f{frames - 1:04d}.png"
    for k in range(hold):
        shutil.copy(last, frame_dir / f"f{frames + k:04d}.png")
    return encode(frame_dir, out, fps)


def probe(path: Path) -> dict:
    """Duration and dimensions of an encoded clip, for the report. Never guess these."""
    exe = shutil.which("ffprobe")
    if not exe:
        return {}
    q = subprocess.run(
        [exe, "-v", "error", "-show_entries", "format=duration",
         "-show_entries", "stream=width,height", "-of", "default=nw=1", str(path)],
        capture_output=True, text=True)
    d: dict[str, str] = {}
    for line in q.stdout.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            d[k] = v
    return d
