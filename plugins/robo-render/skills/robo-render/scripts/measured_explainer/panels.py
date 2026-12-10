#!/usr/bin/env python3
"""The four figures a measured explainer usually needs, with the numbers as parameters.

Each one carries exactly one claim:

  allowed_region()      the SET of states the geometry permits, against the test that judges it.
                        This is normally the money image: the argument reduced to one picture.
  clearance_panels()    N same-scale sections, so the reader compares fits by eye. Same scale is
                        the whole point -- separate scales silently destroy the comparison.
  frame_decomposition() one vector read in two coordinate frames, when the finding IS a frame
                        confusion. Shows the axis mapping and the movement direction apart,
                        because "the axis points at world -z" and "the part moved toward world
                        +z" are both true and easy to conflate.
  item_comparison()     every sibling item on the same axes, so "this one is anomalous" is shown
                        rather than asserted. Often the cheapest figure and the most persuasive.
  profile_vs_budget()   a measured 1-D profile against the BUDGETS that are supposed to bound it,
                        with the events that actually happened marked on the same axis. Use it
                        when the question is "did it fail where the budget said it would?" -- and
                        note that it is just as good at showing the answer is only NEARLY, which
                        is a different claim and must not be drawn as a hit.

Nothing here knows about any particular assembly. Reference:
references/measured-explainer.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

import numpy as np
import matplotlib.pyplot as plt
from matplotlib.patches import Circle, Rectangle, FancyArrowPatch

from .style import P, plain_axes, label_box, save


# --------------------------------------------------------------------------- constraints
@dataclass(frozen=True)
class Disc:
    """|offset| <= radius. A round hole on a round pin, a peg in a socket."""
    radius: float
    label: str = "radial limit"

    def mask(self, X, Y):
        return X ** 2 + Y ** 2 <= self.radius ** 2


@dataclass(frozen=True)
class Strip:
    """|offset along one axis| <= halfwidth. Two faces straddling a tab, a slot, a rail."""
    halfwidth: float
    axis: str = "x"
    label: str = "lateral limit"

    def mask(self, X, Y):
        v = X if self.axis == "x" else Y
        return np.abs(v) <= self.halfwidth


@dataclass(frozen=True)
class Box:
    """The test region: |component| <= halfwidth on each axis, independently.

    Drawn as the rectangle it actually is. A per-axis test is NOT a radius, and drawing it as a
    circle would misrepresent what the checker computes.
    """
    half_x: float
    half_y: float
    label: str = "test allowance"


def _intersection_polygon(constraints: Sequence, lim: float, n: int = 900):
    """Contour the intersection of arbitrary constraints on a grid.

    Grid-based on purpose: it accepts any constraint exposing mask(X, Y), so a caller can add a
    shape this module never anticipated without touching it.
    """
    g = np.linspace(-lim, lim, n)
    X, Y = np.meshgrid(g, g)
    m = np.ones_like(X, dtype=bool)
    for c in constraints:
        m &= c.mask(X, Y)
    return X, Y, m.astype(float)


def allowed_region(
    *,
    constraints: Sequence,
    test_box: Box | None = None,
    nominated: tuple[float, float] = (0.0, 0.0),
    recorded: tuple[float, float] | None = None,
    axis_labels: tuple[str, str] = ("left–right (mm)", "up–down (mm)"),
    title: str = "",
    footer: str = "",
    lim: float | None = None,
    dims: Sequence[tuple[str, str, float]] = (),
    out: str = "allowed-region.png",
):
    """The set of permitted states, the test region, and where the run landed.

    `dims` are extra callouts as (kind, text, value) with kind in {"width", "height"}.
    """
    if lim is None:
        span = [getattr(c, "radius", getattr(c, "halfwidth", 0.0)) for c in constraints]
        span.append(max(test_box.half_x, test_box.half_y) if test_box else 0.0)
        lim = 1.18 * max(span)

    fig, ax = plt.subplots(figsize=(9.4, 8.0))
    ax.axhline(0, lw=0.8, color=P.grid, zorder=0)
    ax.axvline(0, lw=0.8, color=P.grid, zorder=0)

    # each constraint outlined faintly, so the reader sees what is being intersected
    for c in constraints:
        if isinstance(c, Disc):
            ax.add_patch(Circle((0, 0), c.radius, fill=False, lw=1.6, ls=(0, (6, 4)),
                                ec=P.radial, zorder=3))
            ax.annotate(c.label, xy=(-c.radius * 0.71, c.radius * 0.71),
                        xytext=(-lim * 0.97, lim * 0.80), fontsize=9.4, color=P.radial,
                        fontweight="bold", ha="left", va="center", bbox=label_box(),
                        arrowprops=dict(arrowstyle="-", lw=1.0, color=P.radial))
        elif isinstance(c, Strip):
            if c.axis == "x":
                ax.add_patch(Rectangle((-c.halfwidth, -lim), 2 * c.halfwidth, 2 * lim,
                                       facecolor="#f3d9e3", alpha=0.75, ec="none", zorder=1))
            else:
                ax.add_patch(Rectangle((-lim, -c.halfwidth), 2 * lim, 2 * c.halfwidth,
                                       facecolor="#f3d9e3", alpha=0.75, ec="none", zorder=1))
            ax.text(c.halfwidth + lim * 0.04, -lim * 0.80, c.label, fontsize=9.0,
                    color="#a8547a", fontweight="bold", ha="left", va="bottom",
                    bbox=label_box())

    X, Y, m = _intersection_polygon(constraints, lim)
    ax.contourf(X, Y, m, levels=[0.5, 1.5], colors=[P.radial], alpha=0.85, zorder=4)
    ax.contour(X, Y, m, levels=[0.5], colors=[P.radial], linewidths=1.8, zorder=5)

    if test_box is not None:
        ax.add_patch(Rectangle((-test_box.half_x, -test_box.half_y),
                               2 * test_box.half_x, 2 * test_box.half_y, fill=False,
                               lw=2.2, ec=P.allowance, zorder=6))
        ax.annotate(test_box.label, xy=(-test_box.half_x, test_box.half_y * 0.55),
                    xytext=(-lim * 0.97, lim * 0.94), fontsize=9.4, color=P.allowance,
                    fontweight="bold", ha="left", va="center", bbox=label_box(),
                    arrowprops=dict(arrowstyle="-", lw=1.0, color=P.allowance))

    ax.plot([nominated[0]], [nominated[1]], marker="+", ms=14, mew=2.2, color=P.ink, zorder=8)
    ax.text(nominated[0] + lim * 0.12, nominated[1] - lim * 0.07, "nominated", fontsize=9.4,
            color=P.ink, ha="left", va="top", fontweight="bold", **{"bbox": label_box()})
    if recorded is not None:
        ax.plot([recorded[0]], [recorded[1]], marker="*", ms=22, color=P.landed,
                mec="white", mew=1.2, zorder=9)
        ax.annotate("where it landed", xy=recorded, xytext=(lim * 0.30, lim * 0.90),
                    fontsize=10.2, color=P.landed, fontweight="bold", ha="left",
                    va="center", bbox=label_box(),
                    arrowprops=dict(arrowstyle="-", lw=1.1, color=P.landed,
                                    connectionstyle="angle,angleA=0,angleB=90,rad=4"))

    for kind, text, value in dims:
        if kind == "width":
            y = -lim * 0.96
            ax.annotate("", xy=(-value / 2, y), xytext=(value / 2, y),
                        arrowprops=dict(arrowstyle="<|-|>", color=P.ink, lw=1.2,
                                        mutation_scale=8))
            ax.text(value / 2 + lim * 0.05, y, text, fontsize=9, color=P.ink,
                    ha="left", va="center", bbox=label_box())
        else:
            x = lim * 0.94
            ax.annotate("", xy=(x, -value / 2), xytext=(x, value / 2),
                        arrowprops=dict(arrowstyle="<|-|>", color=P.ink, lw=1.2,
                                        mutation_scale=8))
            ax.text(x - lim * 0.03, 0, text, fontsize=9, color=P.ink, ha="center",
                    va="center", rotation=90, bbox=label_box())

    ax.set_aspect("equal")
    ax.set_xlim(-lim, lim); ax.set_ylim(-lim, lim)
    ax.set_xlabel(axis_labels[0], fontsize=9.6, color=P.muted)
    ax.set_ylabel(axis_labels[1], fontsize=9.6, color=P.muted)
    ax.tick_params(labelsize=8.4, colors=P.muted)
    for s in ax.spines.values():
        s.set_color(P.rule)
    if title:
        ax.set_title(title, fontsize=13.4, fontweight="bold", color=P.ink, pad=14)
    if footer:
        fig.text(0.5, 0.028, footer, ha="center", va="center", fontsize=11,
                 fontweight="bold", color=P.ink)
        fig.subplots_adjust(top=0.93, bottom=0.11)
    return save(fig, out)


# --------------------------------------------------------------------------- clearance panels
@dataclass
class ClearancePanel:
    """One concentric-pair section: an outer bore around an inner pin, optionally off-centre."""
    heading: str
    outer_r: float
    inner_r: float
    subtitle: str = ""
    offset: tuple[float, float] = (0.0, 0.0)
    outer_colour: str | None = None
    callouts: list[tuple[tuple[float, float], str, str, tuple[float, float]]] = \
        field(default_factory=list)   # (tip, text, colour, text_xy)
    footnote: str = ""

    def narrowest(self) -> tuple[tuple[float, float], float]:
        """Midpoint and width of the thinnest part of the gap, for pointing a callout at it.

        The bore is drawn shifted by `offset` around a pin fixed at the origin, so the gap is
        thinnest on the side AWAY from the offset. Centred, every direction ties; +y is used.
        """
        ox, oy = self.offset
        shift = float(np.hypot(ox, oy))
        ux, uy = (-ox / shift, -oy / shift) if shift > 0 else (0.0, 1.0)
        width = self.outer_r - shift - self.inner_r
        along = self.inner_r + width / 2
        return (ux * along, uy * along), width


def clearance_panels(panels: Sequence[ClearancePanel], *, title: str = "",
                     lim: float | None = None, out: str = "clearance.png"):
    """N sections at ONE shared scale.

    Identical axis limits plus equal aspect in every panel is what makes the comparison honest.
    Do not let a panel autoscale: a 0.1 mm ring and a 1.2 mm ring drawn to fill equal boxes
    would look the same, which is the exact misreading the figure exists to prevent.
    """
    if lim is None:
        lim = 1.36 * max(p.outer_r + abs(p.offset[0]) + abs(p.offset[1]) for p in panels)

    fig, axes = plt.subplots(1, len(panels), figsize=(4.6 * len(panels), 5.9))
    if len(panels) == 1:
        axes = [axes]

    for ax, p_ in zip(axes, panels):
        th = np.linspace(0, 2 * np.pi, 600)
        ox, oy = p_.offset
        ec = p_.outer_colour or P.mover
        # fill the whole outer disc, then draw the inner one opaque on top, so the remaining
        # gap is exactly the real one even when the pair is off-centre
        ax.fill(ox + p_.outer_r * np.cos(th), oy + p_.outer_r * np.sin(th),
                color=P.gap, zorder=1)
        ax.add_patch(Circle((ox, oy), p_.outer_r, fill=False, lw=2.0, ec=ec, zorder=4))
        ax.add_patch(Circle((0, 0), p_.inner_r, facecolor=P.fixed_fill, ec=P.fixed,
                            lw=2.0, zorder=3))
        ax.plot([0], [0], marker="+", ms=10, mew=1.8, color=P.fixed, zorder=6)
        if (ox, oy) != (0.0, 0.0):
            ax.plot([ox], [oy], marker="+", ms=10, mew=1.8, color=ec, zorder=6)
            ax.add_patch(FancyArrowPatch((0, 0), (ox, oy), arrowstyle="-|>", lw=2.0,
                                         color=P.radial, mutation_scale=14, zorder=7))

        for tip, text, colour, at in p_.callouts:
            ax.annotate(text, xy=tip, xytext=at, fontsize=8.5, fontweight="bold",
                        color=colour, ha="left", va="center", linespacing=1.45, zorder=9,
                        arrowprops=dict(arrowstyle="-", lw=0.9, color=colour,
                                        shrinkA=3, shrinkB=1))
        if p_.footnote:
            ax.text(0, -lim + lim * 0.08, p_.footnote, ha="center", va="bottom",
                    fontsize=9.4, fontweight="bold", color=ec)

        ax.set_aspect("equal")
        ax.set_xlim(-lim, lim); ax.set_ylim(-lim, lim)
        plain_axes(ax)
        ax.set_title(p_.heading, fontsize=10.6, fontweight="bold", pad=9, color=P.ink)
        if p_.subtitle:
            ax.text(0.5, -0.035, p_.subtitle, transform=ax.transAxes, ha="center",
                    va="top", fontsize=8.5, color=P.muted, linespacing=1.45)

    if title:
        fig.suptitle(title, fontsize=13.0, fontweight="bold", y=0.985)
    fig.subplots_adjust(top=0.91, bottom=0.13, wspace=0.09)
    return save(fig, out)


# --------------------------------------------------------------------------- frame diagram
def frame_decomposition(
    *,
    rows: Sequence[tuple[str, str, str, str]],      # (local, world, meaning, role)
    sign_notes: dict[str, str] | None = None,       # local axis -> movement-direction note
    along: float,
    across: float,
    along_label: str = "along the axis",
    across_label: str = "across it",
    intro: str = "",
    conclusion: str = "",
    title: str = "",
    heading: str = "How the local axes map to the world",
    out: str = "frames.png",
):
    """One vector read in two frames.

    `rows` gives the AXIS mapping. `sign_notes` gives the MOVEMENT direction, which is the
    opposite sense whenever the recorded component is negative. Keeping them on separate lines
    is deliberate: collapsing them is the error this figure exists to correct.
    """
    sign_notes = sign_notes or {}
    fig = plt.figure(figsize=(13.4, 6.0))
    gs = fig.add_gridspec(1, 2, width_ratios=[1.06, 1.0], wspace=0.12)
    t = fig.add_subplot(gs[0, 0]); t.axis("off")
    v = fig.add_subplot(gs[0, 1])

    t.set_xlim(0, 1); t.set_ylim(0, 1)
    t.text(0.0, 0.97, heading, fontsize=12.0, fontweight="bold", va="top", color=P.ink)
    if intro:
        t.text(0.0, 0.895, intro, fontsize=9.6, va="top", color=P.muted, linespacing=1.65)

    y = 0.755
    for local, world, meaning, role in rows:
        note = sign_notes.get(local, "")
        colour = P.axial if role == "axial" else P.radial
        h = 0.175 if note else 0.125
        t.add_patch(Rectangle((0.0, y - h), 1.0, h - 0.018, transform=t.transAxes,
                              facecolor="#eefaf4" if role == "axial" else "#fdf2f6",
                              edgecolor=colour, lw=1.3, zorder=1))
        t.text(0.028, y - 0.055, local, fontsize=13.6, fontweight="bold", color=colour,
               va="center", family="DejaVu Sans Mono")
        t.text(0.215, y - 0.055, "→", fontsize=13, color=P.muted, va="center")
        t.text(0.275, y - 0.055, world, fontsize=13.6, fontweight="bold", color=P.ink,
               va="center", family="DejaVu Sans Mono")
        t.text(0.475, y - 0.055, "→", fontsize=13, color=P.muted, va="center")
        t.text(0.535, y - 0.055, meaning.upper(), fontsize=11.2, fontweight="bold",
               color=colour, va="center")
        if note:
            t.text(0.028, y - 0.126, note, fontsize=8.9, color=P.ink, va="center")
        y -= h + 0.012

    if conclusion:
        t.text(0.0, max(y, 0.02), conclusion, fontsize=10.6, va="top", color=P.ink,
               linespacing=1.7, fontweight="bold")

    # the movement, to scale: the axial leg then the resultant across it
    v.set_aspect("equal")
    span = max(abs(along), abs(across))
    v.set_xlim(-0.22 * span, 1.25 * span)
    v.set_ylim(-0.22 * span, 1.22 * span)
    plain_axes(v)
    v.plot([0], [0], marker="o", ms=9, color=P.ink, zorder=6)
    v.text(-0.04 * span, -0.06 * span, "nominated", fontsize=9.6, color=P.ink,
           ha="left", va="top", fontweight="bold")
    v.add_patch(FancyArrowPatch((0, 0), (abs(along), 0), arrowstyle="-|>", lw=2.8,
                                color=P.axial, mutation_scale=15, zorder=5))
    v.add_patch(FancyArrowPatch((abs(along), 0), (abs(along), across), arrowstyle="-|>",
                                lw=2.8, color=P.radial, mutation_scale=15, zorder=5))
    v.plot([abs(along)], [across], marker="*", ms=19, color=P.landed, mec="white",
           mew=1.1, zorder=7)
    v.annotate(f"{along_label}\n{abs(along):.5f}", xy=(abs(along) / 2, -0.01 * span),
               xytext=(0.24 * span, 0.26 * span), fontsize=9.8, color=P.axial,
               fontweight="bold", ha="left", va="top", linespacing=1.5,
               arrowprops=dict(arrowstyle="-", lw=1.0, color=P.axial))
    v.text(abs(along) + 0.07 * span, across / 2, f"{across_label}\n{across:.5f}",
           fontsize=10.6, color=P.radial, fontweight="bold", va="center", linespacing=1.5)
    if abs(along) > 0:
        v.text(0.52 * span, 0.08 * span, f"{across / abs(along):.0f}× longer",
               fontsize=9.2, color=P.muted, ha="left", va="bottom")
    if title:
        v.set_title(title, fontsize=11.8, fontweight="bold", pad=10)

    fig.subplots_adjust(top=0.90, bottom=0.05, left=0.04, right=0.975)
    return save(fig, out)


# --------------------------------------------------------------------------- profile vs budget
@dataclass(frozen=True)
class Budget:
    """A bound that is supposed to contain the profile. Drawn as a band from zero."""
    value: float
    label: str
    colour: str = P.allowance
    detail: str = ""


@dataclass(frozen=True)
class Event:
    """Something that happened, at a position on the profile's own axis."""
    x: float
    label: str
    colour: str = P.landed
    y: float | None = None          # None -> read the profile at x
    style: str = "line"             # "line" | "point"
    detail: str = ""
    text_xy: tuple[float, float] | None = None


def profile_at(profile: np.ndarray, x: float) -> float:
    """The profile's y at x, for a profile sampled with x ascending or descending.

    A profile whose x turns back on itself has more than one y at some x; reading one would be
    a guess, so that case asks for the event's `y` instead.
    """
    xs, ys = profile[:, 0], profile[:, 1]
    steps = np.diff(xs)
    if np.all(steps > 0):
        return float(np.interp(x, xs, ys))
    if np.all(steps < 0):
        return float(np.interp(x, xs[::-1], ys[::-1]))
    raise ValueError("profile x is not strictly monotonic, so an event's height there is "
                     "ambiguous; give the Event an explicit y")


def profile_vs_budget(
    *,
    profile: Sequence[Sequence[float]],
    budgets: Sequence[Budget] = (),
    events: Sequence[Event] = (),
    exact_points: Sequence[tuple[float, float, str]] = (),
    spans: Sequence[tuple[float, float, float, str, str]] = (),
    xlim: tuple[float, float] | None = None,
    ylim: tuple[float, float] | None = None,
    axis_labels: tuple[str, str] = ("", ""),
    title: str = "",
    footer: str = "",
    offscale_note: str = "",
    out: str = "profile.png",
):
    """The measured profile, the budgets that bound it, and the events on one axis.

    `profile` is (x, y) pairs, MEASURED. `exact_points` are the (x, y, label) that were queried
    exactly rather than read off the sampled curve -- they are drawn as rings on top, because a
    sampled curve interpolated between two samples is not a measurement and must not be
    dimensioned as one.

    `spans` are (x0, x1, y, text, colour), measured along the PROFILE'S OWN AXIS. Use one for
    any quantity that lives on that axis -- a shortfall, an overshoot, a lead time. Putting such
    a quantity on the curve instead silently claims the profile's y value for it, which it does
    not have: a part that stopped short is not sitting at the clearance its axial position
    implies, because whatever stopped it moved it off the axis too.

    Clipping the y range is normal here: the interesting part of a clearance profile is the last
    fraction of a millimetre, and an axis that fits the entry ramp flattens it to nothing. Say so
    with `offscale_note` rather than silently cropping.
    """
    prof = np.asarray(profile, float)
    fig, ax = plt.subplots(figsize=(11.6, 6.4))

    if xlim is None:
        xlim = (float(prof[:, 0].min()), float(prof[:, 0].max()))
    if ylim is None:
        ylim = (0.0, float(np.nanmax(prof[:, 1])) * 1.1)

    # budgets first, so the measured curve is drawn on top of them
    for b in sorted(budgets, key=lambda b: -b.value):
        ax.add_patch(Rectangle((xlim[0], 0.0), xlim[1] - xlim[0], b.value,
                               facecolor=b.colour, alpha=0.13, ec="none", zorder=1))
        ax.axhline(b.value, color=b.colour, lw=1.8, ls=(0, (7, 4)), zorder=4)
        ax.text(xlim[0] + 0.015 * (xlim[1] - xlim[0]), b.value + 0.012 * (ylim[1] - ylim[0]),
                b.label, fontsize=9.6, color=b.colour, fontweight="bold", ha="left",
                va="bottom", bbox=label_box(0.9), zorder=6)
        if b.detail:
            ax.text(xlim[0] + 0.015 * (xlim[1] - xlim[0]), b.value - 0.020 * (ylim[1] - ylim[0]),
                    b.detail, fontsize=8.6, color=b.colour, ha="left", va="top",
                    bbox=label_box(0.9), zorder=6)

    ax.plot(prof[:, 0], prof[:, 1], lw=2.6, color=P.axial, zorder=5,
            solid_capstyle="round")

    for pt in exact_points:
        x, y, lab = pt[0], pt[1], pt[2]
        dx, dy = (pt[3] if len(pt) > 3 else (0.0, 0.085 * (ylim[1] - ylim[0])))
        ha = "right" if dx < 0 else ("left" if dx > 0 else "center")
        ax.plot([x], [y], "o", ms=8.5, mfc="white", mec=P.axial, mew=2.0, zorder=8)
        if lab:
            ax.annotate(lab, xy=(x, y), xytext=(x + dx, y + dy), fontsize=9.0,
                        color=P.axial, ha=ha, va="bottom", bbox=label_box(0.92), zorder=9,
                        arrowprops=dict(arrowstyle="-", lw=0.9, color=P.axial, shrinkB=4))

    for e in events:
        y = e.y
        if y is None:
            y = profile_at(prof, e.x)
        if e.style == "line":
            ax.axvline(e.x, color=e.colour, lw=1.7, zorder=3, alpha=0.85)
        ax.plot([e.x], [y], marker="*", ms=20, color=e.colour, mec="white", mew=1.2, zorder=10)
        tx, ty = e.text_xy or (e.x, ylim[1] * 0.86)
        ax.annotate(e.label, xy=(e.x, y), xytext=(tx, ty), fontsize=10.0, color=e.colour,
                    fontweight="bold", ha="left", va="center", linespacing=1.45,
                    bbox=label_box(0.93), zorder=11,
                    arrowprops=dict(arrowstyle="-", lw=1.1, color=e.colour, shrinkB=6))
        if e.detail:
            ax.text(tx, ty - 0.075 * (ylim[1] - ylim[0]), e.detail, fontsize=8.8,
                    color=e.colour, ha="left", va="top", linespacing=1.45,
                    bbox=label_box(0.93), zorder=11)

    for x0, x1, y, text, colour in spans:
        ax.annotate("", xy=(x0, y), xytext=(x1, y),
                    arrowprops=dict(arrowstyle="<|-|>", color=colour, lw=1.6,
                                    mutation_scale=10), zorder=9)
        for xx in (x0, x1):
            ax.plot([xx, xx], [y - 0.018 * (ylim[1] - ylim[0]),
                               y + 0.018 * (ylim[1] - ylim[0])],
                    color=colour, lw=1.6, zorder=9)
        ax.text(0.5 * (x0 + x1), y + 0.028 * (ylim[1] - ylim[0]), text, fontsize=9.6,
                color=colour, fontweight="bold", ha="center", va="bottom",
                bbox=label_box(0.93), zorder=10, linespacing=1.4)

    if offscale_note:
        ax.annotate(offscale_note, xy=(prof[0, 0], ylim[1]), xytext=(0.055, 0.965),
                    textcoords="axes fraction", fontsize=8.8, color=P.muted, ha="left",
                    va="top", bbox=label_box(0.92), zorder=7,
                    arrowprops=dict(arrowstyle="-|>", lw=1.0, color=P.faint,
                                    mutation_scale=9))

    ax.set_xlim(*xlim); ax.set_ylim(*ylim)
    ax.set_xlabel(axis_labels[0], fontsize=10.0, color=P.muted)
    ax.set_ylabel(axis_labels[1], fontsize=10.0, color=P.muted)
    ax.tick_params(labelsize=8.8, colors=P.muted)
    ax.grid(color=P.grid, lw=0.85, zorder=0)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("bottom", "left"):
        ax.spines[s].set_color(P.rule)
    if title:
        ax.set_title(title, fontsize=13.6, fontweight="bold", color=P.ink, pad=14)
    if footer:
        fig.text(0.5, 0.012, footer, ha="center", va="bottom", fontsize=10.6,
                 fontweight="bold", color=P.ink, linespacing=1.5)
        fig.subplots_adjust(bottom=0.17)
    return save(fig, out)

# --------------------------------------------------------------------------- item comparison
def item_comparison(
    *,
    items: Sequence[str],
    left: dict,          # {"title","values","refs":[(x,label,colour)],"xlim","fmt"}
    right: dict,
    highlight: str | None = None,
    title: str = "",
    footer: str = "",
    out: str = "comparison.png",
):
    """Every sibling on the same two axes, so "this one is the outlier" is shown, not claimed.

    Usually the cheapest figure to build and the one that most reliably changes a reader's mind,
    because it answers "compared to what?" before the reader thinks to ask.
    """
    ys = np.arange(len(items))[::-1]
    fig, (a, b) = plt.subplots(1, 2, figsize=(13.2, 4.9), sharey=True,
                               gridspec_kw={"wspace": 0.08})

    for ax, spec, colour in ((a, left, P.axial), (b, right, P.radial)):
        for x, lab, c in spec.get("refs", []):
            ax.axvline(x, color=c, lw=1.4, ls=(0, (5, 3)))
            ax.text(x, len(items) - 0.30, lab, fontsize=8.8, color=c, ha="center",
                    va="bottom", fontweight="bold", linespacing=1.45)
        for name, val, y in zip(items, spec["values"], ys):
            hot = name == highlight
            ax.plot([0, val], [y, y], lw=2.4, color=colour, alpha=0.30, zorder=2)
            ax.plot([val], [y], "o", ms=12 if hot else 9, color=colour, zorder=4,
                    mec="white", mew=1.4)
            ax.text(val + spec.get("pad", 0.02) * spec["xlim"][1], y,
                    spec.get("fmt", "{:.5f}").format(val), fontsize=9, va="center",
                    color=colour, fontweight="bold" if hot else "normal",
                    family="DejaVu Sans Mono")
        ax.set_xlim(*spec["xlim"])
        ax.set_title(spec["title"], fontsize=11.4, fontweight="bold", pad=10, color=colour)
        ax.set_xlabel(spec.get("units", ""), fontsize=9, color=P.muted)
        ax.set_yticks(ys); ax.set_yticklabels(items, fontsize=10.4)
        ax.tick_params(axis="x", labelsize=8.5, colors=P.muted)
        for s in ("top", "right", "left"):
            ax.spines[s].set_visible(False)
        ax.spines["bottom"].set_color(P.rule)
        ax.set_ylim(-0.85, len(items) - 0.05)
        ax.grid(axis="x", color=P.grid, lw=0.9, zorder=0)

    if highlight:
        for lab in a.get_yticklabels():
            if lab.get_text() == highlight:
                lab.set_fontweight("bold"); lab.set_color(P.ink)

    fig.subplots_adjust(top=0.72)
    if title:
        fig.suptitle(title, fontsize=13.6, fontweight="bold", y=1.02)
    if footer:
        fig.text(0.5, -0.045, footer, ha="center", va="center", fontsize=10,
                 color=P.ink, linespacing=1.7)
    return save(fig, out)
