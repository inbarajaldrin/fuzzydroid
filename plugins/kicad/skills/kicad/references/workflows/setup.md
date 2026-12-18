# kicad setup

Run setup when `kicad.toml` is missing, after the plugin updates, and when
doctor's `artifacts` check fails. Running it again is safe: it brings the
install up to date and, for KiCad 10, rebuilds the KiCad bindings. It needs the
internet every time it runs.

Run it, and every later KiCad command, as the user who runs KiCad, from their
own session.

```bash
uv run --python 3.11 --with-editable "${CLAUDE_PLUGIN_ROOT}/lib/fuzzydroid_kicad" \
  fzd-kicad --json setup --plugin-root "${CLAUDE_PLUGIN_ROOT}"
```

Setup takes the first `kicad-cli` it finds in this order: `--kicad-cli <path>`,
`KICAD_CLI`, the one the previous setup recorded while it still exists, PATH,
then `/Applications/KiCad` on macOS, `/usr/bin/kicad-cli` on Linux, and on
Windows the newest KiCad 10 (else the newest version) under
`Program Files\KiCad` or `%LOCALAPPDATA%\Programs\KiCad`. Pass
`--kicad-cli <path>` to use any other install, on Linux the `.AppImage` file
itself. Pass `--plugin-dir <path>` for a nonstandard KiCad settings folder.

| Result | Do |
|---|---|
| The shell finds no `uv`, or `Install uv` | Ask the user to install `uv` (macOS and Linux: `curl -LsSf https://astral.sh/uv/install.sh \| sh`; Windows: `powershell -c "irm https://astral.sh/uv/install.ps1 \| iex"`), then run setup again. |
| `FileNotFoundError`: `No kicad-cli found` | On Linux, ask the user where their KiCad `.AppImage` file is (an update renames it) and rerun with `--kicad-cli <that file>`. Elsewhere, ask the user to install KiCad 10 from kicad.org, or where their `kicad-cli` is. Don't install or reinstall KiCad yourself. |
| `FileNotFoundError`: `kicad-cli not found at <path>` | The `--kicad-cli` path or `KICAD_CLI` names a missing file. Confirm the right path with the user and rerun with it; if `KICAD_CLI` is stale, rerun with it unset. |
| `UnsupportedKiCadError` | Tell the user the Flatpak of KiCad isn't supported and that KiCad's distribution package or AppImage is. |
| `Official IPC requires KiCad 9 or newer` | Tell the user the plugin needs KiCad 9 or newer, and KiCad 10 for the embedded backend. |
| `The embedded backend is qualified for KiCad 10` | If the user also has KiCad 10, rerun with `--kicad-cli` and its `kicad-cli`. Otherwise rerun with `--no-native`, and tell the user IPC hasn't been run live on that version. |
| `SetupCommandError` naming FUSE | Ask the user to install FUSE 2 as the message says, then rerun setup. |
| `DownloadError` | Rerun setup once gitlab.com is reachable. After a checksum failure setup deleted the file, so a rerun downloads it again; if the checksum fails twice, report it. |
| `SetupCommandError` or `BindingsError` | Report the message; when it's a network failure, rerun setup once the network is back. |
| `FileExistsError` for a loader | Another plugin owns `fzd_kicad_loader.py`. Show the user the path; don't delete it. |
| Success | Ask the user to do the steps below, then run [doctor](doctor.md). |

After success, ask the user to:

1. Finish KiCad's own first-run setup if the PCB Editor opens it.
2. Save their work and restart the PCB Editor, so it loads the bridge. Don't
   restart it yourself.
3. Turn on **Enable KiCad API** in **Preferences > Plugins** if doctor's `ipc`
   check fails with the editor open.

Then read `<plugin-root>/skills/kicad/references/workflows/doctor.md` and run
its workflow yourself; the user doesn't need to invoke another skill. Resume the
original request once its checks pass. Don't substitute another machine's paths.

To disable the native bridge, rerun setup with `--no-native` and ask the user to
restart the PCB Editor. That removes only the loader this plugin wrote. Do the
same before the user removes the plugin: removing it doesn't unload a bridge
already running, which stays loaded until the PCB Editor restarts.
