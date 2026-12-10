# Fusion Bridge — Wire Protocol

Reference for the protocol between the CLI and the `fusion_bridge` add-in.
Transport: Unix domain socket on macOS (`~/.config/fuzzydroid/fusion_bridge.sock`),
TCP 127.0.0.1:8765-8775 on Windows. The live endpoint is advertised in
`fusion_bridge.json` in the fuzzydroid config folder (`~/.config/fuzzydroid` on
macOS, `%APPDATA%\fuzzydroid` on Windows); clients ping it before trusting it,
and accept only a reply carrying `"bridge": "fusion_bridge"`.
Agents normally never see this layer — they call the CLI, which serialises to JSON
and sends here. Documented for: low-level debugging, writing custom clients, and
understanding why certain failures look the way they do.

## Architecture

```
CLI (Python)
  │
  ▼
UDS or TCP socket  (newline-delimited JSON, one command per connection)
  │
  ▼
fusion_bridge add-in  (runs inside Fusion 360 on the main UI thread via CustomEvent)
  │
  ▼
Fusion 360 API  (adsk.core, adsk.fusion, adsk.cam)
```

The CLI never imports the Fusion API directly. Every operation is one JSON line
sent over the socket. The bridge marshals all API calls onto Fusion's main UI thread
(threading directly into the Fusion API crashes the process).

## Connection lifecycle

One command per connection:

1. CLI resolves the endpoint (env override -> discovery file -> default socket -> TCP scan) and connects.
2. CLI sends one JSON object on one line, terminated by `\n`.
3. Bridge enqueues the command via `app.fireCustomEvent`.
4. Bridge handler runs on the main UI thread, executes the command, writes the
   response to the socket.
5. CLI reads one JSON line.
6. CLI closes the socket.

No streaming, no keepalive, no pipelining. Each call is a fresh connection.

## Request format

```json
{"cmd": "<command_name>", "timeout": 300, "key1": "value1", "key2": ...}
```

`timeout` (seconds, default 300) bounds how long the bridge waits for Fusion's
main thread. A command the main thread has not started by then is cancelled
and never runs; the reply is
`{"status": "error", "error": "bridge_timeout", "cancelled": true}`. A command
that started but did not finish in time runs to completion, and the reply says
`"cancelled": false`. The CLI sends its own timeout with every command and
waits a few seconds longer for this reply.

## Protocol version

`ping` reports `protocol`. Version 2 adds the request `timeout` with
cancellation, `startup_complete` in `ping` and in the discovery file, and the
model-baseline commands. `launch` and `quit` refuse an older add-in with
`bridge_outdated`; Fusion loads the add-in only when it starts.

## Response format

```json
{"status": "ok", ...}
{"status": "error", "message": "<description>", ...}
```

`status` is always present; the other top-level fields depend on the command
(see the tables below and "Errors").

## Supported commands (22)

### Connectivity

| Command | Payload | Returns |
|---|---|---|
| `ping` | `{}` | `{"status": "ok", "message": "pong", "bridge": "fusion_bridge", "pid": <fusion_pid>, "protocol": 2, "startup_complete": <bool>}` |

`ping` is answered off the main thread, so it works while a dialog blocks
Fusion. `startup_complete` turns true when Fusion fires `startupCompleted` (or
is already true when the add-in is started by hand later); the add-in then
rewrites its discovery file, so a client watching that folder hears it.

### Model baselines

`quit` uses these commands. The add-in keeps one model-fingerprint baseline per
document, keyed by `Document.creationId`, in `fusion_model_baselines.json` in
the config folder. It records one on `record_baselines`, `open_file`, every
`export_*`, and Fusion's `documentSaved` event. What a fingerprint covers and
when a document counts as changed: `references/lifecycle.md`.

| Command | Payload | Returns |
|---|---|---|
| `record_baselines` | `{"reason": "...", "scope": "all"\|"active", "only_new_in_session": bool}` | `documents`: what was recorded per document |
| `model_changes` | `{}` | `documents`: per document `verdict` (`unchanged`, `changed`, `unsaved_when_first_seen`, `no_baseline`, `not_a_design`, `unreadable`), `changed` sections, `baseline` and `current` summaries, `would_lose_changes` |
| `close_documents` | `{"discard_unsaved": bool}` | Closes every document without saving in one main-thread step, or none: `refused` lists documents that would lose changes when `discard_unsaved` is false |

### Project / file operations

| Command | Payload | Description |
|---|---|---|
| `list_projects` | `{}` | All projects in the active Fusion data hub |
| `open_file` | `{"project": "...", "file": "...", "folders": [...]}` | Open a file (folders = list, may be empty) |
| `search_files` | `{"term": "..."}` | Live search across all projects (slow) |
| `cache_files` | `{}` | Build a local index of every project file |
| `search_cached` | `{"term": "..."}` | Search the cached index (instant) |

### Design inspection

| Command | Payload | Returns |
|---|---|---|
| `get_document` | `{}` | `name` of the active document, `bodies` (root component body count), `components` (occurrence count) |
| `list_bodies` | `{}` | `bodies`: names of the root component's bodies |
| `list_components` | `{}` | `components`: names of every occurrence |
| `get_bounding_box` | `{}` | `{"min": {"x", "y", "z"}, "max": {"x", "y", "z"}}` in **cm** |
| `get_timeline` | `{}` | `count` and `items`: the design's feature history |

### Export

| Command | Payload | Description |
|---|---|---|
| `export_step` | `{"path": "..."}` | Export active design as STEP |
| `export_stl` | `{"path": "..."}` | Export active design as STL — **mm units** |
| `export_f3d` | `{"path": "..."}` | Export as F3D archive |

Each returns `path`, `size`, `document`, and `baseline` (what was recorded).

URDF and USD are not single bridge commands — they're orchestrated client-side by
the CLI, which runs `scripts/export_urdf.py` (URDF) or `scripts/export_usd.py`
(USD) via `exec_python`.

### Generic API

| Command | Payload | Notes |
|---|---|---|
| `api_call` | `{"api_path": "...", "args": [...], "kwargs": {...}, "store_as": "...", "return_properties": [...]}` | Call any Fusion API method by dotted path |
| `api_docs` | `{"search_term": "...", "category": "<class>", "max_results": 5}` | Search bundled API docstrings |
| `online_docs` | `{"class_name": "...", "member_name": "..."}` | Return the Autodesk online docs URL |
| `exec_python` | `{"code": "...", "session_id": "...", "persistent": false}` | Execute arbitrary Python in Fusion's runtime |
| `clear_context` | `{}` | Drop all `store_as` references |

`store_as` lets you chain calls without re-resolving objects:

```json
{"cmd": "api_call", "api_path": "rootComponent.sketches.add",
 "args": ["rootComponent.xYConstructionPlane"], "store_as": "sketch1"}
{"cmd": "api_call", "api_path": "sketch1.sketchCurves.sketchLines.addByTwoPoints",
 "args": [[0,0,0], [1,0,0]]}
```

## Errors

Every error reply has `"status": "error"` and a `message`. Errors with a known
cause also carry an `error` code:

| `error` | Set by | Meaning |
|---|---|---|
| `bad_request` | add-in | A bad `timeout`, or a missing or invalid field of `record_baselines` or `close_documents` |
| `bridge_timeout` | add-in | Fusion's main thread did not take or finish the command in time; `cancelled` says whether it ran (see "Request format") |
| `bridge_timeout` | client | The add-in never answered; `cancelled` is null |
| `fusion_not_running`, `bridge_not_loaded` | client | No endpoint answered the verifying ping; `remedy` says what to do |

Other errors carry only `message`:

- `Unknown command: <cmd>`: a typo in `cmd`, or an add-in older than the CLI.
- A command's own failure, such as `No active design` or `Project not found: <name>`.
- An exception inside a command handler, which adds `traceback`.
- `Connection error (<endpoint>): ...`: the client's connection failed mid-command.

Code run by `exec_python` that raises is not an error reply: the reply is `ok`,
and its `output` starts with `ERROR:` followed by the traceback.

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `FUSION_BRIDGE_SOCKET` | auto-discover | CLI |
| `FUSION_BRIDGE_HOST` | `127.0.0.1` | CLI |
| `FUSION_BRIDGE_PORT` | auto-discover | CLI |
| `FUSION_BRIDGE_TIMEOUT` | `300` (seconds) | CLI |
| `CLAUDE_PLUGIN_ROOT` | (unset) | CLI's URDF export to locate `scripts/export_urdf.py` |

## Add-in location

The bridge add-in lives at `plugins/fusion/addin/fusion_bridge/` and is symlinked
into Fusion's AddIns directory by `workflows/setup.md`:

- macOS: `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns/fusion_bridge`
- Windows: `%APPDATA%\Autodesk\Autodesk Fusion 360\API\AddIns\fusion_bridge`

The user enables it once via **Shift+S → Add-Ins → fusion_bridge → Run** (with
**Run on Startup** ticked). After that, subsequent Fusion launches auto-load the
bridge.
