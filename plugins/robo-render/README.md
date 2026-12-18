# robo-render

Render robot descriptions and CAD to inspect robot assets—joints, limits, frames, units—and let
agents explain an issue in 2D or 3D instead of words. Part of the
[fuzzydroid](https://github.com/inbarajaldrin/fuzzydroid) marketplace.

## What you get

| Ask for | You get |
|---|---|
| "Show me this robot in 3D", "show the assembly move", "compare these two models" | A folder with `index.html` and its assets: an interactive viewer you can orbit, scrub, and click through, with highlights, labels, layers, camera presets, and motion. |
| "Why did this fail?", "explain this result before I decide" | A measured explainer: a self-contained page of figures drawn from exact geometry, short clips, and tables in which every number carries its source. |

The viewer reads URDF (the XML format ROS uses to describe a robot's links and joints),
GLB/GLTF, STL, OBJ, DAE, STEP, and USD. It picks the view from the input: joint sliders and a
switch for the robot's collision geometry (the simplified shapes it is checked for contact with)
for a URDF robot, pickable CAD faces for a STEP part, a general scene for meshes, and two panels
side by side for a comparison. When something cannot be shown faithfully, such as a
`package://` mesh path (a path inside a ROS package) that does not resolve or a missing
converter, you get a named reason and a fix instead of a quietly degraded page.

Everything the viewer does, its looks included, is a mod: a small folder with a
manifest and one JavaScript module. Ask for a different look or behaviour and the
agent writes a mod for it instead of editing robo-render; your own mods live in
`~/.fuzzydroid/robo-render/mods/`.

## Install

In Claude Code:

```
/plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
/plugin install robo-render@fuzzydroid
```

In Codex:

```bash
codex plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
codex plugin add fuzzydroid@fuzzydroid
codex plugin add robo-render@fuzzydroid
```

Start a new session and describe what you want to see. The entry point is
`/robo-render:robo-render` in Claude Code or `$robo-render:robo-render` in
Codex; both hosts use the same skill and scripts.

## Requirements

- Python 3.12 or newer with `numpy` and `trimesh`, or
  [`uv`](https://docs.astral.sh/uv/) (a Python package manager) to supply them on demand.
- Format adapters, which the agent installs when that format comes up, each at the release
  robo-render pins: `pycollada` for DAE, `cadquery-ocp` for STEP, and `usd-core` for USD
  (plus `pillow` for textured USD).
- A web browser. Open the page through a local web server, for example
  `python3 -m http.server`, because browsers block loading models from `file://`.
- For pictures and clips of a viewer, on macOS or Linux: Google Chrome or Chromium, and for
  clips `ffmpeg` built with libx264.
- For a measured explainer: `matplotlib`; for exact geometry, an Open CASCADE binding
  (`cadquery-ocp` or `pythonocc-core`); for its clips, `ffmpeg`.
- Node.js 22 or newer, for update notices and updates.

The viewer needs no npm packages: three.js and urdf-loader ship pre-bundled.

## Author

[Aldrin Inbaraj](https://github.com/inbarajaldrin)

## License

Apache-2.0 — see [fuzzydroid root LICENSE](../../LICENSE) and
[NOTICES.md](../../NOTICES.md). The bundled three.js (MIT), urdf-loader
(Apache-2.0) and Inter typeface (OFL-1.1) keep their licenses in
[`skills/robo-render/assets/licenses/`](skills/robo-render/assets/licenses/), which every viewer
carries; [`PROVENANCE.md`](skills/robo-render/PROVENANCE.md) records the version and source of
each third-party work and how the bundled ones are rebuilt and checked.
