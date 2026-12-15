# Check the Fusion plugin's health

Run doctor after setup, when a command fails without an `error` code, and
when Fusion runs but the plugin does not answer.

```bash
CLAUDE_PLUGIN_ROOT="<plugin-root>" \
  uv run --python 3.11 \
    --with-editable "<plugin-root>/lib/fuzzydroid_fusion" \
    python -m fuzzydroid_fusion.doctor
```

It prints a table, one row per check, and exits 0 when every row passes, 1
otherwise. It finishes in a few seconds, even when Fusion is down.

## Act on each failing row

Work down the table; a fix for an early row often fixes later ones.

| Row | Fails when | Do |
|---|---|---|
| state file | `fusion.toml` is missing or corrupt. | Run the [setup](setup.md) workflow. |
| venv | The plugin's Python environment is gone. | Run setup. |
| add-in | `fusion_bridge` in Fusion's add-ins folder is missing, is not in the mode `fusion.toml` records, or is a copy whose files changed since setup. | Run setup; it keeps a changed copy in `addin-backups`. If the detail names a dev link whose checkout is gone, run setup with `--copy`. |
| pyproject.toml | The plugin's dependencies changed since setup. | Run setup. |
| editable install | The environment runs the CLI from another copy of the plugin. | Run setup. |
| add-in list | Fusion's add-in list names copies of the add-in outside the installed one. They stay idle, so nothing is broken. | To remove them, run setup while Fusion is closed. If the detail says `unreadable`, tell the user which file. |
| bridge | No Fusion answers. | Run `fzd-fusion --json launch` and act on its result. |
| bridge | The detail starts with an `error` code, such as `bridge_restart_required`. | Do what that code's row in [lifecycle](../lifecycle.md) says. |

The add-in row reads `development mode` while the add-in is a dev link to a
checkout. Unless you are editing the add-in itself, run setup with `--copy`
while Fusion is closed.
