# Changelog

## 0.3.0

fuzzydroid now has version numbers. From this release on, it tells you when a
new release is out and updates with one command.

### If you don't have `/fuzzydroid:update` yet

Get it once by hand. You need Node.js 22 or newer. If Fusion 360 is open, quit
it first.

In Claude Code:

```text
/plugin marketplace update fuzzydroid
/plugin install fuzzydroid@fuzzydroid
```

then type `/reload-plugins` and run `/fuzzydroid:update`.

In Codex:

```bash
codex plugin marketplace upgrade fuzzydroid
codex plugin add fuzzydroid@fuzzydroid
```

then quit Codex, run `codex resume --last` to continue where you were, and run
`$fuzzydroid:update`.

### Updates from now on

- When a new release is out, a line tells you at the start of a session. It
  checks at most once a day. In Codex, trust fuzzydroid's hook in `/hooks`
  first. To turn the check off, set `checkUpdates` to `false` in
  `~/.config/fuzzydroid/settings.json` (`%APPDATA%\fuzzydroid\settings.json`
  on Windows).
- `/fuzzydroid:update` (`$fuzzydroid:update` in Codex) shows what changed and
  asks first. Then it updates your fuzzydroid plugins and sets Fusion 360,
  KiCad, Isaac Sim and Isaac Lab up again where you use them, checking each
  one. If a check fails, the previous setup is put back and you're told what
  to fix.
- The update never quits or restarts your apps. If Fusion 360 is open, it
  updates everything else and asks you to quit Fusion and then run the update
  again.

### What's new

- **Still have robodocs?** The update replaces it with robo-docs, keeping its
  scope and whether it is enabled.
- **KiCad** works on Windows and Linux too.
