# fuzzydroid

An AI agent plugin marketplace for robotics developers using Claude Code or Codex.

https://github.com/user-attachments/assets/546c56ae-6638-4640-8cca-06db912f37f8

## Plugins

| Plugin | Description |
|---|---|
| [`fuzzydroid`](plugins/fuzzydroid/) | The core: tells you when a new release is out, and `/fuzzydroid:update` brings your plugins and their setups up to date. Install it with any plugin; Claude Code adds it for you. |
| [`fusion`](plugins/fusion/) | Control Autodesk Fusion 360—search projects, open files, export STEP/STL/URDF, and run Python scripts inside Fusion. |
| [`kicad`](plugins/kicad/) | Control the running KiCad PCB Editor—inspect and edit boards, load footprints and 3D models, and export designs. |
| [`isaacsim`](plugins/isaacsim/) | Control NVIDIA Isaac Sim—find NVIDIA assets, build scenes, import robots, add physics, and animate them from Claude Code or Codex. |
| [`isaaclab`](plugins/isaaclab/) | Set up Isaac Lab, check its health, and start new Isaac Lab projects you can watch live. |
| [`robo-docs`](plugins/robo-docs/) | Live-fetched docs for the robotics stack — LeRobot, MuJoCo, and the NVIDIA Physical-AI suite (Isaac, GR00T, Cosmos, Warp, Omniverse, OpenUSD) |
| [`robo-render`](plugins/robo-render/) | Render URDFs and CAD to inspect robot assets—joints, limits, frames, units—and let agents explain an issue in 2D or 3D instead of words. |

## Install

In Claude Code:

```
/plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
```

Then install the plugins you want. Each brings the `fuzzydroid` core with it:

```
/plugin install fusion@fuzzydroid
/plugin install kicad@fuzzydroid
/plugin install isaacsim@fuzzydroid
/plugin install isaaclab@fuzzydroid
/plugin install robo-docs@fuzzydroid
/plugin install robo-render@fuzzydroid
```

In Codex CLI, add the core first, then the plugins you want:

```bash
codex plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
codex plugin add fuzzydroid@fuzzydroid
codex plugin add fusion@fuzzydroid
codex plugin add kicad@fuzzydroid
codex plugin add isaacsim@fuzzydroid
codex plugin add isaaclab@fuzzydroid
codex plugin add robo-docs@fuzzydroid
codex plugin add robo-render@fuzzydroid
```

Then start a new session in Claude Code or Codex and describe your task. Your
agent handles setup and diagnostics as needed. Robo Docs needs no local setup.

You can also call a plugin by name: `/fusion:fusion` in Claude Code or
`$fusion:fusion` in Codex, and likewise for the others. Robo Docs has one per
documentation source: `/robo-docs:lerobot`, `/robo-docs:mujoco` and
`/robo-docs:nvidia`.

## Staying up to date

When a new release is out, a line at the start of a session tells you. Run
`/fuzzydroid:update` in Claude Code, or `$fuzzydroid:update` in Codex. It shows
what changed and asks first. Then it updates your fuzzydroid plugins and sets
Fusion 360, KiCad, Isaac Sim and Isaac Lab up again where you use them. If one
fails its check, your previous setup is put back and you're told what to fix.

The update never quits or restarts your apps. If Fusion 360 is open, it updates
everything else and asks you to quit Fusion and then run the update again.

In Codex, trust fuzzydroid's hook in `/hooks` so it can tell you about new
releases; Codex asks again after each update.

If you installed fuzzydroid before version 0.3.0, update once by hand: the
steps are in the [changelog](CHANGELOG.md). The core plugin's
[README](plugins/fuzzydroid/README.md) says how to turn the notices off.

## Requirements

- Claude Code or a Codex client with plugin support
- Node.js 22 or newer, for update notices and `/fuzzydroid:update`

Plugin-specific requirements live in each plugin's README:

- [`fusion`](plugins/fusion/README.md) — Fusion 360, `uv`, macOS/Windows
- [`kicad`](plugins/kicad/README.md) — KiCad 10, `uv`
- [`isaacsim`](plugins/isaacsim/README.md) — `uv`; Linux with an NVIDIA GPU to run it, or macOS to view a remote one
- [`isaaclab`](plugins/isaaclab/README.md) — `uv`; Linux with an NVIDIA GPU to run it, or macOS to view a remote one
- [`robo-docs`](plugins/robo-docs/README.md) — none
- [`robo-render`](plugins/robo-render/README.md) — `uv`, or Python 3.12+ with `numpy` and `trimesh`; Chrome or Chromium for screenshots and video

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICES.md](NOTICES.md).

## Contributing

[Contributing](docs/CONTRIBUTING.md)
