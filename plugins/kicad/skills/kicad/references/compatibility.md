# Compatibility and evidence

Run live, end to end:

| Platform | KiCad | KiCad's embedded Python |
|---|---|---|
| macOS ARM64 | 10.0.7 | 3.9 |
| Windows 11 x64 | 10.0.9, KiCad's installer | 3.11 |
| Linux x64, Ubuntu 22.04 | 10.0.9, KiCad's AppImage | 3.11 |

The external plugin runtime is Python 3.11 on every platform. Keep code that runs
inside KiCad (`bridge.py`, `native.py`, `panel.py`, `registry.py`, `paths.py`,
`platform.py`) compatible with Python 3.9.

| | macOS | Windows | Linux |
|---|---|---|---|
| `kicad-cli` | `/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli` | `%ProgramFiles%\KiCad\<version>\bin\kicad-cli.exe`, or `%LOCALAPPDATA%\Programs\KiCad\<version>\...` for one user | `/usr/bin/kicad-cli`, or `<AppImage file> kicad-cli` |
| Loader folder | `~/Library/Preferences/kicad/10.0/scripting/plugins` | `%APPDATA%\kicad\10.0\scripting\plugins` | `$XDG_CONFIG_HOME/kicad/10.0/scripting/plugins` (default `~/.config`) |
| IPC socket | `/tmp/kicad/api.sock` | `%TEMP%\kicad\api.sock` | `/tmp/kicad/api.sock` |
| Setup state | `~/.config/fuzzydroid/kicad.toml` | `%APPDATA%\fuzzydroid\kicad.toml` | `~/.config/fuzzydroid/kicad.toml` |

The loader folder is KiCad's user settings folder, which KiCad 10 searches for
action plugins on every platform. `KICAD_API_SOCKET` overrides the socket. The
Flathub Flatpak keeps its settings inside its sandbox and has no `kicad-cli` on
PATH, so setup refuses it with `UnsupportedKiCadError`.

Menu paths read `View > 3D Viewer` on every platform.

KiCad 10's published kicad-python 0.8.0 wheel does not decode ReferencePoint items
returned by the qualified app. Setup builds the official stable bindings at
`8cdeb8964597968b11b2176ee288ccf1811d1633`, with proto submodule
`17d01cb65d379cd14a16c8ca141ab1d857c562a5`. Archives are revision-pinned and
checksum-verified. The proto archive is downloaded as a subtree, avoiding KiCad's
full Git history. This code is an installed dependency, not bundled KiCad source.
Setup imports the built bindings and fails with `BindingsError` if they don't
import; rerun setup.

Setup installs `fuzzydroid_kicad`, its own package namespace, in the plugin venv
and writes the setup state above; it never touches the Fusion plugin's modules
or settings. KiCad executable paths, plugin loader path and source root are recorded
facts, not constants in the published skill. A tiny generated user-level loader points
to the installed plugin package. Application files and unrelated plugins are
preserved. Loader changes take effect after restarting PCB Editor.

Doctor checks setup state, package version, dependency hash, editable-install root,
loader hash, IPC decoding and native source provenance. A source mismatch requires
an editor restart; dependency or checkout drift requires rerunning setup.

The official IPC and native bindings expose selected functionality. No claim is
made of complete schematic, camera-internal or arbitrary C++ control. Native
menu discovery/invocation gives access to real menus without keyboard simulation.
Menu labels depend on application language. Discover the current labels.

Legacy SWIG bindings are deprecated and planned for removal in KiCad 11. The
native backend explicitly refuses other major versions. `--no-native` sets up
the IPC-only path for another supported installation, whose operations still
require version-specific validation.

Sources:

- https://dev-docs.kicad.org/en/apis-and-binding/pcbnew/
- https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/
- https://gitlab.com/kicad/code/kicad-python/-/tree/stable
