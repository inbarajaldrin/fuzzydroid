"""The Python half of a handed-off command, run in the signed-in user's session.

core.handoff writes this file, beside handoff_child.ps1, into its own call
folder. The PowerShell half, run as the user, finds their own install of the
plugin and runs this file with that install's Python:

    python -I child.py <fzd-fusion arguments>

It imports the user's own `fuzzydroid_fusion.cli`, runs the command, and
prints one line of JSON: {exit_code, stdout, stderr, failure}. `failure` is
None when the command ran; "import" when the user's environment cannot load
the plugin's CLI; "usage" when their CLI does not take the arguments (an
older plugin); "crash" when it raised. The line is ASCII, whatever the
console's code page. Because the caller ships this file, the record's layout
is always the caller's, whatever version the user's plugin is.

It imports only the standard library until it loads the user's CLI.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import traceback

# Set in the handed-off command's environment, so it never hands off again.
HANDED_OFF_ENV = "FZD_FUSION_HANDED_OFF"


def child(args: list) -> dict:
    """Run fzd-fusion `args` here; its output, exit code and failure, if any."""
    os.environ[HANDED_OFF_ENV] = "1"
    out, err = io.StringIO(), io.StringIO()
    code, failure = 1, None
    try:
        import click
        from fuzzydroid_fusion.cli import cli
    except BaseException:  # noqa: BLE001 - reported to the caller, which is waiting
        err.write(traceback.format_exc())
        failure = "import"
    else:
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rv = cli.main(args=list(args), prog_name="fzd-fusion", standalone_mode=False)
            code = rv if isinstance(rv, int) else 0
        except click.UsageError as e:
            err.write(e.format_message())
            code, failure = e.exit_code, "usage"
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else 1
        except BaseException:  # noqa: BLE001 - reported to the caller, which is waiting
            err.write(traceback.format_exc())
            failure = "crash"
    return {"exit_code": code, "stdout": out.getvalue(), "stderr": err.getvalue(),
            "failure": failure}


def main(args: list) -> int:
    record = child(args)
    sys.stdout.write(json.dumps(record) + "\n")  # ensure_ascii: plain ASCII
    sys.stdout.flush()
    return record["exit_code"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
