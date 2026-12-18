import pytest

from fuzzydroid_kicad import doctor, ipc


def test_doctor_distinguishes_missing_setup_and_closed_app(monkeypatch):
    def missing():
        raise FileNotFoundError("Run setup")

    monkeypatch.setattr(doctor, "read_state", missing)
    monkeypatch.setattr(ipc, "inspect_board", lambda: (_ for _ in ()).throw(RuntimeError("Closed")))
    monkeypatch.setattr(doctor.client, "discover", list)
    report = doctor.diagnose()
    checks = {check["name"]: check for check in report["checks"]}
    assert checks["state"]["ok"] is False
    assert checks["ipc"]["error"] == "Closed"
    assert "restart" in checks["native"]["error"]


def test_doctor_detects_dependency_drift(tmp_path, monkeypatch):
    root = tmp_path / "plugin"
    package = root / "lib/fuzzydroid_kicad"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text("changed dependency")
    monkeypatch.setattr(
        doctor,
        "read_state",
        lambda: {
            "plugin_root": str(root),
            "plugin_version": doctor.__version__,
            "pyproject_hash": "old",
            "setup_complete": True,
        },
    )
    monkeypatch.setattr(ipc, "inspect_board", dict)
    monkeypatch.setattr(doctor.client, "discover", list)
    report = doctor.diagnose()
    artifact = next(check for check in report["checks"] if check["name"] == "artifacts")
    assert artifact["ok"] is False
    assert "drift" in artifact["error"]


def test_doctor_keeps_native_protobuf_evidence_json_safe(monkeypatch):
    import json

    from google.protobuf.wrappers_pb2 import StringValue

    monkeypatch.setattr(doctor, "read_state", dict)
    monkeypatch.setattr(ipc, "inspect_board", lambda: {"id": StringValue(value="uuid")})
    monkeypatch.setattr(doctor.client, "discover", list)
    report = doctor.diagnose()
    assert next(c for c in report["checks"] if c["name"] == "ipc")["evidence"] == {"id": "uuid"}
    json.dumps(report)


def test_doctor_reports_this_machine_beside_the_qualified_combinations(monkeypatch):
    monkeypatch.setattr(doctor, "read_state", lambda: {"kicad_version": "10.0.9"})
    monkeypatch.setattr(ipc, "inspect_board", dict)
    monkeypatch.setattr(doctor.client, "discover", list)
    report = doctor.diagnose()
    assert report["platform"]["os"] in {"macos", "windows", "linux"}
    assert report["platform"]["kicad"] == "10.0.9"
    assert report["platform"]["machine"] in {"ARM64", "x64"}
    systems = {entry["system"] for entry in report["qualified"]}
    assert systems == {"macOS", "Windows 11", "Ubuntu 22.04"}
    keys = {"kicad", "install", "system", "machine"}
    assert all(set(entry) == keys for entry in report["qualified"])
    assert keys <= set(report["platform"])


@pytest.mark.parametrize(
    "facts, qualified",
    [
        (
            ("macos", "macOS", "arm64", "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"),
            True,
        ),
        (
            ("macos", "macOS", "x86_64", "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli"),
            False,
        ),
        (("linux", "Ubuntu 22.04", "x86_64", "APPIMAGE"), True),
        (("linux", "Ubuntu 22.04", "x86_64", "/usr/bin/kicad-cli"), False),
        (("linux", "Ubuntu 24.04", "x86_64", "APPIMAGE"), False),
    ],
)
def test_doctor_matches_this_machine_against_the_qualified_list(
    tmp_path, monkeypatch, facts, qualified
):
    os_name, system, machine, executable = facts
    if executable == "APPIMAGE":
        executable = tmp_path / "KiCad-renamed"
        executable.write_bytes(b"\x7fELF\x02\x01\x01\x00AI\x02" + bytes(32))
    monkeypatch.setattr(doctor, "detect_os", lambda: os_name)
    monkeypatch.setattr(doctor, "system", lambda: (system, system))
    monkeypatch.setattr(doctor.platform, "machine", lambda: machine)
    state = {
        "kicad_cli": str(executable),
        "kicad_version": "10.0.7" if os_name == "macos" else "10.0.9",
    }
    assert doctor.machine_platform(state)["qualified"] is qualified


def test_doctor_names_a_windows_install_by_where_it_lives(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "detect_os", lambda: "windows")
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "Program Files"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    machine = tmp_path / "Program Files/KiCad/10.0/bin/kicad-cli.exe"
    user = tmp_path / "Local/Programs/KiCad/10.0/bin/kicad-cli.exe"
    assert doctor.install_kind(str(machine)) == "Program Files"
    assert doctor.install_kind(str(user)) == "per-user"


def test_doctor_sends_a_half_finished_setup_back_to_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(
        doctor, "read_state", lambda: {"kicad_cli": "kicad-cli", "setup_complete": False}
    )
    monkeypatch.setattr(ipc, "inspect_board", dict)
    monkeypatch.setattr(doctor.client, "discover", list)
    artifact = next(c for c in doctor.diagnose()["checks"] if c["name"] == "artifacts")
    assert artifact["ok"] is False
    assert "rerun setup" in artifact["error"]


def test_doctor_runs_and_points_to_setup_when_the_bindings_do_not_import(monkeypatch):
    """A broken bindings build fails the ipc check alone, with the remedy, not doctor itself."""
    import sys

    monkeypatch.delitem(sys.modules, "fuzzydroid_kicad.ipc")
    monkeypatch.delattr("fuzzydroid_kicad.ipc")
    monkeypatch.setitem(sys.modules, "kipy", None)  # importing kipy now raises ImportError
    monkeypatch.setattr(doctor, "read_state", dict)
    monkeypatch.setattr(doctor.client, "discover", list)
    checks = {check["name"]: check for check in doctor.diagnose()["checks"]}
    assert checks["ipc"]["ok"] is False
    assert "kipy" in checks["ipc"]["error"]
    assert "rerun setup" in checks["ipc"]["error"]
