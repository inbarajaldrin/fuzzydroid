#!/usr/bin/env python3
"""Viewer stills and clips for the explainer, with the camera that took them.

`viewer_still` and `viewer_clip` build a robo-render viewer from the explainer's placed parts
(and its fact sheet, through the `measurements` mod), capture it with scripts/capture.py, and
return the media with a `Projector`: the capture receipt's camera matrices and viewport, so a
3-D point lands on the pixel the viewer drew it at. A callout placed through it is registered,
not placed by eye. `annotate` draws callouts onto a still. A `ViewerShot` is a figure reference:
`section.figure(shot, caption)` embeds its media. Shots taken through one
`capture.CaptureSession` (an `ExplainerPage` keeps one) share one Chrome.

The parts' coordinates are in the explainer's own frame; `Frame(units, up_axis, pose)` is how the
viewer places them (the same transform the measurement producers use), so a fact sheet measured
in that frame binds to these parts by their keys.

matplotlib's `render3d` stays the other way to draw context: no browser, no GPU, coarser
occlusion. Pick per figure.

Reference: references/measured-explainer.md, references/capture.md.
"""

from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Mapping, Sequence

import numpy as np

from errors import refuse
from glb import mesh_glb

from .factsheet import FactSheet
from .geometry import Frame, Placed
from .style import role_colour

CAMERA_ID = "explainer"
STAGE = "explainer-viewer"


class Projector:
    """Normalized-world point → image pixel, from one pane's captured camera.

    Pixel (0, 0) is the top-left corner of the image; pixel centres sit at +0.5. Points behind the
    camera project to NaN.
    """

    def __init__(self, camera: Mapping[str, Any], dpr: float, frame: Frame | None = None) -> None:
        if not camera or "view" not in camera or "projection" not in camera:
            refuse("CAPTURE_FAILED", STAGE, "The capture receipt carries no camera matrices.",
                   "Capture with a robo-render whose capture mod records them.")
        self.view = np.asarray(camera["view"], float).reshape(4, 4)
        self.projection = np.asarray(camera["projection"], float).reshape(4, 4)
        self.rect = np.asarray(camera["rect"], float)
        self.dpr = float(dpr)
        self.frame = frame or Frame()

    def world(self, points: Any) -> np.ndarray:
        """Pixels of points in the viewer's normalized world (metres, Y up)."""
        p = np.atleast_2d(np.asarray(points, float))
        clip = np.column_stack([p, np.ones(len(p))]) @ (self.projection @ self.view).T
        with np.errstate(divide="ignore", invalid="ignore"):
            ndc = clip[:, :3] / clip[:, 3:4]
        x, y, w, h = self.rect
        pixels = np.column_stack([(x + (ndc[:, 0] + 1) / 2 * w) * self.dpr, (y + (1 - ndc[:, 1]) / 2 * h) * self.dpr])
        pixels[clip[:, 3] <= 0] = np.nan
        return pixels

    def __call__(self, points: Any) -> np.ndarray:
        """Pixels of points in the parts' own frame."""
        return self.world(self.frame.world(points))


@dataclass
class ViewerShot:
    media: Path
    receipt: dict[str, Any]
    viewer: Path
    projector: Projector
    frame: Frame
    factsheet_sha256: str | None = None

    def project(self, points: Any, *, frame: str = "source") -> np.ndarray:
        """`frame="source"` for the parts' coordinates, `"world"` for a fact sheet's drawings."""
        if frame not in {"source", "world"}:
            refuse("PAGE_INVALID", STAGE, f"Unknown frame {frame!r}.", "Use source or world.")
        return self.projector(points) if frame == "source" else self.projector.world(points)

    def __fspath__(self) -> str:
        """A shot is a figure reference: `section.figure(shot, caption)` embeds its media."""
        return str(self.media)


def _spec(parts: Sequence[Placed], frame: Frame, *, colours: Mapping[str, str], camera: Mapping[str, Any] | None,
          title: str, factsheet: str | None, animations: list | None, extra: Mapping[str, Any] | None) -> dict:
    spec: dict[str, Any] = {"schemaVersion": 1, "title": title, "lens": "scene", "assets": []}
    for part in parts:
        asset = {"id": part.key, "path": f"parts/{part.key}.glb", "format": "glb", "units": frame.units,
                 "upAxis": frame.up_axis, "color": colours.get(part.key, role_colour(part.colour_role))}
        if frame.pose:
            asset["pose"] = frame.pose
        spec["assets"].append(asset)
    if camera is not None:
        position, target = frame.world([camera["position"], camera["target"]])
        preset = {"id": CAMERA_ID, "position": position.tolist(), "target": target.tolist(),
                  "fov": float(camera.get("fov", 35))}
        if "projection" in camera:
            preset["projection"] = camera["projection"]
        spec["views"] = [preset]
    if factsheet is not None:
        spec["mods"] = ["measurements"]
        spec["measurements"] = {"factsheet": factsheet}
    if animations:
        spec["animations"] = animations
    spec.update(extra or {})
    return spec


def build_viewer(parts: Sequence[Placed], *, out: Path, frame: Frame = Frame(), factsheet: FactSheet | Path | None = None,
                 camera: Mapping[str, Any] | None = None, colours: Mapping[str, str] | None = None,
                 title: str = "Measured explainer view", animations: list | None = None,
                 extra: Mapping[str, Any] | None = None) -> tuple[Path, str | None]:
    """A robo-render viewer of the placed parts at `out`; returns it and the packaged sheet's sha256.

    `camera` is `{position, target, fov?, projection?}` in the parts' frame. `extra` adds spec keys
    (mods, a `capture` default, a style). An earlier viewer at `out` is replaced.
    """
    from build_viewer import build

    keys = [part.key for part in parts]
    if len(set(keys)) != len(keys):
        refuse("PAGE_INVALID", STAGE, "Two placed parts share a key.", "Each part is one viewer asset, keyed by its key.")
    with tempfile.TemporaryDirectory(prefix="explainer-viewer-") as temporary:
        source = Path(temporary)
        (source / "parts").mkdir()
        for part in parts:
            (source / "parts" / f"{part.key}.glb").write_bytes(mesh_glb(part.verts, part.tris, name=part.key))
        sheet = None
        if isinstance(factsheet, FactSheet):
            (source / "facts").mkdir()
            factsheet.to_json(source / "facts" / "factsheet.json")
            sheet = "facts/factsheet.json"
        elif factsheet is not None:
            sheet = str(Path(factsheet).resolve())
        spec = _spec(parts, frame, colours=colours or {}, camera=camera, title=title, factsheet=sheet,
                     animations=animations, extra=extra)
        (source / "scene.json").write_text(json.dumps(spec, indent=1))
        emitted = build(source / "scene.json", Path(out), force=True)
    return Path(out).resolve(), (emitted.get("measurements") or {}).get("sha256")


def _shot(receipt: dict, out: Path, viewer: Path, frame: Frame, sha: str | None) -> ViewerShot:
    pane = receipt["view"]["panes"][0]
    recorded = (receipt["viewer"].get("measurements") or [{}])[0].get("sha256")
    if sha is not None and recorded != sha:
        refuse("CAPTURE_FAILED", STAGE, "The captured viewer does not carry the fact sheet that was packaged.",
               "Rebuild the viewer and capture again.")
    return ViewerShot(Path(out).resolve(), receipt, viewer, Projector(pane.get("camera"), receipt["view"]["dpr"], frame),
                      frame, sha)


@contextmanager
def _session(session: Any, backend: str | None) -> Iterator[Any]:
    """The caller's capture session, or one of its own for a single shot."""
    import capture

    if session is not None:
        if backend is not None and backend != session.backend:
            refuse("CAPTURE_INVALID", STAGE, f"The capture session draws with {session.backend}, not {backend}.",
                   "Leave backend out, or capture in a session of that backend.")
        yield session
        return
    with capture.CaptureSession(backend or "gpu") as own:
        yield own


def viewer_still(parts: Sequence[Placed], *, out: Path, frame: Frame = Frame(), factsheet: FactSheet | Path | None = None,
                 camera: Mapping[str, Any] | None = None, size: tuple[int, int] = (1280, 720), dpr: float = 1.0,
                 backend: str | None = None, time: float = 0.0, viewer: Path | None = None,
                 colours: Mapping[str, str] | None = None, title: str = "Measured explainer view",
                 animations: list | None = None, extra: Mapping[str, Any] | None = None,
                 session: Any = None) -> ViewerShot:
    """Build a viewer of the parts and capture one still (PNG or JPEG by `out`'s suffix).

    The viewer goes to `viewer` (default `<out stem>.viewer/` beside the still) so the page can
    link it. `session` is a `capture.CaptureSession` to take the shot in (one Chrome for many
    shots); without one the shot opens its own, drawing with `backend` (`gpu` by default, or
    `cpu`: SwiftShader, byte-stable on one machine).
    """
    import capture

    out = Path(out)
    viewer = Path(viewer or out.with_name(f"{out.stem}.viewer"))
    viewer, sha = build_viewer(parts, out=viewer, frame=frame, factsheet=factsheet, camera=camera, colours=colours,
                               title=title, animations=animations, extra=extra)
    shot = capture.Still(size=tuple(size), dpr=dpr, camera=CAMERA_ID if camera is not None else None, time=time)
    with _session(session, backend) as capturing:
        receipt = capturing.still(viewer, out, shot)
    return _shot(receipt, out, viewer, frame, sha)


def viewer_clip(parts: Sequence[Placed], *, out: Path, animations: list, frame: Frame = Frame(),
                factsheet: FactSheet | Path | None = None, camera: Mapping[str, Any] | None = None,
                size: tuple[int, int] = (1280, 720), dpr: float = 1.0, backend: str | None = None, fps: int = 30,
                start: float = 0.0, end: float | None = None, speed: float = 1.0, viewer: Path | None = None,
                colours: Mapping[str, str] | None = None, title: str = "Measured explainer clip",
                extra: Mapping[str, Any] | None = None, session: Any = None) -> ViewerShot:
    """Build a viewer whose parts move by `animations` (scene-spec pose tracks keyed by part key,
    in the viewer's world) and capture an MP4. The projector is the camera of the first frame; a
    clip whose camera moves says so in its receipt (`view.cameraMoved`) and is refused here.
    `session` and `backend` are as for `viewer_still`."""
    import capture

    out = Path(out)
    viewer = Path(viewer or out.with_name(f"{out.stem}.viewer"))
    viewer, sha = build_viewer(parts, out=viewer, frame=frame, factsheet=factsheet, camera=camera, colours=colours,
                               title=title, animations=animations, extra=extra)
    shot = capture.Clip(size=tuple(size), dpr=dpr, camera=CAMERA_ID if camera is not None else None, fps=fps,
                        start=start, end=end, speed=speed)
    with _session(session, backend) as capturing:
        receipt = capturing.clip(viewer, out, shot)
    if receipt["view"].get("cameraMoved"):
        refuse("CAPTURE_INVALID", STAGE, "The clip's camera moved, so one projector cannot place its callouts.",
               "Hold the camera still, or capture stills at the moments that need callouts.")
    return _shot(receipt, out, viewer, frame, sha)


@dataclass
class Callout:
    """A label pointing at a 3-D point. `frame` is `source` (the parts') or `world` (a fact sheet's)."""
    point: Sequence[float]
    text: str
    frame: str = "source"
    offset: tuple[float, float] = (40.0, -40.0)      # label position from the point, in pixels
    colour: str = "#1b1f24"
    marker: bool = True
    extra: dict = field(default_factory=dict)


def annotate(shot: ViewerShot, callouts: Sequence[Callout], *, out: Path, font_size: float = 12.0) -> Path:
    """Draw callouts onto the still at their projected pixels and write an image of the same size."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    if shot.media.suffix.lower() == ".mp4":
        refuse("PAGE_INVALID", STAGE, "annotate draws on stills.", "Annotate a still taken with the same camera.")
    image = plt.imread(str(shot.media))
    height, width = image.shape[:2]
    figure = plt.figure(figsize=(width / 100, height / 100), dpi=100)
    axes = figure.add_axes((0, 0, 1, 1))
    axes.imshow(image, extent=(0, width, height, 0), interpolation="nearest")
    axes.set_xlim(0, width)
    axes.set_ylim(height, 0)
    axes.axis("off")
    for callout in callouts:
        (x, y), = shot.project([callout.point], frame=callout.frame)
        if not np.isfinite([x, y]).all():
            refuse("PAGE_INVALID", STAGE, f"Callout {callout.text!r} points behind the camera.", "Move the camera or the point.")
        if callout.marker:
            axes.plot([x], [y], marker="o", markersize=4, color=callout.colour)
        axes.annotate(callout.text, xy=(x, y), xytext=(x + callout.offset[0], y + callout.offset[1]),
                      textcoords="data", fontsize=font_size, color=callout.colour,
                      arrowprops={"arrowstyle": "-", "color": callout.colour, "lw": 0.9}, **callout.extra)
    figure.savefig(str(out), dpi=100)
    plt.close(figure)
    return Path(out)
