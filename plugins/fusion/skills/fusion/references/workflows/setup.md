# Set up the Fusion plugin

Run setup when `fusion.toml` is missing, after the plugin updates, and when
[doctor](doctor.md) or an `error` row in [lifecycle](../lifecycle.md) says to.
Running it again is safe: it brings the install up to date.

## Run it

```bash
CLAUDE_PLUGIN_ROOT="<plugin-root>" \
  uv run --python 3.11 \
    --with-editable "<plugin-root>/lib/fuzzydroid_fusion" \
    python -m fuzzydroid_fusion.setup
```

It exits 0 on success and 1 on failure, with the reason as its last error
line and what to do after `Remedy:`.

| Result | Do |
|---|---|
| The shell finds no `uv` | Ask the user to install `uv` (macOS: `curl -LsSf https://astral.sh/uv/install.sh \| sh`; Windows: `powershell -c "irm https://astral.sh/uv/install.ps1 \| iex"`), then run setup again. Don't install it yourself any other way. |
| `Linux is not supported` | Tell the user: Fusion has no Linux build. |
| `Fusion 360 Add-Ins directory parent does not exist` | Ask the user to install Fusion and open it once, then run setup again. |
| `... links to ..., and Fusion is running` | Run `fzd-fusion --json quit`, run setup again, then `fzd-fusion --json launch`. |
| `The add-in is a dev link to ..., which holds no fusion_bridge.py` | Run setup with `--copy`. |
| `could not be replaced`, `could not be moved into`, or `Remedy: Quit Fusion` | Run `fzd-fusion --json quit`, and ask the user to close any other program showing the add-in's files; run setup again, then `fzd-fusion --json launch`. |
| `stale fusion_bridge entries` kept because Fusion is running | Nothing is broken: those copies stay idle. Run setup again the next time Fusion is closed to remove them. |
| A warning naming a folder that was kept or moved to `addin-backups` | Tell the user where it is; it may hold their own edits. |
| Any other failure | Do what its `Remedy:` line says. Without one, tell the user the last error line. |
| Success | Run [doctor](doctor.md) and act on its failing rows, then resume the user's request. |

Setup never quits Fusion. A running Fusion keeps the add-in code it started
with; when that differs from the installed add-in, setup's last lines say so
and what to do, and doctor's bridge row names `bridge_restart_required`.

Fusion starts the installed add-in by itself whenever it starts, so setup
asks nothing of the user. Should Fusion ever start without it, `launch`
returns `addin_not_loaded`, and its row in [lifecycle](../lifecycle.md) says
what to ask the user.

## Edit the add-in itself

Setup copies the add-in into Fusion's add-ins folder. Only while you are
editing the add-in's own code, link that folder to your checkout instead: run
setup with `CLAUDE_PLUGIN_ROOT` set to the checkout's `plugins/fusion` and add
`--dev-link`. Fusion loads your edits at its next start (`fzd-fusion quit`,
then `launch`). A plain setup keeps the link, so as soon as the edits are
done, run setup with `--copy` while Fusion is closed to return to the normal
install; setup refuses to replace the link while Fusion runs.
