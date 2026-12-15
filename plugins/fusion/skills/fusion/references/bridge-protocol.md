# Fusion bridge protocol

How `fzd-fusion` talks to the `fusion_bridge` add-in inside Fusion. Use
`fzd-fusion` for your work; read this only to debug below the CLI or to write
another client.

## Endpoint

The add-in listens at a fixed address that only its own computer reaches:

| | Transport | Address | Who may connect |
|---|---|---|---|
| macOS | Unix socket | `~/.config/fuzzydroid/fusion_bridge.sock` | The user (file mode 0600) |
| Windows | Named pipe | `\\.\pipe\fuzzydroid-fusion-<SID>`, the SID of the account Fusion runs as | That account, SYSTEM and the Administrators group; never another computer |

Each account has its own pipe name. While a bridge serves it, a second
bridge cannot take it. Any account can create a pipe of a name no bridge
holds, so trust a pipe only by its own security, read from the handle you
connected with (`GetSecurityInfo`): its owner must be the account its name
carries, or the Administrators group (which owns what an elevated process
creates); its access list exactly the bridge's: full access for that
account, SYSTEM and Administrators, and nothing for anyone else; and its
mandatory label, if it has one, at least medium integrity, since what a
sandboxed (low integrity) process of the account creates is labelled low.
Never trust a pipe by the process serving it: a process id can be reused.

The add-in advertises its live endpoint in `fusion_bridge.json` in the
fuzzydroid config folder (`~/.config/fuzzydroid` on macOS,
`%APPDATA%\fuzzydroid` on Windows):

```json
{"transport": "uds", "path": "...", "pid": 123, "owner": "...", "protocol": 2, "startup_complete": true}
{"transport": "pipe", "pipe": "\\\\.\\pipe\\fuzzydroid-fusion-S-1-5-21-...", "pid": 123, "...": "..."}
```

Find the endpoint in this order: `FUSION_BRIDGE_PIPE` (Windows) or
`FUSION_BRIDGE_SOCKET`, your discovery file, then the default socket, or on
Windows your account's pipe. On Windows, then try the pipe of the other
account that runs Fusion, by its fixed name: with several, the one of the
user signed in on the PC's screen, and with none of them signed in there,
refuse (`bridge_ambiguous`); never read another account's discovery file,
which that account writes. Only an administrator finds and reaches another
account's bridge. Open only a name of the form
`\\.\pipe\fuzzydroid-fusion-<SID>`, never a pipe of another computer or a
file. Send `ping` to each candidate and trust only a reply carrying
`"bridge": "fusion_bridge"`: a discovery file can be stale.

An older add-in serves TCP on Windows, at an address any account of the
computer can take, and says so in its discovery file:
`{"transport": "tcp", "host": "127.0.0.1", "port": ...}`. Never connect to
it. `launch`, `quit` and doctor report `bridge_serves_tcp` while Fusion runs
it: the user quits Fusion by hand, setup installs the current add-in, and
`launch` starts Fusion with it.

## From another computer

The bridge is never reachable from another computer. Run the CLI on the
computer running Fusion, over ssh: the `fzd-fusion` of a plugin install
there (`venv_path` in its `fusion.toml` names the venv; on Windows the CLI
is `<venv>\Scripts\fzd-fusion.exe`).

```bash
ssh <pc> <fzd-fusion> --json ping
ssh <pc> <fzd-fusion> --json export step --path C:/Users/<user>/exports/part.step
scp <pc>:C:/Users/<user>/exports/part.step .
```

- On Windows, an ssh login as an administrator reaches the pipe of the
  account running Fusion (of several, the one signed in on the PC's
  screen). Any other account reaches only its own.
- `launch` and `quit` hand off to the signed-in user's session
  ([lifecycle](lifecycle.md)); the other commands talk to the pipe directly.
- Exports and every other file a command writes land on that computer. Give
  `--path` as a path there, and copy the files back with `scp`.

## Requests and replies

One command per connection: connect, send one JSON object on one line ending
in `\n`, read one JSON line back, close.

```json
{"cmd": "<command>", "timeout": 300, "key1": "value1"}
{"status": "ok", "...": "..."}
{"status": "error", "message": "<description>", "error": "<code, when the cause is known>"}
```

The add-in runs every command but `ping` on Fusion's main thread, one at a
time. `timeout` (seconds, default 300) bounds the wait for it:

- `"error": "bridge_timeout", "cancelled": true`: the command never started
  and never will. Send it again if you still need it.
- `"error": "bridge_timeout", "cancelled": false`: the command started and
  runs to completion. Check its effect before sending it again.

Wait a few seconds longer than `timeout` for the reply, so the add-in's own
timeout reply arrives first.

## Protocol version

`ping` reports `protocol`; this document describes version 2. `quit` refuses
an add-in older than that with `bridge_outdated`. An add-in that lacks a
command answers `Unknown command: <cmd>`; Fusion loads an add-in's code only
when it starts, which `launch` and doctor check with `addin_fingerprint` (see
below).

## Commands

### Connectivity

| Command | Payload | Returns |
|---|---|---|
| `ping` | `{}` | `message: "pong"`, `bridge: "fusion_bridge"`, `pid` (Fusion's), `protocol`, `startup_complete`, `addin_path`, `addin_fingerprint` |

`ping` answers even while a dialog blocks Fusion's main thread.
`startup_complete` is true once Fusion has finished starting; the add-in then
rewrites the discovery file. `addin_path` is the folder of the copy of the
add-in that answers, with links resolved. `addin_fingerprint` identifies
the Python code that copy runs, as Fusion loaded it.

### Model baselines

`quit` uses these. What a fingerprint covers, when one is recorded, and when
a document counts as changed: [lifecycle](lifecycle.md).

| Command | Payload | Returns |
|---|---|---|
| `record_baselines` | `{"reason": "...", "scope": "all"\|"active", "document_id": "...", "only_new_in_session": bool}` | `documents`: what was recorded for each (with `document_id`, only that document) |
| `model_changes` | `{}` | `documents`: per document `verdict`, `changed` sections, `baseline` and `current` summaries, `would_lose_changes` |
| `close_documents` | `{"discard_unsaved": bool}` | Closes every document without saving, or none: with `discard_unsaved` false, `refused` lists the documents that would lose changes and nothing closes |

### Projects and files

| Command | Payload | Returns |
|---|---|---|
| `list_projects` | `{}` | `projects` in the active hub |
| `open_file` | `{"project": "...", "file": "...", "folders": [...]}` | `opened`, `baseline` |
| `search_files` | `{"term": "..."}` | `matches` across every project, searched live (slow) |
| `cache_files` | `{}` | Builds a local index of every project file |
| `search_cached` | `{"term": "..."}` | `matches` in that index (instant) |

### Design inspection

| Command | Payload | Returns |
|---|---|---|
| `get_document` | `{"document_id": "..."}` or `{"document": "..."}` | `name`, `id`, `active`, `saved`, `modified`, `bodies` (root component), `components` (occurrences) of that document, or of the active one |
| `list_bodies` | `{}` | `bodies`: the root component's body names |
| `list_components` | `{}` | `components`: every occurrence's name |
| `get_bounding_box` | `{}` | `min` and `max` `{x, y, z}`, in cm |
| `get_timeline` | `{}` | `count` and `items`: the feature history |

### Export and save

| Command | Payload | Returns |
|---|---|---|
| `export_step`, `export_stl`, `export_f3d` | `{"path": "...", "document_id": "...", "overwrite": false}` | `path`, `size`, `document`, `document_id`, `baseline`. STL is in mm. |
| `save_document` | `{"document_id": "...", "description": "...", "project": "...", "folders": [...], "name": "..."}` | `document`, `document_id`, `saved` (`new_version`, `unchanged` or `save_as`), `baseline`, `has_active_jobs`, and `previous_document_id` when the save gave the document a new id |

`get_document`, the exports and `save_document` act on the document
`document_id` names (Fusion's `creationId`), or `document` (a name only one
open document has), or else the active one. A name several open documents
share is refused (`document_ambiguous`).

Send an export `path` as an absolute path: Fusion resolves a relative one
against its own working folder. Without a path, the file goes to the system
temp folder as `<document>.<ext>`. An existing file is replaced only with
`"overwrite": true`. The export is written beside `path` first and moved
there once Fusion wrote it, so a failed export leaves `path` as it was.

`save_document` saves to the user's Fusion cloud. With `project` (and
`folders`) it saves the document there as a new file named `name` (required
with `project`); otherwise it adds a version to a document saved before.
Fusion gives a document a new id when it is first saved.

URDF and USD exports are not bridge commands: `export urdf` sends
`scripts/export_urdf.py` through `exec_python`, and `scripts/export_usd.py`
runs outside Fusion.

### Generic API

| Command | Payload | Notes |
|---|---|---|
| `api_call` | `{"api_path": "...", "args": [...], "kwargs": {...}, "store_as": "...", "return_properties": [...]}` | Calls any Fusion API method or property by dotted path |
| `api_docs` | `{"search_term": "...", "category": "<class>", "max_results": 5}` | Searches the API docstrings in Fusion |
| `online_docs` | `{"class_name": "...", "member_name": "..."}` | The Autodesk online docs URL |
| `exec_python` | `{"code": "...", "session_id": "...", "persistent": false}` | Runs Python in Fusion; `output` is what it printed |
| `clear_context` | `{}` | Drops every `store_as` result |

`store_as` keeps a result for later calls:

```json
{"cmd": "api_call", "api_path": "rootComponent.sketches.add",
 "args": ["rootComponent.xYConstructionPlane"], "store_as": "sketch1"}
{"cmd": "api_call", "api_path": "sketch1.sketchCurves.sketchLines.addByTwoPoints",
 "args": [[0,0,0], [1,0,0]]}
```

## Errors

What each `error` code means and what to do: [lifecycle](lifecycle.md). The
add-in sets `bad_request`, `bridge_timeout`, and the codes of the document,
export and `save_document` commands, each with a `remedy`; the client sets
`bridge_timeout` with `cancelled: null` when no reply came, and
`fusion_not_running` or `bridge_not_loaded` when no endpoint answered.

Errors without a code carry only `message`:

| `message` | Cause |
|---|---|
| `Unknown command: <cmd>` | A typo in `cmd`, or an add-in older than the client |
| A command's own failure, such as `Project not found: <name>` | What it says |
| Any other text, with `traceback` | A command raised inside the add-in |
| `Connection error (<endpoint>): ...` | The client's connection failed mid-command |

On Windows, `bridge_not_loaded` while Fusion runs can mean another account
runs Fusion and yours is not an administrator: run the command as that
account, or as an administrator. `bridge_untrusted` means a pipe of the
bridge's name is not the bridge's: another account owns it, its access list
is not the bridge's, or a sandboxed process made it (`message` says which,
and names the process serving it where your account can read it), so the
bridge cannot serve it. `bridge_ambiguous` means Fusion runs as several
other accounts, none of them the user signed in on the PC's screen.

Code that `exec_python` runs and that raises gives an `ok` reply whose
`output` starts with `ERROR:` and the traceback.

## Which copy of the add-in serves

Setup installs the add-in in Fusion's add-ins folder, as `fusion_bridge`:

| | Installed add-in |
|---|---|
| macOS | `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/AddIns/fusion_bridge` |
| Windows | `%APPDATA%\Autodesk\Autodesk Fusion 360\API\AddIns\fusion_bridge` |

Normally it is a copy, and Fusion's add-in list holds that one folder. With
`--dev-link` it is a link to a checkout, and the list holds the link and the
checkout behind it.

Fusion loads every folder its add-in list holds, including those of earlier
installs and other checkouts. Only the installed copy serves: the folder
`addin_path` in `fusion.toml` names, with links resolved. Every other copy
stays idle and writes why to Fusion's Text Commands panel and app log, as
`Fusion Bridge: idle: ...`. Without a readable `fusion.toml` naming an
existing folder, every copy stays idle.

A copy decides whether it serves, and reads its code, when Fusion starts.
`launch` and doctor compare `ping`'s `addin_path` with the installed folder
(`bridge_not_installed_copy`) and its `addin_fingerprint` with the installed
files' (`bridge_restart_required`).
