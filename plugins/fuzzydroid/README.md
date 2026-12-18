# fuzzydroid core

The core keeps your fuzzydroid plugins up to date. When a new release is out, a
line at the start of a session tells you, and one command updates everything.

## Install

Claude Code installs the core with any fuzzydroid plugin. In Codex, add it
yourself:

```bash
codex plugin add fuzzydroid@fuzzydroid
```

You need Node.js 22 or newer. In Codex, trust fuzzydroid's hook in `/hooks`;
Codex asks again after each update.

## Updating

Run `/fuzzydroid:update` in Claude Code, or `$fuzzydroid:update` in Codex. Your
agent shows you what changed and asks before it changes anything. Then it:

- updates your fuzzydroid plugins in Claude Code and Codex;
- sets Fusion 360, KiCad, Isaac Sim and Isaac Lab up again where you use them,
  and checks each one. If a check fails, your previous setup is put back and
  you're told what to fix;
- replaces `robodocs` with `robo-docs`, keeping where it is installed and
  whether it is on.

The update never starts, quits or restarts your apps:

- If Fusion 360 is open, the update does everything else and asks you to quit
  Fusion (or ask your agent to), then run the update again. Until then, a line
  at the start of each session reminds you.
- If Fusion or KiCad's PCB Editor still runs the previous code, you're asked to
  restart it when it suits you.

Finish with `/reload-plugins` in Claude Code, or restart Codex.

If you're told a setup is from an older release, run `/fuzzydroid:update`
(`$fuzzydroid:update` in Codex): it brings everything to the same release.

## Settings

Put settings in `~/.config/fuzzydroid/settings.json`
(`%APPDATA%\fuzzydroid\settings.json` on Windows):

```json
{
  "checkUpdates": false
}
```

| Setting | What it does |
|---|---|
| `"checkUpdates": false` | No release notices; `/fuzzydroid:update` still works |
| `"channel": "prerelease"` | Offer pre-releases too |

## License

Apache-2.0. See [LICENSE](../../LICENSE) and [NOTICES.md](../../NOTICES.md).
