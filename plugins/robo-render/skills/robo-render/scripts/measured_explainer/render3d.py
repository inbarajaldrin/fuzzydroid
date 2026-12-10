#!/usr/bin/env python3
"""Offscreen flat-shaded 3-D views for the measured explainer.

Deliberately matplotlib, not a GPU renderer: an explainer must build on a headless box with no
display and no driver, and these views are context for the measured 2-D figures, not the
argument. For the viewer's own lit, z-buffered look, `viewer.viewer_still` captures one.

matplotlib's 3-D axis has NO z-buffer; it painter-sorts whole collections. Three consequences
are baked in here rather than left to be rediscovered:

  * every part goes into ONE Poly3DCollection, so triangles from different parts sort against
    each other. Per-part collections mis-occlude at their intersections.
  * faces stay opaque. Transparency makes any remaining sort error obvious and ugly.
  * annotations are drawn as 2-D overlays AFTER the render (see `to_figure_xy`), because text
    added to a 3-D axis cannot be sorted against geometry at all.

Shading is two-sided (|n·l|). Tessellated triangle winding is often not uniformly outward, and a
signed Lambert term then shades one flat face in two tones, which reads as a modelling error
that is not there.

Reference: references/measured-explainer.md.
"""

from __future__ import annotations

from typing import Sequence

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
from mpl_toolkits.mplot3d.art3d import Poly3DCollection
from mpl_toolkits.mplot3d import proj3d

from .style import P, role_colour


def shade(colour: str, normals: np.ndarray, *, light=(0.35, -0.72, 0.60),
          ambient: float = 0.42) -> np.ndarray:
    c = np.array(matplotlib.colors.to_rgb(colour))
    l = np.asarray(light, float)
    l = l / np.linalg.norm(l)
    lam = np.abs(normals @ l)          # two-sided; see the module docstring
    f = ambient + (1 - ambient) * lam
    return np.clip(c[None, :] * f[:, None], 0, 1)


def draw(ax, placed: Sequence, *, elev: float = 13, azim: float = -58,
         colours: dict[str, str] | None = None) -> np.ndarray:
    """Render every Placed part into one sorted collection. Returns all triangles."""
    colours = colours or {}
    polys, facecols = [], []
    for p_ in placed:
        tri = p_.verts[p_.tris]
        n = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
        ln = np.linalg.norm(n, axis=1, keepdims=True)
        n = n / np.where(ln == 0, 1, ln)
        colour = colours.get(p_.key) or role_colour(p_.colour_role)
        polys.append(tri)
        facecols.append(shade(colour, n))
    tri = np.concatenate(polys)
    coll = Poly3DCollection(tri, facecolors=np.concatenate(facecols), linewidths=0.0,
                            edgecolors="none")
    coll.set_sort_zpos(None)
    ax.add_collection3d(coll)
    ax.view_init(elev=elev, azim=azim)
    ax.set_proj_type("ortho")   # a fixed orthographic camera; no perspective drift in a clip
    return tri


def frame_axes(ax, tri: np.ndarray, *, pad: float = 0.004) -> None:
    """Cube the view around the geometry.

    For an animation, pass the triangles of the WIDEST frame (usually fully exploded) every
    time, so the camera does not drift while the part moves.
    """
    pts = tri.reshape(-1, 3)
    lo, hi = pts.min(0) - pad, pts.max(0) + pad
    c, r = 0.5 * (lo + hi), 0.5 * (hi - lo).max()
    ax.set_xlim(c[0] - r, c[0] + r)
    ax.set_ylim(c[1] - r, c[1] + r)
    ax.set_zlim(c[2] - r, c[2] + r)
    ax.set_box_aspect((1, 1, 1))
    ax.set_axis_off()


def to_figure_xy(ax, fig, point: Sequence[float]) -> tuple[float, float]:
    """Project a world point to figure coordinates, for a 2-D overlay after the render."""
    x, y, _ = proj3d.proj_transform(point[0], point[1], point[2], ax.get_proj())
    return tuple(fig.transFigure.inverted().transform(ax.transData.transform((x, y))))


def callout(fig, at: tuple[float, float], text: str, colour: str,
            tip: tuple[float, float], ha: str = "left") -> None:
    """A boxed label with a leader, in figure coordinates, drawn over the 3-D render."""
    fig.text(at[0], at[1], text, fontsize=9.5, color=colour, ha=ha, va="center",
             fontweight="bold", linespacing=1.5, zorder=10,
             bbox=dict(boxstyle="round,pad=0.42", fc=P.paper, ec=colour, lw=1.1))
    anchor = at[0] + (0.004 if ha == "left" else -0.004)
    fig.add_artist(plt.Line2D([anchor, tip[0]], [at[1], tip[1]],
                              transform=fig.transFigure, color=colour, lw=1.1, zorder=4))
