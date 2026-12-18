import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fuzzydroid_kicad import handoff


class LiveBoard:
    def __init__(self, layers=2):
        self.layers = layers

    def call(self, tool, params):
        if tool == "ipc.save":
            return {"saved": True}
        assert tool == "native.python"
        return {
            "result": {
                "copper_layers": self.layers,
                "width_mm": 35,
                "height_mm": 25,
                "thickness_mm": 1.6,
                "footprints": [],
            }
        }


def sources(tmp_path):
    board = tmp_path / "board.kicad_pcb"
    board.write_text("board")
    board.with_suffix(".kicad_sch").write_text("schematic")
    return board


def test_existing_output_is_preserved(tmp_path):
    board = sources(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    original = out / "keep.txt"
    original.write_text("keep")
    with pytest.raises(FileExistsError):
        handoff.run(str(board), str(out))
    assert original.read_text() == "keep"


@pytest.mark.parametrize("failed_check", ["erc", "drc"])
def test_rule_failure_prevents_fabrication_exports(tmp_path, monkeypatch, failed_check):
    board = sources(tmp_path)
    calls = []

    def process(args, **kwargs):
        calls.append(args)
        return SimpleNamespace(
            returncode=5 if failed_check in args else 0,
            stdout="rule violation" if failed_check in args else "10.0.7",
            stderr="",
        )

    monkeypatch.setattr(handoff, "cli_path", lambda: Path("kicad-cli"))
    monkeypatch.setattr(handoff.subprocess, "run", process)
    out = tmp_path / "out"
    with pytest.raises(RuntimeError, match="rule violation"):
        handoff.run(str(board), str(out), service=LiveBoard())
    assert not any("gerbers" in call for call in calls)
    assert not list(out.rglob("*.zip"))
    assert json.loads((out / "handoff.json").read_text())["status"] == "failed"


def test_multilayer_board_cannot_use_two_layer_preset(tmp_path):
    board = sources(tmp_path)
    with pytest.raises(ValueError, match="two-layer"):
        handoff.run(str(board), str(tmp_path / "out"), service=LiveBoard(layers=4))


def test_fusion_cli_can_use_legacy_or_current_console_name(tmp_path, monkeypatch):
    monkeypatch.setattr(handoff, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(handoff, "detect_os", lambda: "macos")
    monkeypatch.setattr(handoff, "venv_python", lambda _: tmp_path / "bin/python")
    (tmp_path / "fusion.toml").write_text('venv_path = "test"')
    folder = tmp_path / "bin"
    folder.mkdir()
    old = folder / "cli-anything-fusion"
    old.touch()
    assert handoff.fusion_cli() == old
    current = folder / "fzd-fusion"
    current.touch()
    assert handoff.fusion_cli() == current


def test_kicad_cli_errors_reach_the_caller_as_written(tmp_path, monkeypatch):
    """kicad-cli writes UTF-8; Windows would otherwise decode it in the cp1252 code page."""
    board = sources(tmp_path)

    def process(args, **kwargs):
        failed = "erc" in args
        raw = ("Violation… at Ångström" if failed else "10.0.9").encode()
        text = raw.decode(kwargs.get("encoding") or "cp1252", kwargs.get("errors") or "strict")
        return SimpleNamespace(returncode=5 if failed else 0, stdout=text, stderr="")

    monkeypatch.setattr(handoff, "cli_path", lambda: Path("kicad-cli"))
    monkeypatch.setattr(handoff.subprocess, "run", process)
    with pytest.raises(RuntimeError, match="Violation… at Ångström"):
        handoff.run(str(board), str(tmp_path / "out"), service=LiveBoard())


def test_the_fusion_payload_is_ascii_for_any_receipt_path(tmp_path):
    """fzd-fusion reads its stdin in the locale's encoding, so the code it gets is ASCII."""
    script = Path(handoff.__file__).with_name("fusion_import.py").read_bytes()
    assert script.isascii()
    receipt = tmp_path / "Zoë 日本" / "handoff.json"
    code = handoff.fusion_code(receipt)
    assert code.isascii()
    namespace = {}
    exec(code.split("\n", 3)[2].strip(), namespace)  # the HANDOFF_PATH line
    assert namespace["HANDOFF_PATH"] == str(receipt)
