#!/usr/bin/env python3
"""The measurement layer: the contract, the exact producers, packaging, identity, and the bridge.

    uv run -q --python 3.12 --with numpy --with trimesh --with pillow --with matplotlib \\
        --with cadquery-ocp==8.0.1.1.0 \\
        python tests/test_measurements.py

The contract and packaging cases need only the standard library (one packaging case opens the
viewer in Chrome). Producer and identity cases need numpy and cadquery-ocp; the
bridge case needs Chrome, numpy, trimesh, pillow and matplotlib. Each skips without them.
"""

from __future__ import annotations

import copy
import json
import math
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import frames  # noqa: E402
import glb  # noqa: E402
import measurements  # noqa: E402
from errors import RenderRefusal  # noqa: E402
from measured_explainer.factsheet import Fact, FactSheet, Measured, Measurement  # noqa: E402

DIGEST = "0123456789abcdef"
IDENTITY = [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]


def good_document() -> dict:
    return {
        "schemaVersion": 1,
        "subject": "two blocks",
        "facts": [
            {"key": "gap", "label": "gap between the blocks", "value": 5.0, "units": "mm", "origin": "measured",
             "source": "OCP BRepExtrema on the two block solids", "display": "5.000 mm", "exact": None, "note": ""},
            {"key": "limit", "label": "allowed gap", "value": 4.0, "units": "mm", "origin": "declared",
             "source": "design rule", "display": None, "exact": None, "note": ""},
        ],
        "measurements": [{
            "id": "clearance", "fact": "gap", "operation": "minimum-distance",
            "quality": {"basis": "brep", "method": "OCP BRepExtrema_DistShapeShape", "toleranceM": 1e-10,
                        "assertion": "measured"},
            "subjects": [{"asset": "pair", "node": "1", "face": 1,
                          "signature": {"type": "plane", "origin": [0.01, 0, 0], "normal": [1, 0, 0]}},
                         {"asset": "pair", "node": "2"}],
            "validity": {"geometryDigest": DIGEST, "placements": [IDENTITY, IDENTITY], "unitScales": [1.0, 1.0]},
            "drawing": {"kind": "dimension", "frame": "normalized-world",
                        "witnesses": [[0.01, 0.0, 0.0], [0.015, 0.0, 0.0]]},
        }],
    }


def refused(test: unittest.TestCase, code: str, fn, *args, **kwargs) -> RenderRefusal:
    with test.assertRaises(RenderRefusal) as caught:
        fn(*args, **kwargs)
    test.assertEqual(caught.exception.code, code, caught.exception.reason)
    return caught.exception


class ContractTests(unittest.TestCase):
    def test_a_good_document_validates(self) -> None:
        document = measurements.validate(good_document())
        self.assertEqual(document["measurements"][0]["quality"]["basis"], "brep")

    def test_any_version_but_one_is_refused(self) -> None:
        for version in (2, "1", 1.0, True):
            with self.subTest(version=version):
                refused(self, "MEASUREMENTS_VERSION", measurements.validate, {**good_document(), "schemaVersion": version})
        unversioned = good_document()
        del unversioned["schemaVersion"]
        refused(self, "MEASUREMENTS_VERSION", measurements.validate, unversioned)

    def test_bad_documents_are_refused_with_the_reason(self) -> None:
        cases = {
            "no such fact": lambda d: d["measurements"][0].update(fact="nope"),
            "unknown basis": lambda d: d["measurements"][0]["quality"].update(basis="guess"),
            "witness count": lambda d: d["measurements"][0]["drawing"].update(witnesses=[[0, 0, 0]]),
            "drawing for the operation": lambda d: d["measurements"][0]["drawing"].update(kind="overlap-region"),
            "frame": lambda d: d["measurements"][0]["drawing"].update(frame="source"),
            "measured assertion on a declared fact": lambda d: d["measurements"][0].update(fact="limit"),
            "brep without tolerance": lambda d: d["measurements"][0]["quality"].update(toleranceM=None),
            "signature fields": lambda d: d["measurements"][0]["subjects"][0]["signature"].update(radius=1.0),
            "signature without face": lambda d: d["measurements"][0]["subjects"][0].pop("face"),
            "stray geometry": lambda d: d["measurements"][0]["drawing"].update(resource="x.glb"),
            "unsafe resource": lambda d: d["measurements"][0].update(
                operation="common-volume", drawing={"kind": "overlap-region", "frame": "normalized-world",
                                                    "resource": "../escape.glb"}),
            "duplicate ids": lambda d: d["measurements"].append(copy.deepcopy(d["measurements"][0])),
            "missing source": lambda d: d["facts"][0].update(source="  "),
            "unknown field": lambda d: d["measurements"][0].update(colour="red"),
            "assumed on a measured fact": lambda d: d["measurements"][0]["quality"].update(assertion="assumed"),
            "a placement per subject": lambda d: d["measurements"][0]["validity"]["placements"].pop(),
            "placement bottom row": lambda d: d["measurements"][0]["validity"].update(placements=[IDENTITY, [0.0] * 16]),
            "polylines on a dimension": lambda d: d["measurements"][0]["drawing"].update(polylines=[[[0, 0, 0], [1, 0, 0]]]),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                document = good_document()
                edit(document)
                refused(self, "MEASUREMENTS_INVALID", measurements.validate, document)

    def test_mesh_values_cannot_claim_more_than_their_deflection(self) -> None:
        document = good_document()
        document["measurements"][0]["quality"].update(basis="mesh", toleranceM=1e-6)
        document["measurements"][0]["drawing"]["deflectionM"] = 1e-4
        refused(self, "MEASUREMENTS_INVALID", measurements.validate, document)
        document["measurements"][0]["quality"]["toleranceM"] = 1e-4
        measurements.validate(document)

    def test_resources_must_exist_beside_the_sheet(self) -> None:
        document = good_document()
        document["facts"][0]["key"] = "overlap"
        document["measurements"][0].update(fact="overlap", operation="common-volume", drawing={
            "kind": "overlap-region", "frame": "normalized-world", "resource": "sheet.resources/x.glb"})
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            refused(self, "MEASUREMENTS_INVALID", measurements.validate, document, base=base)
            (base / "sheet.resources").mkdir()
            (base / "sheet.resources" / "x.glb").write_bytes(b"not a glb")
            refused(self, "MEASUREMENTS_INVALID", measurements.validate, document, base=base)
            (base / "sheet.resources" / "x.glb").write_bytes(b"glTF" + b"\0" * 16)
            measurements.validate(document, base=base)

    def test_frames_follow_the_viewer(self) -> None:
        # 1 mm along source +Z (Z up) is 1 mm along world +Y.
        matrix = measurements.frame_matrix("mm", "Z")
        self.assertEqual([round(v, 12) for v in frames.transform_point(matrix, [0, 0, 1])], [0, 0.001, 0])
        # A quarter turn about Y (quaternion) and the same turn as XYZ Euler agree.
        q = frames.pose_matrix({"quaternion": [0, 0.7071067811865476, 0, 0.7071067811865476]})
        e = frames.pose_matrix({"euler": [0, 1.5707963267948966, 0]})
        for row in range(3):
            for column in range(3):
                self.assertAlmostEqual(q[row][column], e[row][column], places=12)
        self.assertEqual([round(v, 12) for v in frames.transform_point(q, [1, 0, 0])], [0, 0, -1])
        refused(self, "MEASUREMENT_FRAME_UNSUPPORTED", measurements.frame_matrix, "m", "Y", {"scale": [1, 2, 1]})
        # A placement is pose times up-axis rotation, row by row, independent of source units.
        self.assertEqual(measurements.placement("Z"), [1, 0, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1])
        self.assertEqual(measurements.placement("Y", {"position": [0.5, 0, 0]})[3], 0.5)

    def test_placements_agree_within_the_tolerance_on_each_of_twelve_numbers(self) -> None:
        tolerance = measurements.PLACEMENT_TOLERANCE
        self.assertEqual(tolerance, 1e-6)
        here = measurements.placement("Z", {"position": [0.1, 0.2, 0.3]})
        for index in range(12):
            with self.subTest(index):
                near, far = list(here), list(here)
                near[index] += 0.9 * tolerance
                far[index] += 1.1 * tolerance
                self.assertTrue(measurements.placements_agree(here, near))
                self.assertFalse(measurements.placements_agree(here, far))
        # The same rotation spelt as a quaternion and as Euler angles agrees, though the floats differ.
        quarter = measurements.placement("Y", {"quaternion": [0, 0.7071067811865476, 0, 0.7071067811865476]})
        euler = measurements.placement("Y", {"euler": [0, 1.5707963267948966, 0]})
        self.assertTrue(measurements.placements_agree(quarter, euler))
        self.assertFalse(measurements.placements_agree(measurements.placement("Z"), measurements.placement("Y")))

    def test_units_and_origins_have_one_owner(self) -> None:
        self.assertEqual(measurements.unit_factor("length", "um"), 1e-6)
        self.assertEqual(measurements.unit_factor("length", "µm"), 1e-6)
        self.assertEqual(measurements.unit_factor("length", "ft"), 0.3048)
        for spelling in ("mm3", "mm^3", "mm³"):
            self.assertAlmostEqual(measurements.unit_factor("volume", spelling), 1e-9, delta=1e-24)
        refused(self, "MEASUREMENTS_INVALID", measurements.unit_factor, "length", "mm3")
        refused(self, "MEASUREMENTS_INVALID", measurements.unit_factor, "volume", "furlong3")
        self.assertEqual(measurements.ORIGINS, ("measured", "record", "source", "derived", "declared"))
        self.assertEqual([measurements.fact_origin(a) for a in ("measured", "bound", "assumed")],
                         ["measured", "measured", "declared"])
        for assertion, allowed in measurements.FACT_ORIGINS.items():
            self.assertIn(measurements.fact_origin(assertion), allowed)

    def test_cli_validates(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            sheet = Path(temporary) / "sheet.json"
            sheet.write_text(json.dumps(good_document()), encoding="utf-8")
            self.assertEqual(measurements.main(["validate", str(sheet)]), 0)


class SignatureTests(unittest.TestCase):
    """A converted face's analytic record (GLB-local) against a measured signature (world)."""

    # A quarter turn about Y, doubled, then moved: local +X is world -Z, lengths double.
    WORLD = measurements.pose_matrix({"position": [0.1, 0.2, 0.3], "quaternion": [0, 0.7071067811865476, 0, 0.7071067811865476],
                                      "scale": 2})

    def world_point(self, point):
        return measurements.transform_point(self.WORLD, point)

    def check(self, record, signature, changes):
        self.assertIsNone(measurements.signature_mismatch(record, signature, self.WORLD))
        for field_name, value, why in changes:
            with self.subTest(field_name):
                problem = measurements.signature_mismatch(record, {**signature, field_name: value}, self.WORLD)
                self.assertIsNotNone(problem)
                self.assertIn(why, problem)

    def test_a_cone_matches_by_apex_axis_and_half_angle(self) -> None:
        record = {"type": "cone", "apex": [0.01, 0, 0], "axis": [1, 0, 0], "semi_angle": 0.3}
        signature = {"type": "cone", "apex": self.world_point([0.01, 0, 0]), "axis": [0, 0, -1], "semiAngle": -0.3}
        self.check(record, signature, [("apex", [0.12, 0.2, 0.28], "apexes"), ("axis", [0, 1, 0], "axes"),
                                       ("semiAngle", 0.31, "half-angles")])

    def test_a_sphere_matches_by_centre_and_scaled_radius(self) -> None:
        record = {"type": "sphere", "center": [0, 0.01, 0], "radius": 0.005}
        signature = {"type": "sphere", "center": self.world_point([0, 0.01, 0]), "radius": 0.010}
        self.check(record, signature, [("center", self.world_point([0, 0.0101, 0]), "centres"),
                                       ("radius", 0.005, "radii")])

    def test_a_torus_matches_by_centre_axis_and_both_radii(self) -> None:
        record = {"type": "torus", "center": [0, 0, 0], "axis": [0, 0, 1], "major_radius": 0.02, "minor_radius": 0.004}
        signature = {"type": "torus", "center": self.world_point([0, 0, 0]), "axis": [1, 0, 0],
                     "majorRadius": 0.04, "minorRadius": 0.008}
        self.check(record, signature, [("center", [0.1, 0.2, 0.31], "centres"), ("axis", [0, 0, 1], "axes"),
                                       ("majorRadius", 0.02, "major radii"), ("minorRadius", 0.0081, "minor radii")])

    def test_a_different_surface_type_never_matches(self) -> None:
        problem = measurements.signature_mismatch({"type": "cylinder"}, {"type": "torus"}, self.WORLD)
        self.assertIn("cylinder", problem)


class FactSheetContractTests(unittest.TestCase):
    def measured(self) -> Measured:
        source = good_document()["measurements"][0]
        return Measured(0.005, "length", Measurement(**{**source, "id": "", "fact": ""}))

    def test_record_keeps_page_and_drawing_on_one_number(self) -> None:
        sheet = FactSheet("blocks")
        fact = sheet.record(self.measured(), key="gap", label="gap", units="mm", source="OCP BRepExtrema")
        self.assertAlmostEqual(fact.value, 5.0)
        self.assertEqual(fact.origin, "measured")
        self.assertEqual(sheet.measurements[0].fact, "gap")
        refused(self, "MEASUREMENTS_INVALID", sheet.record, self.measured(), key="gap2", label="gap", units="mm3", source="x")
        assumed = self.measured()
        assumed.measurement.quality["assertion"] = "assumed"
        self.assertEqual(sheet.record(assumed, key="gap3", label="gap", units="um", source="x").origin, "declared")
        self.assertAlmostEqual(sheet.value("gap3"), 5000.0)

    def test_round_trip_writes_the_document_and_resources(self) -> None:
        sheet = FactSheet("blocks")
        sheet.record(self.measured(), key="gap", label="gap", units="mm", source="OCP BRepExtrema")
        overlap = Measurement(id="", fact="", operation="common-volume",
                              quality={"basis": "brep", "method": "OCP BRepAlgoAPI_Common", "toleranceM": 1e-10,
                                       "assertion": "measured"},
                              subjects=[{"asset": "a"}, {"asset": "b"}],
                              validity={"geometryDigest": DIGEST, "placements": [IDENTITY, IDENTITY], "unitScales": [1.0, 1.0]},
                              drawing={"kind": "overlap-region", "frame": "normalized-world", "deflectionM": 1e-4},
                              resource=b"glTF" + b"\0" * 16)
        sheet.record(Measured(1e-9, "volume", overlap), key="overlap", label="overlap", units="mm3", source="OCP")
        with tempfile.TemporaryDirectory() as temporary:
            path = sheet.to_json(Path(temporary) / "sheet.json")
            document = json.loads(path.read_text())
            self.assertEqual(document["schemaVersion"], 1)
            self.assertEqual(document["measurements"][1]["drawing"]["resource"], "sheet.resources/overlap.glb")
            self.assertTrue((Path(temporary) / "sheet.resources" / "overlap.glb").is_file())
            again = FactSheet.from_json(path)
            self.assertEqual([m.as_dict() for m in again.measurements], document["measurements"])
            moved = again.to_json(Path(temporary) / "moved.json")
            self.assertTrue((Path(temporary) / "moved.resources" / "overlap.glb").is_file())
            self.assertEqual(json.loads(moved.read_text())["facts"], document["facts"])

    def test_a_measurement_needs_its_fact(self) -> None:
        sheet = FactSheet("blocks").add(Fact(key="x", label="x", value=1, units="mm", origin="measured", source="s"))
        measurement = self.measured().measurement
        measurement.id, measurement.fact = "m", "missing"
        refused(self, "MEASUREMENTS_INVALID", sheet.add_measurement, measurement)


try:
    import numpy as np
    from measured_explainer import geometry
    geometry.OCPBackend()
    HAVE_OCP = True
except Exception:  # noqa: BLE001 - numpy or an Open CASCADE binding is absent
    HAVE_OCP = False


def occ(module: str, name: str):
    """An Open CASCADE class from whichever binding is installed (OCP, else pythonocc)."""
    try:
        return getattr(__import__(f"OCP.{module}", fromlist=[name]), name)
    except ImportError:
        return getattr(__import__(f"OCC.Core.{module}", fromlist=[name]), name)


def ocp_box(backend, corner, size):
    gp_Pnt = occ("gp", "gp_Pnt")
    return occ("BRepPrimAPI", "BRepPrimAPI_MakeBox")(gp_Pnt(*map(float, corner)), *map(float, size)).Shape()


def ocp_sphere(backend, centre, radius):
    gp_Pnt = occ("gp", "gp_Pnt")
    return occ("BRepPrimAPI", "BRepPrimAPI_MakeSphere")(gp_Pnt(*map(float, centre)), float(radius)).Shape()


def ocp_cylinder(backend, base, radius, height):
    gp_Ax2, gp_Pnt, gp_Dir = (occ("gp", name) for name in ("gp_Ax2", "gp_Pnt", "gp_Dir"))
    return occ("BRepPrimAPI", "BRepPrimAPI_MakeCylinder")(
        gp_Ax2(gp_Pnt(*map(float, base)), gp_Dir(0.0, 0.0, 1.0)), float(radius), float(height)).Shape()


@unittest.skipUnless(HAVE_OCP, "numpy and an Open CASCADE binding (cadquery-ocp) are needed")
class ProducerTests(unittest.TestCase):
    """Generated solids in millimetres, Z up, measured into the Y-up metre world."""

    def setUp(self) -> None:
        self.ocp = geometry.OCPBackend()
        self.frame = geometry.Frame(units="mm", up_axis="Z")
        self.block = ocp_box(self.ocp, (0, 0, 0), (10, 20, 30))

    def test_distance_between_two_boxes_is_exact_with_witnesses(self) -> None:
        other = ocp_box(self.ocp, (15, 0, 0), (10, 10, 10))
        measured = geometry.exact_distance(self.ocp, self.block, other, frame=self.frame,
                                           subjects=(geometry.Subject("pair", node="1"), geometry.Subject("pair", node="2")))
        self.assertAlmostEqual(measured.value_si, 0.005, delta=1e-12)
        m = measured.measurement
        self.assertEqual((m.quality["basis"], m.quality["assertion"]), ("brep", "measured"))
        self.assertLessEqual(m.quality["toleranceM"], 1e-9)
        a, b = np.asarray(m.drawing["witnesses"])
        self.assertAlmostEqual(a[0], 0.010, delta=1e-12)
        self.assertAlmostEqual(b[0], 0.015, delta=1e-12)
        self.assertAlmostEqual(float(np.linalg.norm(b - a)), 0.005, delta=1e-12)
        # Source z (up) is world y; source y is world -z.
        self.assertTrue(0 <= a[1] <= 0.010 + 1e-12 and -0.010 - 1e-12 <= a[2] <= 0)
        self.assertEqual(m.validity["placements"], [measurements.placement("Z")] * 2)

    def test_distance_into_faces_records_face_identity_and_signatures(self) -> None:
        ball = ocp_sphere(self.ocp, (20, 10, 15), 3)
        measured = geometry.exact_distance(self.ocp, self.block, ball, frame=self.frame,
                                           subjects=(geometry.Subject("block"), geometry.Subject("ball")))
        self.assertAlmostEqual(measured.value_si, 0.007, delta=1e-12)
        block, sphere = measured.measurement.subjects
        self.assertEqual(block["face"], 1)                       # the box's +X face, in explorer order
        self.assertEqual(block["signature"]["type"], "plane")
        self.assertAlmostEqual(abs(block["signature"]["normal"][0]), 1.0, places=12)
        self.assertAlmostEqual(block["signature"]["origin"][0], 0.010, places=12)
        self.assertEqual(sphere["signature"]["type"], "sphere")
        self.assertAlmostEqual(sphere["signature"]["radius"], 0.003, places=12)
        np.testing.assert_allclose(sphere["signature"]["center"], [0.020, 0.015, -0.010], atol=1e-12)

    def test_overlap_keeps_the_intersection_solid_as_a_glb(self) -> None:
        other = ocp_box(self.ocp, (5, 0, 0), (10, 10, 10))
        measured = geometry.exact_overlap(self.ocp, self.block, other, frame=self.frame, deflection=0.1,
                                          subjects=(geometry.Subject("a"), geometry.Subject("b")))
        self.assertEqual(measured.dimension, "volume")
        self.assertAlmostEqual(measured.value_si, 5 * 10 * 10 * 1e-9, delta=1e-18)
        document = glb.parse(measured.measurement.resource, stage="test").document
        bounds = document["accessors"][0]
        np.testing.assert_allclose(bounds["min"], [0.005, 0.0, -0.010], atol=1e-7)
        np.testing.assert_allclose(bounds["max"], [0.010, 0.010, 0.0], atol=1e-7)
        apart = ocp_box(self.ocp, (50, 0, 0), (1, 1, 1))
        with self.assertRaises(RenderRefusal) as caught:
            geometry.exact_overlap(self.ocp, self.block, apart, frame=self.frame, deflection=0.1,
                                   subjects=(geometry.Subject("a"), geometry.Subject("b")))
        self.assertEqual(caught.exception.code, "GEOMETRY_REFUSED")

    def test_exact_producers_take_any_solid_backend_and_refuse_anything_else(self) -> None:
        self.assertIsInstance(self.ocp, geometry.SolidBackend)

        class Mesh:   # free play's two methods, not an exact kernel
            def translated(self, solid, delta): return solid
            def min_distance(self, a, b): return 1.0, (), ()

        self.assertNotIsInstance(Mesh(), geometry.SolidBackend)
        with self.assertRaises(RenderRefusal) as caught:
            geometry.exact_distance(Mesh(), self.block, self.block, frame=self.frame,
                                    subjects=(geometry.Subject("a"), geometry.Subject("b")))
        self.assertEqual(caught.exception.code, "GEOMETRY_REFUSED")
        # The backend's own answers, in the solids' coordinates (millimetres here).
        ball = ocp_sphere(self.ocp, (20, 10, 15), 3)
        closest = self.ocp.closest(self.block, ball)
        self.assertAlmostEqual(closest.distance, 7.0, places=9)
        np.testing.assert_allclose(closest.points, [(10, 10, 15), (17, 10, 15)], atol=1e-4)
        block_face, ball_face = closest.faces
        self.assertEqual(self.ocp.surface(self.block, block_face)["type"], "plane")
        np.testing.assert_allclose(self.ocp.surface(self.block, block_face)["origin"][0], 10.0)
        self.assertEqual(self.ocp.surface(ball, ball_face), {"type": "sphere", "center": [20.0, 10.0, 15.0], "radius": 3.0})
        self.assertEqual(len(self.ocp.fingerprint(self.block)), 16)

    def test_section_of_a_box_is_the_analytic_rectangle(self) -> None:
        measured = geometry.exact_section(self.ocp, self.block, origin=(0, 0, 12), normal=(0, 0, 1),
                                          frame=self.frame, subject=geometry.Subject("block"), deflection=0.05)
        self.assertAlmostEqual(measured.value_si, 0.060, delta=1e-12)     # 2 x (10 + 20) mm
        drawing = measured.measurement.drawing
        (loop,) = drawing["polylines"]
        self.assertEqual(len(loop), 5)
        self.assertEqual(loop[0], loop[-1])
        corners = {tuple(round(c, 12) + 0.0 for c in point) for point in loop[:-1]}
        expected = {(x, 0.012, -y) for x in (0.0, 0.010) for y in (0.0, 0.020)}
        self.assertEqual(corners, {tuple(round(c, 12) + 0.0 for c in point) for point in expected})
        np.testing.assert_allclose(drawing["plane"]["normal"], [0, 1, 0], atol=1e-12)
        self.assertEqual(measured.measurement.quality["basis"], "brep")

    def test_section_of_a_cylinder_samples_curves_within_the_deflection(self) -> None:
        rod = ocp_cylinder(self.ocp, (0, 0, 0), 5, 10)
        measured = geometry.exact_section(self.ocp, rod, origin=(0, 0, 4), normal=(0, 0, 1),
                                          frame=self.frame, subject=geometry.Subject("rod"), deflection=0.01)
        self.assertAlmostEqual(measured.value_si, 2 * np.pi * 0.005, delta=1e-12)
        (loop,) = measured.measurement.drawing["polylines"]
        radii = np.linalg.norm(np.asarray(loop)[:, [0, 2]], axis=1)
        np.testing.assert_allclose(radii, 0.005, atol=1e-12)              # samples lie ON the exact circle
        self.assertEqual(measured.measurement.drawing["deflectionM"], 0.01 * 0.001)

    def test_mesh_section_says_it_is_a_mesh(self) -> None:
        placed = geometry.tessellate_at(self.ocp, self.block, key="block", deflection=0.05)
        measured = geometry.mesh_section(placed, origin=(0, 0, 12), normal=(0, 0, 1), frame=self.frame,
                                         subject=geometry.Subject("block"), deflection=0.05)
        quality = measured.measurement.quality
        self.assertEqual((quality["basis"], quality["toleranceM"]), ("mesh", 0.05 * 0.001))
        self.assertAlmostEqual(measured.value_si, 0.060, delta=1e-9)

    def test_producers_record_into_a_valid_sheet(self) -> None:
        sheet = FactSheet("blocks")
        other = ocp_box(self.ocp, (5, 0, 0), (10, 10, 10))
        subjects = (geometry.Subject("a"), geometry.Subject("b"))
        sheet.record(geometry.exact_overlap(self.ocp, self.block, other, frame=self.frame, deflection=0.1,
                                            subjects=subjects),
                     key="overlap", label="interference", units="mm3", source="OCP common of the two blocks")
        sheet.record(geometry.exact_section(self.ocp, self.block, origin=(0, 0, 12), normal=(0, 0, 1),
                                            frame=self.frame, subject=subjects[0], deflection=0.05),
                     key="outline", label="section outline", units="mm", source="OCP section at z = 12 mm")
        self.assertAlmostEqual(sheet.value("overlap"), 500.0, places=9)
        with tempfile.TemporaryDirectory() as temporary:
            path = sheet.to_json(Path(temporary) / "facts.json")
            document, _ = measurements.load(path)
            self.assertEqual([m["id"] for m in document["measurements"]], ["overlap", "outline"])

    def test_non_uniform_frames_are_refused(self) -> None:
        frame = geometry.Frame(units="mm", up_axis="Z", pose={"scale": [1, 1, 2]})
        with self.assertRaises(RenderRefusal) as caught:
            geometry.exact_distance(self.ocp, self.block, ocp_box(self.ocp, (15, 0, 0), (1, 1, 1)), frame=frame,
                                    subjects=(geometry.Subject("a"), geometry.Subject("b")))
        self.assertEqual(caught.exception.code, "MEASUREMENT_FRAME_UNSUPPORTED")


def triangle_glb(name: str = "overlap") -> bytes:
    """A one-triangle GLB, written with the GLB codec."""
    import struct
    document = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0]}], "nodes": [{"mesh": 0, "name": name}],
                "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
                "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                               "min": [0, 0, 0], "max": [0.01, 0.01, 0]}]}
    return glb.pack(document, [struct.pack("<9f", 0, 0, 0, 0.01, 0, 0, 0, 0.01, 0)])


POSES = {"a": {"position": [0.0, 0.05, 0.0]}, "b": {"position": [0.2, 0.05, 0.0]}}


def primitive_sheet(poses: dict = POSES, *, source: str = "a design rule", asset_b: str = "b",
                    unit_scales: tuple[float, float] = (1.0, 1.0)) -> dict:
    """Two measurements over the primitive boxes a and b: a gap (witnesses) and an overlap (GLB)."""
    quality = {"basis": "analytic", "method": "box faces", "toleranceM": 0.0, "assertion": "measured"}
    validity = {"geometryDigest": DIGEST, "placements": [measurements.placement("Y", poses["a"]),
                                                         measurements.placement("Y", poses["b"])],
                "unitScales": list(unit_scales)}
    return {
        "schemaVersion": 1, "subject": "two boxes",
        "facts": [
            {"key": "gap", "label": "gap", "value": 100.0, "units": "mm", "origin": "measured", "source": source},
            {"key": "overlap", "label": "overlap", "value": 0.0, "units": "mm3", "origin": "measured", "source": "x"},
        ],
        "measurements": [
            {"id": "gap", "fact": "gap", "operation": "minimum-distance", "quality": quality,
             "subjects": [{"asset": "a"}, {"asset": asset_b}], "validity": validity,
             "drawing": {"kind": "dimension", "frame": "normalized-world", "witnesses": [[0.05, 0.05, 0], [0.15, 0.05, 0]]}},
            {"id": "overlap", "fact": "overlap", "operation": "common-volume", "quality": quality,
             "subjects": [{"asset": "a"}, {"asset": asset_b}], "validity": validity,
             "drawing": {"kind": "overlap-region", "frame": "normalized-world", "resource": "sheet.resources/overlap.glb",
                         "deflectionM": 0.0001}},
        ],
    }


def primitive_spec(poses: dict = POSES, **config) -> dict:
    return {
        "schemaVersion": 1, "title": "Measured boxes", "mods": ["measurements"],
        "assets": [{"id": key, "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "pose": pose}
                   for key, pose in poses.items()],
        "measurements": {"factsheet": "facts/sheet.json", **config},
    }


class PackagingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="robo-render-measurements-")
        self.root = Path(self.temporary.name)
        (self.root / "facts" / "sheet.resources").mkdir(parents=True)
        (self.root / "facts" / "sheet.resources" / "overlap.glb").write_bytes(triangle_glb())

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def build(self, sheet: dict, spec: dict | None = None, name: str = "out") -> Path:
        from build_viewer import build
        (self.root / "facts" / "sheet.json").write_text(json.dumps(sheet, indent=1))
        (self.root / "scene.json").write_text(json.dumps(spec or primitive_spec()))
        output = self.root / name
        build(self.root / "scene.json", output)
        return output

    def test_the_sheet_and_its_resources_travel_unchanged(self) -> None:
        output = self.build(primitive_sheet())
        emitted = json.loads((output / "assets" / "scene-spec.json").read_text())
        config = emitted["measurements"]
        source = (self.root / "facts" / "sheet.json").read_bytes()
        self.assertEqual(config["document"], "assets/measurements/scene/factsheet.json")
        self.assertEqual((output / config["document"]).read_bytes(), source)
        self.assertEqual(config["sha256"], __import__("hashlib").sha256(source).hexdigest())
        self.assertEqual(config["schemaVersion"], 1)
        self.assertNotIn("factsheet", config)
        self.assertEqual((output / "assets" / "measurements" / "scene" / "sheet.resources" / "overlap.glb").read_bytes(),
                         triangle_glb())
        world = {key: measurements.flat(measurements.pose_matrix(pose)) for key, pose in POSES.items()}
        self.assertEqual(config["resolved"]["gap"], [{"asset": "a", "binding": "asset", "world": world["a"]},
                                                     {"asset": "b", "binding": "asset", "world": world["b"]}])
        self.assertEqual(world["b"][3], 0.2)
        self.assertEqual(config["placementTolerance"], measurements.PLACEMENT_TOLERANCE)
        self.assertIn('"measurements"', (output / "index.html").read_text())
        for path in output.rglob("*"):
            if path.suffix in {".json", ".html"}:
                text = path.read_text(encoding="utf-8")
                self.assertNotIn(str(self.root), text, path.name)
                self.assertNotIn(str(Path.home()), text, path.name)

    def test_a_machine_path_in_the_sheet_is_refused(self) -> None:
        sheet = primitive_sheet(source=f"measured on {self.root / 'part.step'}")
        refusal = refused(self, "SPEC_INVALID", self.build, sheet)
        self.assertEqual(refusal.stage, "privacy-check")
        self.assertFalse((self.root / "out").exists())

    def test_unknown_and_moved_subjects_are_refused(self) -> None:
        refused(self, "MEASUREMENT_SUBJECT_UNRESOLVED", self.build, primitive_sheet(asset_b="ghost"))
        moved = {**POSES, "b": {"position": [0.3, 0.05, 0.0]}}
        refusal = refused(self, "MEASUREMENT_STALE", self.build, primitive_sheet(), primitive_spec(moved))
        self.assertIn("asset b ", refusal.reason)
        nudged = {**POSES, "b": {"position": [0.2 + 0.5e-6, 0.05, 0.0]}}       # within the placement tolerance
        self.build(primitive_sheet(), primitive_spec(nudged), name="nudged")
        turned = {**POSES, "b": {"position": [0.2, 0.05, 0.0], "euler": [0, 0, 1e-3]}}
        refused(self, "MEASUREMENT_STALE", self.build, primitive_sheet(), primitive_spec(turned), name="turned")
        refused(self, "MEASUREMENT_FRAME_UNSUPPORTED", self.build, primitive_sheet(),
                primitive_spec({**POSES, "b": {"position": [0.2, 0.05, 0], "scale": [1, 2, 1]}}))

    def test_a_units_change_is_stale(self) -> None:
        """A subject measured in one unit and read by the scene in another is stale at build: the
        drawing would be 1000 (or 25.4) times off while its pose still agrees."""
        triangles = "".join(f"facet normal 0 0 1\nouter loop\n{corners}endloop\nendfacet\n" for corners in (
            "vertex 0 0 0\nvertex 100 0 0\nvertex 0 100 0\n", "vertex 100 0 0\nvertex 100 100 0\nvertex 0 100 0\n"))
        (self.root / "b.stl").write_text(f"solid b\n{triangles}endsolid b\n")

        def spec(units: str) -> dict:
            return {**primitive_spec(), "assets": [
                {"id": "a", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "pose": POSES["a"]},
                {"id": "b", "path": "b.stl", "units": units, "upAxis": "Y", "pose": POSES["b"]}]}

        self.build(primitive_sheet(unit_scales=(1.0, 0.001)), spec("mm"), name="mm")
        for units, words in (("m", "measured in mm but the scene reads it in m, so the drawing would be 1000 times too small"),
                             ("in", "measured in mm but the scene reads it in in")):
            with self.subTest(units=units):
                refusal = refused(self, "MEASUREMENT_STALE", self.build, primitive_sheet(unit_scales=(1.0, 0.001)), spec(units),
                                  name=f"out-{units}")
                self.assertIn(f"asset b was {words}", refusal.reason)
        refusal = refused(self, "MEASUREMENT_STALE", self.build, primitive_sheet(unit_scales=(0.001, 0.001)), spec("mm"), name="out-a")
        self.assertIn("asset a was measured in mm but the scene reads it in m", refusal.reason)
        broken = primitive_sheet()
        broken["measurements"][0]["validity"]["unitScales"] = [1.0]
        refused(self, "MEASUREMENTS_INVALID", self.build, broken, name="out-count")
        del broken["measurements"][0]["validity"]["unitScales"]
        refused(self, "MEASUREMENTS_INVALID", self.build, broken, name="out-missing")

    def test_build_owned_keys_are_refused_in_the_source_spec(self) -> None:
        spec = primitive_spec(document="assets/measurements/scene/factsheet.json")
        refused(self, "SPEC_INVALID", self.build, primitive_sheet(), spec)
        broken = primitive_sheet()
        broken["measurements"][0]["fact"] = "nope"
        refused(self, "MEASUREMENTS_INVALID", self.build, broken)

    def test_the_mod_exposes_the_document_as_state(self) -> None:
        from headless import Chrome, find_chrome, open_viewer
        if not find_chrome():
            self.skipTest("Chrome or Chromium is unavailable")
        output = self.build(primitive_sheet())
        written = json.loads((self.root / "facts" / "sheet.json").read_text())
        with Chrome(find_chrome(), 480, 320, 1, 60, backend="cpu", log=self.root / "chrome.log") as chrome:
            verdict = open_viewer(chrome, output, "", timeout=90)
            self.assertTrue(verdict.get("ready"), verdict)
            document = chrome.evaluate("window.__roboRender.state.get('measurements', 'document')")
            resolved = chrome.evaluate("window.__roboRender.state.get('measurements', 'resolved')")
        self.assertEqual(document, written)
        self.assertEqual(sorted(resolved), ["gap", "overlap"])


@unittest.skipUnless(HAVE_OCP, "cadquery-ocp is needed")
class IdentityTests(unittest.TestCase):
    """A STEP pair measured and converted through OCP, bound face by face."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="robo-render-identity-")
        self.root = Path(self.temporary.name)
        self.ocp = geometry.OCPBackend()
        compound = occ("TopoDS", "TopoDS_Compound")()
        builder = occ("BRep", "BRep_Builder")()
        builder.MakeCompound(compound)
        builder.Add(compound, ocp_box(self.ocp, (0, 0, 0), (10, 20, 30)))
        builder.Add(compound, ocp_sphere(self.ocp, (20, 10, 15), 3))
        writer = occ("STEPControl", "STEPControl_Writer")()
        writer.Transfer(compound, occ("STEPControl", "STEPControl_AsIs"))
        self.step = self.root / "pair.step"
        writer.Write(str(self.step))
        self.frame = geometry.Frame(units="mm", up_axis="Z")
        self.block, self.ball = self.ocp.solids(self.ocp.load(self.step))
        # Occurrence names come from the STEP's products; read them off a first build, as an author would.
        from build_viewer import build
        (self.root / "plain.json").write_text(json.dumps({"schemaVersion": 1, "lens": "scene", "assets": [
            {"id": "pair", "path": "pair.step", "upAxis": "Z"}]}))
        records = build(self.root / "plain.json", self.root / "plain")["assets"][0]["brep"]["records"]
        self.names = [record["nodeNames"][0] for record in sorted(records, key=lambda r: r["meshIndex"])]

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def sheet(self, edit=None) -> Path:
        measured = geometry.exact_distance(
            self.ocp, self.block, self.ball, frame=self.frame,
            subjects=(geometry.Subject("pair", node=self.names[0], source=self.step),
                      geometry.Subject("pair", node=self.names[1], source=self.step)))
        if edit:
            edit(measured.measurement)
        sheet = FactSheet("pair")
        sheet.record(measured, key="gap", label="gap", units="mm", source="OCP BRepExtrema on pair.step")
        return sheet.to_json(self.root / "facts.json")

    def build(self, sheet: Path, assets: list | None = None, name: str = "out", **config) -> dict:
        from build_viewer import build
        spec = {"schemaVersion": 1, "title": "Pair", "lens": "scene", "mods": ["measurements"],
                "assets": assets or [{"id": "pair", "path": "pair.step", "upAxis": "Z"}],
                "measurements": {"factsheet": sheet.name, **config}}
        (self.root / "scene.json").write_text(json.dumps(spec))
        return build(self.root / "scene.json", self.root / name)

    def test_faces_bind_and_their_signatures_verify(self) -> None:
        emitted = self.build(self.sheet())
        block, ball = emitted["measurements"]["resolved"]["gap"]
        self.assertEqual((block["binding"], block["node"], block["face"], block["faceType"], block["signature"]),
                         ("face", self.names[0], 1, "plane", "verified"))
        self.assertEqual((ball["binding"], ball["node"], ball["faceType"], ball["signature"]), ("face", self.names[1], "sphere", "verified"))
        self.assertGreater(block["triangles"], 0)
        self.assertEqual((block["geometry"], ball["geometry"]), ("verified", "verified"))
        # Each record carries its occurrence's world matrix, as the viewer's GLB node holds it.
        import glb
        document = glb.read(self.root / "out" / emitted["assets"][0]["uri"]).document
        worlds = measurements.gltf_world_matrices(document)
        for record in (block, ball):
            self.assertEqual(record["world"], measurements.flat(worlds[record["nodeIndex"]]))

    def test_an_unresolvable_subject_is_refused_not_guessed(self) -> None:
        cases = {
            "unknown node": lambda m: m.subjects[0].update(node="no such part"),
            "no node with a face (two occurrences)": lambda m: m.subjects[0].pop("node"),
            "face out of range": lambda m: (m.subjects[0].update(face=40), m.subjects[0].pop("signature")),
        }
        for name, edit in cases.items():
            with self.subTest(name):
                refused(self, "MEASUREMENT_SUBJECT_UNRESOLVED", self.build, self.sheet(edit), name=f"out-{len(name)}")

    def test_a_face_that_is_not_the_measured_one_is_refused(self) -> None:
        sheet = self.sheet(lambda m: m.subjects[0].update(face=0))       # the box's -X face, not +X
        refusal = refused(self, "MEASUREMENT_SUBJECT_MISMATCH", self.build, sheet)
        self.assertIn("apart", refusal.reason)

    def test_faces_on_an_asset_without_face_identity(self) -> None:
        verts, tris = self.ocp.tessellate(self.block, 0.1)
        (self.root / "block.glb").write_bytes(glb.mesh_glb(verts, tris, name="block"))
        assets = [{"id": "pair", "path": "block.glb", "units": "mm", "upAxis": "Z"}]
        measured = geometry.exact_section(self.ocp, self.block, origin=(0, 0, 12), normal=(0, 0, 1), frame=self.frame,
                                          subject=geometry.Subject("pair", node="block"), deflection=0.05)
        measured.measurement.subjects[0]["face"] = 1
        sheet = FactSheet("block")
        sheet.record(measured, key="outline", label="outline", units="mm", source="OCP section")
        path = sheet.to_json(self.root / "facts.json")
        # Always refused, naming the measurement, the subject, the asset and why, with both ways on.
        refusal = refused(self, "MEASUREMENT_SUBJECT_UNRESOLVED", self.build, path, assets)
        for words in ("measurement outline, subject 0", "face 1", "asset 'pair'", "no face identity", "glb source",
                      "without `face`", "STEP"):
            self.assertIn(words, refusal.reason + " " + refusal.remedy)
        # No setting binds such a face to its occurrence instead: the schema refuses one.
        refused(self, "SPEC_INVALID", self.build, path, assets, name="out-policy", onMissingFaceIdentity="downgrade")
        # Measuring the part as a whole is written in the sheet: the subject names no face.
        whole = geometry.exact_section(self.ocp, self.block, origin=(0, 0, 12), normal=(0, 0, 1), frame=self.frame,
                                       subject=geometry.Subject("pair", node="block", faces=False), deflection=0.05)
        sheet = FactSheet("block")
        sheet.record(whole, key="outline", label="outline", units="mm", source="OCP section")
        emitted = self.build(sheet.to_json(self.root / "facts.json"), assets, name="out-whole")
        (record,) = emitted["measurements"]["resolved"]["outline"]
        self.assertEqual((record["binding"], record["node"]), ("occurrence", "block"))
        self.assertNotIn("face", record)
        # A primitive asset has no faces either.
        primitive = [{"id": "pair", "primitive": {"type": "box", "size": [0.01, 0.02, 0.03]}}]
        primitive_sheet_path = self.sheet(lambda m: [subject.pop("node") for subject in m.subjects])
        reason = refused(self, "MEASUREMENT_SUBJECT_UNRESOLVED", self.build, primitive_sheet_path, primitive,
                         name="out-primitive").reason
        self.assertIn("primitive asset, which carries no B-rep faces", reason)


def box_part(key, low, high):
    lo, hi = np.asarray(low, float), np.asarray(high, float)
    verts = np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1]) for z in (lo[2], hi[2])])
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = [t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))]
    return geometry.Placed(key, verts, np.asarray(tris, np.int64))


def sphere_part(key, centre, radius, rings=24, segments=48):
    theta = np.linspace(0, np.pi, rings + 1)
    phi = np.linspace(0, 2 * np.pi, segments, endpoint=False)
    verts = [[0, 0, radius]] + [[radius * np.sin(t) * np.cos(p), radius * np.sin(t) * np.sin(p), radius * np.cos(t)]
                                for t in theta[1:-1] for p in phi] + [[0, 0, -radius]]
    tris = [(0, 1 + j, 1 + (j + 1) % segments) for j in range(segments)]
    for i in range(rings - 2):
        for j in range(segments):
            a, b = 1 + i * segments + j, 1 + i * segments + (j + 1) % segments
            tris += [(a, a + segments, b), (b, a + segments, b + segments)]
    last, bottom = 1 + (rings - 2) * segments, len(verts) - 1
    tris += [(last + j, bottom, last + (j + 1) % segments) for j in range(segments)]
    return geometry.Placed(key, np.asarray(verts) + np.asarray(centre, float), np.asarray(tris, np.int64))


try:
    import numpy as np  # noqa: F811
    from PIL import Image
    from headless import find_chrome
    import matplotlib  # noqa: F401
    import trimesh  # noqa: F401
    from measured_explainer import geometry  # noqa: F811
    HAVE_BRIDGE = bool(find_chrome())
except ImportError:
    HAVE_BRIDGE = False


@unittest.skipUnless(HAVE_BRIDGE, "Chrome, numpy, trimesh and pillow are needed")
@unittest.skipUnless(HAVE_OCP, "cadquery-ocp is needed")
class TwoSolidPartTests(unittest.TestCase):
    """A part of two solids is numbered once, across both solids, by the converter and by the
    measurement side, so a face measured on the part's second solid binds and verifies."""

    def test_a_face_of_a_parts_second_solid_binds(self) -> None:
        sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
        from build_viewer import build
        from step_fixtures import write_two_solid_step

        with tempfile.TemporaryDirectory(prefix="robo-render-two-solid-") as temporary:
            root = Path(temporary)
            step = write_two_solid_step(root / "pair.step")
            backend = geometry.OCPBackend()
            parts = {part.node: part.shape for part in backend.parts(step)}
            self.assertEqual(sorted(parts), ["post-1", "twin-1"])
            # Every face of the part, numbered on the measurement side, is the converted asset's face.
            plain = {"schemaVersion": 1, "lens": "scene", "assets": [{"id": "pair", "path": "pair.step", "upAxis": "Z"}]}
            (root / "plain.json").write_text(json.dumps(plain))
            emitted = build(root / "plain.json", root / "plain")
            document = glb.read(root / "plain" / emitted["assets"][0]["uri"]).document
            twin_mesh = next(node["mesh"] for node in document["nodes"] if node.get("name") == "twin-1")
            converted: list = []
            for primitive in document["meshes"][twin_mesh]["primitives"]:
                for index, record in enumerate(primitive["extensions"]["TM_brep_faces"]["faces"]):
                    converted += [None] * (index + 1 - len(converted))
                    converted[index] = converted[index] or (record and record["type"])
            measured = [(backend.surface(parts["twin-1"], index) or {}).get("type") for index in range(len(converted))]
            self.assertEqual(measured, converted)
            self.assertEqual(converted[6], "cylinder")
            frame = geometry.Frame(units="mm", up_axis="Z")
            result = geometry.exact_distance(backend, parts["twin-1"], parts["post-1"], frame=frame, subjects=(
                geometry.Subject("pair", node="twin-1", source=step), geometry.Subject("pair", node="post-1", source=step)))
            self.assertEqual(result.measurement.subjects[0]["face"], 6)
            sheet = FactSheet("pair")
            sheet.record(result, key="gap", label="gap", units="mm", source="OCP BRepExtrema on pair.step")
            sheet.to_json(root / "facts.json")
            (root / "scene.json").write_text(json.dumps({**plain, "mods": ["measurements"], "measurements": {"factsheet": "facts.json"}}))
            twin, _ = build(root / "scene.json", root / "out")["measurements"]["resolved"]["gap"]
            self.assertEqual((twin["binding"], twin["node"], twin["face"], twin["faceType"], twin["signature"]),
                             ("face", "twin-1", 6, "cylinder", "verified"))
            # Open CASCADE reads STEP in millimetres: a Frame in any other unit draws the gap off scale.
            metres = geometry.exact_distance(backend, parts["twin-1"], parts["post-1"], frame=geometry.Frame(units="m", up_axis="Z"),
                                             subjects=(geometry.Subject("pair", node="twin-1", faces=False),
                                                       geometry.Subject("pair", node="post-1", faces=False)))
            sheet = FactSheet("pair")
            sheet.record(metres, key="gap", label="gap", units="mm", source="OCP BRepExtrema on pair.step")
            sheet.to_json(root / "facts.json")
            with self.assertRaises(RenderRefusal) as caught:
                build(root / "scene.json", root / "out-metres")
            self.assertEqual(caught.exception.code, "MEASUREMENT_STALE")
            self.assertIn("1000 times too large", caught.exception.reason)
            self.assertAlmostEqual(result.value_si, 0.003, places=9)


class BridgeTests(unittest.TestCase):
    def test_a_callout_lands_within_two_pixels_of_its_rendered_point(self) -> None:
        from measured_explainer import viewer as bridge
        frame = geometry.Frame(units="mm", up_axis="Z")
        point = (12.0, -8.0, 25.0)
        base = box_part("base", (-30, -20, 0), (30, 20, 10))
        marker = sphere_part("marker", point, 1.2)
        sheet = FactSheet("base")
        sheet.record(geometry.mesh_section(base, origin=(0, 0, 5), normal=(0, 0, 1), frame=frame,
                                           subject=geometry.Subject("base"), deflection=0.01),
                     key="outline", label="outline", units="mm", source="mesh cut of the base")
        with tempfile.TemporaryDirectory(prefix="robo-render-bridge-") as temporary:
            out = Path(temporary) / "still.png"
            shot = bridge.viewer_still([base, marker], out=out, frame=frame, factsheet=sheet, backend="cpu",
                                       camera={"position": (120, -160, 110), "target": (0, 0, 10), "fov": 30},
                                       size=(480, 360), colours={"marker": "#ff00ff", "base": "#b8c2cc"})
            with Image.open(out) as still:
                pixels = np.asarray(still.convert("RGB")).astype(int)
            receipt = json.loads((Path(temporary) / "still.png.receipt.json").read_text())
            annotated = bridge.annotate(shot, [bridge.Callout(point, "marker")], out=Path(temporary) / "callout.png")
            with Image.open(annotated) as drawn:
                self.assertEqual(drawn.size, pixels.shape[1::-1])
        r, g, b = pixels[..., 0], pixels[..., 1], pixels[..., 2]
        mask = (r > 110) & (b > 110) & (g < 0.6 * np.minimum(r, b))
        self.assertGreater(mask.sum(), 10, "the marker is visible")
        rows, columns = np.nonzero(mask)
        seen = np.array([columns.mean() + 0.5, rows.mean() + 0.5])
        projected = shot.project([point])[0]
        self.assertLess(float(np.linalg.norm(projected - seen)), 2.0, f"projected {projected}, rendered {seen}")
        # The same point given in the normalized world projects to the same pixel.
        np.testing.assert_allclose(shot.project(frame.world([point]), frame="world")[0], projected, atol=1e-9)
        self.assertEqual(receipt["viewer"]["measurements"][0]["sha256"], shot.factsheet_sha256)
        self.assertFalse(receipt["view"]["cameraMoved"])


# ---------------------------------------------------------------------------- the browser stage

sys.path.insert(0, str(ROOT / "tests"))
try:
    import harness  # noqa: E402
    HAVE_HARNESS = bool(find_chrome())
except ImportError:
    HAVE_HARNESS = False

LIVE_RGB = (0xE1, 0x1D, 0x48)        # mods/measurements LIVE
OUTLINE_RGB = (0xF9, 0x73, 0x16)     # mods/section-outlines COLOUR

# Where the measurement drawings and labels stand in a pane, read through the part model and the
# page: each drawing group's dressing name, depth role and visibility, its lines' world positions,
# its arrowheads' tips, its region's material, and its label's text, box and stale flag.
DRAWINGS = """(rr => {
  const out = {};
  rr.parts.named('measurement').forEach(group => {
    const id = group.name.replace(/^measurement-/, '');
    const lines = group.children.find(o => o.isLineSegments);
    const heads = group.children.find(o => o.isMesh && !o.isGroup);
    const read = (object, count) => { if (!object) return null; const a = object.geometry.getAttribute('position'); const n = Math.min(a.count, count);
      const pts = []; for (let k = 0; k < n; k += 1) pts.push([a.getX(k), a.getY(k), a.getZ(k)]); return pts; };
    let region = null;
    group.traverse(o => { if (o.isMesh && o !== heads && !region) region = { transparent: o.material.transparent, opacity: o.material.opacity,
      depthTest: o.material.depthTest, colour: o.material.color.getHexString() }; });
    const label = document.querySelector(`.rr-measure-label[data-measurement="${id}"]`);
    const box = label.getBoundingClientRect(); const pane = rr.ui.slots.pane.getBoundingClientRect();
    out[id] = { kind: rr.parts.kind(group), role: rr.parts.depthOf(group), visible: window.__h.shown(group),
      lines: lines ? read(lines, lines.geometry.drawRange.count) : null, heads: read(heads, heads ? heads.geometry.drawRange.count : 0),
      dashed: Boolean(lines && lines.material.isLineDashedMaterial), colour: lines ? lines.material.color.getHexString() : null,
      region, label: { text: label.textContent, shown: label.style.visibility === 'visible', stale: label.hasAttribute('data-stale'),
                       box: [box.left - pane.left, box.top - pane.top, box.width, box.height] } };
  });
  return out;
})(window.__h.rr(0))"""

# A mod listed beneath `measurements` that reports a name-tag box over the whole lower part of the
# pane, from the anchor of the gap's dimension down: the gap's label must keep clear of it.
BLOCKING_TAG = """export function register(on) {
  on('labels.layout', (rr, e, next) => {
    const placements = next(e) || [];
    const mid = new rr.THREE.Vector3(0.1, 0.05, 0).project(e.camera);
    const y = (-mid.y * 0.5 + 0.5) * e.viewport.height;
    window.__blocked = [0, y, e.viewport.width, e.viewport.height - y];
    return [...placements, { id: 'blocking', visible: true, box: window.__blocked }];
  });
}
"""


@unittest.skipUnless(HAVE_HARNESS, "Chrome is needed")
class DrawnMeasurementTests(unittest.TestCase):
    """The measurements mod draws every measurement at its place in the world: a dimension on its
    witness points, an overlap region as a translucent solid, each labelled with its value and basis;
    a measurement whose parts moved is grey, dashed and labelled stale, and live again once they are
    back; labels keep clear of name tags; the panel shows and hides each; nothing ties in depth."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = harness.workdir("drawn-measurements")
        (cls.root / "facts" / "sheet.resources").mkdir(parents=True, exist_ok=True)
        (cls.root / "facts" / "sheet.resources" / "overlap.glb").write_bytes(triangle_glb())
        (cls.root / "facts" / "sheet.json").write_text(json.dumps(primitive_sheet(), indent=1))
        harness.make_mod(cls.root, "blocking-tag", BLOCKING_TAG)
        moved = {"position": [0.2, 0.05, 0.08]}
        cls.spec = {**primitive_spec(), "title": "Drawn measurements",
                    "views": [{"id": "front", "position": [0.1, 0.35, 0.55], "target": [0.1, 0.05, 0], "fov": 40}],
                    "labels": {"show": True, "items": [{"target": "a", "text": "Block A"}, {"target": "b", "text": "Block B"}]},
                    "animations": [{"target": "b", "keys": [{"t": 0, "position": POSES["b"]["position"]}, {"t": 1, **moved}]}]}

    def open(self, spec: dict | None = None) -> "harness.Page":
        page = harness.viewer(spec or self.spec, self.root)
        self.assertTrue(page.ready, page.verdict)
        self.assertEqual(page.errors, [])
        return page

    def drawings(self, page) -> dict:
        page.tick()
        return page.js(DRAWINGS)

    def test_a_dimension_sits_on_its_witness_points(self) -> None:
        page = self.open()
        gap = self.drawings(page)["gap"]
        a, b = [0.05, 0.05, 0.0], [0.15, 0.05, 0.0]
        self.assertEqual((gap["kind"], gap["role"], gap["visible"]), ("dressing", "over", True))
        lines = np.asarray(gap["lines"])
        self.assertEqual(len(lines), 6, "two witness lines and the dimension line")
        np.testing.assert_allclose(lines[0:2].mean(axis=0), a, atol=1e-7)     # a witness line through each point
        np.testing.assert_allclose(lines[2:4].mean(axis=0), b, atol=1e-7)
        np.testing.assert_allclose(lines[4:6], [a, b], atol=1e-7)            # the dimension line between them
        heads = np.asarray(gap["heads"])
        np.testing.assert_allclose(heads[[0, 3]], [a, b], atol=1e-7)         # an arrowhead's tip on each point
        for witness in (lines[0:2], lines[2:4]):
            self.assertLess(abs(float(np.dot(witness[1] - witness[0], np.subtract(b, a)))), 1e-9, "witness lines cross the dimension")
        self.assertIn("gap: 100 mm", gap["label"]["text"])
        self.assertIn("exact · from a face's exact surface", gap["label"]["text"])
        self.assertNotIn("±", gap["label"]["text"], "an exact basis keeps its tolerance off the label")
        self.assertTrue(gap["label"]["shown"])
        # The label points at the dimension's middle on screen.
        x, y = page.client([0.1, 0.05, 0.0])
        left, top = page.js("(b => [b.left, b.top])(window.__h.rr(0).ui.slots.pane.getBoundingClientRect())")
        box = gap["label"]["box"]
        self.assertLess(abs((box[0] + box[2] / 2) - (x - left)), 2, (box, x - left))
        self.assertEqual(gap["colour"], "e11d48")
        region = self.drawings(page)["overlap"]["region"]
        self.assertEqual((region["transparent"], region["depthTest"]), (True, False))
        self.assertLess(region["opacity"], 0.6)
        self.assertEqual(page.state("measurements", "stale"), [])
        self.assertEqual([row for row in page.tie_sweep() if row["ties"]], [])

    def test_stale_when_parts_move_and_live_again_when_they_return(self) -> None:
        page = self.open()
        page.js("window.__roboRender.time.set(1)")
        self.assertEqual(page.state("measurements", "stale"), ["gap", "overlap"])
        gap = self.drawings(page)["gap"]
        self.assertTrue(gap["dashed"])
        self.assertEqual(gap["colour"], "6b7280")
        self.assertTrue(gap["label"]["stale"])
        self.assertIn("stale: parts moved since measured", gap["label"]["text"])
        self.assertIn("stale: parts moved since measured", page.panel_text("measurements"))
        np.testing.assert_allclose(np.asarray(gap["lines"])[4:6], [[0.05, 0.05, 0], [0.15, 0.05, 0]], atol=1e-7)
        page.js("window.__roboRender.time.set(0)")
        self.assertEqual(page.state("measurements", "stale"), [])
        gap = self.drawings(page)["gap"]
        self.assertFalse(gap["dashed"] or gap["label"]["stale"])
        self.assertEqual(gap["colour"], "e11d48")
        # Only a re-check on a change, never a timer: a move the part model is not told of is not seen.
        page.js("window.__h.rr(0).assets.b.root.position.z = 0.3")
        page.tick(3)
        self.assertEqual(page.state("measurements", "stale"), [])
        page.js("window.__h.rr(0).emit('parts.change', {reason: 'pose'})")
        self.assertEqual(page.state("measurements", "stale"), ["gap", "overlap"])
        page.js("window.__roboRender.time.set(0)")

    def test_labels_keep_clear_of_name_tags(self) -> None:
        spec = {**self.spec, "title": "Blocked labels", "mods": [str(self.root / "blocking-tag"), "measurements"]}
        page = self.open(spec)
        gap = self.drawings(page)["gap"]
        blocked = page.js("window.__blocked")
        box = gap["label"]["box"]
        self.assertTrue(gap["label"]["shown"])
        self.assertLessEqual(box[1] + box[3], blocked[1] + 0.5, "the label moved above the tag box below the dimension")
        for tag in page.tags():
            left, top, right, bottom = tag["box"]
            for label in self.drawings(page).values():
                x, y, w, h = label["label"]["box"]
                if label["label"]["shown"]:
                    self.assertFalse(x < right and left < x + w and y < bottom and top < y + h, (tag, label["label"]))

    def test_the_panel_shows_and_hides_each_measurement(self) -> None:
        page = self.open()
        self.assertIn("gap: 100 mm", page.panel_text("measurements"))
        page.js("window.__h.panel('measurements', 0).querySelector('input[data-measurement=gap]').click()")
        self.assertEqual(page.state("measurements", "shown"), {"gap": False, "overlap": True})
        drawn = self.drawings(page)
        self.assertFalse(drawn["gap"]["visible"] or drawn["gap"]["label"]["shown"])
        self.assertTrue(drawn["overlap"]["visible"])
        page.js("window.__h.panel('measurements', 0).querySelector('input[data-measurement=gap]').click()")
        self.assertTrue(self.drawings(page)["gap"]["label"]["shown"])


def holed_plate_step(path: Path) -> tuple[Any, Path]:
    """A 40 x 30 x 8 mm plate with a 12 mm-radius hole through it, written as STEP (mm, Z up)."""
    gp_Ax2, gp_Pnt, gp_Dir = (occ("gp", name) for name in ("gp_Ax2", "gp_Pnt", "gp_Dir"))
    plate = occ("BRepPrimAPI", "BRepPrimAPI_MakeBox")(gp_Pnt(0.0, 0.0, 0.0), 40.0, 30.0, 8.0).Shape()
    hole = occ("BRepPrimAPI", "BRepPrimAPI_MakeCylinder")(gp_Ax2(gp_Pnt(20.0, 15.0, -1.0), gp_Dir(0.0, 0.0, 1.0)), 12.0, 10.0).Shape()
    cut = occ("BRepAlgoAPI", "BRepAlgoAPI_Cut")(plate, hole).Shape()
    writer = occ("STEPControl", "STEPControl_Writer")()
    writer.Transfer(cut, occ("STEPControl", "STEPControl_AsIs"))
    writer.Write(str(path))
    return cut, path


@unittest.skipUnless(HAVE_HARNESS and HAVE_OCP, "Chrome and cadquery-ocp are needed")
class SectionOutlineTests(unittest.TestCase):
    """The section-outlines mod traces the live cut on the mesh: its length agrees with an exact
    B-rep section of the same cut within what the tessellation allows, it follows the plane at full
    precision, it lies over the caps without tying, and the panel says it is approximate."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = harness.workdir("section-outlines")
        cls.solid, cls.step = holed_plate_step(cls.root / "plate.step")
        cls.spec = {"schemaVersion": 1, "title": "Holed plate", "mods": ["section"],
                    "section": {"normal": [0, 1, 0], "offset": 0.004},
                    "assets": [{"id": "plate", "path": "plate.step", "upAxis": "Z"}]}

    def test_the_outline_agrees_with_an_exact_section_of_the_same_cut(self) -> None:
        page = harness.viewer(self.spec, self.root)
        self.assertTrue(page.ready, page.verdict)
        outline = page.state("section-outlines", "outline")
        # The live cut is world y = 0.004 m: the STEP's z = 4 mm (Z up).
        ocp = geometry.OCPBackend()
        exact = geometry.exact_section(ocp, self.solid, origin=(0, 0, 4), normal=(0, 0, 1), frame=geometry.Frame(units="mm", up_axis="Z"),
                                       subject=geometry.Subject("plate"), deflection=0.001)
        self.assertAlmostEqual(exact.value_si, 2 * (0.040 + 0.030) + 2 * np.pi * 0.012, places=9)
        tessellation = page.js("window.__h.rr(0).assets.plate.metadata.tessellation")
        deflection = tessellation["linearDeflectionM"]
        # The plate is meshed at the relative chord height of its own 40 x 30 x 8 mm box's diagonal.
        self.assertAlmostEqual(deflection, tessellation["relativeDeflection"] * math.sqrt(0.040 ** 2 + 0.030 ** 2 + 0.008 ** 2))
        # A chord of an arc of radius r whose sagitta is at most d is shorter than its arc by at most
        # the share d / r; the straight edges are exact.
        bound = 2 * np.pi * 0.012 * deflection / 0.012
        self.assertLessEqual(abs(outline["length"] - exact.value_si), bound, (outline, exact.value_si, bound))
        self.assertGreater(outline["segments"], 20)
        text = page.panel_text("section")
        self.assertIn(f"Cut outline: {outline['length'] * 1000:.2f} mm long", text)
        self.assertIn(f"approximate · traced on the mesh, each point within {deflection * 1000:.2f} mm of the surface", text)
        lines = page.js("(rr => { const o = rr.parts.named('section-outline')[0]; return {role: rr.parts.depthOf(o), kind: rr.parts.kind(o), "
                        "visible: window.__h.shown(o)}; })(window.__h.rr(0))")
        self.assertEqual(lines, {"role": "on", "kind": "dressing", "visible": True})
        self.assertEqual([row for row in page.tie_sweep() if row["ties"]], [])

    def test_the_outline_follows_the_plane_at_full_precision(self) -> None:
        page = harness.viewer(self.spec, self.root)
        offset = 0.00612345678901
        page.set_state("section", "offset", offset)
        self.assertEqual(page.section_changes()[-1]["offset"], offset)
        page.tick()
        outline = page.state("section-outlines", "outline")
        # Above the hole's top (z = 8 mm is the plate's top; the plane is at 6.12 mm) the cut is still a ring.
        ocp = geometry.OCPBackend()
        exact = geometry.exact_section(ocp, self.solid, origin=(0, 0, offset * 1000), normal=(0, 0, 1),
                                       frame=geometry.Frame(units="mm", up_axis="Z"), subject=geometry.Subject("plate"), deflection=0.001)
        deflection = page.js("window.__h.rr(0).assets.plate.metadata.tessellation")["linearDeflectionM"]
        self.assertLessEqual(abs(outline["length"] - exact.value_si), 2 * np.pi * 0.012 * deflection / 0.012)
        page.set_state("section", "enabled", False)
        page.tick()
        self.assertEqual(page.state("section-outlines", "outline")["length"], None)
        self.assertFalse(page.js("window.__h.shown(window.__h.rr(0).parts.named('section-outline')[0])"))
        page.set_state("section", "enabled", True)
        page.set_state("section", "offset", 0.004)
        page.tick()

    def test_changes_between_two_draws_trace_the_cut_once_before_the_draw(self) -> None:
        """However many changes come between two draws, the next draw traces the cut once, and
        before it draws anything: the frame right after a move shows the moved part's cut."""
        page = harness.viewer(self.spec, self.root)
        traces = lambda: len(page.states("section-outlines"))  # noqa: E731
        before = traces()
        # Twenty changes in one task, the plate lifted 2 mm by the last: no trace until a draw.
        page.js("(rr => { const root = rr.assets.plate.root; for (let k = 1; k <= 20; k += 1) {"
                " root.position.y = 0.0001 * k; root.updateMatrixWorld(true);"
                " rr.emit('parts.change', { reason: 'pose', objects: [root] }); } })(window.__h.rr(0))")
        self.assertEqual(traces(), before)
        # The draw's own render hooks trace it first: one trace, and the outline it draws is the cut
        # of the lifted plate (the plane at world y 4 mm meets the plate's z = 2 mm).
        drawn = page.js("(rr => { let seen = null; rr.renderNow(); seen = rr.state.get('section-outlines', 'outline');"
                        " return seen; })(window.__h.rr(0))")
        self.assertEqual(traces(), before + 1)
        ocp = geometry.OCPBackend()
        exact = geometry.exact_section(ocp, self.solid, origin=(0, 0, 2), normal=(0, 0, 1), frame=geometry.Frame(units="mm", up_axis="Z"),
                                       subject=geometry.Subject("plate"), deflection=0.001)
        self.assertLessEqual(abs(drawn["length"] - exact.value_si), 2 * np.pi * 0.012 * 1e-5 / 0.012)
        page.tick()
        self.assertEqual(traces(), before + 1, "a draw with nothing changed traces nothing")
        page.js("(rr => { const root = rr.assets.plate.root; root.position.y = 0; root.updateMatrixWorld(true);"
                " rr.emit('parts.change', { reason: 'pose', objects: [root] }); rr.renderNow(); })(window.__h.rr(0))")


@unittest.skipUnless(HAVE_HARNESS and HAVE_OCP, "Chrome and cadquery-ocp are needed")
class InspectTests(unittest.TestCase):
    """The inspect mod reads the selection out: a face's analytic surface exactly, in the model's
    axes, its area and position from its triangles; a part's size and recorded volume."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = harness.workdir("inspect")
        ocp = geometry.OCPBackend()
        compound = occ("TopoDS", "TopoDS_Compound")()
        builder = occ("BRep", "BRep_Builder")()
        builder.MakeCompound(compound)
        builder.Add(compound, ocp_box(ocp, (0, 0, 0), (10, 20, 30)))
        builder.Add(compound, ocp_sphere(ocp, (20, 10, 15), 3))
        writer = occ("STEPControl", "STEPControl_Writer")()
        writer.Transfer(compound, occ("STEPControl", "STEPControl_AsIs"))
        writer.Write(str(cls.root / "pair.step"))
        cls.spec = {"schemaVersion": 1, "title": "Inspect", "lens": "scene",
                    "assets": [{"id": "pair", "path": "pair.step", "upAxis": "Z", "pose": {"position": [0.1, 0, 0]}}]}

    def card(self, page) -> dict:
        return page.panel_model("inspect")

    def face(self, page, kind: str, index: int) -> dict:
        """Select face `index` of the mesh whose record holds a `kind` surface there, through state."""
        page.set_state("selection", "filter", "faces")
        found = page.js(f"""(rr => {{ const b = rr.assets.pair.capabilities.brep;
            const mesh = b.meshes.find(m => (b.record(m).faces[{index}] || {{}}).type === {json.dumps(kind)});
            return {{mesh: b.record(mesh).meshName, index: {index}, body: rr.parts.body(mesh)}}; }})(window.__h.rr(0))""")
        page.set_state("selection", "face", found)
        return self.card(page)

    @staticmethod
    def rows(card: dict) -> dict:
        return {row["name"]: (row["value"], row["basis"]) for row in card["rows"]}

    def test_a_sphere_face_reads_exactly_in_the_model_axes(self) -> None:
        page = harness.viewer(self.spec, self.root)
        card = self.face(page, "sphere", 0)
        rows = self.rows(card)
        self.assertEqual((card["kind"], card["type"], card["axes"]), ("face", "sphere", "Z"))
        # The pose moves the pair 0.1 m along world x, which is the model's X.
        self.assertEqual(rows["centre"], ("(120.000, 10.000, 15.000) mm", "exact"))
        self.assertEqual(rows["radius"], ("3.000 mm", "exact"))
        self.assertEqual(rows["diameter"], ("6.000 mm", "exact"))
        area = float(rows["area"][0].split()[0])
        self.assertEqual(rows["area"][1], "approximate")
        self.assertAlmostEqual(area, 4 * np.pi * 9, delta=4 * np.pi * 9 * 0.01)
        text = page.panel_text("inspect")
        self.assertIn("exact · from the face's analytic record", text)
        self.assertIn("approximate · the sum of its", text)

    def test_a_plane_face_and_its_area(self) -> None:
        page = harness.viewer(self.spec, self.root)
        card = self.face(page, "plane", 1)           # the box's +X face, in explorer order
        rows = self.rows(card)
        self.assertEqual(rows["surface normal"], ("(1.0000, 0.0000, 0.0000)", "exact"))
        self.assertEqual(rows["offset along its normal"][0], "110.000 mm")
        self.assertEqual(rows["area"][0], "600.000 mm²")
        self.assertEqual(rows["position"][0], "(110.000, 10.000, 15.000) mm")

    def test_a_part_shows_its_size_and_recorded_volume(self) -> None:
        page = harness.viewer(self.spec, self.root)
        page.set_state("selection", "filter", "components")
        target = page.js("(rr => rr.parts.body(rr.assets.pair.capabilities.brep.meshes.find(m => "
                         "rr.assets.pair.capabilities.brep.record(m).faces.length === 6)))(window.__h.rr(0))")
        page.set_state("selection", "target", target)
        rows = self.rows(self.card(page))
        self.assertEqual(rows["bounding size"], ("10.000 × 20.000 × 30.000 mm", "approximate"))
        self.assertEqual(rows["volume"], ("6000.000 mm³", "exact"))
        page.set_state("selection", "target", None)
        self.assertIsNone(self.card(page)["kind"])


@unittest.skipUnless(HAVE_HARNESS and HAVE_OCP, "Chrome and cadquery-ocp are needed")
class CaptureWaitTests(unittest.TestCase):
    """A capture never shows a half-drawn overlay: the viewer is ready only once every measurement
    drawing (an overlap region's GLB included) is loaded, and outlines and drawings are recomputed
    on the events that change them, so the first frame a capture draws already holds them."""

    def test_the_first_frame_holds_the_drawings_and_the_outline(self) -> None:
        import capture
        root = harness.workdir("capture-wait")
        _, step = holed_plate_step(root / "plate.step")
        (root / "facts" / "sheet.resources").mkdir(parents=True, exist_ok=True)
        (root / "facts" / "sheet.resources" / "overlap.glb").write_bytes(triangle_glb())
        sheet = primitive_sheet()
        (root / "facts" / "sheet.json").write_text(json.dumps(sheet, indent=1))
        spec = {**primitive_spec(), "title": "Capture wait", "mods": ["section", "measurements"]}
        spec["assets"].append({"id": "plate", "path": "plate.step", "upAxis": "Z", "pose": {"position": [0.1, 0.0, -0.1]}})
        spec["section"] = {"normal": [0, 1, 0], "offset": 0.004, "handle": False}
        spec["views"] = [{"id": "over", "position": [0.1, 0.4, 0.3], "target": [0.1, 0.0, -0.05], "fov": 40}]
        output = harness.build_scene(spec, root, harness=False)
        still = root / "still.png"
        with capture.CaptureSession(backend="cpu") as session:
            session.still(output, still, capture.Still(size=(640, 400), camera="over"))
        width, height, rows = harness.decode_png(still.read_bytes())
        near = lambda pixel, rgb: all(abs(pixel[i] - rgb[i]) <= 24 for i in range(3))  # noqa: E731
        live = sum(near(pixel, LIVE_RGB) for row in rows for pixel in row)
        outlined = sum(near(pixel, OUTLINE_RGB) for row in rows for pixel in row)
        self.assertGreater(live, 40, "the dimension, its arrowheads and its label are in the first frame")
        self.assertGreater(outlined, 40, "the section outline is in the first frame")


if __name__ == "__main__":
    unittest.main(verbosity=1)
