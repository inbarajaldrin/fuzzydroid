#!/usr/bin/env python3
"""Stills, short videos and filmstrips of a built robo-render viewer, drawn by headless Chrome.

    python3 capture.py still VIEWER --out shot.png [--time T] [--camera ID]
    python3 capture.py video VIEWER --out clip.mp4 [--start S] [--end E] [--fps N] [--speed X]
    python3 capture.py filmstrip VIEWER --out strip.png --at 0 --at 1.5=Contact [--columns N]
    python3 capture.py check [MEDIA]

Every capture steps the viewer's timeline frame by frame (the built-in `capture` mod draws each
frame on demand) and screenshots the composited viewport, so HTML labels, leaders and the stage
background are in the image. Video frames go straight into ffmpeg (H.264, CRF 18, yuv420p,
BT.709). Each output gets `<name>.receipt.json` beside it. `check` with no file reports which
WebGL backends this machine has; with a file, it checks the file against its receipt.

From Python, a `CaptureSession` keeps one Chrome open across shots of any number of viewers,
each shot typed as a `Still`, `Clip` or `Filmstrip`; the command line is a session of one shot.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config_schema
from errors import RenderRefusal, refuse, run_guarded
from headless import (BACKENDS, Chrome, ChromeError, backend_flags, find_chrome, open_viewer, renderer_matches,
                      require_supported_platform)
from privacy import assert_no_source_paths

RECEIPT_VERSION = 1
DEFAULTS = {"width": 1280, "height": 720, "dpr": 1.0, "fps": 30}
JPEG_QUALITY = 95
CRF = 18
LOAD_TIMEOUT_S = 180.0
CALL_TIMEOUT_S = 120.0
TIME_EPSILON = 1e-9
STILL_SUFFIXES = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg"}
FRAME_FORMATS = ("png", "jpeg")
CAPTURE_SCHEMA_PATH = Path(__file__).resolve().parent.parent / "mods" / "capture" / "schema.json"

# One composited image of the panels, each with its caption and timeline time beneath it.
FILMSTRIP_JS = r"""(async (panels, layout) => {
  document.documentElement.style.background = '#ffffff';
  const body = document.body;
  body.style.cssText = 'margin:0;padding:' + layout.pad + 'px;display:inline-grid;gap:' + layout.gap + 'px;'
    + 'grid-template-columns:repeat(' + layout.columns + ',' + (layout.width + 2) + 'px);background:#ffffff;'
    + 'font:13px/1.35 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;color:#1f2933';
  const images = [];
  for (const panel of panels) {
    const figure = document.createElement('figure');
    figure.style.cssText = 'margin:0;display:grid;gap:6px;align-content:start';
    const image = new Image();
    image.src = 'data:image/' + panel.format + ';base64,' + panel.data;
    image.style.cssText = 'display:block;width:' + layout.width + 'px;height:' + layout.height + 'px;'
      + 'border:1px solid #d5dae0;box-sizing:content-box';
    images.push(image.decode());
    const caption = document.createElement('figcaption');
    const title = document.createElement('div');
    title.style.cssText = 'font-weight:650';
    title.textContent = panel.caption || '';
    const when = document.createElement('div');
    when.style.cssText = 'color:#6b7480;font-size:12px;font-variant-numeric:tabular-nums';
    when.textContent = 't = ' + panel.time.toFixed(2) + ' s';
    caption.append(...(panel.caption ? [title, when] : [when]));
    figure.append(image, caption);
    body.append(figure);
  }
  await Promise.all(images);
  const box = body.getBoundingClientRect();
  return [Math.ceil(box.width), Math.ceil(box.height)];
})"""

PROBE_JS = """(() => {
  const canvas = document.createElement('canvas');
  const gl = canvas.getContext('webgl2') || canvas.getContext('webgl');
  if (!gl) return null;
  const debug = gl.getExtension('WEBGL_debug_renderer_info');
  return {vendor: debug ? gl.getParameter(debug.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
          renderer: debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
          version: gl.getParameter(gl.VERSION)};
})()"""


# ---------------------------------------------------------------------------- small helpers


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def image_size(data: bytes) -> tuple[int, int] | None:
    """Pixel size of a PNG or baseline/progressive JPEG, from its header."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        return struct.unpack(">II", data[16:24])
    if data[:2] == b"\xff\xd8":
        index = 2
        while index + 9 < len(data):
            if data[index] != 0xFF:
                index += 1
                continue
            marker = data[index + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                index += 2
                continue
            length = struct.unpack(">H", data[index + 2:index + 4])[0]
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                height, width = struct.unpack(">HH", data[index + 5:index + 9])
                return width, height
            index += 2 + length
    return None


def receipt_path(media: Path) -> Path:
    return media.with_name(media.name + ".receipt.json")


def _tool(name: str, env: str) -> str | None:
    override = os.environ.get(env)
    return override if override and Path(override).is_file() else shutil.which(name)


def _round(value: float, places: int = 3) -> float:
    return round(float(value), places)


def _parse_size(text: str) -> tuple[int, int]:
    try:
        width, height = (int(part) for part in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("size is WIDTHxHEIGHT in CSS pixels, e.g. 1280x720") from None
    return width, height


def _parse_at(text: str) -> "Panel":
    time_text, _, caption = text.partition("=")
    try:
        moment = float(time_text)
    except ValueError:
        raise argparse.ArgumentTypeError("--at is TIME or TIME=CAPTION, e.g. 1.5=Contact") from None
    return Panel(moment, caption)


def _check_out(path: Path, suffixes: set[str], kind: str) -> Path:
    path = Path(path).expanduser().resolve()
    if path.suffix.lower() not in suffixes:
        refuse("CAPTURE_INVALID", "capture-args", f"A {kind} is written as {' or '.join(sorted(suffixes))}, not {path.name}.")
    if not path.parent.is_dir():
        refuse("CAPTURE_INVALID", "capture-args", f"The folder for {path.name} does not exist.")
    return path


# ---------------------------------------------------------------------------- the viewer


@dataclass
class Viewer:
    folder: Path
    spec: dict[str, Any]
    spec_bytes: bytes

    @classmethod
    def load(cls, folder: Path) -> "Viewer":
        folder = Path(folder).expanduser().resolve()
        spec_file = folder / "assets" / "scene-spec.json"
        if not (folder / "index.html").is_file() or not spec_file.is_file():
            refuse("CAPTURE_INVALID", "capture-viewer", f"{folder.name} is not a built viewer (index.html and assets/scene-spec.json).",
                   "Build one with build_viewer.py and pass its output folder.")
        data = spec_file.read_bytes()
        try:
            spec = json.loads(data)
        except json.JSONDecodeError as exc:
            refuse("CAPTURE_INVALID", "capture-viewer", f"assets/scene-spec.json is not JSON: {exc.msg}.")
        names = [item.get("name") for item in spec.get("mods", []) if isinstance(item, dict)]
        if "capture" not in names:
            refuse("CAPTURE_UNAVAILABLE", "capture-viewer", "This viewer was built without the capture mod.",
                   'Rebuild it without "-capture" in the spec\'s mods (or with a robo-render that ships capture).')
        return cls(folder, spec, data)

    def summary(self) -> dict[str, Any]:
        summary = {
            "folder": self.folder.name, "title": self.spec.get("title"), "lens": self.spec.get("lens"),
            "style": self.spec.get("style"), "specSha256": _sha256(self.spec_bytes),
            "mods": [item.get("name") for item in self.spec.get("mods", []) if isinstance(item, dict)],
        }
        scenes = [("scene", self.spec)] + [(panel.get("id"), panel.get("scene") or {})
                                           for panel in self.spec.get("panels", []) if isinstance(panel, dict)]
        sheets = [{"pane": pane, "document": config["document"], "sha256": config.get("sha256")}
                  for pane, scene in scenes
                  if isinstance(config := scene.get("measurements"), dict) and "document" in config]
        if sheets:
            summary["measurements"] = sheets
        return summary


# ---------------------------------------------------------------------------- what to capture


@dataclass(frozen=True)
class Shot:
    """How a shot frames the viewer. A field left None falls back to the viewer spec's `capture`
    config, then to DEFAULTS; the result is checked against the capture mod's schema."""

    size: tuple[int, int] | None = None     # CSS pixels, (width, height)
    dpr: float | None = None                # output pixels = size x dpr
    camera: str | None = None               # a camera preset id of the spec


@dataclass(frozen=True)
class Still(Shot):
    """One image (PNG or JPEG, by the output's suffix) at a timeline time."""

    time: float = 0.0


@dataclass(frozen=True)
class Clip(Shot):
    """An H.264 MP4 of the timeline from `start` to `end` (default: its end)."""

    fps: int | None = None
    start: float = 0.0
    end: float | None = None
    speed: float = 1.0                      # timeline seconds per video second
    frames: str = "png"                     # frame transfer format: png (lossless) or jpeg (q95, faster)
    keep_frames: Path | None = None         # also write every frame into this folder


@dataclass(frozen=True)
class Panel:
    time: float
    caption: str = ""


@dataclass(frozen=True)
class Filmstrip(Shot):
    """Panels at chosen times, captioned, in one PNG."""

    at: tuple[Panel, ...] = ()
    columns: int = 4
    panel_width: int | None = None          # CSS pixels (default: the capture width)


@dataclass
class Settings:
    """A shot's framing resolved against the viewer: what the capture actually uses."""

    backend: str
    width: int
    height: int
    dpr: float
    fps: int
    camera: str | None

    @property
    def pixels(self) -> tuple[int, int]:
        return round(self.width * self.dpr), round(self.height * self.dpr)


_capture_schema: dict[str, Any] | None = None


def capture_schema() -> dict[str, Any]:
    """The capture mod's config schema: the one statement of the size, DPR, fps and camera ranges."""
    global _capture_schema
    if _capture_schema is None:
        _capture_schema = json.loads(CAPTURE_SCHEMA_PATH.read_text(encoding="utf-8"))
    return _capture_schema


def _ranges() -> str:
    """The capture schema's ranges in words, for a refusal's remedy."""
    fields = capture_schema()["properties"]
    size, dpr, fps = fields["width"], fields["dpr"], fields["fps"]
    return (f"Sizes are {size['minimum']} to {size['maximum']} CSS pixels, dpr above {dpr['exclusiveMinimum']:g} "
            f"and at most {dpr['maximum']:g}, fps {fps['minimum']} to {fps['maximum']} (mods/capture/schema.json).")


def settings_for(shot: Shot, viewer: Viewer, backend: str) -> Settings:
    """The shot's own fields win over the spec's `capture` config, which wins over DEFAULTS."""
    config = viewer.spec.get("capture") if isinstance(viewer.spec.get("capture"), dict) else {}
    width, height = shot.size or (config.get("width", DEFAULTS["width"]), config.get("height", DEFAULTS["height"]))
    values = {
        "width": width, "height": height,
        "dpr": shot.dpr if shot.dpr is not None else config.get("dpr", DEFAULTS["dpr"]),
        "fps": getattr(shot, "fps", None) or config.get("fps", DEFAULTS["fps"]),
        "camera": shot.camera if shot.camera is not None else config.get("camera"),
    }
    problems = config_schema.errors({key: value for key, value in values.items() if value is not None},
                                    capture_schema(), "capture")
    if problems:
        refuse("CAPTURE_INVALID", "capture-args", "; ".join(problems) + ".", _ranges())
    return Settings(backend, int(width), int(height), float(values["dpr"]), int(values["fps"]), values["camera"] or None)


# ---------------------------------------------------------------------------- one viewer, loaded for capture


def _places_alike(a: list[dict[str, Any] | None] | None, b: list[dict[str, Any] | None] | None) -> bool:
    """Whether two frames' cameras place every point on the same pixel: the same canvas rect, view
    matrix and projection x, y and w rows, to rounding (1e-9 relative). The projection's depth row
    (the clip planes, which the viewer fits to the content every frame) places nothing, and a
    perspective projection rebuilt from other clip planes rounds its other rows differently."""
    if a is None or b is None or len(a) != len(b):
        return a == b

    def close(x: list[float], y: list[float]) -> bool:
        return len(x) == len(y) and all(abs(p - q) <= 1e-9 * max(1.0, abs(p), abs(q)) for p, q in zip(x, y))

    for one, other in zip(a, b):
        if one is None or other is None:
            if one is not other:
                return False
            continue
        if one["type"] != other["type"] or one["rect"] != other["rect"] or not close(one["view"], other["view"]):
            return False
        if not close(one["projection"][:8] + one["projection"][12:], other["projection"][:8] + other["projection"][12:]):
            return False
    return True


@dataclass
class _Page:
    """A viewer loaded in the session's Chrome in capture mode, checked and ready to draw frames."""

    viewer: Viewer
    settings: Settings
    chrome: Chrome
    log: Path
    timings: dict[str, float] = field(default_factory=dict)
    info: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    cameras: list[dict[str, Any] | None] | None = None     # each pane's camera at the first frame
    last_cameras: list[dict[str, Any] | None] | None = None
    camera_moved: bool = False

    def _log_hint(self) -> str:
        try:
            lines = [line for line in self.log.read_text(errors="replace").splitlines() if "ERROR" in line or "FATAL" in line]
        except OSError:
            lines = []
        return ("Chrome reported: " + " | ".join(line[-200:] for line in lines[-3:])) if lines else ""

    def admit(self, verdict: dict[str, Any]) -> None:
        if not verdict.get("ready"):
            refuse("CAPTURE_FAILED", "capture-load", f"The viewer stopped with {verdict.get('error')}.",
                   "Open it in a browser to read the refusal, or run mods.py test on a suspect mod.",
                   detail=verdict.get("diagnostics"))
        if not self.chrome.evaluate("Boolean(window.__roboRender && window.__roboRender.state.get('capture', 'active'))"):
            refuse("CAPTURE_UNAVAILABLE", "capture-load", "The viewer did not enter capture mode (a mod above capture replaced it?).")
        s = self.settings
        if s.camera:
            try:
                self.chrome.evaluate(f"window.__roboRender.view({json.dumps(s.camera)})")
            except ChromeError as exc:
                refuse("CAPTURE_INVALID", "capture-camera", str(exc).splitlines()[0],
                       "Pick one of the spec's camera preset ids.")
        self.info = self.chrome.evaluate("window.__roboRender.info()")
        renderer = (self.info.get("webgl") or {}).get("renderer")
        if not renderer_matches(s.backend, renderer):
            refuse("CAPTURE_BACKEND_MISMATCH", "capture-backend",
                   f"Asked for the {s.backend} backend but Chrome's WebGL renderer is {renderer or 'missing'}.",
                   "Chrome fell back silently. Use --backend cpu, or fix the GPU driver/flags on this host."
                   if s.backend == "gpu" else "SwiftShader is unavailable in this Chrome build.")
        dpr = self.info["dpr"]
        for pane in self.info["panes"]:
            css_width, css_height = pane["css"]
            width, height = pane["canvas"]
            if abs(width - css_width * dpr) >= 1 or abs(height - css_height * dpr) >= 1:
                refuse("CAPTURE_DPR_UNSUPPORTED", "capture-dpr",
                       f"Pane {pane['id']} draws {width}x{height} pixels for {css_width:g}x{css_height:g} CSS pixels at DPR {dpr:g}; "
                       "the image would be upscaled.",
                       f"Pass --dpr {width / css_width:g}, the pixel ratio this viewer's renderer draws at.")
        self.diagnostics = list(self.chrome.evaluate("RoboRender.diagnostics()") or [])
        errors = [item for item in self.diagnostics if item.get("level") == "error"]
        if errors:
            refuse("CAPTURE_FAILED", "capture-load", f"The viewer reported {errors[0].get('code')}: {errors[0].get('message')}",
                   detail=errors)
        x, y, w, h = self.info["viewport"]
        self.clip = {"x": x, "y": y, "width": w, "height": h}

    @property
    def duration(self) -> float:
        return float(self.info.get("duration") or 0)

    def time_in_range(self, moment: float) -> None:
        if moment < 0 or moment > self.duration + TIME_EPSILON:
            what = f"0 to {self.duration:g} s" if self.duration else "0 (nothing in this viewer moves)"
            refuse("CAPTURE_INVALID", "capture-args", f"Time {moment:g} s is outside the timeline ({what}).")

    def frame(self, moment: float, fmt: str = "png") -> tuple[bytes, list[float | None]]:
        """Set the timeline, draw, wait for the paint, and return the composited viewport image."""
        try:
            drawn = self.chrome.evaluate(f"window.__roboRender.frame({moment!r})")
            data = self.chrome.capture(self.clip, fmt, JPEG_QUALITY if fmt == "jpeg" else None)
        except ChromeError as exc:
            refuse("CAPTURE_FAILED", "capture-frame", f"Chrome failed at t={moment:g}: {exc}.", self._log_hint())
        if any(stat["colours"] <= 1 for stat in drawn["stats"]):
            refuse("CAPTURE_BLANK", "capture-frame", f"The canvas at t={moment:g} is a single colour: nothing was drawn.",
                   "Check the camera and that the scene loads in a browser; try the other --backend.")
        size = image_size(data)
        if size != self.settings.pixels:
            refuse("CAPTURE_FAILED", "capture-frame", f"Chrome returned a {size} image, not {self.settings.pixels}.")
        cameras = drawn.get("cameras")
        if self.cameras is None:
            self.cameras = cameras
        elif not _places_alike(cameras, self.cameras):
            self.camera_moved = True
        self.last_cameras = cameras
        return data, drawn["times"]

    def receipt(self, kind: str, media: Path, data: bytes, fmt: str, timeline: dict[str, Any],
                extra: dict[str, Any] | None = None) -> dict[str, Any]:
        s = self.settings
        receipt = {
            "receipt": f"robo-render-capture/{RECEIPT_VERSION}",
            "kind": kind,
            "media": {"file": media.name, "format": fmt, "bytes": len(data), "sha256": _sha256(data),
                      "size": list(image_size(data) or s.pixels) if fmt != "mp4" else list(s.pixels)},
            "viewer": self.viewer.summary(),
            "render": {
                "backend": s.backend, "method": "frame stepping: renderNow, two painted frames, Page.captureScreenshot",
                "webgl": self.info.get("webgl"), "chrome": self.chrome.version(), "chromeFlags": list(self.chrome.flags),
                "platform": sys.platform,
            },
            "view": {"cssSize": [s.width, s.height], "dpr": s.dpr, "pixels": list(s.pixels), "camera": s.camera,
                     "panes": [{"id": pane["id"], "canvas": pane["canvas"], "animated": pane["animated"],
                                "projection": pane.get("projection"),
                                "camera": (self.cameras or [None] * len(self.info["panes"]))[index]}
                               for index, pane in enumerate(self.info["panes"])],
                     "cameraMoved": self.camera_moved},
            "timeline": {"duration": self.duration, **timeline},
            "timings": {key: _round(value) for key, value in self.timings.items()},
            "diagnostics": [{"code": item.get("code"), "level": item.get("level"), "message": item.get("message")}
                            for item in self.diagnostics],
        }
        receipt.update(extra or {})
        return receipt


def write_receipt(media: Path, receipt: dict[str, Any]) -> Path:
    try:
        assert_no_source_paths(receipt, where="receipt")
    except RenderRefusal as exc:
        refuse("CAPTURE_FAILED", "capture-receipt", f"The receipt would leak a machine path ({exc.reason}).")
    path = receipt_path(media)
    path.write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def frame_times(start: float, end: float, fps: int, speed: float) -> list[float]:
    """Timeline times of each video frame: start, then every speed/fps seconds, ending on `end`."""
    step = speed / fps
    count = int((end - start) / step + TIME_EPSILON) + 1
    times = [start + index * step for index in range(count)]
    if end - times[-1] > TIME_EPSILON:
        times.append(end)
    return times


def ffmpeg_command(fps: int, frame_format: str, out_name: str) -> list[str]:
    decoder = "png" if frame_format == "png" else "mjpeg"
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "image2pipe", "-framerate", str(fps), "-c:v", decoder, "-i", "-", "-an",
        "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p,"
        "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
        "-c:v", "libx264", "-preset", "slow", "-crf", str(CRF), "-pix_fmt", "yuv420p",
        "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv",
        "-map_metadata", "-1", "-movflags", "+faststart", out_name,
    ]


def probe_video(ffprobe: str | None, path: Path) -> dict[str, Any] | None:
    if not ffprobe:
        return None
    result = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
         "stream=codec_name,pix_fmt,width,height,nb_read_frames,avg_frame_rate,color_space,color_primaries,color_transfer:format=duration",
         "-of", "json", str(path)], capture_output=True, text=True)
    if result.returncode:
        return None
    data = json.loads(result.stdout)
    stream = (data.get("streams") or [{}])[0]
    return {
        "codec": stream.get("codec_name"), "pixelFormat": stream.get("pix_fmt"),
        "size": [stream.get("width"), stream.get("height")], "frames": int(stream.get("nb_read_frames") or 0),
        "frameRate": stream.get("avg_frame_rate"), "duration": float(data.get("format", {}).get("duration") or 0),
        "colour": [stream.get("color_space"), stream.get("color_primaries"), stream.get("color_transfer")],
    }


# ---------------------------------------------------------------------------- the capture session


class CaptureSession:
    """One headless Chrome kept open across shots: stills, clips and filmstrips of any built viewer.

        with CaptureSession("cpu") as session:
            session.still(viewer, out / "a.png", Still(time=0.5))
            session.clip(other_viewer, out / "b.mp4", Clip(end=2, fps=24))

    Chrome starts at the first shot (or `open`), so a request that is refused on its own terms
    never launches it, and stops when the session closes. `backend` is `gpu` (the platform's GPU
    through ANGLE) or `cpu` (SwiftShader). `flags` adds Chrome flags; `timeout` bounds each
    viewer's load in seconds.
    """

    def __init__(self, backend: str = "gpu", *, timeout: float = LOAD_TIMEOUT_S, flags: tuple[str, ...] = ()) -> None:
        if backend not in BACKENDS:
            refuse("CAPTURE_INVALID", "capture-args", f"backend must be one of {', '.join(BACKENDS)}, not {backend!r}.")
        self.backend, self.timeout, self.flags = backend, timeout, tuple(flags)
        self._stack: ExitStack | None = None
        self._chrome: Chrome | None = None
        self.launch_s: float | None = None

    def __enter__(self) -> "CaptureSession":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._stack is not None:
            self._stack.close()
        self._stack = self._chrome = None

    @property
    def chrome(self) -> Chrome:
        """The session's Chrome, launched on first use."""
        if self._chrome is None:
            require_supported_platform()
            executable = find_chrome()
            if not executable:
                refuse("DEPENDENCY_MISSING", "capture-browser", "Capture needs Chrome or Chromium.",
                       "Install Google Chrome, or set ROBO_RENDER_CHROME to a Chromium executable.")
            stack = ExitStack()
            self.work = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="robo-render-capture-")))
            self.log = self.work / "chrome.log"
            started = time.monotonic()
            try:
                self._chrome = stack.enter_context(Chrome(
                    executable, DEFAULTS["width"], DEFAULTS["height"], DEFAULTS["dpr"], CALL_TIMEOUT_S,
                    backend=self.backend, log=self.log, flags=self.flags))
            except ChromeError as exc:
                stack.close()
                refuse("CAPTURE_FAILED", "capture-load", f"Chrome did not start: {exc}.")
            except BaseException:
                stack.close()
                raise
            self._stack = stack
            self.launch_s = time.monotonic() - started
        return self._chrome

    def open(self, folder: Path, *, query: str = "", size: tuple[int, int] = (DEFAULTS["width"], DEFAULTS["height"]),
             dpr: float = DEFAULTS["dpr"]) -> dict[str, Any]:
        """Load a built viewer at `size` CSS pixels and `dpr`, and return its verdict (ready, error,
        diagnostics). Console errors are collected afresh in `chrome.errors`. `query` "?capture"
        opens it in capture mode. A Chrome failure raises ChromeError."""
        chrome = self.chrome
        chrome.errors.clear()
        chrome.console.clear()
        chrome.viewport(int(size[0]), int(size[1]), float(dpr))
        return open_viewer(chrome, Path(folder), query, timeout=self.timeout)

    def _load(self, viewer: Viewer, settings: Settings) -> _Page:
        launched = self._chrome is None
        chrome = self.chrome
        page = _Page(viewer, settings, chrome, self.log)
        if launched and self.launch_s is not None:
            page.timings["launch_s"] = self.launch_s
        loaded = time.monotonic()
        try:
            verdict = self.open(viewer.folder, query="?capture", size=(settings.width, settings.height), dpr=settings.dpr)
        except ChromeError as exc:
            refuse("CAPTURE_FAILED", "capture-load", f"Chrome did not load the viewer: {exc}.", page._log_hint())
        page.timings["load_s"] = time.monotonic() - loaded
        page.admit(verdict)
        return page

    # ---- shots

    def still(self, viewer: Path, out: Path, shot: Still = Still()) -> dict[str, Any]:
        """One image at `shot.time`; writes `out` and its receipt, returns the receipt."""
        out = _check_out(out, set(STILL_SUFFIXES), "still")
        fmt = STILL_SUFFIXES[out.suffix.lower()]
        loaded = Viewer.load(viewer)
        settings = settings_for(shot, loaded, self.backend)
        started = time.monotonic()
        page = self._load(loaded, settings)
        page.time_in_range(shot.time)
        taken = time.monotonic()
        data, times = page.frame(shot.time, fmt)
        page.timings["capture_s"] = time.monotonic() - taken
        out.write_bytes(data)
        page.timings["total_s"] = time.monotonic() - started
        receipt = page.receipt("still", out, data, fmt, {"time": shot.time, "paneTimes": times})
        write_receipt(out, receipt)
        return receipt

    def clip(self, viewer: Path, out: Path, shot: Clip = Clip()) -> dict[str, Any]:
        """An MP4 of the timeline; writes `out` and its receipt, returns the receipt."""
        out = _check_out(out, {".mp4"}, "video")
        ffmpeg = _tool("ffmpeg", "ROBO_RENDER_FFMPEG")
        if not ffmpeg:
            refuse("DEPENDENCY_MISSING", "capture-encode", "Video capture needs ffmpeg with libx264.",
                   "Install ffmpeg (or set ROBO_RENDER_FFMPEG to its executable), or capture stills.")
        if shot.speed <= 0:
            refuse("CAPTURE_INVALID", "capture-args", "--speed must be above 0.")
        if shot.frames not in FRAME_FORMATS:
            refuse("CAPTURE_INVALID", "capture-args", f"frames must be {' or '.join(FRAME_FORMATS)}, not {shot.frames!r}.")
        loaded = Viewer.load(viewer)
        settings = settings_for(shot, loaded, self.backend)
        width, height = settings.pixels
        if width % 2 or height % 2:
            refuse("CAPTURE_INVALID", "capture-args", f"H.264 yuv420p needs even pixel sizes; {width}x{height} is not.",
                   "Pick --size and --dpr whose product is even on both sides.")
        started = time.monotonic()
        page = self._load(loaded, settings)
        if page.duration <= 0:
            refuse("CAPTURE_INVALID", "capture-args", "Nothing in this viewer moves; capture a still instead.")
        start = shot.start
        end = page.duration if shot.end is None else shot.end
        page.time_in_range(start)
        page.time_in_range(end)
        if end <= start:
            refuse("CAPTURE_INVALID", "capture-args", f"--end ({end:g}) must come after --start ({start:g}).")
        times = frame_times(start, end, settings.fps, shot.speed)
        keep = Path(shot.keep_frames).expanduser().resolve() if shot.keep_frames else None
        if keep:
            keep.mkdir(parents=True, exist_ok=True)
        command = ffmpeg_command(settings.fps, shot.frames, out.name)
        error_log = self.work / "ffmpeg.log"
        with open(error_log, "wb") as errors:
            encoder = subprocess.Popen([ffmpeg, *command[1:-1], str(out)], stdin=subprocess.PIPE,
                                       stdout=subprocess.DEVNULL, stderr=errors)
            try:
                capture_started = time.monotonic()
                for index, moment in enumerate(times):
                    data, _ = page.frame(moment, shot.frames)
                    if keep:
                        (keep / f"frame-{index:05d}.{'png' if shot.frames == 'png' else 'jpg'}").write_bytes(data)
                    try:
                        encoder.stdin.write(data)
                    except BrokenPipeError:
                        break
                page.timings["capture_s"] = time.monotonic() - capture_started
                page.timings["per_frame_ms"] = page.timings["capture_s"] / len(times) * 1000
                encode_wait = time.monotonic()
                encoder.stdin.close()
                code = encoder.wait()
                page.timings["encode_tail_s"] = time.monotonic() - encode_wait
            except BaseException:
                encoder.kill()
                encoder.wait()
                out.unlink(missing_ok=True)
                raise
        if code:
            out.unlink(missing_ok=True)
            refuse("CAPTURE_FAILED", "capture-encode", "ffmpeg failed: " + error_log.read_text(errors="replace").strip()[-600:])
        data = out.read_bytes()
        probe = probe_video(_tool("ffprobe", "ROBO_RENDER_FFPROBE"), out)
        if probe and (probe["frames"] != len(times) or probe["size"] != [width, height]):
            refuse("CAPTURE_FAILED", "capture-encode", f"The video holds {probe['frames']} frames of {probe['size']}, "
                   f"not {len(times)} of {[width, height]}.")
        page.timings["total_s"] = time.monotonic() - started
        version = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True).stdout.splitlines()[:1]
        receipt = page.receipt("video", out, data, "mp4", {
            "start": start, "end": end, "fps": settings.fps, "speed": shot.speed, "frames": len(times),
            "frameFormat": shot.frames, "videoSeconds": _round(len(times) / settings.fps, 4),
        }, {"encode": {"ffmpeg": version[0] if version else None, "command": command, "probe": probe}})
        write_receipt(out, receipt)
        return receipt

    def filmstrip(self, viewer: Path, out: Path, shot: Filmstrip) -> dict[str, Any]:
        """Captioned panels in one PNG; writes `out` and its receipt, returns the receipt."""
        out = _check_out(out, {".png"}, "filmstrip")
        if not shot.at:
            refuse("CAPTURE_INVALID", "capture-args", "A filmstrip needs at least one --at TIME[=CAPTION].")
        if shot.columns < 1:
            refuse("CAPTURE_INVALID", "capture-args", "--columns must be at least 1.")
        loaded = Viewer.load(viewer)
        settings = settings_for(shot, loaded, self.backend)
        started = time.monotonic()
        page = self._load(loaded, settings)
        for panel in shot.at:
            page.time_in_range(panel.time)
        shots = time.monotonic()
        panels = []
        for panel in shot.at:
            data, times = page.frame(panel.time)
            panels.append({"time": panel.time, "caption": panel.caption, "format": "png", "data": data,
                           "paneTimes": times, "cameras": page.last_cameras})
        page.timings["capture_s"] = time.monotonic() - shots
        composed = time.monotonic()
        panel_width = shot.panel_width or settings.width
        layout = {"columns": min(shot.columns, len(panels)), "width": panel_width,
                  "height": round(panel_width * settings.height / settings.width), "pad": 16, "gap": 16}
        chrome = page.chrome
        try:
            chrome.navigate("about:blank")
            payload = [{"time": p["time"], "caption": p["caption"], "format": p["format"],
                        "data": base64.b64encode(p["data"]).decode("ascii")} for p in panels]
            strip_w, strip_h = chrome.evaluate(f"{FILMSTRIP_JS}({json.dumps(payload)}, {json.dumps(layout)})")
            chrome.viewport(strip_w, strip_h, settings.dpr)
            chrome.evaluate("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
            data = chrome.capture({"x": 0, "y": 0, "width": strip_w, "height": strip_h})
        except ChromeError as exc:
            refuse("CAPTURE_FAILED", "capture-filmstrip", f"Chrome could not compose the filmstrip: {exc}.")
        page.timings["compose_s"] = time.monotonic() - composed
        out.write_bytes(data)
        page.timings["total_s"] = time.monotonic() - started
        receipt = page.receipt("filmstrip", out, data, "png", {
            "panels": [{"time": p["time"], "caption": p["caption"], "paneTimes": p["paneTimes"], "cameras": p["cameras"]}
                       for p in panels],
            "layout": {key: layout[key] for key in ("columns", "width", "height")},
        })
        write_receipt(out, receipt)
        return receipt


def probe_backends() -> dict[str, Any]:
    """Which WebGL renderer each backend gets on this machine, and the tools capture needs."""
    require_supported_platform()
    executable = find_chrome()
    ffmpeg = _tool("ffmpeg", "ROBO_RENDER_FFMPEG")
    report: dict[str, Any] = {"chrome": None, "ffmpeg": None, "ffprobe": bool(_tool("ffprobe", "ROBO_RENDER_FFPROBE")),
                              "backends": {}}
    if ffmpeg:
        version = subprocess.run([ffmpeg, "-version"], capture_output=True, text=True).stdout.splitlines()[:1]
        encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
        report["ffmpeg"] = {"version": version[0] if version else None, "libx264": "libx264" in encoders}
    if not executable:
        return report
    for backend in BACKENDS:
        started = time.monotonic()
        entry: dict[str, Any] = {}
        try:
            with tempfile.TemporaryDirectory(prefix="robo-render-probe-") as work, \
                    Chrome(executable, 320, 240, 1, 60, backend=backend, log=Path(work) / "chrome.log") as chrome:
                report["chrome"] = chrome.version()
                webgl = chrome.evaluate(PROBE_JS)
                entry = {"webgl": webgl, "usable": bool(webgl) and renderer_matches(backend, (webgl or {}).get("renderer"))}
        except ChromeError as exc:
            entry = {"webgl": None, "usable": False, "error": str(exc)}
        entry["seconds"] = _round(time.monotonic() - started)
        entry["flags"] = backend_flags(backend)
        report["backends"][backend] = entry
    return report


def check_media(media: Path) -> dict[str, Any]:
    media = media.expanduser().resolve()
    receipt_file = receipt_path(media)
    if not media.is_file() or not receipt_file.is_file():
        refuse("CAPTURE_INVALID", "capture-check", f"{media.name} needs its receipt {receipt_file.name} beside it.")
    receipt = json.loads(receipt_file.read_text(encoding="utf-8"))
    data = media.read_bytes()
    problems = []
    try:
        assert_no_source_paths(receipt, where="receipt")
    except RenderRefusal as exc:
        problems.append(f"privacy: {exc.reason}")
    recorded = receipt.get("media", {})
    if recorded.get("file") != media.name:
        problems.append(f"receipt names {recorded.get('file')}, not {media.name}")
    if recorded.get("bytes") != len(data) or recorded.get("sha256") != _sha256(data):
        problems.append("bytes differ from the receipt")
    if recorded.get("format") == "mp4":
        probe = probe_video(_tool("ffprobe", "ROBO_RENDER_FFPROBE"), media)
        if probe is None:
            problems.append("ffprobe is unavailable or cannot read the video")
        else:
            if probe["frames"] != receipt.get("timeline", {}).get("frames"):
                problems.append(f"video holds {probe['frames']} frames, receipt says {receipt.get('timeline', {}).get('frames')}")
            if probe["size"] != recorded.get("size"):
                problems.append(f"video is {probe['size']}, receipt says {recorded.get('size')}")
    elif list(image_size(data) or []) != recorded.get("size"):
        problems.append(f"image is {image_size(data)}, receipt says {recorded.get('size')}")
    if problems:
        refuse("CAPTURE_RECEIPT_MISMATCH", "capture-check", "; ".join(problems))
    return {"status": "ok", "file": media.name, "kind": receipt.get("kind"), "size": recorded.get("size"),
            "backend": receipt.get("render", {}).get("backend")}


# ---------------------------------------------------------------------------- CLI


def _common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("viewer", type=Path, help="a built viewer folder (index.html + assets/)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--backend", choices=BACKENDS, default="gpu",
                        help="gpu: the platform's GPU through ANGLE; cpu: SwiftShader (any host, byte-stable)")
    parser.add_argument("--size", type=_parse_size, help="viewport in CSS pixels, WIDTHxHEIGHT (default 1280x720)")
    parser.add_argument("--dpr", type=float, help="device pixel ratio; output pixels = size x dpr (default 1)")
    parser.add_argument("--camera", help="a camera preset id from the spec")
    parser.add_argument("--timeout", type=float, default=LOAD_TIMEOUT_S, help="seconds to wait for the viewer to load")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    still = sub.add_parser("still", help="one image at a timeline time")
    _common(still)
    still.add_argument("--time", type=float, default=0.0, help="timeline seconds (default 0)")
    video = sub.add_parser("video", help="an H.264 MP4 of the timeline")
    _common(video)
    video.add_argument("--fps", type=int, help="frames per second (default 30)")
    video.add_argument("--start", type=float, default=0.0)
    video.add_argument("--end", type=float, help="timeline seconds (default: the timeline's end)")
    video.add_argument("--speed", type=float, default=1.0, help="timeline seconds per video second")
    video.add_argument("--frames", choices=FRAME_FORMATS, default="png",
                       help="frame transfer format: png is lossless; jpeg (q95) moves frames about twice as fast")
    video.add_argument("--keep-frames", type=Path, help="also write every frame into this folder")
    strip = sub.add_parser("filmstrip", help="panels at chosen times, captioned, in one PNG")
    _common(strip)
    strip.add_argument("--at", type=_parse_at, action="append", default=[], metavar="TIME[=CAPTION]")
    strip.add_argument("--columns", type=int, default=4)
    strip.add_argument("--panel-width", type=int, help="each panel's width in CSS pixels (default: the capture width)")
    check = sub.add_parser("check", help="the backends this machine has, or a media file against its receipt")
    check.add_argument("media", type=Path, nargs="?")
    return parser


def shot_from_args(args: argparse.Namespace) -> Shot:
    """The typed shot a still, video or filmstrip command line asks for."""
    framing = {"size": args.size, "dpr": args.dpr, "camera": args.camera}
    if args.command == "still":
        return Still(**framing, time=args.time)
    if args.command == "video":
        return Clip(**framing, fps=args.fps, start=args.start, end=args.end, speed=args.speed, frames=args.frames,
                    keep_frames=args.keep_frames)
    return Filmstrip(**framing, at=tuple(args.at), columns=args.columns, panel_width=args.panel_width)


def run(args: argparse.Namespace, flags: tuple[str, ...] = ()) -> dict[str, Any]:
    """Capture what a still, video or filmstrip command line asks for, in a session of its own."""
    shot = shot_from_args(args)
    take = {Still: CaptureSession.still, Clip: CaptureSession.clip, Filmstrip: CaptureSession.filmstrip}[type(shot)]
    with CaptureSession(args.backend, timeout=args.timeout, flags=flags) as session:
        return take(session, args.viewer, args.out, shot)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    def command() -> int:
        if args.command == "check":
            result = check_media(args.media) if args.media else probe_backends()
        else:
            receipt = run(args)
            result = {"status": "captured", "file": receipt["media"]["file"], "receipt": receipt_path(Path(receipt["media"]["file"])).name,
                      "size": receipt["media"]["size"], "backend": receipt["render"]["backend"],
                      "renderer": (receipt["render"]["webgl"] or {}).get("renderer"), "timings": receipt["timings"]}
        print(json.dumps(result, indent=2))
        return 0

    return run_guarded(command)


if __name__ == "__main__":
    raise SystemExit(main())
