# fzd-fusion — Full CLI Surface

Every subcommand the agent can invoke via `Bash`. The CLI lives in the plugin
venv (`~/.local/share/fuzzydroid/fusion/venv/bin/fzd-fusion`) and talks to
the `fusion_bridge` add-in over an auto-discovered endpoint (Unix socket on
macOS, TCP 127.0.0.1:8765-8775 on Windows).

## Global flags

| Flag | Effect |
|---|---|
| `--json` | Machine-readable JSON output. **Always pass this when an agent is calling the CLI.** |
| `--host HOST` | Override bridge TCP host (default: auto-discover). |
| `--port N` | Override bridge TCP port (default: auto-discover). |
| `--socket PATH` | Override bridge Unix-socket path (default: auto-discover). |
| `--version` | Print CLI version and exit. |

Set via env instead: `FUSION_BRIDGE_SOCKET`, `FUSION_BRIDGE_HOST`, `FUSION_BRIDGE_PORT`,
`FUSION_BRIDGE_TIMEOUT` (default 300 s).

## Connectivity

```bash
fzd-fusion --json ping
```

Succeeds when the bridge answers. If it is unreachable, the error is
`fusion_not_running` or `bridge_not_loaded` (Fusion runs without the add-in), each
with a `remedy`.

**Always ping first** when a session opens — it's the cheapest "is Fusion alive"
check.

## Start and stop Fusion (macOS only)

```bash
fzd-fusion --json launch [--timeout 300]
fzd-fusion --json quit [--wait-uploads] [--upload-timeout 600] [--discard-unsaved] [--timeout 180]
```

| Flag | Effect |
|---|---|
| `launch --timeout` | Seconds to wait for Fusion to become ready (default 300). |
| `quit --wait-uploads` | Wait for queued cloud uploads to finish instead of pausing them until the next launch. |
| `quit --upload-timeout` | With `--wait-uploads`, seconds to wait for the uploads (default 600). |
| `quit --discard-unsaved` | Close the documents `quit` otherwise refuses to close (`model_changed`), discarding their unsaved changes. |
| `quit --timeout` | Seconds to wait for Fusion to exit after its Exit command (default 180). |

What they do, what they return and their typed errors: `references/lifecycle.md`. On
Windows the user starts and quits Fusion.

## Project / file operations

```bash
# List all projects in the active Fusion data hub
fzd-fusion --json project list

# Build the local file cache (slow — minutes; do once per session)
fzd-fusion --json project cache

# Search the cached index (instant)
fzd-fusion --json project find --term "scara"

# Live search the Fusion cloud (slow — 30–60 s)
fzd-fusion --json project search --term "scara"

# Open a file. Required: --project, --file. Optional: --folder (repeat for nested)
fzd-fusion --json project open \
  --project "SO-ARM101" --file "arm_base"

fzd-fusion --json project open \
  --project "Default Project" --file "widget" \
  --folder "MyProject" --folder "parts"
```

When the user's request is ambiguous ("open the scara"), run `project find` first,
present candidates, and confirm before opening.

## Design inspection

```bash
fzd-fusion --json design info         # document name, root body count, occurrence count
fzd-fusion --json design bodies       # names of the root component's bodies
fzd-fusion --json design components   # list component occurrences
fzd-fusion --json design bbox         # bounding box (min/max XYZ in cm)
fzd-fusion --json design timeline     # feature history
```

All return JSON; `bbox` reports cm (Fusion's internal unit) — multiply by 0.01 for
metres.

## Export

```bash
fzd-fusion --json export step --path ./outputs/out.step
fzd-fusion --json export stl  --path ./outputs/out.stl
fzd-fusion --json export f3d  --path ./outputs/out.f3d

fzd-fusion --json export urdf \
  --path ./outputs/scara_urdf \
  --pkg-name scara_description \
  --robot-name scara_arm
```

- `step` / `stl` / `f3d` are first-class bridge commands.
- `urdf` runs `plugins/fusion/scripts/export_urdf.py` inside Fusion via the bridge's
  `exec_python`. Requires the design to follow the conventions in
  `references/cad-to-urdf.md`.
- USD is a separate post-process: `fzd-fusion export stl` → run
  `plugins/fusion/scripts/export_usd.py <stl> <usd>` standalone.

If `--path` is omitted, output goes to `./outputs/<active_doc_name>.<ext>` — never
`/tmp/` (one of the hard rules).

## Execute Python inside Fusion

```bash
# One-liner
fzd-fusion --json exec --code "import adsk.core; print(adsk.core.Application.get().activeDocument.name)"

# Multi-line via stdin
printf 'import adsk.core
app = adsk.core.Application.get()
print(app.activeDocument.name)' \
  | fzd-fusion --json exec -

# Persistent session — variables survive between calls
fzd-fusion --json exec --code "x = 42" --session-id work --persistent
fzd-fusion --json exec --code "print(x)" --session-id work --persistent
```

Hard rules for code sent via `exec`:

1. Import `adsk.core`, `adsk.fusion`, `adsk.cam` at the top — they only exist inside
   Fusion's Python runtime.
2. Print results to stdout — the CLI captures stdout and returns it in the JSON
   response. Don't write to files unless the task explicitly says so.
3. For screenshots, use `app.activeViewport.saveAsImageFile(path, w, h)` — never
   Peekaboo or macos-control.
4. Never spawn background threads. The bridge marshals to the Fusion main UI
   thread; threading from your Python code bypasses that and crashes Fusion.

## Run a bundled script

```bash
printf "exec(open('plugins/fusion/scripts/export_step.py').read())" \
  | fzd-fusion --json exec -
```

Bundled scripts (in `plugins/fusion/scripts/`):

| Script | Purpose |
|---|---|
| `search_all_projects.py` | Scan all projects/folders in Fusion |
| `open_file.py` | Open a file by project/folder path |
| `export_step.py` | Export active design as STEP |
| `export_urdf.py` | Full ROS 2 URDF package export — see `references/cad-to-urdf.md` |
| `export_single_urdf.py` | Single-link URDF |
| `export_multi_link_urdf.py` | Multi-link URDF |
| `export_usd.py` | STL → USD post-processor (standalone, uses `pxr`, not Fusion API) |
| `create_container_with_cap.py` | Parametric container + cap example |

The first 6 expect to run inside Fusion's runtime (`exec(open(...).read())` via
the bridge). `export_usd.py` is standalone.

## Generic API access

For Fusion API calls the CLI doesn't wrap explicitly:

```bash
fzd-fusion --json api call --path "design.rootComponent.bRepBodies.count"

# Store a reference for chained calls
fzd-fusion --json api call \
  --path "rootComponent.sketches.add" \
  --args '["rootComponent.xYConstructionPlane"]' \
  --store-as sketch1

# Search the Fusion API docs
fzd-fusion --json api docs --search "ExtrudeFeatures"

# Get the online docs URL
fzd-fusion --json api online --class "Sketch" --member "profiles"

# Clear stored references
fzd-fusion --json api clear
```

## Interactive REPL (non-agent use)

```bash
fzd-fusion           # default behaviour with no subcommand
fzd-fusion repl      # explicit REPL
```

Agents should not use the REPL — every call should be a discrete one-shot for
auditability.

## Resolving the venv-bound CLI from a workflow

Internal setup and doctor workflows need to find the
venv's Python at runtime. The canonical snippet:

```bash
VENV_PYTHON=$(python3 -c "
import tomllib, os, sys
from pathlib import Path
cfg = (Path(os.environ['APPDATA']) / 'fuzzydroid' / 'fusion.toml') if os.name == 'nt' \
      else Path.home() / '.config' / 'fuzzydroid' / 'fusion.toml'
if not cfg.exists():
    sys.exit(1)
state = tomllib.loads(cfg.read_text())
venv = Path(state['venv_path'])
print(venv / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python'))
")

if [ -z "$VENV_PYTHON" ]; then
    echo "fusion plugin is not set up - run workflows/setup.md first"
    exit 1
fi

"$VENV_PYTHON" -m fuzzydroid_fusion.cli --json <subcommand>
```

For ad-hoc invocations from the agent's Bash tool, the binary is at
`~/.local/share/fuzzydroid/fusion/venv/bin/fzd-fusion` (macOS) or
`%LOCALAPPDATA%\fuzzydroid\fusion\venv\Scripts\fzd-fusion.exe` (Windows).
The agent can use that path directly without the TOML lookup.
