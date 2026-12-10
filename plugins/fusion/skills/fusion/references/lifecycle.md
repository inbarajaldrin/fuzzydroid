# Starting and stopping Fusion

The full behaviour of `fzd-fusion launch` and `quit`, and what to do about each `error` they return.

**`fzd-fusion --json launch [--timeout 300]`** finds the installed app,
starts it in the background (no focus change), and waits on Fusion's own
events until Fusion reports it finished starting and its main thread answers
through the bridge. It returns `pid`, `endpoint`, the open `windows` and
`documents`, `design_active`, the cloud `upload_queue`, and `baselines` (see
`quit`). If Fusion is already running and ready, it returns at once.

- If Fusion shows **Recovered Documents**, `launch` presses its **Close**
  button. That keeps every file (File > Recover Documents still lists them).
  `recovered_documents` describes the window it closed (how many entries it
  listed, the newest of them, where to reopen them), or is null when there was
  none. Never press Open or Delete in that window, and never delete recovery
  files.
- `launch` never brings Fusion to the front, with one exception: when
  Fusion's log says Recovered Documents is coming and accessibility cannot
  see that window (it can sit on another Space), `launch` brings Fusion
  forward once to press Close, and reports `brought_forward: true`.
- If `design_active` is false, Fusion's Home page is showing and viewport or
  camera calls will fail. Activate a document (`app.documents.item(0).activate()`)
  or create one before using the viewport.
- Panels such as Job Status or the EAGLE Control Panel may stay open; they are
  listed in `windows` and block nothing.

**`fzd-fusion --json quit [--wait-uploads] [--discard-unsaved]`** closes every
document **without saving**, then runs Fusion's own Exit command, but only
when no model change would be lost:

- fzd-fusion records a fingerprint of each document's model (timeline,
  user parameters, body geometry, sketches, component placement) when
  `launch` or `project open` first sees it in a Fusion session, when Fusion
  saves it to the cloud, and when fzd-fusion exports it (`export step|stl|f3d|urdf`).
  Camera moves, visibility, selection and appearance are not part of it.
- A document whose model still matches its last fingerprint closes silently,
  even though Fusion marks it modified after a pan.
- A document Fusion already marks modified when fzd-fusion first sees it
  (at `launch`, `project open`, or an export of a document it had not
  recorded) holds unsaved work from before fzd-fusion, most likely the user's
  own. It counts as changed (`verdict: unsaved_when_first_seen`), even if
  nothing changes in between, until it is saved as .f3d (`export f3d`) or to
  the cloud. An STL, STEP or URDF export does not save it.
- A document whose model changed, one first seen modified, or one fzd-fusion
  never recorded that Fusion marks modified, stops `quit` with
  `model_changed` before anything closes. `documents` names each one and
  which sections changed. Each can be saved as .f3d
  (`export f3d --path ./outputs/<name>.f3d`), saved to the cloud, or
  discarded by rerunning `quit` with `--discard-unsaved`. For the user's work,
  the user chooses which; when they want neither save, pass the flag.

If cloud uploads are queued, Fusion asks "Cannot close until jobs in progress
complete"; `quit` answers **Pause jobs**, which keeps the jobs queued and
resumes them on the next launch. `--wait-uploads` waits for the uploads to
finish instead, and fails (`uploads_pending`) before touching any document if
they do not. `quit` verifies the process is gone, Fusion's log closed
normally, and Autodesk's crash reporter, once it finishes, wrote no report
of this Fusion (`verified`). Run it when your Fusion work is done.

Exiting while the "Autodesk Assistant" panel's web content is still loading
deadlocks Fusion's process exit. The panel appears a second or two after
`launch` returns and loads within seconds, so before Exit `quit` waits until
Fusion's log reports it loaded (`assistant_panel` shows the state and the
wait), or until 60 s pass. If Fusion nevertheless hangs after a complete,
clean shutdown (every document closed, the log through its normal shutdown,
the process still alive 30 s later), `quit` sends SIGTERM, then SIGKILL if
needed, and reports `force_stopped: true` with the shutdown lines, the time it
hung and any crash report the signal caused. It signals Fusion in no other
state.

Both fail with a typed `error` and a `remedy`. Act on the code:

| `error` | Meaning | Do |
|---|---|---|
| `not_installed` | No Fusion app on this Mac | Tell the user |
| `addin_not_loaded` | Fusion finished starting and `fusion_bridge` does not answer | Ask the user to run it once: Shift+S, Add-Ins, `fusion_bridge`, Run, tick Run on Startup; or run setup |
| `bridge_outdated` | Fusion runs an older `fusion_bridge` than this CLI; it loads the add-in only when it starts | Ask the user to save their work and quit Fusion by hand, then run `launch` |
| `blocked_by_dialog` | A dialog holds Fusion's main thread (`dialogs` lists its text) | Tell the user what it says and let them answer; never click it yourself |
| `bridge_not_ready`, `startup_incomplete`, `main_thread_blocked`, `recovery_dialog_missing` | `launch` timed out at that stage | Report `windows`, `dialogs`, `last_log_lines` to the user (a sign-in may be waiting) |
| `fusion_not_running`, `bridge_not_loaded` | A bridge call found no Fusion, or Fusion without the add-in | Run `launch`, which reports what blocks it |
| `bridge_timeout` | Fusion's main thread did not answer in time; `cancelled: true` means the command never ran | Report it to the user; a dialog may be open |
| `bridge_error` | The bridge connection failed mid-command, or the add-in reported an error without a code (`message` says which) | Run `launch` to see Fusion's state |
| `bridge_unreachable` | `quit` found Fusion running without a bridge | Run `launch` to diagnose; do not kill Fusion |
| `model_changed` | Closing would lose model changes in `documents`; nothing was closed | Save each as .f3d or to the cloud, or rerun with `--discard-unsaved`; for the user's work, as the user chooses |
| `shutdown_cancelled` | Someone pressed Cancel on the upload question | Ask the user before quitting again |
| `uploads_pending` | `--wait-uploads` ran out of time; nothing was closed | Quit without `--wait-uploads`, or ask the user |
| `document_close_failed` | Fusion refused to close some documents (`failed` lists them); it was not quit | Tell the user which documents, then rerun `quit` once they are dealt with |
| `document_close_timeout` | Closing documents did not finish in time; `cancelled: true` means none closed | Tell the user; a dialog may hold Fusion's main thread |
| `exit_command_failed` | Fusion has no Exit command or refused it; documents are already closed | Tell the user |
| `quit_timeout` | Fusion did not exit | Report `dialogs` to the user; never kill it |
| `exit_hung` | Fusion started shutting down but not cleanly through to the end, and its process is still running; it was not signalled | Tell the user what `last_log_lines` show; never kill it yourself |
| `force_stop_failed` | A Fusion hung after a clean shutdown survived SIGTERM and SIGKILL | Tell the user; nothing is open in it |
| `state_file_unreadable` | A Fusion log or XML file was half-written or vanished (`path`) | Run the command again; if it repeats, tell the user the path |
| `dialog_answer_failed` | A Close (launch) or Pause jobs (quit) button could not be pressed | Ask the user to press it, then rerun |
| `crash_report_created`, `unclean_exit` | Fusion is gone but did not exit cleanly | Tell the user |
| `fusion_exited`, `fusion_crashed`, `launch_failed` | Fusion exited or logged a crash unexpectedly, or macOS could not start it | Ask the user to open Fusion by hand once to see what it shows |
| `bridge_exec_failed` | Code `launch` or `quit` ran inside Fusion raised, or did not answer in JSON | Report `message` to the user |
| `accessibility_permission_required` | A dialog must be answered and this terminal lacks Accessibility | Ask the user to grant it (System Settings > Privacy & Security > Accessibility) |
| `unsupported_platform` | `launch` and `quit` run on macOS only | Ask the user to start or quit Fusion by hand |
| `runtime_outdated` | The plugin venv lacks launch/quit's macOS dependencies | Re-run `references/workflows/setup.md` |
