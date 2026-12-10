# Capture: stills, videos and filmstrips

`scripts/capture.py` turns a built viewer into media, on macOS or Linux (on any other platform,
Windows included, it refuses with `PLATFORM_UNSUPPORTED`; WSL is Linux). It needs Chrome or
Chromium (found on PATH or in its usual install location; `ROBO_RENDER_CHROME` names another) and, for video, `ffmpeg`
with libx264 (`ROBO_RENDER_FFMPEG`; `ffprobe` is used to verify when present). Python is stdlib
only.

```bash
python3 "$SKILL_DIR/scripts/capture.py" still     VIEWER --out shot.png  [--time T]
python3 "$SKILL_DIR/scripts/capture.py" video     VIEWER --out clip.mp4  [--start S] [--end E] [--fps N] [--speed X] [--frames png|jpeg] [--keep-frames DIR]
python3 "$SKILL_DIR/scripts/capture.py" filmstrip VIEWER --out strip.png --at 0=Start --at 1.5=Contact [--columns N] [--panel-width PX]
python3 "$SKILL_DIR/scripts/capture.py" check                 # which backends this machine has
python3 "$SKILL_DIR/scripts/capture.py" check shot.png        # a media file against its receipt
```

Shared flags: `--backend gpu|cpu` (default `gpu`), `--size WxH` (CSS pixels, default 1280x720),
`--dpr N` (output pixels = size × dpr, default 1), `--camera ID` (a spec camera preset),
`--timeout S` (viewer load). A still is PNG or JPEG by its suffix; a filmstrip is PNG; a video is MP4.
Flags win over the spec's `capture` key (`width`, `height`, `dpr`, `fps`, `camera`;
`mods/capture/schema.json`), which wins over the defaults. The result is checked against that
schema, which holds the allowed sizes, DPR and fps, and a value outside it is `CAPTURE_INVALID`.

## From Python

A `capture.CaptureSession` keeps one Chrome open across any number of shots, of one viewer or
many, each described by a typed shot; the command line is a session of one shot.

```python
import capture
with capture.CaptureSession("cpu") as session:          # Chrome starts at the first shot
    session.still(viewer, out / "seated.png", capture.Still(time=2.25, size=(960, 540)))
    session.clip(viewer, out / "insert.mp4", capture.Clip(end=2.25, fps=24, frames="jpeg"))
    session.filmstrip(other_viewer, out / "strip.png",
                      capture.Filmstrip(at=(capture.Panel(0, "Start"), capture.Panel(1.5, "Contact")), columns=2))
```

`Still(time)`, `Clip(fps, start, end, speed, frames, keep_frames)` and
`Filmstrip(at, columns, panel_width)` share `size`, `dpr` and `camera`; each method writes the
media and its receipt and returns the receipt. A shot in a reused Chrome is the shot a fresh one
takes (byte-identical on the `cpu` backend). `session.open(folder)` loads a viewer outside
capture mode and returns its verdict, for checks that drive the page through `session.chrome`.

## How it works

The viewer is served to Chrome from inside the DevTools connection (`headless.Chrome.serve`, the
Fetch domain answering a virtual origin), so no local HTTP server or port is involved, and GLB
and URDF fetches work as under any HTTP server. The page opens with `?capture`, which the
built-in `capture` mod (a default built-in; inert without the query) turns into capture mode: the
page is the viewport alone (compare panes keep their titles), playback is paused, the loop's ticks
draw nothing, and every pane's state `capture`/`active` is true. The driver waits on events, not
on a timer: the page's load event, then the promise `RoboRender.verdict()` for the viewer being
ready or stopped (the session timeout is only a deadline that names what it waited for). It works
through the page facade, `window.__roboRender` (mods.md, Page facade): `view(id)`, `info()` and
`frame(t)`, which rejects once a fatal error has stopped the viewer, failing the capture.
Each frame sets every animated pane's timeline, draws once through `rr.renderNow()`, waits two
painted frames, and is screenshotted (`Page.captureScreenshot`, clipped to the viewport), so HTML
labels, leaders and the stage background are in the image. No frame shows an overlay half drawn:
the viewer is ready only once every measurement drawing has loaded (an overlap region's GLB
included), section outlines and stale measurements are recomputed in the same event that changes
the cut or moves a part, and measurement labels are placed in the frame's own `labels.layout`, so
the frame a capture draws holds them for its own time and view. Video frames are piped straight into
ffmpeg: H.264, CRF 18, yuv420p, converted with and tagged as BT.709, `+faststart`. A filmstrip
composes its panels, captions and times in the same Chrome.

Video frame times are `start`, then every `speed / fps` timeline seconds, with a last frame on
`end` (default: the timeline's end). The file plays `frames / fps` seconds.

## Backends

- `gpu`: the platform's GPU through ANGLE (Metal on macOS; EGL on Linux, which needs a GPU driver
  that Chrome can reach headless). Fastest.
- `cpu`: SwiftShader. Works on any host; the same inputs give byte-identical stills on one machine.

GPU and CPU frames are close but not pixel-identical; GPU frames may differ slightly between runs.
`check` prints the WebGL renderer each backend gets and whether it is usable.

## Receipts

Every output gets `<file>.receipt.json` beside it: kind; media file name, format, bytes, sha256 and
pixel size; viewer folder name, title, lens, style, mod stack, the emitted spec's sha256 and, for a
viewer carrying a fact sheet, each pane's packaged sheet and its sha256 (`viewer.measurements`);
backend, WebGL vendor/renderer/version, Chrome version and flags, platform; CSS size, DPR, pixels,
camera, and each pane's canvas size, projection and `camera` at the first frame: `view` and
`projection` matrices (16 numbers, row by row) and `rect`, the canvas's place in the image in CSS
pixels, so a world point `p` lands at pixel `(rect.x + (ndc.x + 1) / 2 · rect.w) · dpr`,
`(rect.y + (1 − ndc.y) / 2 · rect.h) · dpr` with `ndc = projection · view · p`; `view.cameraMoved`
when any later frame's camera placed points differently (its view matrix, or its projection's x, y
or w row, to rounding: the clip planes, which the viewer fits to the content each frame, place
nothing; a filmstrip records each panel's cameras); the timeline
(time, or start/end/fps/speed/frames, or panels);
timings; viewer diagnostics; for video, the ffmpeg version, command and an ffprobe summary. A
receipt never holds an absolute path; writing one that would is refused.

## Hard rules

- No silent fallback: when the WebGL renderer is not the requested backend (Chrome falls back to
  SwiftShader without saying), capture refuses `CAPTURE_BACKEND_MISMATCH`.
- No upscaled pixels: when a pane's canvas is not `CSS size × DPR` (a mod's renderer drawing at
  another pixel ratio), capture refuses `CAPTURE_DPR_UNSUPPORTED`, naming the ratio it draws at.
- A canvas of one colour is a failed draw, not a frame: `CAPTURE_BLANK`.
- Times outside the timeline, a video of a viewer where nothing moves, odd video pixel sizes and
  wrong suffixes are `CAPTURE_INVALID`. A viewer built with `-capture` is `CAPTURE_UNAVAILABLE`.
- A viewer error-level diagnostic, a Chrome that fails or an encoder that fails is
  `CAPTURE_FAILED`; notices are recorded in the receipt and never painted over the media. A
  missing Chrome or Chromium, or a video without ffmpeg and libx264, is `DEPENDENCY_MISSING`.
- Media is what the viewer shows: capture adds no geometry, motion or camera of its own.
- A mod that hooks `tick` must leave a `reason: 'now'` tick drawing (it draws the captured frame).
