# fzd-fusion commands

Every command, with the `--json` you always pass.

## Global flags

| Flag | Effect |
|---|---|
| `--json` | JSON output. Always pass it. |
| `--socket PATH` | Use this bridge Unix socket instead of discovering one. |
| `--pipe NAME` | Windows: use this bridge named pipe instead of discovering one (`\\.\pipe\` may be left out). |
| `--version` | Print the CLI version and exit. |

The same overrides as environment variables: `FUSION_BRIDGE_SOCKET`,
`FUSION_BRIDGE_PIPE`. `FUSION_BRIDGE_TIMEOUT` sets how
long a command waits for Fusion, in whole seconds (default 300).

## Connectivity

```bash
fzd-fusion --json ping
```

Succeeds when the bridge answers, with the add-in's `addin_path` and
`addin_fingerprint`; otherwise returns `fusion_not_running` or
`bridge_not_loaded`.

## Start and stop Fusion

```bash
fzd-fusion --json launch [--timeout 300]
fzd-fusion --json quit [--wait-uploads] [--upload-timeout 600] [--discard-unsaved] [--timeout 180]
```

| Flag | Effect |
|---|---|
| `launch --timeout` | Seconds to wait for Fusion to become ready (default 300). |
| `quit --wait-uploads` | Wait for queued cloud uploads to finish instead of pausing them until Fusion's next start. |
| `quit --upload-timeout` | With `--wait-uploads`, seconds to wait for the uploads (default 600). |
| `quit --discard-unsaved` | Close the documents `quit` otherwise refuses to close (`model_changed`), discarding their changes. |
| `quit --timeout` | Seconds to wait for Fusion to exit after its Exit command (default 180). |

## Projects and files

```bash
# List the projects in the active Fusion hub
fzd-fusion --json project list

# Build the local file index (slow, minutes; once per session)
fzd-fusion --json project cache

# Search the index (instant)
fzd-fusion --json project find --term "scara"

# Search the Fusion cloud live (slow, 30–60 s)
fzd-fusion --json project search --term "scara"

# Open a file. Required: --project, --file. Optional: --folder, repeated for nested folders
fzd-fusion --json project open \
  --project "SO-ARM101" --file "arm_base"

fzd-fusion --json project open \
  --project "Default Project" --file "widget" \
  --folder "MyProject" --folder "parts"
```

## Design inspection

```bash
fzd-fusion --json design info         # the active document's name and id, root body count, occurrence count
fzd-fusion --json design bodies       # names of the root component's bodies
fzd-fusion --json design components   # component occurrences
fzd-fusion --json design bbox         # bounding box, min and max XYZ in cm
fzd-fusion --json design timeline     # feature history
```

## Export

```bash
fzd-fusion --json export step [--path outputs/part.step] [--document-id ID] [--overwrite]
fzd-fusion --json export stl  [--path outputs/part.stl]  [--document-id ID] [--overwrite]
fzd-fusion --json export f3d  [--path outputs/part.f3d]  [--document-id ID] [--overwrite]

fzd-fusion --json export urdf \
  [--path outputs/scara_urdf] \
  [--pkg-name scara_description] \
  [--robot-name scara] \
  [--document-id ID] [--overwrite]
```

| Flag | Effect |
|---|---|
| `--path` | Where to write. A relative path is taken from your working folder. |
| `--document-id`, `--document` | The open document to export, by id or by a name only it has (default: the active one). |
| `--overwrite` | Replace the file at `--path`. Without it an existing file is refused (`export_exists`); for `urdf`, a folder holding anything but an earlier export of this document. |

Without `--path`, a file goes to `outputs/<document>.<ext>` and a URDF package
to `outputs/<document>_urdf`, in your working folder. `<document>` is the
document's name without its version (` v3`), with spaces and characters a
file name cannot hold made `_`. The reply's `path` is where it went, and
`document_id` which document it was.

`urdf` writes a ROS 2 package folder, and needs a design that follows the
[exporter recipe](workflows/cad-to-urdf/references/exporter-recipe.md)
conventions. It makes the document active first. Without `--pkg-name` and
`--robot-name`, the package is `<name>_description` and the robot `<name>`,
where `<name>` is `<document>` as a ROS name: lowercase letters, digits and
`_`. If it reports it cannot find the plugin's scripts, run it with
`CLAUDE_PLUGIN_ROOT=<plugin-root>`.

## Save to the cloud

```bash
fzd-fusion --json save [--document-id ID] [--description TEXT]
fzd-fusion --json save --document-id ID --project PROJECT [--folder FOLDER ...] --name NAME
```

| Flag | Effect |
|---|---|
| `--document-id`, `--document` | The open document to save, by id or by a name only it has (default: the active one). |
| `--description` | The version's description. |
| `--project`, `--folder`, `--name` | Save the document into this project and folder as a new file under this name (`--name` is required with `--project`). A document never saved needs them; one saved before gets a new version where it is without them. Repeat `--folder` for nested folders. |

When to save, and its errors: [lifecycle](lifecycle.md).

## Run Python inside Fusion

```bash
# As an argument
fzd-fusion --json exec "import adsk.core; print(adsk.core.Application.get().activeDocument.name)"

# From stdin, for several lines
printf 'import adsk.core
app = adsk.core.Application.get()
print(app.activeDocument.name)' \
  | fzd-fusion --json exec -

# A persistent session: variables survive between calls with the same --session-id
fzd-fusion --json exec "x = 42" --session-id work --persistent
fzd-fusion --json exec "print(x)" --session-id work --persistent
```

## Run a bundled script

```bash
printf "exec(open('<plugin-root>/scripts/search_all_projects.py').read())" \
  | fzd-fusion --json exec -
```

Scripts in `<plugin-root>/scripts/`. All but `export_usd.py` run inside
Fusion this way; run `export_usd.py` with `python3` on its own, since it uses
`pxr` rather than the Fusion API. For STEP, STL, F3D and URDF, run `export`
instead: it records the export, so `quit` counts the design as kept.

| Script | Purpose |
|---|---|
| `search_all_projects.py` | Scan every project and folder in Fusion |
| `open_file.py` | Open a file by project and folder path |
| `export_step.py` | Export the active design as STEP |
| `export_urdf.py` | Full ROS 2 URDF package; what `export urdf` runs |
| `export_single_urdf.py` | Single-link URDF |
| `export_multi_link_urdf.py` | Multi-link URDF |
| `export_usd.py` | Convert an STL to USD |
| `import_mesh.py` | Import OBJ, STL or 3MF meshes with their units, reading `/tmp/fusion_import_mesh.json` |
| `import_urdf.py` | Import a URDF as an assembly with its joint tree, reading `/tmp/fusion_import_urdf.json` |
| `create_container_with_cap.py` | Example parametric container and cap |

## Generic API access

For Fusion API calls the CLI does not wrap:

```bash
fzd-fusion --json api call --path "design.rootComponent.bRepBodies.count"

# Store a result for chained calls
fzd-fusion --json api call \
  --path "rootComponent.sketches.add" \
  --args '["rootComponent.xYConstructionPlane"]' \
  --store-as sketch1

# Search the Fusion API docs
fzd-fusion --json api docs --search "ExtrudeFeatures"

# Get the online docs URL
fzd-fusion --json api online --class "Sketch" --member "profiles"

# Clear stored results
fzd-fusion --json api clear
```

## Interactive REPL

`fzd-fusion` with no command, or `fzd-fusion repl`, opens a REPL for people at
a terminal. Don't use it; run each command on its own.
