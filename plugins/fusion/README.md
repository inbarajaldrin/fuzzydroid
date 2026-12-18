# fusion

Control Autodesk Fusion 360 from Claude Code or Codex: search your projects,
open files, export STEP, STL and URDF, view models, and run Python inside
Fusion.

Part of the [fuzzydroid](https://github.com/inbarajaldrin/fuzzydroid) marketplace.

## Install

In Claude Code:

```
/plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
/plugin install fusion@fuzzydroid
```

In Codex CLI:

```bash
codex plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
codex plugin add fuzzydroid@fuzzydroid
codex plugin add fusion@fuzzydroid
```

Start a new session and describe your task, for example "rig this gripper and
export a URDF". Setup runs the first time it is needed. You can also call the
skill by name: `/fusion:fusion` in Claude Code, `$fusion:fusion` in Codex.

## Requirements

- macOS, or Windows 10 or later (Fusion 360 has no Linux build).
- [`uv`](https://docs.astral.sh/uv/), a Python package manager:
  - macOS: `curl -LsSf https://astral.sh/uv/install.sh | sh`
  - Windows: `winget install --id=astral-sh.uv -e`
- Autodesk Fusion 360.
- Node.js 22 or newer, for update notices and updates.
- On macOS, give your terminal or agent app the Accessibility permission
  (System Settings › Privacy & Security › Accessibility), so Fusion's dialogs
  can be answered.

## What you can ask for

| Task | What you get |
|---|---|
| CAD from a description | A parametric design you can resize by its dimensions. |
| Assembly | Parts mated from their measured features, with the seating checked. |
| Joint rigging | Drivable joints for arms, grippers and chains. |
| CAD to URDF | A ROS 2 description package, checked against the model. |
| Printable threads | Modeled threads, checked for fit, ready to print. |
| Control palettes | Docked panels in Fusion with controls your agent can use too. |
| Animation | Rendered animation frames and videos of your design. |
| Setup and health checks | The plugin installed into Fusion, and its connection checked. |

When the plugin quits Fusion, it never discards a design change you have not
saved or exported, unless you say so.

The bridge add-in listens only on the computer running Fusion, and only for
your account: through a Unix socket on macOS, and on Windows through a named
pipe that the computer's administrators can also open.

## License

Apache-2.0. See the [fuzzydroid LICENSE](../../LICENSE) and [NOTICES.md](../../NOTICES.md).
