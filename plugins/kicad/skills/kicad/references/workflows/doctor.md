# kicad doctor

```bash
uv run --no-project --python 3.11 "${CLAUDE_PLUGIN_ROOT}/scripts/run.py" --json doctor
```

If the launcher refuses to start because setup state or its recorded environment
is missing, run the same check from this checkout instead:

```bash
uv run --python 3.11 --with-editable "${CLAUDE_PLUGIN_ROOT}/lib/fuzzydroid_kicad" \
  fzd-kicad --json doctor
```

Read `data.checks[*].ok`. The outer `ok` means the diagnostic ran; it can be true
while checks fail. Present the checks as a short table, keeping install health
(`state`, `artifacts`) apart from the live editor (`ipc`, `native`).

| Failing check | Do |
|---|---|
| `state` | Run the [setup](setup.md) workflow. |
| `artifacts`: setup didn't finish, version changed, dependency drift, another checkout, loader changed, KiCad moved | Run the [setup](setup.md) workflow, then ask the user to restart the PCB Editor. |
| `ipc`: bindings don't import | Run the [setup](setup.md) workflow. |
| `ipc`: `Failed to connect to KiCad` | If no PCB Editor is open, ask the user to open their board. If one is, ask them to turn on **Enable KiCad API** in **Preferences > Plugins**. |
| `native`: no live embedded bridge | Ask the user to open the board in the PCB Editor, or to restart it if it was already open during setup. |
| `native`: stale bridge code | Ask the user to save and restart the PCB Editor. |

A closed editor is not a broken install. Read the setup workflow and follow it
yourself when a repair needs it; don't ask the user to invoke another skill.
Resolve failures, or explain the manual step they need, before resuming the
original task.

When more than one PCB Editor runs a bridge, pass `--instance <pid>` to native
calls; ask the user which board when it isn't clear.

Read `data.platform.qualified`. When it's false, tell the user that this
combination of `kicad`, `install`, `system` and `machine` hasn't been run live
(the ones that have are in `data.qualified`), rather than calling it supported.
`kicad` is the version recorded at setup; if the user has updated KiCad since,
run setup again.
