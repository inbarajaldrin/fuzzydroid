import importlib.util
import sys
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[3] / "scripts/run.py"


def load_launcher():
    spec = importlib.util.spec_from_file_location("fzd_kicad_run", LAUNCHER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_on_windows_the_launcher_waits_for_the_cli_and_keeps_its_exit_code(monkeypatch):
    run = load_launcher()
    calls = []
    monkeypatch.setattr(run.sys, "platform", "win32")
    monkeypatch.setattr(run.os, "execv", lambda *args: pytest.fail("Windows has no exec"))
    monkeypatch.setattr(run, "wait_for", lambda command: calls.append(command) or 3)
    with pytest.raises(SystemExit) as exit_:
        run.launch(Path("venv/Scripts/python.exe"), ["--json", "doctor"])
    assert exit_.value.code == 3
    assert calls == [
        [str(Path("venv/Scripts/python.exe")), "-m", "fuzzydroid_kicad.cli", "--json", "doctor"]
    ]


def test_the_launcher_returns_a_real_childs_exit_code():
    run = load_launcher()
    assert run.wait_for([sys.executable, "-c", "import sys; sys.exit(3)"]) == 3
    assert run.wait_for([sys.executable, "-c", "pass"]) == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows exit codes are unsigned 32-bit")
def test_on_windows_a_ctrl_c_exit_code_passes_through_signed():
    """0xC000013A, a process stopped by Ctrl-C, reaches the launcher as 3221225786."""
    run = load_launcher()
    code = run.wait_for([sys.executable, "-c", "import os; os._exit(-1073741510)"])
    assert code == -1073741510
    assert code & 0xFFFFFFFF == 0xC000013A


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals to the parent process")
def test_ctrl_c_while_the_child_runs_does_not_stop_the_launcher():
    """Ctrl-C goes to the whole console; the child decides how to stop, the launcher waits."""
    run = load_launcher()
    code = (
        "import os, signal, sys, time; os.kill(os.getppid(), signal.SIGINT); "
        "time.sleep(0.5); sys.exit(4)"
    )
    assert run.wait_for([sys.executable, "-c", code]) == 4


def test_elsewhere_the_launcher_replaces_itself_with_the_cli(monkeypatch):
    run = load_launcher()
    calls = []
    monkeypatch.setattr(run.sys, "platform", "linux")
    monkeypatch.setattr(run.os, "execv", lambda path, argv: calls.append((path, argv)))
    run.launch(Path("venv/bin/python"), ["mcp"])
    python = str(Path("venv/bin/python"))
    assert calls == [(python, [python, "-m", "fuzzydroid_kicad.cli", "mcp"])]
