# fusion doctor

Diagnose the state of the fusion plugin install.

## What this checks

| Check | Pass condition |
|---|---|
| state file | `~/.config/fuzzydroid/fusion.toml` exists and parses as valid TOML |
| venv | Python binary at the state file's `venv_path` exists |
| addin symlink | Path at the state file's `addin_symlink_path` is a live symlink |
| pyproject.toml | Current hash matches the state file's `pyproject_hash` |
| bridge | a live endpoint answers a verified ping in under 2 seconds (Unix socket on macOS, TCP 8765-8775 on Windows) |

## Execute

Run this via the Bash tool:

```bash
CLAUDE_PLUGIN_ROOT="${CLAUDE_PLUGIN_ROOT}" \
  uv run --python 3.11 \
    --with-editable "${CLAUDE_PLUGIN_ROOT}/lib/fuzzydroid_fusion" \
    python -m fuzzydroid_fusion.doctor
```

Exit code `0` if all checks pass, `1` otherwise. The command always finishes in a few
seconds even when the bridge is unreachable - endpoint probes have a 2-second timeout.

## Reading the output

Read the printed markdown table carefully and act on any failing row:

- **state file missing** -> run `setup.md`.
- **state file corrupt / invalid TOML** -> delete `~/.config/fuzzydroid/fusion.toml` and
  run `setup.md`.
- **venv missing / python not found** -> run `setup.md`.
- **addin symlink missing** -> run `setup.md`. If it was working before, Fusion 360
  may have been reinstalled.
- **pyproject.toml drift** -> dependencies changed since last setup; run `setup.md`
  again to refresh the editable install.
- **bridge not reachable** -> on macOS, run `fzd-fusion --json launch`. It starts Fusion
  if it is not running and reports a typed error if the `fusion_bridge` add-in is not
  loaded (`addin_not_loaded`: Shift+S -> Add-Ins tab -> Run `fusion_bridge`, tick Run on
  Startup) or a dialog blocks it (`blocked_by_dialog`). On Windows, ask the user to
  start Fusion and, if `fusion_bridge` is not running, to start it the same way.
