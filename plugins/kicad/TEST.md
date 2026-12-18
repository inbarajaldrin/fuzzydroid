# Qualification

## Automated checks

From `lib/fuzzydroid_kicad`, on macOS, Windows or Linux:

```bash
uv run --python 3.11 --extra dev python -m pytest -q
uv run --python 3.11 --extra dev --with ruff==0.15.10 ruff check . ../../scripts
```

The default suite tests registry validation, dynamic catalog behavior, token
authentication, ambiguous process selection, queued cancellation, uncertain
started-write timeouts, setup idempotence, preservation of unrelated files,
archive traversal rejection, dependency drift and JSON CLI errors. It also covers
how each platform differs: the Windows launcher's exit codes and Ctrl-C, the
bindings build under a non-ASCII user folder, menu labels on each toolkit, UTF-8
kicad-cli output, an AppImage known by its signature, side-by-side and per-user
Windows installs, and the kicad-cli lookup (never the current folder, the
recorded install before PATH, a stale record skipped). The bindings-build test
installs the real protoc-wheel-0, so it needs the network or uv's cache. Live
edits are skipped unless the target is explicitly selected.

## Running the CLI by hand

`fzd-kicad` is installed in the plugin venv that setup records in `kicad.toml`.
From this plugin directory, the portable launcher finds it there:

```bash
uv run --no-project --python 3.11 ./scripts/run.py --json tools
uv run --no-project --python 3.11 ./scripts/run.py --json ping --backend native
```

With the plugin venv on PATH, the same commands are `fzd-kicad --json tools`
and `fzd-kicad --json ping --backend native`. The bundled `.mcp.json` starts the
MCP server from the same installed runtime.

## Live PCB test

Use a saved LED demo board containing R1, open in the PCB Editor with the plugin
loaded and the API enabled. Set `FZD_KICAD_LIVE_BOARD` to its absolute path.
Optionally set `FZD_KICAD_TEST_LIBRARY` to KiCad's `LED_THT.pretty` folder to
qualify real library loading too:

| KiCad | `LED_THT.pretty` |
|---|---|
| macOS | `/Applications/KiCad/KiCad.app/Contents/SharedSupport/footprints/LED_THT.pretty` |
| Windows | `C:\Program Files\KiCad\10.0\share\kicad\footprints\LED_THT.pretty` |
| Linux package | `/usr/share/kicad/footprints/LED_THT.pretty` |
| Linux AppImage | `share/kicad/footprints/LED_THT.pretty` under the running editor's `APPDIR` mount |

Run the test with the plugin venv's Python (the `venv_path` in `kicad.toml`;
`bin/python`, or `Scripts\python.exe` on Windows): it has the bindings setup
built and the installed `fzd-kicad` the test calls. Install pytest into it, then
from `lib/fuzzydroid_kicad`:

```bash
<venv-python> -m pytest tests/test_live.py -q
```

Run it as the user whose desktop session shows the editor. On Linux a virtual
X display such as Xvfb works.

The test moves/restores R1, forces an IPC rollback, rejects a wrong board path,
adds/removes a real library LED, and checks the entire board snapshot matches its
starting state. It registers a temporary project tool,
executes it from the native panel and MCP, and unregisters it. It renders a fresh
live snapshot to a temporary PNG. The panel and MCP results must agree.

These are actual application tests, not mock evidence. The test intentionally
does not save probe mutations. Save the restored board and run final project DRC
after qualification if the app's modified flag changed. The 3D Viewer and tool
panel it opens stay open; close them before closing the editor.

## Live fabrication and Fusion handoff

Run the handoff command in `skills/kicad/references/handoff.md` with both
applications connected and a fresh
output directory. The qualified LED demo passes ERC, DRC and schematic parity,
exports seven Gerber layers and six plated holes, and imports all three part
models into Fusion. The imported outline measures 35 × 25 mm; finished PCB stack
geometry measures 1.61 mm versus nominal 1.6 mm, within the recorded 0.05 mm CAD
exchange tolerance. The core alone measures 1.51 mm, so the STEP preset includes
copper, pads and solder mask. Local STEP, F3D, application previews and the
hash-linked receipt are retained. Unit tests check that failed ERC/DRC blocks
fabrication, existing exports are preserved, and multilayer boards cannot use
the two-layer preset.

## Release gates

- The live PCB test on each platform in `skills/kicad/references/compatibility.md`.
- Plugin/skill manifest validation and a scan for machine-specific paths.
- Install the built wheel in a clean environment and invoke the installed CLI.
- Confirm Fusion imports/settings remain intact.
- No complete schematic or arbitrary-GUI coverage claim.
