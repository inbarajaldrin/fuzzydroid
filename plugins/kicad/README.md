# kicad

Work on the board open in KiCad's PCB Editor from Claude Code or Codex:
inspect and edit it, add footprints with their 3D models, render it, and export
fabrication files and a 3D model for Fusion 360.

Part of the [fuzzydroid](https://github.com/inbarajaldrin/fuzzydroid) marketplace.

## Install

In Claude Code:

```
/plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
/plugin install kicad@fuzzydroid
```

In Codex CLI:

```bash
codex plugin marketplace add https://github.com/inbarajaldrin/fuzzydroid
codex plugin add fuzzydroid@fuzzydroid
codex plugin add kicad@fuzzydroid
```

Start a new session and describe your task, for example "add a 5 mm LED to this
board". Setup runs the first time it is needed. You can also call the skill by
name: `/kicad:kicad` in Claude Code, `$kicad:kicad` in Codex.

## Requirements

- KiCad 10, from [kicad.org](https://www.kicad.org/download/): the macOS
  download, the Windows installer (or `winget install KiCad.KiCad`), or on Linux
  the AppImage or your distribution's package.
- [`uv`](https://docs.astral.sh/uv/), a Python package manager:
  - macOS and Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
  - Windows: `winget install --id=astral-sh.uv -e`
- Node.js 22 or newer, for update notices and updates.
- On Ubuntu, the AppImage needs FUSE 2: `sudo apt install libfuse2`
  (`libfuse2t64` on 24.04). The Flatpak build of KiCad isn't supported.

## What you can ask for

| Task | What you get |
|---|---|
| Inspect a board | Its footprints, tracks and nets, read from the open editor. |
| Edit a board | Footprints moved, rotated and changed, undoable in KiCad. |
| Library parts | Footprints from KiCad's libraries, placed with their 3D models. |
| 3D views and renders | KiCad's 3D viewer opened, or a render of the board as it is now. |
| Fabrication files | Gerbers and drill files for a two-layer board, after KiCad's electrical and design-rule checks pass. |
| Fusion handoff | A STEP model of the assembled board, imported into Fusion and measured (needs the `fusion` plugin). |
| Setup and health checks | The plugin installed into KiCad, and its connection checked. |

It never restarts or reinstalls KiCad, and never writes over your open board
file behind the editor's back.

The bridge inside KiCad accepts connections only from this computer, and only
from your account.

## License

Apache-2.0. See the [fuzzydroid LICENSE](../../LICENSE) and [NOTICES.md](../../NOTICES.md).
