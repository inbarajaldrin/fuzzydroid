"""Stdlib launcher for the installed plugin venv, including stdio MCP mode."""

import os
import signal
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib/fuzzydroid_kicad"))
from fuzzydroid_kicad.paths import state_path  # noqa: E402 - needs the sys.path entry above


def installed_python() -> Path:
    state = tomllib.loads(state_path().read_text(encoding="utf-8"))
    if Path(state["plugin_root"]).resolve() != ROOT:
        raise RuntimeError("Installation points to another plugin checkout")
    venv = Path(state["venv_path"])
    python = venv / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    if not python.is_file():
        raise RuntimeError("The configured Python environment is missing")
    return python


def launch(python: Path, arguments: list[str]):
    command = [str(python), "-m", "fuzzydroid_kicad.cli", *arguments]
    if sys.platform == "win32":
        # Windows has no exec: os.execv starts a new process and this one exits 0
        # at once, so the caller would lose the exit code and the stdio stream.
        raise SystemExit(wait_for(command))
    os.execv(command[0], command)


def wait_for(command: list[str]) -> int:
    """Run the command to its end and return its exit code as a signed 32-bit value.

    Ctrl-C reaches the child too, which decides how to stop; the launcher ignores it
    and keeps waiting, so it still returns the child's exit code. Windows reports
    codes such as 0xC000013A (stopped by Ctrl-C) as unsigned, which SystemExit
    can't pass on; their signed value is the same 32 bits.
    """
    previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        code = subprocess.call(command)
    finally:
        signal.signal(signal.SIGINT, previous)
    return code - 2**32 if code >= 2**31 else code


def main():
    try:
        python = installed_python()
    except (OSError, KeyError, ValueError, RuntimeError) as error:
        print(f"KiCad plugin is not set up: {error}. Run kicad setup workflow.", file=sys.stderr)
        raise SystemExit(1) from error
    launch(python, sys.argv[1:])


if __name__ == "__main__":
    main()
