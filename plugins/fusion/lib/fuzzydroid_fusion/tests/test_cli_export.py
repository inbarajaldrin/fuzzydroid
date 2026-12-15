"""`fzd-fusion export`: where the files go, which document, the URDF
package's names, and what it refuses.

Fusion resolves a relative path against its own working folder, so the CLI
sends only absolute paths, taken from the caller's working folder.
"""
import ast
import contextlib
import io
import json
import os
import re
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from click.testing import CliRunner

from fuzzydroid_fusion import cli as cli_module
from fuzzydroid_fusion.cli import cli
from fuzzydroid_fusion.core import bridge, names

ARM = {"status": "ok", "name": "Arm Base v7", "id": "arm-id", "active": True, "saved": True,
       "modified": False, "bodies": 1, "components": 3}
URDF_DONE = {"status": "success", "links": ["base_link"], "joints": [], "files": ["package.xml"]}


@pytest.fixture(autouse=True)
def no_bridge_overrides():
    """`--socket` and `--pipe` set these for the process; each test starts without."""
    keys = ("FUSION_BRIDGE_SOCKET", "FUSION_BRIDGE_PIPE")
    saved = {k: os.environ.pop(k) for k in keys if k in os.environ}
    yield
    for k in keys:
        os.environ.pop(k, None)
    os.environ.update(saved)


@pytest.fixture
def fusion(monkeypatch):
    """A Fusion with "Arm Base v7" open and active, behind a fake bridge that
    runs the code the CLI sends to Fusion in this process."""
    docs = [SimpleNamespace(name="Arm Base v7", creationId="arm-id", isActive=True,
                            activate=lambda: None),
            SimpleNamespace(name="Gripper", creationId="grip-id", isActive=False)]
    docs[1].activate = lambda: setattr(docs[1], "isActive", True)
    adsk = ModuleType("adsk")
    adsk.core = ModuleType("adsk.core")
    adsk.core.Application = SimpleNamespace(get=lambda: SimpleNamespace(documents=docs))
    monkeypatch.setitem(sys.modules, "adsk", adsk)
    monkeypatch.setitem(sys.modules, "adsk.core", adsk.core)
    world = SimpleNamespace(sent=[], docs=docs, urdf=dict(URDF_DONE))

    def send(cmd, timeout=None):
        world.sent.append(cmd)
        if cmd["cmd"] == "get_document":
            doc = next((d for d in docs if d.creationId == cmd.get("document_id")), None) \
                if cmd.get("document_id") else docs[0]
            if doc is None:
                return {"status": "error", "error": "document_not_found", "message": "no such",
                        "remedy": "x"}
            return dict(ARM, name=doc.name, id=doc.creationId, active=doc.isActive)
        if cmd["cmd"] == "exec_python":
            if "def prepare()" in cmd["code"] or "def record()" in cmd["code"]:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    exec(cmd["code"], {})
                return {"status": "ok", "output": out.getvalue()}
            if world.urdf.get("status") == "success":  # the script writes the package
                folder = Path(config_of(cmd["code"])["OUTPUT_DIR"])
                for name in world.urdf["files"] if folder.is_dir() else []:
                    (folder / name).write_text(f"<{name} of {docs[0].name}/>")
            return {"status": "ok", "output": json.dumps(world.urdf, indent=2)}
        if cmd["cmd"] == "record_baselines":
            return {"status": "ok", "documents": [{"recorded": True}]}
        return {"status": "ok", "path": cmd.get("path")}

    monkeypatch.setattr(bridge, "send_command", send)
    return world


def run(*args):
    r = CliRunner().invoke(cli, ["--json", *args])
    return r.exit_code, json.loads(r.output) if r.output.strip().startswith("{") else r.output


def fzd(*args):
    code, out = run(*args)
    assert code == 0, out
    return out


def config_of(code: str) -> dict:
    """The CONFIG constants of the export script the CLI sent, as Python reads them."""
    tree = ast.parse(code)
    return {t.id: ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
            for t in n.targets if isinstance(t, ast.Name) and t.id in ("OUTPUT_DIR", "PKG_NAME", "ROBOT_NAME")}


def script_sent(world) -> str:
    return next(c["code"] for c in world.sent if c["cmd"] == "exec_python"
                and "def prepare()" not in c["code"] and "def record()" not in c["code"])


@pytest.mark.parametrize("fmt", ["step", "stl", "f3d"])
class TestFileExports:
    def test_a_relative_path_is_sent_absolute_from_the_working_folder(self, fusion, fmt, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        fzd("export", fmt, "--path", f"outputs/part.{fmt}")
        assert fusion.sent[-1] == {"cmd": f"export_{fmt}", "path": str(tmp_path / "outputs" / f"part.{fmt}"),
                                   "overwrite": False, "document_id": "arm-id"}

    def test_without_a_path_it_goes_to_outputs_in_the_working_folder(self, fusion, fmt, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        fzd("export", fmt)
        assert fusion.sent[-1]["path"] == str(tmp_path / "outputs" / f"Arm_Base.{fmt}")

    def test_an_absolute_path_is_sent_as_given(self, fusion, fmt, tmp_path):
        target = tmp_path / "elsewhere" / f"x.{fmt}"
        fzd("export", fmt, "--path", str(target), "--overwrite")
        assert fusion.sent[-1]["path"] == str(target) and fusion.sent[-1]["overwrite"] is True

    def test_another_document_by_id_names_the_default_file(self, fusion, fmt, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        fzd("export", fmt, "--document-id", "grip-id")
        assert fusion.sent[0] == {"cmd": "get_document", "document_id": "grip-id"}
        assert fusion.sent[-1]["document_id"] == "grip-id"
        assert fusion.sent[-1]["path"] == str(tmp_path / "outputs" / f"Gripper.{fmt}")

    def test_an_error_exits_1(self, fusion, fmt, monkeypatch):
        monkeypatch.setattr(bridge, "export", lambda **kw: {
            "status": "error", "error": "export_exists", "message": "x exists", "remedy": "r"})
        code, r = run("export", fmt)
        assert code == 1 and r["error"] == "export_exists"

    def test_an_unknown_document_exits_1_before_exporting(self, fusion, fmt):
        code, r = run("export", fmt, "--document-id", "nope")
        assert code == 1 and r["error"] == "document_not_found"
        assert [c["cmd"] for c in fusion.sent] == ["get_document"]


class TestUrdfExport:
    def test_defaults_come_from_the_document_name(self, fusion, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        r = fzd("export", "urdf")
        cfg = config_of(script_sent(fusion))
        assert cfg == {"OUTPUT_DIR": str(tmp_path / "outputs" / "Arm_Base_urdf"),
                       "PKG_NAME": "arm_base_description", "ROBOT_NAME": "arm_base"}
        assert (r["path"], r["pkg_name"], r["robot_name"]) == tuple(cfg.values())
        assert r["links"] == ["base_link"] and r["document_id"] == "arm-id"
        assert fusion.sent[-1] == {"cmd": "record_baselines", "reason": "export_urdf", "scope": "active",
                                   "document_id": "arm-id"}
        marker = json.loads((tmp_path / "outputs" / "Arm_Base_urdf" / cli_module.URDF_MARKER).read_text())
        assert marker["document_id"] == "arm-id"

    def test_the_help_states_the_defaults_the_code_uses(self, fusion):
        out = CliRunner().invoke(cli, ["export", "urdf", "--help"]).output
        flat = " ".join(out.split())
        assert "(default: <name>_description)" in flat and "(default: <name>)" in flat
        assert "outputs/<document>_urdf" in flat and "keeps its case" not in flat

    def test_given_names_and_a_relative_path(self, fusion, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        fzd("export", "urdf", "--path", "pkg", "--pkg-name", "scara_description", "--robot-name", "scara")
        assert config_of(script_sent(fusion)) == {"OUTPUT_DIR": str(tmp_path / "pkg"),
                                                  "PKG_NAME": "scara_description", "ROBOT_NAME": "scara"}

    def test_a_folder_it_did_not_write_is_refused_unless_overwrite(self, fusion, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "pkg").mkdir()
        (tmp_path / "pkg" / "notes.txt").write_text("the user's")
        code, r = run("export", "urdf", "--path", "pkg")
        assert code == 1 and r["error"] == "export_exists" and "no `export urdf` wrote" in r["message"]
        assert "--overwrite" in r["remedy"] and not (tmp_path / "pkg" / cli_module.URDF_MARKER).exists()
        assert all("def prepare()" in c["code"] for c in fusion.sent if c["cmd"] == "exec_python")
        fzd("export", "urdf", "--path", "pkg", "--overwrite")
        assert (tmp_path / "pkg" / "notes.txt").read_text() == "the user's"

    def test_another_documents_export_is_refused_and_its_own_is_updated(self, fusion, tmp_path, monkeypatch):
        """Two documents of one name share a default folder: the second must not overwrite the first."""
        monkeypatch.chdir(tmp_path)
        fzd("export", "urdf", "--path", "pkg")
        code, r = run("export", "urdf", "--path", "pkg", "--document-id", "grip-id")
        assert code == 1 and r["error"] == "export_exists" and "'Arm Base v7'" in r["message"]
        assert r["written_by"]["document_id"] == "arm-id"
        fzd("export", "urdf", "--path", "pkg")  # the same document again: its own export
        assert not fusion.docs[1].isActive

    def test_its_own_export_edited_by_hand_is_refused_unless_overwrite(self, fusion, tmp_path,
                                                                       monkeypatch):
        """The marker records the hash of each file the export wrote: a hand
        edit or an added file is not overwritten without --overwrite."""
        monkeypatch.chdir(tmp_path)
        fzd("export", "urdf", "--path", "pkg")
        marker = json.loads((tmp_path / "pkg" / cli_module.URDF_MARKER).read_text())
        assert list(marker["files"]) == ["package.xml"]
        fzd("export", "urdf", "--path", "pkg")  # unchanged: its own export again
        for edit in ("package.xml", "urdf/hand_tuned.urdf"):
            (tmp_path / "pkg" / edit).parent.mkdir(exist_ok=True)
            (tmp_path / "pkg" / edit).write_text("<the user's edit/>")
            code, r = run("export", "urdf", "--path", "pkg")
            assert code == 1 and r["error"] == "export_exists" and r["changed"] == [edit]
            assert "--overwrite" in r["remedy"]
            assert (tmp_path / "pkg" / edit).read_text() == "<the user's edit/>"
            fzd("export", "urdf", "--path", "pkg", "--overwrite")

    def test_an_export_that_failed_midway_may_be_run_again(self, fusion, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        fusion.urdf = {"status": "error", "message": "no base_link component", "trace": "..."}
        run("export", "urdf", "--path", "pkg")
        (tmp_path / "pkg" / "package.xml").write_text("<half written/>")
        fusion.urdf = dict(URDF_DONE)
        fzd("export", "urdf", "--path", "pkg")

    def test_a_file_at_the_path_is_refused(self, fusion, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "pkg").write_text("x")
        code, r = run("export", "urdf", "--path", "pkg", "--overwrite")
        assert code == 1 and r["error"] == "export_path_unwritable"

    def test_another_document_is_made_active_for_the_script(self, fusion, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        r = fzd("export", "urdf", "--document-id", "grip-id")
        assert r["activated"] is True and fusion.docs[1].isActive
        assert r["path"] == str(tmp_path / "outputs" / "Gripper_urdf") and r["robot_name"] == "gripper"

    def test_a_failed_export_exits_1_and_records_no_baseline(self, fusion, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        fusion.urdf = {"status": "error", "message": "no base_link component", "trace": "..."}
        code, r = run("export", "urdf")
        assert code == 1 and r["error"] == "export_failed" and "no base_link" in r["message"]
        assert all(c["cmd"] != "record_baselines" for c in fusion.sent)

    def test_the_script_prints_its_result(self):
        """The CLI reads the export's outcome from what the script prints."""
        script = (cli_module._find_plugin_scripts_dir() / "export_urdf.py").read_text(encoding="utf-8")
        assert script.rstrip().endswith("print(_result)")

    def test_the_script_is_read_as_utf8(self, fusion, monkeypatch):
        """The script holds non-ASCII text; Windows' default encoding (cp1252) cannot read it."""
        from pathlib import Path
        real = Path.read_text
        monkeypatch.setattr(Path, "read_text", lambda self, encoding=None, errors=None: real(
            self, encoding=encoding or "cp1252", errors=errors))
        assert cli_module._run_export_script("export_urdf.py", "/x", {})["status"] == "ok"
        assert "═" in fusion.sent[-1]["code"]

    def test_a_windows_path_reaches_the_script_intact(self, fusion):
        path = r"C:\Users\u\outputs\new_urdf"
        r = cli_module._run_export_script("export_urdf.py", path, {"PKG_NAME": "a", "ROBOT_NAME": "b"})
        assert r["status"] == "ok"
        assert config_of(fusion.sent[-1]["code"])["OUTPUT_DIR"] == path


@pytest.mark.parametrize("stem, file_name, ros", [
    ("Arm Base", "Arm_Base", "arm_base"),
    ("2-DOF arm (copy)", "2-DOF_arm_(copy)", "robot_2_dof_arm_copy"),
    ("a/b:c", "a_b_c", "a_b_c"),
])
def test_names_from_a_document(stem, file_name, ros):
    assert names.file_name(stem) == file_name
    assert names.ros_name(stem) == ros
    assert re.fullmatch(r"[a-z][a-z0-9_]*", names.ros_name(stem))


def test_distinct_file_names_never_repeat():
    docs = [{"name": "Untitled", "id": "aaaaaaaa-1"}, {"name": "Untitled", "id": "aaaaaaaa-2"},
            {"name": "Base v3", "id": "b1"}, {"name": "Base v7", "id": "b2"}, {"name": "Arm", "id": "c"}]
    out = names.distinct_file_names(docs)
    assert len(set(out)) == len(out) and out[-1] == "Arm"
    assert out[:2] == ["Untitled_aaaaaaaa1", "Untitled_aaaaaaaa2"]


def test_absolute_expands_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert cli_module._absolute("~/x.step") == os.path.join(str(tmp_path), "x.step")
