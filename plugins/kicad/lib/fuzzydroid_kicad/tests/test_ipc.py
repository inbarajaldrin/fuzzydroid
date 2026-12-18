from pathlib import Path
from types import SimpleNamespace

from fuzzydroid_kicad import ipc


def test_snapshot_preserves_project_relative_model_paths_and_is_cleaned(tmp_path, monkeypatch):
    document = SimpleNamespace(
        project=SimpleNamespace(path=str(tmp_path)), board_filename="demo.kicad_pcb"
    )
    board = SimpleNamespace(document=document, get_as_string=lambda: '(kicad_pcb (text "λ"))')
    monkeypatch.setattr(ipc, "connect", lambda _: None)
    monkeypatch.setattr(ipc, "checked_board", lambda *_: board)
    monkeypatch.setattr(ipc, "cli_path", lambda: Path("kicad-cli"))
    snapshots = []
    output = tmp_path / "renders/board.png"

    def export(arguments, **kwargs):
        snapshot = Path(arguments[-1])
        assert snapshot.parent == tmp_path
        assert "λ" in snapshot.read_text(encoding="utf-8")
        snapshots.append(snapshot)
        output.write_bytes(b"\x89PNG")
        return SimpleNamespace(returncode=0, stdout="rendered", stderr="")

    monkeypatch.setattr(ipc.subprocess, "run", export)
    result = ipc.snapshot_job("render", str(output), str(tmp_path / "demo.kicad_pcb"))
    assert result["returncode"] == 0
    assert all(not snapshot.exists() for snapshot in snapshots)


def windows_process(output: bytes, created: Path):
    """subprocess.run as on Windows: text output is decoded in the cp1252 code page unless
    the caller names an encoding."""

    def run(arguments, **kwargs):
        created.write_bytes(b"\x89PNG")
        text = output.decode(kwargs.get("encoding") or "cp1252", kwargs.get("errors") or "strict")
        return SimpleNamespace(returncode=0, stdout=text, stderr="")

    return run


def test_snapshot_reads_kicad_cli_output_as_utf8(tmp_path, monkeypatch):
    document = SimpleNamespace(
        project=SimpleNamespace(path=str(tmp_path)), board_filename="demo.kicad_pcb"
    )
    board = SimpleNamespace(document=document, get_as_string=lambda: "(kicad_pcb)")
    monkeypatch.setattr(ipc, "connect", lambda _: None)
    monkeypatch.setattr(ipc, "checked_board", lambda *_: board)
    monkeypatch.setattr(ipc, "cli_path", lambda: Path("kicad-cli"))
    output = tmp_path / "board.png"
    log = "Loading… Ångström board\n".encode()
    monkeypatch.setattr(ipc.subprocess, "run", windows_process(log, output))
    result = ipc.snapshot_job("render", str(output), str(tmp_path / "demo.kicad_pcb"))
    assert result["log"] == "Loading… Ångström board\n"


def test_exports_through_an_appimage_name_its_kicad_cli(tmp_path, monkeypatch):
    document = SimpleNamespace(
        project=SimpleNamespace(path=str(tmp_path)), board_filename="demo.kicad_pcb"
    )
    board = SimpleNamespace(document=document, get_as_string=lambda: "(kicad_pcb)")
    appimage = tmp_path / "kicad-10.0.9-x86_64.AppImage"
    appimage.write_bytes(b"\x7fELF\x02\x01\x01\x00AI\x02" + bytes(53))
    monkeypatch.setattr(ipc, "connect", lambda _: None)
    monkeypatch.setattr(ipc, "checked_board", lambda *_: board)
    monkeypatch.setattr(ipc, "cli_path", lambda: appimage)
    output = tmp_path / "board.step"
    commands = []

    def export(arguments, **kwargs):
        commands.append(arguments)
        output.write_text("ISO-10303-21;")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ipc.subprocess, "run", export)
    ipc.snapshot_job("step", str(output), str(tmp_path / "demo.kicad_pcb"))
    assert commands[0][:4] == [str(appimage), "kicad-cli", "pcb", "export"]
