"""The quit decision: a model change blocks closing, a view change does not."""
import importlib.util
import json
from pathlib import Path

import pytest

from tests.fake_design import FakeDesign, FakeDoc

_SRC = Path(__file__).resolve().parents[3] / "addin/fusion_bridge/lib/model_baseline.py"
_spec = importlib.util.spec_from_file_location("model_baseline", _SRC)
mb = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mb)

SESSION = 4242


def cast(product):
    return product


@pytest.fixture
def store(tmp_path):
    return mb.BaselineStore(tmp_path / "fusion_model_baselines.json")


@pytest.fixture
def doc(store):
    d = FakeDoc("plate", FakeDesign())
    mb.record(store, d, cast, "launch", SESSION)
    return d


def verdict(store, d):
    return mb.assess(store, d, cast)


class TestViewChangesDoNotCount:
    def test_pan_only(self, store, doc):
        doc.pan()
        a = verdict(store, doc)
        assert doc.isModified is True
        assert (a["verdict"], a["changed"], a["would_lose_changes"]) == ("unchanged", [], False)

    @pytest.mark.parametrize("view_change", ["hide_body", "recolour_body"])
    def test_visibility_and_appearance(self, store, doc, view_change):
        getattr(doc.design, view_change)()
        doc.edit()
        assert verdict(store, doc)["verdict"] == "unchanged"

    def test_float_noise_below_the_rounding(self, store, doc):
        body = doc.design.root.bRepBodies.items[0]
        body.volume += 1e-12
        body.boundingBox.maxPoint.x += 1e-9
        assert verdict(store, doc)["verdict"] == "unchanged"


class TestModelChangesCount:
    def test_geometry_change(self, store, doc):
        doc.design.add_body("rib", volume=2.0)
        a = verdict(store, doc)
        assert (a["verdict"], a["would_lose_changes"]) == ("changed", True)
        assert a["changed"] == ["timeline", "geometry"]
        assert (a["baseline"]["bodies"], a["current"]["bodies"]) == (1, 2)

    def test_parameter_change(self, store, doc):
        doc.design.set_parameter("width", "30 mm", 3.0)
        a = verdict(store, doc)
        assert (a["verdict"], a["changed"]) == ("changed", ["parameters"])

    def test_body_resized_in_place(self, store, doc):
        body = doc.design.root.bRepBodies.items[0]
        body.volume, body.boundingBox.maxPoint.x = 12.0, 3.0
        assert verdict(store, doc)["changed"] == ["geometry"]

    def test_sketch_dimension_change(self, store, doc):
        doc.design.root.sketches.items[0].sketchDimensions.items[0].parameter.value = 2.5
        assert verdict(store, doc)["changed"] == ["sketches"]

    def test_component_moved(self, store, tmp_path):
        from types import SimpleNamespace

        from tests.fake_design import Coll, Matrix
        design = FakeDesign()
        occ = SimpleNamespace(fullPathName="gripper:1", transform2=Matrix(0.0))
        design.root.allOccurrences = Coll([occ])
        d = FakeDoc("cell", design)
        mb.record(store, d, cast, "launch", SESSION)
        occ.transform2 = Matrix(5.0)
        assert verdict(store, d)["changed"] == ["placement"]


class TestBaselines:
    def test_a_local_save_resets_the_baseline(self, store, doc):
        doc.design.add_body("rib", volume=2.0)
        assert verdict(store, doc)["verdict"] == "changed"
        mb.record(store, doc, cast, "export_f3d", SESSION)
        a = verdict(store, doc)
        assert (a["verdict"], a["baseline_reason"]) == ("unchanged", "export_f3d")

    def test_first_sight_in_a_session_is_kept(self, store, doc):
        doc.design.add_body("rib", volume=2.0)
        again = mb.record(store, doc, cast, "launch", SESSION, only_new_in_session=True)
        assert again["recorded"] is False
        assert verdict(store, doc)["verdict"] == "changed"

    def test_a_new_session_records_again(self, store, doc):
        doc.design.add_body("rib", volume=2.0)
        assert mb.record(store, doc, cast, "launch", SESSION + 1, only_new_in_session=True)["recorded"]
        assert verdict(store, doc)["verdict"] == "unchanged"

    def test_store_is_keyed_by_creation_id(self, store, doc):
        data = json.loads(store.path.read_text())["documents"]
        assert list(data) == [doc.creationId]
        rec = data[doc.creationId]
        assert set(rec["sections"]) == set(mb.SECTIONS)
        assert (rec["name"], rec["reason"], rec["session"]) == ("plate", "launch", SESSION)

    def test_store_keeps_the_newest_records(self, store, monkeypatch):
        monkeypatch.setattr(mb, "MAX_RECORDS", 2)
        stamps = iter(["2026-01-01T00:00:01", "2026-01-01T00:00:02", "2026-01-01T00:00:03"])
        monkeypatch.setattr(mb, "now_iso", lambda: next(stamps))
        docs = [FakeDoc(n, FakeDesign()) for n in ("a", "b", "c")]
        for d in docs:
            mb.record(store, d, cast, "launch", SESSION)
        assert sorted(r["name"] for r in store.load().values()) == ["b", "c"]

    def test_a_corrupt_store_is_refused(self, store):
        store.path.write_text('{"something": "else"}')
        with pytest.raises(ValueError):
            store.load()


class TestModifiedWhenFirstSeen:
    @pytest.fixture
    def users_doc(self, store):
        d = FakeDoc("user design", FakeDesign(), modified=True)  # unsaved work before any agent
        mb.record(store, d, cast, "launch", SESSION, only_new_in_session=True)
        return d

    def test_is_refused_even_with_the_model_unchanged(self, store, users_doc):
        a = verdict(store, users_doc)
        assert (a["verdict"], a["changed"], a["would_lose_changes"]) == (
            "unsaved_when_first_seen", [], True)

    def test_a_later_launch_in_the_session_keeps_the_mark(self, store, users_doc):
        mb.record(store, users_doc, cast, "launch", SESSION, only_new_in_session=True)
        assert verdict(store, users_doc)["verdict"] == "unsaved_when_first_seen"

    @pytest.mark.parametrize("save", ["export_f3d", "cloud_save"])
    def test_a_save_makes_the_baseline_clean(self, store, users_doc, save):
        mb.record(store, users_doc, cast, save, SESSION)
        users_doc.pan()
        assert verdict(store, users_doc)["verdict"] == "unchanged"

    @pytest.mark.parametrize("export", ["export_stl", "export_step", "export_urdf"])
    def test_an_export_that_cannot_reopen_the_model_keeps_the_mark(self, store, users_doc, export):
        mb.record(store, users_doc, cast, export, SESSION)
        a = verdict(store, users_doc)
        assert (a["verdict"], a["would_lose_changes"]) == ("unsaved_when_first_seen", True)

    @pytest.mark.parametrize("export", ["export_stl", "export_step", "export_urdf"])
    def test_an_export_of_a_document_first_seen_clean_records_a_clean_baseline(self, store, export):
        d = FakeDoc("clean", FakeDesign(), modified=False)
        mb.record(store, d, cast, "launch", SESSION, only_new_in_session=True)
        d.design.add_body("rib", volume=2.0)
        mb.record(store, d, cast, export, SESSION)
        assert verdict(store, d)["verdict"] == "unchanged"

    def test_an_export_is_the_first_sight_of_a_document_never_recorded(self, store):
        d = FakeDoc("made in Fusion", FakeDesign(), modified=True)
        mb.record(store, d, cast, "export_stl", SESSION)
        assert verdict(store, d)["verdict"] == "unsaved_when_first_seen"

    def test_opened_modified_is_marked_too(self, store):
        d = FakeDoc("opened", FakeDesign(), modified=True)
        mb.record(store, d, cast, "open", SESSION, only_new_in_session=True)
        assert verdict(store, d)["verdict"] == "unsaved_when_first_seen"

    def test_first_seen_unmodified_then_panned_is_unchanged(self, store):
        d = FakeDoc("clean", FakeDesign(), modified=False)
        mb.record(store, d, cast, "launch", SESSION, only_new_in_session=True)
        d.pan()
        assert verdict(store, d)["verdict"] == "unchanged"


class TestWithoutAFingerprint:
    def test_no_baseline_and_modified_fails_safe(self, store):
        d = FakeDoc("by hand", FakeDesign(), modified=True)
        a = verdict(store, d)
        assert (a["verdict"], a["would_lose_changes"]) == ("no_baseline", True)

    def test_no_baseline_and_unmodified_closes(self, store):
        a = verdict(store, FakeDoc("Untitled", FakeDesign(), modified=False, saved=False))
        assert (a["verdict"], a["would_lose_changes"]) == ("no_baseline", False)

    def test_not_a_design_uses_the_modified_flag(self, store):
        a = verdict(store, FakeDoc("drawing", None, modified=True))
        assert (a["verdict"], a["would_lose_changes"]) == ("not_a_design", True)

    def test_an_unreadable_design_uses_the_modified_flag(self, store):
        design = FakeDesign()
        design.allComponents = None
        a = verdict(store, FakeDoc("odd", design, modified=True))
        assert (a["verdict"], a["would_lose_changes"]) == ("unreadable", True)
        assert "AttributeError" in a["error"]

    def test_direct_modelling_has_no_timeline(self, store):
        design = FakeDesign()
        design.designType = 0
        d = FakeDoc("direct", design)
        mb.record(store, d, cast, "launch", SESSION)
        assert verdict(store, d)["current"]["timeline_items"] is None
