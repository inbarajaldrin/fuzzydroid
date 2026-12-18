# End-to-end test of a release

Run it before tagging a release, on macOS and on Windows. It tests the
committed `HEAD`, as a person would receive it: it installs an earlier release
with the real Claude Code and Codex CLIs, updates it to `HEAD` with
`/fuzzydroid:update`'s own scripts, and checks what each app and runtime holds
afterwards.

```bash
git commit ...            # the test runs the commit, not the working tree
node tools/e2e/run.mjs    # about 10 minutes; prints PASS/FAIL per check
```

It exits 0 when every check passes. Each stage's transcript, and every plan and
apply result, is kept in `<work>/out/`.

## What it needs

- Node.js 22 or newer, git (with `git http-backend`, which Git for Windows
  has and MinGit lacks), uv, and the `claude` and `codex` CLIs. They are found
  on `PATH`, or passed with `--claude`, `--codex`, `--git`, `--uv` and
  `--python` (any Python 3, for `tools/release.mjs bump`).
- No account in either app: neither ever reaches a model.
- Network access for uv's first download of Python 3.11 and Fusion's
  dependencies; later runs reuse `<work>/uv-cache`.

## What it does

Everything happens in a throwaway work folder (`--work DIR`, else a new temp
folder): each scenario gets its own home, Claude Code config folder
(`CLAUDE_CONFIG_DIR`), Codex home (`CODEX_HOME`), and on Windows its own
`%APPDATA%` and `%LOCALAPPDATA%`. Nothing outside the work folder is read or
changed, the apps' real settings included.

A local smart-HTTP git server stands in for GitHub. It serves a clone of the
repository with `main` moved as each release is published: an earlier release,
`vX.Y.Z` (the commit under test) and `vX.Y.Z+1` (made with `tools/release.mjs
bump`, with notes of its own). Earlier releases are untagged, like every
release before 0.3.0. It logs every request, which proves the update check runs
once a day.

Fusion runs its real setup and doctor, in the scenario's own home. KiCad, Isaac
Sim and Isaac Lab are fake runtimes (`fake-uv.mjs`): their setup rewrites what
the real one records, and their doctor reports health, so the update's backup,
health checks and rollback run without those applications.

Scenarios (`--only legacy,full,codex,hooks`):

- **legacy**: the legacy release (`--legacy REF`, by default `0c4a54b`, the
  last commit before robodocs became robo-docs), with Fusion recorded as 0.2.0
  and its add-in linked, and robodocs in project scope, disabled, in both apps.
  The update first runs while Fusion counts as running: Fusion's setup refuses
  to replace the link, Fusion stays as it was and pending, everything else
  updates, and the next session start says Fusion is behind. Run again with
  Fusion closed, the add-in becomes a copy, `fzd-fusion --version` prints the
  new version, Fusion's add-in list keeps only that copy, and robodocs becomes
  robo-docs in the same scope, still disabled.
- **full**: the public release (`--baseline REF`, by default `6c9e709`) with
  every plugin and runtime, robo-docs in project scope and disabled. The core
  is added by hand in Claude Code only, and the update adds it to Codex. Then
  the next release is published: the session-start notice appears once the
  background check has run, in each app's wording, only one check reaches the
  server that day, and both off switches silence it. An update to it with
  KiCad's doctor failing on purpose rolls every runtime back to identical
  files; following its printed recovery, command by command, returns both apps
  to exactly the plugins they had. Updating again succeeds.
- **codex**: the public release in Codex only, with Fusion and KiCad set up
  from Codex's own plugin folders. Refreshing the marketplace by hand removes
  the folder Fusion runs from. An update with KiCad failing reports Fusion not
  functional until the update runs again, as its recovery says; the next update
  succeeds. An update to the next release with KiCad failing puts Fusion's
  previous Codex folder back beside the new one, and Fusion's tools run again;
  following the recovery returns Codex to exactly its plugins. Then an update
  is killed outright (`taskkill /F` on Windows) while it sets KiCad up: the
  next plan says it was interrupted, `update.mjs restore` waits while KiCad's
  setup still runs, then puts every runtime file back, and the next update
  succeeds.
- **hooks**: each app starts a session (with no account, so it stops at the
  model request) and runs the core's SessionStart hook with
  `${CLAUDE_PLUGIN_ROOT}` filled in. The hook's background check writing its
  cache file proves the hook found its script. Codex runs with
  `--dangerously-bypass-hook-trust`, since a person trusts the hook in `/hooks`.

## Options

| Option | Use |
|---|---|
| `--work DIR` | The work folder, instead of a new temp folder. `out/` and the uv cache stay in it |
| `--keep` | Keep the scenarios' homes and the release repository after a pass too (they stay after a failure) |
| `--only legacy,full,codex,hooks` | Run some scenarios |
| `--fake-fusion` | A fake Fusion runtime too. Use it where another account runs Fusion: an administrator's doctor tries other accounts' Fusion bridges |
| `--port N` | The git server's port (47612) |
| `--baseline REF` | The public release the full and codex scenarios install first |
| `--legacy REF` | The release the legacy scenario installs first |

On macOS the test stands in for a running Fusion with its own `ps`. With
`--fake-fusion` it does so on any platform.

## On Windows

Run it as an account that runs no Fusion, from a folder whose path has a space
(it tests quoting), with npm's `claude.cmd` and `codex.cmd`, whose programs the
updater starts directly:

```powershell
npm install -g --prefix C:\fzd-tools\npm @anthropic-ai/claude-code @openai/codex
node tools\e2e\run.mjs --work "$env:USERPROFILE\fzd e2e run" --claude C:\fzd-tools\npm\claude.cmd --codex C:\fzd-tools\npm\codex.cmd
```

Add `--fake-fusion` if another account on that computer runs Fusion.
