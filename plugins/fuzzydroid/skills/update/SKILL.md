---
name: update
description: Update installed fuzzydroid plugins and their local runtimes (Fusion 360, KiCad, Isaac Sim, Isaac Lab), showing release notes first, then checking health and restoring runtime backups on failure. Use for fuzzydroid updates, an update-available notice, or a notice that a runtime's setup is from an older release.
---

Run `node <plugin>/scripts/update.mjs plan`, where `<plugin>` is two directories
above this skill's directory. It changes nothing, so run it before asking.

If the plan stops because an earlier update was interrupted, show the user its
message. With their confirmation, run `node <plugin>/scripts/update.mjs restore`,
report its result as for a failed update below, then run the plan again. If
`restore` says programs of that update still run, wait for them to end. Run
`restore --force` only when the user confirms that the process the message
names is no fuzzydroid update.

Show the user the installed and latest versions, source repository and ref,
release notes, and affected hosts. Explain that this updates every installed
fuzzydroid plugin on those hosts and sets up again the runtimes listed in
`runtimes` (each is backed up, set up again from the new release, and
health-checked); runtimes not set up on this machine are skipped. When
`migrations` is not empty, say that each `from` plugin will be replaced by its
`to` plugin in the same scope, keeping whether it is enabled. When `additions`
is not empty, say which plugins will be added, and where. Report every entry of
`untouched`. Ask them to confirm this concrete plan. Wait for their reply
before applying it.

After confirmation, run, with `planFile` from the plan and paths quoted:

```sh
node <plugin>/scripts/update.mjs apply --plan <planFile> --yes
```

Updates take minutes. Wait for apply to finish, and never interrupt it. In
Codex, if the command tool takes `timeout_ms`, give at least 1800000.

If `ok` is false, report the exact `error`, whether `rolledBack` is true with
any `rollbackErrors`, and the `recovery` text. If the rollback failed, tell the
user to apply the reported fix before updating again. Never turn a failed check
into success or install an absent runtime.

If `ok` is true, report `message` (`all good on v<version>`, or which runtime is
pending), any `skipped` runtimes, and every entry of `untouched`, `notes` and
`pending`:

- `pending` names a runtime whose setup waited because its application is
  running (Fusion 360 while its add-in must change). Everything else is
  updated. Tell the user its `remedy`. If they ask you to quit Fusion and the
  remedy allows it, use the fusion skill's `quit`, which refuses to lose
  unsaved design changes.
- `notes` ask for a restart when Fusion or KiCad's PCB Editor still runs the
  previous code. Leave the restart to the user.

When a runtime is reported with `functional: false`, tell the user it does not
work until its `remedy` is done.

Never quit, kill or restart Fusion 360, KiCad or Isaac Sim yourself, unless the
user asks you to.

End with the returned reload instructions: `/reload-plugins` for Claude Code;
restart the Codex session and review changed hooks.

For disabling checks, trying a release from another repository, pre-releases or
branch/tag selection, read [the update settings](references/settings.md).
