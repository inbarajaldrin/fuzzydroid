# fuzzydroid

An AI agent plugin marketplace for robotics developers using Claude Code or Codex.

https://github.com/user-attachments/assets/546c56ae-6638-4640-8cca-06db912f37f8

## Plugins

| Plugin | Description |
|---|---|
| [`fusion`](plugins/fusion/) | Control Autodesk Fusion 360—search projects, open files, export STEP/STL/URDF, and run Python scripts inside Fusion. |
| [`kicad`](plugins/kicad/) | Control the running KiCad PCB Editor—inspect and edit boards, load footprints and 3D models, and export designs. |
| [`isaacsim`](plugins/isaacsim/) | Control NVIDIA Isaac Sim—find NVIDIA assets, build scenes, import robots, add physics, and animate them from Claude Code or Codex. |
| [`isaaclab`](plugins/isaaclab/) | Isaac Lab setup, health, and project scaffolding — pinned-template projects with bridge+livestream launch support |
| [`robo-docs`](plugins/robo-docs/) | Live-fetched docs for the robotics stack — LeRobot, MuJoCo, and the NVIDIA Physical-AI suite (Isaac, GR00T, Cosmos, Warp, Omniverse, OpenUSD) |
| [`robo-render`](plugins/robo-render/) | Render URDFs and CAD to inspect robot assets—joints, limits, frames, units—and let agents explain an issue in 2D or 3D instead of words. |

## Install

In Claude Code:

```
/plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
```

Then install the plugins you want:

```
/plugin install fusion@fuzzydroid
/plugin install kicad@fuzzydroid
/plugin install isaacsim@fuzzydroid
/plugin install isaaclab@fuzzydroid
/plugin install robo-docs@fuzzydroid
/plugin install robo-render@fuzzydroid
```

In Codex CLI:

```bash
codex plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
codex plugin add fusion@fuzzydroid
codex plugin add kicad@fuzzydroid
codex plugin add isaacsim@fuzzydroid
codex plugin add isaaclab@fuzzydroid
codex plugin add robo-docs@fuzzydroid
codex plugin add robo-render@fuzzydroid
```

Install the plugins you need, then start a new session in Claude Code or Codex
and describe your task. Your agent handles setup and diagnostics as needed.
Robo Docs needs no local setup.

Each plugin exposes one main skill that loads its internal workflows as needed. Robo Docs is a collection instead: `/robo-docs:lerobot`, `/robo-docs:mujoco` and `/robo-docs:nvidia` each open one live documentation source.

## Requirements

- Claude Code or a Codex client with plugin support

Plugin-specific requirements live in each plugin's README:

- [`fusion`](plugins/fusion/README.md) — Fusion 360, `uv`, macOS/Windows
- [`kicad`](plugins/kicad/README.md) — KiCad 10, `uv`
- [`isaacsim`](plugins/isaacsim/README.md) — `uv`; Linux (sim box) or macOS (viewer box)
- [`isaaclab`](plugins/isaaclab/README.md) — `uv`; Linux (sim box) or macOS (viewer box)
- [`robo-docs`](plugins/robo-docs/README.md) — none
- [`robo-render`](plugins/robo-render/README.md) — `uv`, or Python 3.12+ with `numpy` and `trimesh`; Chrome or Chromium for screenshots and video

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICES.md](NOTICES.md).

## Contributing

See [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) and [docs/CONVENTIONS.md](docs/CONVENTIONS.md).
