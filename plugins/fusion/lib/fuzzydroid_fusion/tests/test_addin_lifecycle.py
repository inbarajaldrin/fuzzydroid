"""The bridge add-in's lifecycle, without the proprietary Autodesk runtime.

Covers endpoint ownership, job cancellation when a caller's timeout passes,
the startup state that `ping` and the discovery file report, and the
model-baseline commands `quit` relies on.
"""

import importlib.util
import json
import os
import sys
import threading
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from tests.fake_design import FakeDesign, FakeDoc

ADDIN = Path(__file__).resolve().parents[3] / "addin/fusion_bridge"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def addin(monkeypatch):
    adsk = ModuleType("adsk")
    adsk.core = ModuleType("adsk.core")
    adsk.core.CustomEventHandler = object
    adsk.core.ApplicationEventHandler = object
    adsk.core.DocumentEventHandler = object
    adsk.fusion = ModuleType("adsk.fusion")
    adsk.fusion.Design = SimpleNamespace(cast=lambda p: p)
    for name, module in {
        "adsk": adsk,
        "adsk.core": adsk.core,
        "adsk.fusion": adsk.fusion,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    lib = ModuleType("test_addin.lib")
    lib.fusionAddInUtils = SimpleNamespace(log=lambda *a, **k: None)
    lib.model_baseline = _load("test_addin.lib.model_baseline", ADDIN / "lib/model_baseline.py")
    monkeypatch.setitem(sys.modules, "test_addin", ModuleType("test_addin"))
    monkeypatch.setitem(sys.modules, "test_addin.lib", lib)
    monkeypatch.setitem(sys.modules, "test_addin.lib.fusionAddInUtils", lib.fusionAddInUtils)
    monkeypatch.setitem(sys.modules, "test_addin.lib.model_baseline", lib.model_baseline)
    monkeypatch.setitem(sys.modules, "test_addin.config", ModuleType("test_addin.config"))
    return _load("test_addin.commands.tcpServer.entry", ADDIN / "commands/tcpServer/entry.py")


@pytest.mark.parametrize("owner", ["current", "another", "corrupt"])
def test_cleanup_preserves_another_instances_endpoint(
    tmp_path, monkeypatch, addin, owner
):
    monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path)
    discovery = tmp_path / "fusion_bridge.json"
    socket = tmp_path / "fusion_bridge.sock"
    socket.touch()
    discovery.write_text(
        "corrupt"
        if owner == "corrupt"
        else json.dumps({"pid": os.getpid() if owner == "current" else -1})
    )
    addin._cleanup_discovery_files()
    assert discovery.exists() is (owner != "current")
    assert socket.exists() is (owner != "current")


class TestJobCancellation:
    def test_a_job_not_started_in_time_is_cancelled_and_never_runs(self, addin, monkeypatch):
        ran = []
        monkeypatch.setattr(addin, "_handle_command", lambda data: ran.append(data) or {"status": "ok"})
        reply = addin._dispatch_to_main_thread({"cmd": "close_documents", "timeout": 0.05})
        assert reply["error"] == "bridge_timeout" and reply["cancelled"] is True
        addin._drain_queue()  # the main thread frees up later
        assert ran == []

    def test_a_job_that_started_runs_to_completion(self, addin, monkeypatch):
        started, release = threading.Event(), threading.Event()

        def slow(data):
            started.set()
            release.wait(5)
            return {"status": "ok", "done": True}

        monkeypatch.setattr(addin, "_handle_command", slow)
        out = {}
        t = threading.Thread(target=lambda: out.update(addin._dispatch_to_main_thread(
            {"cmd": "exec_python", "timeout": 0.2})))
        t.start()
        while addin._work_queue.empty():
            pass
        main = threading.Thread(target=addin._drain_queue)
        main.start()
        started.wait(5)
        t.join(5)
        assert out["error"] == "bridge_timeout" and out["cancelled"] is False
        release.set()
        main.join(5)

    def test_a_prompt_job_returns_its_result(self, addin, monkeypatch):
        monkeypatch.setattr(addin, "_handle_command", lambda data: {"status": "ok", "x": 1})
        out = {}
        runner = threading.Thread(target=lambda: out.update(
            addin._dispatch_to_main_thread({"cmd": "get_document", "timeout": 5})))
        runner.start()
        while addin._work_queue.empty():
            pass
        addin._drain_queue()
        runner.join(5)
        assert out == {"status": "ok", "x": 1}

    @pytest.mark.parametrize("bad", [0, -1, "10", True, None])
    def test_a_bad_timeout_is_refused(self, addin, bad):
        reply = addin._dispatch_to_main_thread({"cmd": "get_document", "timeout": bad})
        assert reply["error"] == "bad_request"


class TestStartupState:
    def test_ping_reports_protocol_and_startup(self, addin):
        assert addin._pong()["protocol"] == addin.PROTOCOL == 2
        assert addin._pong()["startup_complete"] is False
        addin._startup_complete.set()
        assert addin._pong()["startup_complete"] is True

    def test_startup_rewrites_discovery_atomically(self, addin, monkeypatch, tmp_path):
        monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path)
        addin._write_discovery({"transport": "uds", "path": str(tmp_path / "s.sock")})
        first = json.loads((tmp_path / "fusion_bridge.json").read_text())
        assert first["startup_complete"] is False and first["pid"] == os.getpid()
        addin.StartupCompletedHandler().notify(None)
        info = json.loads((tmp_path / "fusion_bridge.json").read_text())
        assert info["startup_complete"] is True and info["transport"] == "uds"
        assert [p.name for p in tmp_path.iterdir()] == ["fusion_bridge.json"]  # no temp file left


class TestModelCommands:
    @pytest.fixture
    def fusion(self, addin, monkeypatch, tmp_path):
        monkeypatch.setattr(addin, "_config_dir", lambda: tmp_path)
        docs = [FakeDoc("plate", FakeDesign()), FakeDoc("bracket", FakeDesign())]
        app = SimpleNamespace(documents=docs, activeDocument=docs[0], hasActiveJobs=False)
        sys.modules["adsk.core"].Application = SimpleNamespace(get=lambda: app)
        return docs

    def test_launch_records_then_a_pan_closes_silently(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        for d in fusion:
            d.pan()
        r = addin._cmd_close_documents({"discard_unsaved": False})
        assert r["refused"] == [] and [d["name"] for d in r["closed"]] == ["plate", "bracket"]
        assert all(d.closed for d in fusion)

    def test_a_geometry_change_refuses_and_closes_nothing(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch"})
        fusion[1].design.add_body("rib", volume=2.0)
        r = addin._cmd_close_documents({"discard_unsaved": False})
        assert [d["name"] for d in r["refused"]] == ["bracket"]
        assert r["refused"][0]["changed"] == ["timeline", "geometry"]
        assert not any(d.closed for d in fusion)

    def test_discard_unsaved_closes_a_changed_document(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch"})
        fusion[0].design.set_parameter("width", "30 mm", 3.0)
        r = addin._cmd_close_documents({"discard_unsaved": True})
        assert r["refused"] == [] and all(d.closed for d in fusion)
        assert [d["name"] for d in r["closed"] if d["would_lose_changes"]] == ["plate"]

    def test_launch_again_keeps_the_first_baseline(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        fusion[0].design.add_body("boss", volume=1.0)
        again = addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        assert [d["recorded"] for d in again["documents"]] == [False, False]
        changes = addin._cmd_model_changes()["documents"]
        assert [c["verdict"] for c in changes] == ["changed", "unchanged"]

    def test_a_cloud_save_resets_the_baseline(self, addin, fusion):
        addin._cmd_record_baselines({"reason": "launch"})
        fusion[0].design.add_body("boss", volume=1.0)
        addin.DocumentSavedHandler().notify(SimpleNamespace(document=fusion[0]))
        assert [c["verdict"] for c in addin._cmd_model_changes()["documents"]] == ["unchanged"] * 2

    def test_a_document_modified_when_first_seen_is_refused_until_saved(self, addin, fusion):
        fusion[1].isModified = True  # the user's unsaved work, open before launch
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        r = addin._cmd_close_documents({"discard_unsaved": False})
        assert [(d["name"], d["verdict"]) for d in r["refused"]] == [("bracket", "unsaved_when_first_seen")]
        assert not any(d.closed for d in fusion)
        addin.DocumentSavedHandler().notify(SimpleNamespace(document=fusion[1]))
        assert addin._cmd_close_documents({"discard_unsaved": False})["refused"] == []

    @pytest.mark.parametrize("fmt", ["stl", "step"])
    def test_an_stl_or_step_export_leaves_unsaved_user_work_refused(self, addin, fusion, fmt, tmp_path):
        fusion[0].isModified = True  # the user's unsaved work, open before launch
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        _give_export_manager(addin, fusion[0])
        r = addin._cmd_export({"path": str(tmp_path / f"plate.{fmt}")}, fmt)
        assert r["status"] == "ok" and r["baseline"]["recorded"] is True
        refused = addin._cmd_close_documents({"discard_unsaved": False})["refused"]
        assert [(d["name"], d["verdict"]) for d in refused] == [("plate", "unsaved_when_first_seen")]
        assert not any(d.closed for d in fusion)

    def test_an_f3d_export_saves_unsaved_user_work(self, addin, fusion, tmp_path):
        fusion[0].isModified = True
        addin._cmd_record_baselines({"reason": "launch", "only_new_in_session": True})
        _give_export_manager(addin, fusion[0])
        assert addin._cmd_export({"path": str(tmp_path / "plate.f3d")}, "f3d")["status"] == "ok"
        assert addin._cmd_close_documents({"discard_unsaved": False})["refused"] == []

    def test_close_needs_an_explicit_choice(self, addin, fusion):
        assert addin._cmd_close_documents({})["error"] == "bad_request"


class _FakeExportManager:
    """Writes a stand-in file where Fusion's export manager would write the export."""

    def _options(self, path):
        return SimpleNamespace(filename=path)

    def createSTEPExportOptions(self, path, root):
        return self._options(path)

    def createSTLExportOptions(self, root):
        return self._options(None)

    def createFusionArchiveExportOptions(self, path):
        return self._options(path)

    def execute(self, opts):
        Path(opts.filename).write_bytes(b"solid")


def _give_export_manager(addin, doc):
    doc.design.exportManager = _FakeExportManager()
    app = sys.modules["adsk.core"].Application.get()
    app.activeDocument, app.activeProduct = doc, doc.design
