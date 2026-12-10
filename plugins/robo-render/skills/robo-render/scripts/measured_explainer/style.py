#!/usr/bin/env python3
"""Palette and offscreen matplotlib setup for the measured explainer.

One colour grammar across every figure and clip, so a reader who learns "green is along the
axis, magenta is across it" on the first picture keeps that knowledge for the rest of the page.
Roles, not hues: callers name `AXIAL`/`RADIAL`/`FIXED`/`MOVER`, never a hex string.

Headless by construction -- the Agg backend is selected on import, before pyplot exists, so a
driver cannot accidentally open a window on a shared or composited desktop.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import matplotlib
matplotlib.use("Agg")          # must precede pyplot; no X11, ever
import matplotlib.pyplot as plt  # noqa: E402


@dataclass(frozen=True)
class Palette:
    ink: str = "#1b1f24"
    muted: str = "#6b7480"
    faint: str = "#9aa3ad"
    paper: str = "#ffffff"
    rule: str = "#dfe3e8"
    grid: str = "#eef1f4"

    # roles, not hues
    fixed: str = "#3d6fa5"      # the part held still
    mover: str = "#c9781f"      # the part that moves
    axial: str = "#0e7f57"      # anything along the motion axis
    radial: str = "#c81f52"     # anything across it
    allowance: str = "#5457c9"  # the test/acceptance region
    landed: str = "#8a6d3b"     # where the run actually ended up
    gap: str = "#f5d0a9"        # empty space between solids
    fixed_fill: str = "#dbe4f0"
    mover_fill: str = "#f6d9b4"


P = Palette()

# Drawn parts by role, the same in matplotlib context views (render3d) and viewer shots (viewer):
# lighter than the line palette because they are shaded surfaces.
ROLE_COLOUR = {"fixed": "#7ba3cc", "mover": "#e8963c", "context": "#b8c2cc", "muted": "#c8ccd2"}


def role_colour(role: str) -> str:
    """A part's surface colour by role; an unknown role draws as context."""
    return ROLE_COLOUR.get(role, ROLE_COLOUR["context"])


def apply(dpi: int = 170, base_size: float = 9.0) -> None:
    """Set the rc params every figure in a bundle shares."""
    plt.rcParams.update({
        "font.family": "DejaVu Sans",
        "font.size": base_size,
        "axes.edgecolor": P.ink,
        "text.color": P.ink,
        "axes.labelcolor": P.ink,
        "xtick.color": P.ink,
        "ytick.color": P.ink,
        "figure.facecolor": P.paper,
        "savefig.facecolor": P.paper,
        "savefig.dpi": dpi,
    })


def plain_axes(ax, *, spines: bool = True) -> None:
    """Strip ticks and soften the frame -- the default for a drawing, not a chart."""
    ax.set_xticks([]); ax.set_yticks([])
    for s in ax.spines.values():
        s.set_visible(spines)
        s.set_color(P.rule)


def label_box(alpha: float = 0.88) -> dict:
    """White backing for a label that must sit on top of geometry and stay readable."""
    return dict(fc=P.paper, ec="none", alpha=alpha, pad=2.0)


def save(fig, path: str | Path, *, pad: float = 0.12) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(p, bbox_inches="tight", pad_inches=pad)
    plt.close(fig)
    return p
