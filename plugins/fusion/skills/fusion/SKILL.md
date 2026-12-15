---
name: fusion
description: Main entry point for Autodesk Fusion 360 work. Route natural-language requests to setup, diagnostics, CAD creation, assembly, joint rigging, printable threads, control palettes, animation, and STEP/STL/URDF export. Select and load the needed workflows automatically; users do not need to name specialist skills. Use for Fusion 360, CAD automation, parametric design, robot rigging, assembly, CAD-to-URDF, or Autodesk Fusion API work.
---

## Agent host compatibility

This skill works in Claude Code and Codex. Resolve symlinks on this file; the
plugin root is three parent directories above this `SKILL.md`. Use that absolute
root for plugin assets regardless of the working directory (`<plugin-root>`
below), and pass it as `CLAUDE_PLUGIN_ROOT` to commands that use that variable.
Use the current host's equivalent shell, file, web, and user-input tools.
Resolve links below from this skill directory. Within an internal workflow,
resolve its `references/`, `scripts/`, and `evals/` from that workflow's
directory; explicit `skills/<plugin>/...` paths start at the plugin root.

# Fusion 360

Work in Fusion through `fzd-fusion`, the plugin's CLI, which runs each command
inside Fusion through the `fusion_bridge` add-in. Turn the user's request into
CLI calls, run them with your shell tool, and read the JSON they return.

`fzd-fusion` below means `~/.local/share/fuzzydroid/fusion/venv/bin/fzd-fusion`
(Windows: `%LOCALAPPDATA%\fuzzydroid\fusion\venv\Scripts\fzd-fusion.exe`).

## Route internally and complete the request

Read the relevant workflow below and follow it in the current task. Load only
the workflows the request needs.

| Goal | Internal workflow |
|---|---|
| Install the plugin, or repair or update its install | [setup](references/workflows/setup.md) |
| Check the install and the connection to Fusion | [doctor](references/workflows/doctor.md) |
| Mate parts, derive frames, or verify seating | [assemble/workflow](references/workflows/assemble/workflow.md) |
| Author or repair drivable joints and mechanism coupling | [rig-joints/workflow](references/workflows/rig-joints/workflow.md) |
| Export rigged CAD to a ROS description or view a URDF | [cad-to-urdf/workflow](references/workflows/cad-to-urdf/workflow.md) |
| Create modeled printable threads or verify threaded seating | [printable-threads/workflow](references/workflows/printable-threads/workflow.md) |
| Build a docked interactive control panel and agent API | [create-palette/workflow](references/workflows/create-palette/workflow.md) |
| Render Fusion animation frames or videos | [animation/workflow](references/workflows/animation/workflow.md) |

For searches, inspection, opening files and ordinary exports, use the CLI
routes below. Load a specialist workflow before its operations, and chain
workflows when the goal spans them: "rig this gripper and export a URDF" needs
rig-joints, then cad-to-urdf, with verification between them. Keep the same
source model, units, frame convention and output destination throughout.

Do not stop after naming a specialist or ask the user to invoke another skill.
Ask only for missing project facts or decisions the workflow needs. If a
downstream stage needs another plugin, load its skill when available; if it is
not, tell the user what is missing rather than inventing its tools.

## Before the first Fusion command of a session

1. Check that the plugin is set up: `~/.config/fuzzydroid/fusion.toml` exists
   (Windows: `%APPDATA%\fuzzydroid\fusion.toml`). If not, follow the
   [setup](references/workflows/setup.md) workflow.
2. Run `fzd-fusion --json launch`. It returns once Fusion can take commands.

## Start and stop Fusion

- Start Fusion with `fzd-fusion --json launch`. Stop Fusion with
  `fzd-fusion --json quit`. Never open, quit or kill Fusion any other way (no
  `open`, `start`, AppleScript, `kill` or `taskkill`).
- `quit` returns `model_changed` when closing would lose a design change, and
  gives each changed document a `save_command` and an `export_command`. For
  the user's design, ask them: save it to their cloud (its `save_command`),
  save it as .f3d (its `export_command`, which writes that document to a file
  of its own), or discard the change (`quit --discard-unsaved`). For a design
  you made, run its `export_command` unless told otherwise. Then run `quit`
  again.
- `launch` returns `sign_in_required` when Fusion waits for an Autodesk
  sign-in. Ask the user to sign in, then run `launch` again. Never type their
  credentials.
- For any other `error`, find its row in
  [lifecycle](references/lifecycle.md) and do what it says. The same file
  explains the fields `launch` and `quit` return.

## Rules

1. Always pass `--json`.
2. When unsure Fusion is still up, run `fzd-fusion --json ping`. On
   `fusion_not_running` or `bridge_not_loaded`, run `launch`.
3. Write exports under `outputs/` in your working folder, never `/tmp/`
   unless the user asks. `export` writes there when you give no `--path`, and
   takes a relative `--path` from your working folder.
4. In code you run with `exec`:
   - Import `adsk.core`, `adsk.fusion` or `adsk.cam` as needed; they exist only
     inside Fusion.
   - Print results to stdout, which `exec` returns in its JSON. Write files
     only when the task asks for them.
   - Never start threads. The bridge runs your code on Fusion's main thread,
     the only thread the Fusion API works on.
   - Take screenshots with `app.activeViewport.saveAsImageFile(path, w, h)`,
     never a screen-capture tool.

## Routing user intent to CLI calls

| User says | You run |
|---|---|
| "is Fusion alive / connected?" | `fzd-fusion --json ping` |
| "open / start Fusion" | `fzd-fusion --json launch` |
| "close / quit Fusion" | `fzd-fusion --json quit` |
| "list my projects" | `fzd-fusion --json project list` |
| "find the SCARA arm" | `fzd-fusion --json project find --term "scara"` |
| "open the SCARA arm" | `project find` first; if it matches more than one file, ask the user which; then `project open --project ... --file ...` |
| "what's in this design?" | `fzd-fusion --json design info` |
| "list the bodies / components / timeline" | `fzd-fusion --json design {bodies\|components\|timeline}` |
| "what's the bounding box?" | `fzd-fusion --json design bbox` (in cm) |
| "export as STEP / STL / F3D" | `fzd-fusion --json export {step\|stl\|f3d}`, which writes the active document to `outputs/<document>.<ext>`, `<document>` being its name as a file name ([cli-commands](references/cli-commands.md)); add `--document-id` for another open document |
| "export as URDF" | Follow the [cad-to-urdf](references/workflows/cad-to-urdf/workflow.md) workflow; it runs `fzd-fusion --json export urdf` |
| "save it / save to my cloud" | `fzd-fusion --json save`; for a design never saved, ask where and add `--project`, `--folder` and `--name` ([lifecycle](references/lifecycle.md)) |
| "convert to USD" | Export STL, then `python3 <plugin-root>/scripts/export_usd.py <stl> <usd>` |
| "import an STL / OBJ mesh" | For rigid parts: write `/tmp/fusion_import_mesh.json` (units, meshes[file, name, xyz_m, rpy]), then `exec` `<plugin-root>/scripts/import_mesh.py`. The meshes land with correct units, as ordinary bodies. |
| "import a URDF / robot into Fusion" | For articulated inputs with a real joint tree: write `/tmp/fusion_import_urdf.json` (urdf path), then `exec` `<plugin-root>/scripts/import_urdf.py`. For a set of rigid meshes, use `import_mesh.py`. |
| "screenshot the viewport" | The snippet under "Capture a viewport screenshot" |
| "run this Python in Fusion" | `printf '<code>' \| fzd-fusion --json exec -` |

Every command and flag: [cli-commands](references/cli-commands.md).

## High-leverage workflows

### View a URDF in the browser

When the user has a ROS-style URDF package (a directory with `urdf/` and
`meshes/`) and wants to see it:

```bash
python3 <plugin-root>/viewer/urdf/serve_urdf.py <pkg_dir> --port 8090
```

It finds the URDFs and serves an interactive viewer with joint sliders. Flags
and options: [urdf-viewer](references/workflows/cad-to-urdf/references/urdf-viewer.md).

### Jog a rigged design's joints

When the user wants to move joints, enter an IK target, or open or close a
gripper on the active rigged design (not an exported URDF):

```bash
python3 <plugin-root>/jog/serve_jog.py   # serves :8093 and docks a palette in Fusion
```

Robot-specific controls come from `jog/profiles/*.json` (UR5e and RG2 are
bundled; an assembly matching several profiles gets each one's section). You
drive the same server through its JSON endpoints: [robot-jog](references/robot-jog.md).

### Generate parametric CAD from a description

When the user says "design a 60×60×50 mm container with a 5 mm dome cap" or
similar, follow [cad-generation](references/cad-generation.md). In short:

1. Write a parametric script to `/tmp/f360_design.py` with a `CONFIG` dict for
   every tunable dimension.
2. Run it: `printf 'exec(open("/tmp/f360_design.py").read())' | fzd-fusion --json exec -`.
3. Capture a viewport screenshot and show it to the user.
4. Iterate by editing `CONFIG` values and running it again.

### Rig a flattened STEP file into a URDF

When the CAD arrives as one STEP with no assembly tree (hundreds of `Body1`,
`Body2`, ... in one component, as with the AgileX Bunker Mini), `export urdf`
does not apply. Follow Flavour B in
[export-flavors](references/workflows/cad-to-urdf/references/export-flavors.md):
import the STEP, cluster bodies by spatial signature, export per-link STLs,
merge them with `trimesh`, and write the URDF by hand.

### Capture a viewport screenshot

```bash
printf 'import adsk.core
app = adsk.core.Application.get()
app.activeViewport.saveAsImageFile("/tmp/fusion_viewport.png", 1920, 1080)
print("ok")' \
  | fzd-fusion --json exec -
```

Then read `/tmp/fusion_viewport.png`. If `launch` reported `design_active:
false`, activate a design first (see [lifecycle](references/lifecycle.md)).

## Unit conventions

Mixed units are the most common cause of an export that is 100× wrong:

| Source | Unit | Convert to URDF metres by |
|---|---|---|
| `body.boundingBox` from Fusion Python API | **cm** | × `0.01` |
| `body.physicalProperties.volume` | **cm³** | × `1e-6` for m³ |
| Inertia from `getXYZMomentsOfInertia()` | **kg·cm²** | × `1e-6` for kg·m² |
| **STL files exported by `exportManager`** | **mm** | × `0.001` |
| **STEP files from external suppliers** | mm (by convention) | × `0.001` |

Convert to metres at every boundary, and never mix cm, mm and m inside one
computation.

## Bundled assets

| Asset | Location | Used by |
|---|---|---|
| CLI source | `lib/fuzzydroid_fusion/fuzzydroid_fusion/cli.py` | Every command |
| Bridge add-in | `addin/fusion_bridge/` | Runs inside Fusion; setup installs it |
| Scripts | `scripts/` (export_urdf, export_usd, import_mesh, import_urdf, search_all_projects, and more) | Run with `exec` |
| URDF viewer | `viewer/urdf/serve_urdf.py` and `viewer/urdf/viewer/` | Browser-side rendering |
| References | `skills/fusion/references/` | Loaded on demand |

## When things break

1. A command returns an `error` code: follow its `remedy`, or its row in
   [lifecycle](references/lifecycle.md).
2. A command fails without an `error` code, or Fusion is fine but the plugin
   is not: run the [doctor](references/workflows/doctor.md) workflow and act on
   its failing rows.
3. `exec` output starts with `ERROR:` and a traceback: fix the script and run
   it again. Common Fusion causes: a shell that fails to compute (fall back to
   a cut-extrude), a feature that fails validation (reorder the operations), a
   profile not found (the sketch is not closed).
4. Anything else: report it at `https://github.com/inbarajaldrin/fuzzydroid/issues`.

## References (load on demand)

- `references/cli-commands.md`: every CLI command with examples.
- `references/lifecycle.md`: what `launch`, `save` and `quit` do, their
  result fields, and what to do for each `error` code.
- `references/bridge-protocol.md`: the bridge's wire format and commands,
  and which copy of the add-in serves. Read it only to debug below the CLI.
- `references/cad-generation.md`: natural language to parametric Python to a
  Fusion design, with the geometry-technique table and the shell fallback.

## Continue into simulation

The USD and Isaac Sim half of the pipeline lives in the isaacsim plugin:

- `/isaacsim:isaacsim (urdf-to-usd workflow)`: import a URDF into Isaac Sim as a driven PhysX articulation.
- `/isaacsim:isaacsim (animation workflow)`: author USD assembly-sequence animation (unlike
  the [animation](references/workflows/animation/workflow.md) workflow here, which ray-traces frames inside Fusion).
- `/isaacsim:isaacsim (add-physics workflow)`: author Isaac Sim collision approximations for CAD parts.
- `/isaacsim:isaacsim (create-extension workflow)`: build an Isaac Sim tool or extension package.
