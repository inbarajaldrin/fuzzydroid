# Starting, saving and stopping Fusion

What `fzd-fusion launch`, `save` and `quit` do, what they return, and what to
do for each `error` any `fzd-fusion` command returns. They behave the same on
macOS and Windows unless noted.

## launch

`fzd-fusion --json launch` starts Fusion in the background, or adopts the one
running, and returns once Fusion can take commands; if it is already ready, at
once. On the way it answers these dialogs itself:

- **Recovered Documents**: presses **Close**, which keeps every file (File ›
  Recover Documents still lists them). Never press Open or Delete there
  yourself, and never delete recovery files. On Windows, a Fusion that starts
  at its Home tab shows this window only when the first document opens;
  `launch` then returns `recovered_documents.answered: null` with a `note`.
  Any command after that finds Fusion's main thread blocked; run `launch`
  again, which closes the window (`quit` closes it too).
- **Active Sessions Exceeded** (the account is signed in on more computers
  than its subscription allows): suspends a session only when it is provably
  a stale one of this computer, left by a Fusion here that did not exit
  cleanly, and no other Fusion runs here. Otherwise it fails with
  `active_sessions_exceeded`: suspending a session in use elsewhere would cut
  someone off.
- **Fusion is already open** (a second Fusion start, on Windows for example
  from the Startup folder): answers **Cancel**, which keeps the running
  Fusion. Any other second Fusion process fails with
  `multiple_fusion_processes`.

## quit

`fzd-fusion --json quit` closes every document **without saving**, then runs
Fusion's own Exit command. It first refuses with `model_changed`, closing
nothing, when that would lose a model change.

A model change is judged by a fingerprint of the model: timeline, user
parameters, body geometry, sketches and component placement. Camera,
visibility, selection and appearance are not part of it, so a pan is not a
change. fzd-fusion records a document's fingerprint when `launch` or
`project open` first sees it in a Fusion session, when it is saved to the
cloud (by `save`, or by the user in Fusion), and when
`export step|stl|f3d|urdf` writes it. A document counts as changed (its
`verdict`) when:

- `changed`: its model differs from the last recorded fingerprint.
- `unsaved_when_first_seen`: Fusion already marked it modified when
  fzd-fusion first saw it, so it holds unsaved work from before, most likely
  the user's. It stays changed until saved to the cloud (`save`) or as .f3d
  (`export f3d`); an STL, STEP or URDF export does not clear it.
- `no_baseline`, `not_a_design`, `unreadable`: there is no usable
  fingerprint, and Fusion marks the document modified.

If cloud uploads are queued, `quit` answers Fusion's "Cannot close until jobs
in progress complete" with **Pause jobs**, which keeps them queued until
Fusion's next start. With `--wait-uploads` it waits for them instead, before
closing anything.

`quit` force-stops Fusion only when it hangs after a complete, clean shutdown
(every document closed, its log closed normally, the process alive 30 s
later), and reports `force_stopped: true`. It stops Fusion in no other state.

## save

`fzd-fusion --json save` saves a document to the user's Fusion cloud, and
`quit` then counts it as unchanged. A document saved before gets a new
version where it is (`saved: "new_version"`, or `"unchanged"` when Fusion has
nothing new to save); with `--project` it is saved there as a new file
(`saved: "save_as"`). Save only what the user asked you to save, or chose to
save when `quit` returned `model_changed`: a save adds to their data.

- `--document-id <id>` picks an open document by its id; `--document <name>`
  by its name, which must be the only open document so named. Without
  either, the active one. `launch` lists each open document's `id`, and
  `quit`'s `model_changed` each changed one's.
- A document never saved needs a place: `--project <project>`, with
  `--folder` for each folder level and `--name <file name>`. Ask the user
  where. Fusion gives it a new id when it is first saved: use the reply's
  `document_id` from then on.
- The upload runs in the background (`has_active_jobs`). `quit` pauses
  unfinished uploads until Fusion's next start, or waits with
  `--wait-uploads`.

## Over ssh on Windows

Over ssh, run `launch` and `quit` as anywhere else. They run in the desktop
session that holds Fusion (with no Fusion running, that of the user signed
in on the PC's screen), using that user's own install of the plugin, and
their result carries `handed_off`. That user must have set up the plugin
(`handoff_no_user_install` otherwise), and the ssh account must be theirs or
an administrator's. With Fusion in several sessions, none of them the PC's
screen, or running as another account than the user signed in there, they
refuse (`handoff_ambiguous`). Every other command needs no handoff: the pipe
admits the account running Fusion and administrators
([bridge protocol](bridge-protocol.md)).

## Result fields

| Field | Command | Meaning |
|---|---|---|
| `pid`, `seconds` | both | Fusion's process id; how long the command took |
| `handed_off` | both | Windows: the command ran in the user's desktop session (`session`, `user`) with their own install of the plugin (`venv`), not in this one |
| `launched` | launch | `true`: it started Fusion; `false`: it adopted the running one |
| `app`, `endpoint` | launch | The Fusion app started, and the bridge endpoint |
| `windows` | launch | Fusion's open windows. Panels such as Job Status or the EAGLE Control Panel block nothing |
| `documents`, `baselines` | launch | The open documents (`name`, `id`, `active`, `saved`, `modified`), and the fingerprints recorded for them |
| `design_active`, `note` | launch | `false`: no design is active (Fusion's Home page may show), so viewport and camera calls fail. Activate one first: `app.documents.item(0).activate()`, or add one with `app.documents.add(adsk.core.DocumentTypes.FusionDesignDocumentType)` |
| `active_product`, `workspace` | launch | Fusion's active product and workspace |
| `has_active_jobs`, `upload_queue` | launch | Whether cloud jobs run, and the queued uploads |
| `notes` | launch | Anything unusual, such as no default document opening within 60 s |
| `recovered_documents` | both | The Recovered Documents window it closed (entries listed, the newest, where to reopen them), or null |
| `suspended_stale_session` | launch | The stale session of this computer it suspended (`system`, `opened`, `last_activity`), or null |
| `declined_duplicate_start` | both | The duplicate Fusion start it answered Cancel (`pid`, `parent`), or null |
| `brought_forward` | launch | It brought Fusion to the front once to close Recovered Documents |
| `focus_returned` | launch | Windows: Fusion took the foreground while starting, and `launch` gave it back |
| `already_stopped` | quit | Fusion was not running; nothing was done |
| `closed_documents`, `discarded_changes` | quit | The documents closed, and those whose changes `--discard-unsaved` discarded |
| `uploads_pending_at_quit`, `upload_dialog`, `upload_queue_kept` | quit | Whether uploads were queued, how the upload question was answered, and the uploads kept for the next start |
| `assistant_panel` | quit | How long `quit` waited, up to 60 s, for Fusion's Autodesk Assistant panel to load before exiting Fusion |
| `force_stopped`, `force_stop` | quit | It force-stopped a Fusion hung after a clean shutdown: the steps run, the shutdown log lines, how long it hung, and any crash report the force-stop caused |
| `verified`, `log` | quit | What `quit` checked (process gone, log closed cleanly, new crash reports, upload queue before and after); the log it followed |

## Errors

A failure with a known cause carries `error` and `message`; those of
`launch` and `quit` also carry `remedy`.

| `error` | Meaning | Do |
|---|---|---|
| `not_installed` | No complete Fusion install was found on this computer; `message` names any incomplete one it found. | Ask the user to install Fusion, or reinstall it, and open it once by hand; then run `launch` again. |
| `unsupported_platform` | `launch` and `quit` run only on macOS and Windows. | Ask the user to start or quit Fusion by hand. |
| `runtime_outdated` | The plugin venv lacks a dependency of `launch` and `quit` (PyObjC on macOS, comtypes on Windows). | Run the setup workflow. |
| `setup_required` | No `fusion.toml` names an existing installed add-in, so no copy of `fusion_bridge` serves. | Run the setup workflow. Then ask the user to quit Fusion, or to Run `fusion_bridge` in Shift+S › Add-Ins; once they have, run `launch` again. |
| `addin_not_loaded` | Fusion finished starting and `fusion_bridge` does not answer. `idle_copies` lists add-in copies that stayed idle, and why. | Ask the user to load it once: Shift+S › Add-Ins › `fusion_bridge` › Run, with Run on Startup ticked. If it is not listed, run the setup workflow. |
| `bridge_not_installed_copy` | Fusion serves the bridge from a copy of the add-in (`addin_path`) other than the installed one (`installed_path`). No command ran. | Run `quit`, run the setup workflow with Fusion closed, then run `launch`. |
| `bridge_restart_required` | Fusion runs other `fusion_bridge` code than the installed files hold (`running_fingerprint`, `installed_fingerprint`): the add-in changed after Fusion loaded it, and Fusion loads an add-in's code only when it starts. | Run `quit`, then `launch`. |
| `bridge_outdated` | `quit` found Fusion running a `fusion_bridge` too old to close documents safely. | Ask the user to save their work and quit Fusion by hand; then run `launch`. |
| `fusion_not_running`, `bridge_not_loaded` | No Fusion runs, or Fusion runs without its bridge answering. | Run `launch`; it starts Fusion or names what blocks the bridge. |
| `bridge_untrusted` | Windows: no bridge answered, and an address was refused: a pipe of the bridge's name is not the bridge's (another account owns it, its access list is not the bridge's, or a sandboxed process made it, at low integrity), or an override or the discovery file names something that is not a bridge pipe of this computer (`message` names it). | Tell the user what `message` says. Once that program is closed (or the override unset), run `launch`. |
| `bridge_ambiguous` | Windows: your account's own bridge does not answer, and Fusion runs as several other accounts, none of them the user signed in on the PC's screen, so there is no telling whose bridge the command is for. `accounts` lists them, and `message` names them. | Tell the user what `message` says. Run the command as the account whose Fusion it is for, or ask the users to quit every Fusion but that one. |
| `bridge_unreachable` | `quit` found Fusion running without its bridge answering. | Run `launch`; it names what blocks the bridge. |
| `bridge_serves_tcp` | Windows: Fusion runs an older `fusion_bridge` add-in, which serves TCP on 127.0.0.1, an address any account of the PC can take, so the CLI does not connect to it. | Ask the user to save their work and quit Fusion by hand (File › Exit). Then run the setup workflow, and run `launch`. |
| `bridge_timeout` | Fusion's main thread did not answer in time. `cancelled: true`: the command never ran; `false`: it still runs to completion; `null`: unknown. | Unless `cancelled` is `true`, check whether the command took effect before running it again. For slow cloud commands (`project search`, `project open`), raise `FUSION_BRIDGE_TIMEOUT`. Otherwise run `launch`; it names a blocking dialog. |
| `bridge_error` | The bridge connection failed mid-command, or the add-in reported an error without a code (`message` says which). | Run `launch` to see Fusion's state. |
| `bad_request` | The add-in refused a field of a command; `message` names it. | If it names `timeout`, set `FUSION_BRIDGE_TIMEOUT` to a positive whole number. Otherwise run the doctor workflow to see which add-in copy serves, and report `message` to the user. |
| `bridge_exec_failed` | Code that `launch` or `quit` ran inside Fusion raised, or printed no JSON. | Report `message` to the user. |
| `blocked_by_dialog` | A dialog holds Fusion's main thread; `dialogs` lists its text. | Tell the user what it says and let them answer it; never click it yourself. Then run the command again. |
| `sign_in_required` | Fusion waits for the user to sign in to Autodesk; it is left running. | Ask the user to sign in in Fusion's window (Sign In opens their browser); then run `launch` again. Never type their credentials. |
| `bridge_not_ready`, `startup_incomplete`, `main_thread_blocked`, `recovery_dialog_missing` | `launch` timed out at that stage; `message` names it. Fusion is left running. | Tell the user what `windows`, `dialogs` and `last_log_lines` show. |
| `active_sessions_exceeded` | Fusion asks which Autodesk session to end, and none is provably a stale one of this computer. `message` says why; `sessions` lists them. | Ask the user which session to end, since it may be in use, and to answer in Fusion's window; then run `launch` again. |
| `multiple_fusion_processes` | Fusion runs as more than one process here (`pids`, `windows`), beyond a duplicate start asking "Fusion is already open". | Tell the user, who chooses which Fusion to keep. Never kill either. |
| `duplicate_start_hung` | A duplicate Fusion start was answered Cancel and did not exit. It was not killed. | Tell the user. |
| `dialog_answer_failed` | An answer `launch` or `quit` gives could not be given: Close, Cancel, Pause jobs, or a step of suspending a session (Continue is never pressed unless the option and row are chosen). | Ask the user to give that answer in Fusion's window, as `remedy` says; then run the command again. |
| `accessibility_permission_required` | macOS: a dialog must be answered, and the app running the CLI lacks the Accessibility permission. | Ask the user to grant it to their terminal or agent app in System Settings › Privacy & Security › Accessibility; then run the command again. |
| `desktop_session_required` | Windows: the command, run in the user's desktop session, found Fusion in another session (it started or moved there meanwhile), so it cannot answer Fusion's dialogs. | Run the command again. If it fails the same way, tell the user. |
| `no_desktop_session` | Windows: the command runs outside the user's desktop and no user is signed in on the PC's screen, so there is no session to start or quit Fusion in. | Ask the user to sign in on the PC, or to set up automatic sign-in; then run the command again. |
| `handoff_ambiguous` | Windows: Fusion runs in several desktop sessions, none of them the PC's screen, or a Fusion runs as another account than the user signed in where it runs; `message` names them. Nothing ran. | Tell the user what `message` says, and ask them to run the command from a terminal on the desktop where Fusion runs. |
| `handoff_unsafe_folder` | Windows: the handoff folder in your own temporary folder (`fzd-fusion-handoff`) is a link or reached through one, or an account other than yours, SYSTEM or administrators owns it or may write it; or your temporary folder is not on a drive of this computer. Nothing ran. | Do what `remedy` says: delete that folder, then run the command again. |
| `handoff_not_permitted` | Windows: the ssh account is neither the signed-in user nor an administrator, so it may not run the command in the user's session. | Tell the user: connect as the signed-in user or as an administrator, or run the command from a terminal on their desktop. |
| `handoff_no_user_install` | Windows: the command runs the signed-in user's own install of the plugin, and they have none: no state file in their AppData, no `venv_path` in it or one that is not a plain folder on a drive of this computer, its Python environment (or its `pythonw.exe`) is gone, or that environment cannot load the plugin. `message` names the user and what is missing. | Tell the user to set up the Fusion plugin in that account (its setup, run signed in as that user), as `remedy` says; then run the command again. |
| `handoff_not_local` | Windows: the signed-in user's AppData, which holds their state file, is redirected to a network share or a network drive, so it is not read across the network; or the Python environment their state file names is on a network drive, or on a drive letter this PC has no drive for (one their session maps on its own), so the handoff runs nothing from it. `message` names the path. Nothing ran. | Tell the user what `message` says. Ask them to run the command from a terminal on their own desktop, as `remedy` says, or to keep the Fusion plugin's files on a drive of the PC. |
| `handoff_user_install_outdated` | Windows: the signed-in user's own install of the plugin is a version whose CLI does not take the command as given. | Tell the user to update the Fusion plugin in that account and run its setup there, as `remedy` says; then run the command again. |
| `handoff_failed` | Windows: the command could not run in the user's session: where the user's AppData is could not be told from your account (their registry is not loaded, or names it with a variable only their session expands), their session's own `%APPDATA%` is not the folder your account read their state file in, the user's state file could not be read safely (a link, or held open by another program), the task could not be registered or started there, Windows did not run the user's Python, or it ended without a result, or with one larger than 1 MB. | Do what `remedy` says. If it fails the same way again, tell the user what `message` says. |
| `handoff_timeout` | Windows: the command run in the user's session did not finish within its own timeout, so its task was ended. `message` says whether the command's processes there then stopped, or may still run. The handoff never stops Fusion itself. | Do what `remedy` says: run `launch` to see Fusion's state (once the command has ended, if it may still run), then act on its result. |
| `ui_automation_unavailable`, `window_events_unavailable` | Windows: UI Automation (through comtypes) or the window-event hook could not start. | Run the command again. If `ui_automation_unavailable` repeats, run the setup workflow. If either still repeats, tell the user. |
| `state_file_unreadable` | A Fusion log or XML file was half-written or vanished, or a folder could not be watched (`path`). | Run the command again. If it repeats, tell the user the `path`. |
| `fusion_exited`, `fusion_crashed`, `launch_failed` | Fusion exited or logged a crash unexpectedly, or the system could not start it. | Tell the user. During `launch`, ask them to open Fusion by hand once to see what it shows. |
| `model_changed` | Closing would lose the model changes in `documents` (each with its `id`, `verdict`, `changed` sections, a `note`, and the `save_command` and `export_command` that keep it, or `null` for a document whose id holds characters a shell reads). Nothing was closed. | For the user's design, ask them: save it to their cloud (its `save_command`; for one never saved, ask where and fill in `--project` and `--name`), save it as .f3d (its `export_command`, which writes a file of its own), or discard the changes. For a design you made, run its `export_command` unless told otherwise. Then run `quit` again, with `--discard-unsaved` to discard. |
| `uploads_pending` | `--wait-uploads` ran out of time; nothing was closed (`queue` lists the uploads). | Run `quit` without `--wait-uploads`, or ask the user. |
| `shutdown_cancelled` | Someone pressed Cancel in "Cannot close until jobs in progress complete"; Fusion still runs. | Ask the user before running `quit` again. |
| `document_close_failed` | Fusion refused to close some documents (`failed`); it was not quit. | Tell the user which; run `quit` again once they are dealt with. |
| `document_close_timeout` | Closing documents did not finish in time. `cancelled: true`: none closed; `false`: the close still runs to completion. | Tell the user; a dialog may hold Fusion's main thread. Run `quit` again once it is answered. |
| `exit_command_failed` | Fusion has no Exit command, or refused it. The documents are already closed. | Tell the user. |
| `quit_timeout` | Fusion still ran `--timeout` seconds after its Exit command. | Tell the user what `dialogs` show and let them answer. Never kill Fusion. |
| `exit_hung` | Fusion began shutting down but not cleanly through to the end, and still runs. It was not stopped. | Tell the user what `last_log_lines` show. Never kill Fusion. |
| `force_stop_failed` | A Fusion hung after a clean shutdown survived the force-stop, or a step could not run (`signals`, `failed_step`, `os_error`). | Tell the user; nothing is open in it. |
| `crash_report_created`, `unclean_exit` | Fusion is gone but did not exit cleanly: Autodesk's crash reporter wrote a report, or the log recorded no normal shutdown. | Tell the user. Fusion may offer recovered documents at its next start. |
| `document_not_found` | `--document` or `--document-id` names no open document, or none is open or active; `documents` lists the open ones. | Run the command again with `--document-id` and an id from `documents`. |
| `document_ambiguous` | `--document` names more than one open document (`matches`, with their ids). Nothing was done. | Run the command again with `--document-id` and the id of the document you mean; if unsure which, ask the user. |
| `no_design` | The document has no design to export or inspect (a drawing, or Fusion's Home tab is active). | Do what `remedy` says: for `design` commands, activate a design (`launch` lists the open documents); for an export, run it again naming a design with `--document-id`. |
| `export_exists` | The export's path already holds a file, or (`export urdf`) a folder holding files that no export of this document wrote (`written_by`), or files changed or added since its last export (`changed`). Nothing was written. | Give another `--path`. Pass `--overwrite` only when replacing those files is what the user wants. |
| `export_path_unwritable` | The path names a folder where a file belongs (or the reverse), does not end in the format's extension, or its folder cannot be made or written. | Give a `--path` that can be written. |
| `export_failed` | Fusion wrote no export: its exporter failed, or reported success without writing a file, or (`export urdf`) the export script failed (`trace`). No baseline was recorded. | Do what `remedy` says. If it fails the same way again, tell the user what `message` says. |
| `save_location_required` | The document was never saved, so `save` needs a place for it. | Ask the user which project and folder to save it in, and its name; then run `save` again with `--project`, `--folder` and `--name`. |
| `save_location_not_found` | The project or a folder given to `save` does not exist; `message` names which. | Run `project list` to see the projects, and ask the user if the place is unclear. |
| `save_failed` | Fusion did not save the document; `message` says what Fusion reported. | Tell the user, and ask them to save it in Fusion (File › Save). |
