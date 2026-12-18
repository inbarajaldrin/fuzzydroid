# Contributing to fuzzydroid

## Development setup

```bash
git clone https://github.com/inbarajaldrin/fuzzydroid.git
cd fuzzydroid
uv venv .venv --python 3.11
uv pip install --python .venv/bin/python -e plugins/fusion/lib/fuzzydroid_fusion
uv pip install --python .venv/bin/python pytest pytest-cov
```

Run the Fusion test suite:

```bash
.venv/bin/python -m pytest plugins/fusion/lib/fuzzydroid_fusion/tests -v
```

Run each other Python plugin's tests from its package directory:

```bash
cd plugins/kicad/lib/fuzzydroid_kicad  # or isaacsim / isaaclab's lib/<package>
uv run --python 3.11 --extra dev python -m pytest -q
```

From the repository root, validate release packaging:

```bash
python3 tools/sync_plugins.py --check
python3 tools/check_plugins.py
python3 -m unittest discover -s tools -p 'test_*.py'
python3 tools/check_common_sync.py
git diff --check
node tools/release.mjs check
node --test plugins/fuzzydroid/tests/*.test.cjs
```

With Codex installed, `python3 tools/check_plugins.py --codex` also loads the
repo catalog, skills, and MCP declarations through the actual Codex parser.
This read-only check does not install plugins or edit Codex settings.

After changing a Claude plugin manifest or marketplace entry, run
`python3 tools/sync_plugins.py` to refresh the Codex manifests and catalog.
Keep generated files in the same commit as their sources.
Personal tutorials, their CAD exports, and timestamped backups belong in a user's
project or reference archive. Skills retain general methods and reusable tools;
do not bundle personal session histories. Live Fusion, KiCad, and NVIDIA
application tests require their respective applications and are separate from
these unit checks.

## Releasing

fuzzydroid has one version number for every plugin and runtime package.

1. Run `node tools/release.mjs bump X.Y.Z`. It writes `VERSION`, every Claude
   manifest and every runtime package's version (`pyproject.toml`,
   `__version__`, `uv.lock`), then regenerates the Codex manifests.
2. Add a `## X.Y.Z` section to `CHANGELOG.md`, written for users: what changed
   for them and anything they must do. The updater shows it before an update.
3. Run `node tools/release.mjs check` and every check above.
4. Commit, then run the end-to-end test on macOS and Windows
   (`node tools/e2e/run.mjs`; see `tools/e2e/README.md`). It installs an
   earlier release with the real Claude Code and Codex, updates it to this
   commit, and fails an update on purpose to check the rollback and the printed
   recovery.
5. Publish the tested tree on `main` as reviewed commits, one per change users
   would notice, the last one named for the release, and tag that last commit
   `vX.Y.Z`. CI fails a tag that does not name `VERSION`. Once the tag's CI passes, create a
   GitHub release whose notes are `node tools/release.mjs notes X.Y.Z`. Update
   notices and the updater look for that release.

Never tag an older commit afterwards: a failed update's recovery returns to the
tag of the release that was installed, and expects it to offer every plugin of
that release.

To try a release on real machines first, push it to a separate private
repository as a pre-release tag and point a test profile at it. The core reads
these from `~/.config/fuzzydroid/settings.json`
(`%APPDATA%\fuzzydroid\settings.json` on Windows), and the environment
variables override them:

| Setting | Environment variable | Effect |
|---|---|---|
| `"source": "owner/repo"` or a git URL | `FUZZYDROID_UPDATE_SOURCE` | Check and update from that repository |
| `"channel": "prerelease"` | `FUZZYDROID_UPDATE_CHANNEL` | Offer pre-releases too |
| `"ref": "branch-or-tag"` | `FUZZYDROID_UPDATE_REF` | Update to that branch or tag |
| `"checkUpdates": false` | `FUZZYDROID_NO_UPDATE_CHECK=1` | No release notices |

For a private GitHub repository, sign in with `gh auth login` or set
`GH_TOKEN`. To return to the public repository after a trial, set `source` to
it explicitly.

## Adding a plugin

See `docs/CONVENTIONS.md` — specifically the bootstrap checklist at the bottom.

## Code style

- Python 3.11+, use stdlib `tomllib` (no `tomli` dep).
- Format with `ruff format`, lint with `ruff check`.
- Type hints on public functions.
- Tests required for every new module in `plugins/<plugin>/lib/fuzzydroid_<plugin>/fuzzydroid_<plugin>/`. If you touch the vendored `_common.py`, edit the master at `tools/common/_common.py` and re-vendor (`tools/check_common_sync.py` must pass).

## Testing on Windows

Most fuzzydroid developers use macOS. When modifying cross-platform code (the vendored `_common.py` or fusion's `_symlink.py`), test on a Windows 10+ machine before merging. If you can't, mark the PR `needs-windows-test` and ask someone else to verify.

## License

By contributing, you agree that your contributions will be licensed under Apache-2.0.
