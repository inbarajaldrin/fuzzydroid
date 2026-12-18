# Update settings

Settings live in `~/.config/fuzzydroid/settings.json`
(`%APPDATA%\fuzzydroid\settings.json` on Windows). An environment variable
overrides its setting.

| Setting | Environment variable | Effect |
|---|---|---|
| `"checkUpdates": false` | `FUZZYDROID_NO_UPDATE_CHECK=1` | No release notices; the update still works |
| `"channel": "prerelease"` | `FUZZYDROID_UPDATE_CHANNEL=prerelease` | Offer pre-releases too |
| `"source": "owner/repo"` or a git URL | `FUZZYDROID_UPDATE_SOURCE=...` | Update from another repository, such as a fork or a trial copy |
| `"ref": "branch-or-tag"` | `FUZZYDROID_UPDATE_REF=...` | Update to that branch or tag |

For a private GitHub repository, have the user sign in with `gh auth login`, or
set `GH_TOKEN`. To return to the public repository after a trial, set `source`
to it explicitly.
