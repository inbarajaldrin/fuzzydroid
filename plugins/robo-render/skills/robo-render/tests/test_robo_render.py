#!/usr/bin/env python3
"""Deterministic unit and integration tests for the skill package."""

from __future__ import annotations

import importlib.util
import json
import xml.etree.ElementTree as ET
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
sys.path.insert(0, str(ROOT / "tests"))

import frames  # noqa: E402
import glb  # noqa: E402
from articulated_example import write_example  # noqa: E402
from build_viewer import build  # noqa: E402
from errors import RenderRefusal  # noqa: E402
from glb_utils import face_indices  # noqa: E402
from harness import Page, brep_box_glb, glb_with_color, open_page, viewer  # noqa: E402
from headless import find_chrome  # noqa: E402
from privacy import assert_no_source_paths  # noqa: E402
from scene_spec import load_json, validate_spec  # noqa: E402
from step_fixtures import (HOUSING_RED, HOUSING_RED_FACE, faces_off_their_surfaces,  # noqa: E402
                           write_box_step, write_multibody_step, write_sphere_step)

HAVE_OCP = importlib.util.find_spec("OCP") is not None


def _glb_primitives(path: Path) -> tuple[dict, list[dict]]:
    """Every primitive's attributes and indices as numpy arrays, read through the GLB codec."""
    import numpy as np

    parsed = glb.read(path)
    document = parsed.document

    def accessor(index: int):
        return np.asarray(glb.accessor(parsed, index))

    primitives = []
    for mesh in document.get("meshes", []):
        for primitive in mesh["primitives"]:
            arrays = {name: accessor(index) for name, index in primitive["attributes"].items()}
            if "indices" in primitive:
                arrays["indices"] = accessor(primitive["indices"]).reshape(-1, 3)
            arrays["material"] = primitive.get("material")
            primitives.append(arrays)
    return document, primitives


def _write_stl(path: Path, triangles: list) -> None:
    lines = ["solid fixture"]
    for triangle in triangles:
        lines += ["facet normal 0 0 0", "outer loop", *[f"vertex {x!r} {y!r} {z!r}" for x, y, z in triangle], "endloop", "endfacet"]
    path.write_text("\n".join(lines + ["endsolid fixture"]) + "\n", encoding="utf-8")


def _folded_strip() -> tuple[list, list]:
    """Three 1 m strips extruded along Y: A flat, B turned 20 deg from A, C turned 90 deg from B."""
    import math

    b_end = (1 + math.cos(math.radians(20)), math.sin(math.radians(20)))
    c_dir = (-math.sin(math.radians(20)), math.cos(math.radians(20)))
    profile = [(0.0, 0.0), (1.0, 0.0), b_end, (b_end[0] + c_dir[0], b_end[1] + c_dir[1])]
    triangles = []
    for (x0, z0), (x1, z1) in zip(profile, profile[1:]):
        a, b, c, d = (x0, 0.0, z0), (x1, 0.0, z1), (x1, 1.0, z1), (x0, 1.0, z0)
        triangles += [[a, c, b], [a, d, c]]
    return profile, triangles


def _usd_textured_quad(root: Path, *, specular: bool = False) -> Path:
    """A Z-up USDA quad whose UsdPreviewSurface reads a 2 x 2 PNG through UsdUVTexture."""
    from PIL import Image
    from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, Vt

    image = Image.new("RGB", (2, 2))
    # Rows are top to bottom: red green / blue white. USD st (0, 0) is the bottom-left texel.
    image.putdata([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)])
    image.save(root / "checker.png")
    rough = Image.new("L", (2, 2), 77)
    rough.save(root / "rough.png")
    stage = Usd.Stage.CreateNew(str(root / "quad.usda"))
    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
    mesh = UsdGeom.Mesh.Define(stage, "/World/Quad")
    mesh.CreatePointsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(1, 1, 0), Gf.Vec3f(0, 1, 0)])
    mesh.CreateFaceVertexCountsAttr([4])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
    st = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar("st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.faceVarying)
    st.Set(Vt.Vec2fArray([Gf.Vec2f(0, 0), Gf.Vec2f(1, 0), Gf.Vec2f(1, 1), Gf.Vec2f(0, 1)]))
    material = UsdShade.Material.Define(stage, "/World/Looks/Checker")
    surface = UsdShade.Shader.Define(stage, "/World/Looks/Checker/Surface")
    surface.CreateIdAttr("UsdPreviewSurface")
    reader = UsdShade.Shader.Define(stage, "/World/Looks/Checker/StReader")
    reader.CreateIdAttr("UsdPrimvarReader_float2")
    reader.CreateInput("varname", Sdf.ValueTypeNames.Token).Set("st")
    for name, file_name, output, kind in (
        ("diffuseColor", "checker.png", "rgb", Sdf.ValueTypeNames.Float3),
        ("roughness", "rough.png", "r", Sdf.ValueTypeNames.Float),
    ):
        texture = UsdShade.Shader.Define(stage, f"/World/Looks/Checker/{name}Texture")
        texture.CreateIdAttr("UsdUVTexture")
        texture.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(file_name)
        texture.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(reader.ConnectableAPI(), "result")
        texture.CreateOutput(output, kind)
        surface.CreateInput(name, Sdf.ValueTypeNames.Color3f if output == "rgb" else Sdf.ValueTypeNames.Float).ConnectToSource(
            texture.ConnectableAPI(), output)
    surface.CreateInput("metallic", Sdf.ValueTypeNames.Float).Set(0.0)
    if specular:
        surface.CreateInput("useSpecularWorkflow", Sdf.ValueTypeNames.Int).Set(1)
    material.CreateSurfaceOutput().ConnectToSource(surface.ConnectableAPI(), "surface")
    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(material)
    stage.GetRootLayer().Save()
    return root / "quad.usda"


def _path_spellings(path: Path) -> set[str]:
    """Every spelling a path can leak as; macOS reports /var/... and /private/var/... for one folder."""
    spellings = {str(path), str(path.resolve())}
    for spelling in list(spellings):
        if spelling.startswith("/private/"):
            spellings.add(spelling[len("/private"):])
        elif spelling.startswith(("/var/", "/tmp/", "/etc/")):
            spellings.add("/private" + spelling)
    return spellings


def _write_urdf(path: Path, mesh_filename: str | None = None) -> None:
    visual = f'<visual><geometry><mesh filename="{mesh_filename}"/></geometry></visual>' if mesh_filename else ""
    path.write_text(f'<?xml version="1.0"?>\n<robot name="probe"><link name="base">{visual}</link></robot>\n', encoding="utf-8")


def _has_usd_and_pillow() -> bool:
    return bool(importlib.util.find_spec("pxr") and importlib.util.find_spec("PIL"))


# The smallest STEP text whose geometry context states its length unit (millimetres).
STEP_MM = ("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n"
           "#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));\n"
           "#2=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNIT_ASSIGNED_CONTEXT((#1))REPRESENTATION_CONTEXT('',''));\n"
           "ENDSEC;\nEND-ISO-10303-21;\n")


class RoboRenderTests(unittest.TestCase):
    def test_shipped_examples_validate(self) -> None:
        expected = {
            "scene-primitives.json": "scene",
            "scene-animation.json": "scene",
            "compare-left.json": "scene",
            "compare-right.json": "scene",
            "compare.json": "compare",
            "articulated-joint-animation.json": "articulated",
            "scene-neutral.json": "scene",
            "scene-id-pass.json": "scene",
        }
        for name, lens in expected.items():
            with self.subTest(name=name):
                self.assertEqual(validate_spec(load_json(ROOT / "examples" / name))["lens"], lens)

    def test_scene_and_compare_build(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-test-") as temporary:
            root = Path(temporary)
            scene_out = root / "scene"
            scene = build(ROOT / "examples" / "scene-primitives.json", scene_out)
            self.assertEqual(scene["lens"], "scene")
            self.assertTrue((scene_out / "index.html").is_file())
            self.assertTrue((scene_out / "assets" / "robo-render-vendor.iife.js").is_file())
            validate_spec(load_json(scene_out / "assets" / "scene-spec.json"), emitted=True)
            compare_out = root / "compare"
            compare = build(ROOT / "examples" / "compare.json", compare_out)
            self.assertEqual(compare["lens"], "compare")
            self.assertEqual(len(compare["panels"]), 2)
            validate_spec(load_json(compare_out / "assets" / "scene-spec.json"), emitted=True)
            self.assertTrue(compare["panels"][0]["scene"]["animations"])
            self.assertTrue(compare["panels"][1]["scene"]["animations"])

    def test_animation_schema_build_and_holds(self) -> None:
        source = load_json(ROOT / "examples" / "scene-animation.json")
        validated = validate_spec(source)
        self.assertEqual(validated["schemaVersion"], 1)
        track = validated["animations"][0]
        self.assertEqual(track["delay"], 0.25)
        self.assertEqual(track["easing"], "easeInOut")
        self.assertNotIn("quaternion", track["keys"][0])
        self.assertNotIn("quaternion", track["keys"][2])
        overlay = validated["frameOverlays"][0]
        self.assertEqual(overlay["authority"]["kind"], "declared_graph")
        self.assertEqual(overlay["samplingClock"], "recorded_time")
        with tempfile.TemporaryDirectory(prefix="robo-render-animation-") as temporary:
            output = Path(temporary) / "output"
            emitted = build(ROOT / "examples" / "scene-animation.json", output)
            self.assertEqual(emitted["animations"], validated["animations"])
            validate_spec(load_json(output / "assets" / "scene-spec.json"), emitted=True)
            # The transport and frame panels ship as built-in mods inside the output.
            runtime = "\n".join(path.read_text(encoding="utf-8") for path in sorted((output / "assets").rglob("*.js")))
            self.assertIn("Animation", runtime)
            self.assertIn("speed-control", runtime)
            self.assertIn("Frame sources", runtime)

    def test_frame_overlay_requires_typed_authority_and_time_binding(self) -> None:
        base = {
            "schemaVersion": 1,
            "assets": [{"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}],
        }
        good = {
            "id": "frames", "authority": {"kind": "live_tf", "reference": "cellTf"},
            "samplingClock": "simulation_time",
            "frames": [{"id": "tool", "samples": [{"t": 0, "position": [0, 0, 0]}]}],
        }
        sample = validate_spec({**base, "frameOverlays": [good]})["frameOverlays"][0]["frames"][0]["samples"][0]
        self.assertEqual(sample["t"], 0)
        invalid = [
            {**good, "authority": {"kind": "guessed", "reference": "cellTf"}},
            {**good, "samplingClock": "static", "frames": [{"id": "tool", "samples": [{"t": 1}]}]},
            {**good, "frames": [{"id": "tool", "samples": [{"t": 1}, {"t": 1}]}]},
        ]
        for overlay in invalid:
            with self.subTest(overlay=overlay), self.assertRaises(RenderRefusal) as caught:
                validate_spec({**base, "frameOverlays": [overlay]})
            self.assertEqual(caught.exception.code, "SPEC_INVALID")

    def test_animation_validation_and_lens_refusals(self) -> None:
        base_asset = {"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}
        invalid_tracks = [
            [{"target": "part", "keys": [{"t": 1, "position": [0, 0, 0]}, {"t": 1, "position": [1, 0, 0]}]}],
            [{"target": "part/node", "keys": [{"t": 0, "position": [0, 0, 0]}]}],
            [{"target": "part", "keys": [{"t": 0}]}],
        ]
        for animations in invalid_tracks:
            with self.subTest(animations=animations), self.assertRaises(RenderRefusal) as caught:
                validate_spec({"schemaVersion": 1, "assets": [base_asset], "animations": animations})
            self.assertEqual(caught.exception.code, "SPEC_INVALID")
        for lens, asset in (
            ("articulated", {"id": "part", "path": "part.urdf"}),
            ("faces", {"id": "part", "path": "part.step", "upAxis": "Z"}),
        ):
            with self.subTest(lens=lens), self.assertRaises(RenderRefusal) as caught:
                validate_spec({"schemaVersion": 1, "lens": lens, "assets": [asset], "animations": []})
            self.assertEqual(caught.exception.code, "LENS_FEATURE_UNSUPPORTED")

    def test_joint_animation_schema_and_lens_refusals(self) -> None:
        base = {"schemaVersion": 1, "lens": "articulated", "assets": [{"id": "tool", "path": "tool.urdf"}]}
        tracks = [
            {"joint": "spin", "mode": "rate", "rate": 12.0, "duration": 2.0},
            {"joint": "slide", "mode": "position", "keys": [{"t": 0, "value": 0}, {"t": 1, "value": 0.02}]},
        ]
        validated = validate_spec({**base, "jointAnimations": tracks})
        self.assertEqual(validated["jointAnimations"][0]["delay"], 0)
        self.assertEqual(validated["jointAnimations"][1]["easing"], "linear")
        invalid = [
            {**base, "jointAnimations": []},
            {**base, "jointAnimations": [{"joint": "spin", "mode": "rate", "rate": 0, "duration": 1}]},
            {**base, "jointAnimations": [{"joint": "spin", "mode": "rate", "rate": 1, "duration": 1, "keys": []}]},
            {**base, "jointAnimations": [{"joint": "slide", "mode": "spline", "keys": []}]},
            {**base, "jointAnimations": [{"joint": "slide", "mode": "position", "keys": [{"t": 0.1, "value": 0}, {"t": 1, "value": 1}]}]},
            {**base, "jointAnimations": [tracks[0], tracks[0]]},
        ]
        for spec in invalid:
            with self.subTest(spec=spec), self.assertRaises(RenderRefusal) as caught:
                validate_spec(spec)
            self.assertEqual(caught.exception.code, "SPEC_INVALID")
        with self.assertRaises(RenderRefusal) as caught:
            validate_spec({"schemaVersion": 1, "assets": [{"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}],
                           "jointAnimations": tracks})
        self.assertEqual(caught.exception.code, "JOINT_ANIMATION_UNSUPPORTED")
        # schemaVersion is the integer 1; any other value, or none, is refused.
        scene = {"assets": [{"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}],
                 "animations": [{"target": "part", "keys": [{"t": 0, "position": [0, 0, 0]}]}]}
        self.assertEqual(len(validate_spec({"schemaVersion": 1, **scene})["animations"]), 1)
        for version in (None, "1", 1.0, 2, True):
            with self.subTest(version=version), self.assertRaises(RenderRefusal) as caught:
                validate_spec(scene if version is None else {"schemaVersion": version, **scene})
            self.assertEqual(caught.exception.code, "SPEC_INVALID")

    def test_joint_animation_build_checks_urdf_joints(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-joint-animation-") as temporary:
            root = Path(temporary)
            emitted = build(write_example(root / "example"), root / "out")
            self.assertEqual(emitted["schemaVersion"], 1)
            self.assertEqual([track["joint"] for track in emitted["jointAnimations"]], ["output_spin", "carriage_slide"])
            validate_spec(load_json(root / "out" / "assets" / "scene-spec.json"), emitted=True)
            source = root / "example" / "articulated-joint-animation.json"
            original = json.loads(source.read_text(encoding="utf-8"))
            cases = {
                "JOINT_TARGET_NOT_FOUND": [{"joint": "missing", "mode": "rate", "rate": 1, "duration": 1}],
                "JOINT_ANIMATION_UNSUPPORTED": [{"joint": "carriage_slide", "mode": "rate", "rate": 1, "duration": 1}],
                "JOINT_LIMIT_EXCEEDED": [{"joint": "carriage_slide", "mode": "position", "keys": [{"t": 0, "value": 0}, {"t": 1, "value": 0.2}]}],
            }
            for code, tracks in cases.items():
                with self.subTest(code=code), self.assertRaises(RenderRefusal) as caught:
                    source.write_text(json.dumps({**original, "jointAnimations": tracks}), encoding="utf-8")
                    build(source, root / f"out-{code}")
                self.assertEqual(caught.exception.code, code)

    def test_camera_preset_forms_are_validated(self) -> None:
        base = {"schemaVersion": 1, "assets": [{"id": "box", "primitive": {"type": "box", "size": [1, 1, 1]}}]}
        for views in (
            [{"id": "both", "position": [1, 1, 1], "orbit": {"azimuth": 0, "elevation": 0}}],
            [{"id": "neither", "fov": 30}],
            [{"id": "steep", "orbit": {"azimuth": 0, "elevation": 120}}],
            [{"id": "flat", "orbit": {"azimuth": 0, "elevation": 0, "fit": 0}}],
            [{"id": "wide", "position": [1, 1, 1], "aspect": -1}],
        ):
            with self.subTest(views=views), self.assertRaises(RenderRefusal) as caught:
                validate_spec({**base, "views": views})
            self.assertEqual(caught.exception.code, "SPEC_INVALID")
        filled = validate_spec({**base, "views": [{"id": "o", "orbit": {"azimuth": 10, "elevation": 5}}]})["views"][0]
        self.assertEqual((filled["fov"], filled["orbit"]["fit"]), (42, 0.8))
        self.assertNotIn("target", filled)

    @unittest.skipUnless(shutil.which("node"), "Node is unavailable")
    def test_animation_math_runtime(self) -> None:
        result = subprocess.run(
            [shutil.which("node"), str(ROOT / "tests" / "test_animation_math.js")],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertIn('"animationMath":"PASS"', result.stdout)

    def test_all_styles_build_at_small_part_scale(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-styles-") as temporary:
            root = Path(temporary)
            for style in ("warm", "blueprint", "dark", "cad"):
                with self.subTest(style=style):
                    source = root / f"{style}.json"
                    source.write_text(json.dumps({
                        "schemaVersion": 1,
                        "title": f"{style} small-part check",
                        "style": style,
                        "assets": [{"id": "part", "primitive": {"type": "box", "size": [0.09, 0.025, 0.04]}}],
                    }), encoding="utf-8")
                    output = root / f"out-{style}"
                    emitted = build(source, output)
                    self.assertEqual(emitted["style"], style)
                    validate_spec(load_json(output / "assets" / "scene-spec.json"), emitted=True)

    def test_hostile_label_cannot_close_json_script(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-xss-") as temporary:
            root = Path(temporary)
            source = root / "hostile.json"
            payload = "</script><img src=x onerror=alert(1)>"
            source.write_text(json.dumps({
                "schemaVersion": 1,
                "assets": [{"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}],
                "labels": [{"target": "part", "text": payload}],
            }), encoding="utf-8")
            output = root / "output"
            build(source, output)
            page = (output / "index.html").read_text(encoding="utf-8")
            self.assertNotIn(payload, page)
            self.assertIn("\\u003c/script\\u003e\\u003cimg", page)

    def test_comment_script_sequence_cannot_swallow_the_page(self) -> None:
        """'<!--<script' would keep the parser in the data block past its closing tag."""
        with tempfile.TemporaryDirectory(prefix="robo-render-xss-") as temporary:
            root = Path(temporary)
            title = "gap <!--<script> & check"
            source = root / "hostile.json"
            source.write_text(json.dumps({
                "schemaVersion": 1,
                "title": title,
                "assets": [{"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}],
                "labels": [{"target": "part", "text": "<!--<script>"}],
            }), encoding="utf-8")
            build(source, root / "output")
            page = (root / "output" / "index.html").read_text(encoding="utf-8")
            start = page.index('<script id="robo-render-spec" type="application/json">')
            body = page[start:].split(">", 1)[1].split("</script>", 1)[0]
            self.assertNotIn("<", body)
            self.assertEqual(json.loads(body)["title"], title)

    def test_a_format_that_states_no_frame_needs_the_spec_to_declare_it(self) -> None:
        """STL and OBJ state neither units nor up axis: validation names the asset, each missing field
        and where it goes, and, knowing the spec's file, the geometry's extents in file units."""
        for fmt in ("stl", "obj"):
            for declared, missing in (({}, ["assets[0].units", "assets[0].upAxis"]), ({"units": "mm"}, ["assets[0].upAxis"]),
                                      ({"upAxis": "Z"}, ["assets[0].units"])):
                with self.subTest(fmt=fmt, declared=declared), self.assertRaises(RenderRefusal) as caught:
                    validate_spec({"schemaVersion": 1, "assets": [{"id": "bracket", "path": f"bracket.{fmt}", **declared}]})
                self.assertEqual(caught.exception.code, "FRAME_UNDECLARED")
                self.assertEqual(caught.exception.stage, "validation")
                self.assertIn("'bracket'", caught.exception.reason)
                self.assertIn(fmt.upper(), caught.exception.reason)
                for field in missing:
                    self.assertIn(field, caught.exception.remedy)
                for field in {"assets[0].units", "assets[0].upAxis"} - set(missing):
                    self.assertNotIn(field, caught.exception.remedy)
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-frame-evidence-") as temporary:
            root = Path(temporary)
            trimesh.creation.box(extents=[120, 40, 10]).export(root / "bracket.stl")
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [
                {"id": "base", "primitive": {"type": "box", "size": [1, 1, 1]}},
                {"id": "bracket", "path": "bracket.stl"}]}), encoding="utf-8")
            with self.assertRaises(RenderRefusal) as caught:
                build(source, root / "output")
            self.assertEqual(caught.exception.code, "FRAME_UNDECLARED")
            self.assertIn("assets[1] of scene.json", caught.exception.reason)
            self.assertIn("spans 120 x 40 x 10 file units", caught.exception.reason)
            self.assertIn("assets[1].units", caught.exception.remedy)
            self.assertIn("in the spec of scene.json", caught.exception.remedy)
        for path in ("part.glb", "part.gltf", "arm.urdf"):
            with self.subTest(path=path):
                validate_spec({"schemaVersion": 1, "assets": [{"id": "part", "path": path}]})

    def test_mesh_conversion_and_normalization(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-obj-") as temporary:
            root = Path(temporary)
            obj = root / "triangle.obj"
            obj.write_text("v 0 0 0\nv 1000 0 0\nv 0 0 1000\nf 1 2 3\n", encoding="utf-8")
            source = root / "scene.json"
            source.write_text(json.dumps({
                "schemaVersion": 1,
                "assets": [{"id": "triangle", "path": str(obj), "units": "mm", "upAxis": "Z"}],
            }), encoding="utf-8")
            output = root / "output"
            emitted = build(source, output)
            norm = emitted["assets"][0]["normalization"]
            self.assertEqual(norm["sourceUnits"], "mm")
            self.assertEqual(norm["sourceUpAxis"], "Z")
            self.assertEqual(norm["appliedAt"], "conversion")
            glbs = [path for path in (output / "assets").iterdir() if path.suffix == ".glb"]
            self.assertEqual(len(glbs), 1)
            # The geometry itself, not just the record: 1000 mm along source Z is 1 m along Y.
            import numpy as np
            import trimesh

            bounds = trimesh.load(glbs[0], force="scene").bounds
            np.testing.assert_allclose(bounds, [[0, 0, 0], [1, 1, 0]], atol=1e-9)
            assert_no_source_paths(emitted)
            texts = [(output / "index.html").read_text(encoding="utf-8"),
                     (output / "assets" / "scene-spec.json").read_text(encoding="utf-8")]
            for spelling in _path_spellings(root):
                for text in texts:
                    self.assertNotIn(spelling, text)
                self.assertNotIn(spelling.encode(), glbs[0].read_bytes())

    def test_camera_path_is_refused(self) -> None:
        with self.assertRaises(RenderRefusal) as caught:
            validate_spec({
                "schemaVersion": 1,
                "assets": [{"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}],
                "views": [{"id": "orbit", "position": [1, 1, 1], "path": [[1, 1, 1]]}],
            })
        self.assertEqual(caught.exception.code, "SPEC_INVALID")
        self.assertIn("path is not a known field", caught.exception.reason)

    def test_unsupported_format_is_typed(self) -> None:
        with self.assertRaises(RenderRefusal) as caught:
            validate_spec({"schemaVersion": 1, "assets": [{"id": "part", "path": "part.fbx"}]})
        self.assertEqual(caught.exception.code, "FORMAT_UNSUPPORTED")

    def test_page_facade_is_narrow_and_built_on_the_mod_api(self) -> None:
        runtime = (ROOT / "assets" / "robo-render-viewer.js").read_text(encoding="utf-8")
        self.assertIn("window.__roboRender = Object.freeze(", runtime)
        self.assertIn("core.boot({ beforeReady: facade })", runtime)
        # Built on the rr the core hands over: no private viewer or pane fields, no raw scene or controls.
        for private in ("viewer.panes", "pane.base", "rrFor", "orbitControls", "interactionSurface", "resolveTarget"):
            self.assertNotIn(private, runtime)
        self.assertNotIn("collisionVerdict", runtime)
        self.assertNotIn("physicsVerdict", runtime)

    @unittest.skipUnless(find_chrome(), "Chrome or Chromium is unavailable")
    def test_urdf_embedded_material_and_explicit_override_reach_browser(self) -> None:
        """Exercise source GLB -> emitted GLB/URDF -> URDFLoader material application."""
        with tempfile.TemporaryDirectory(prefix="robo-render-appearance-") as temporary:
            root = Path(temporary)
            mesh = root / "red.glb"
            glb_with_color(mesh, (204, 26, 51, 255))
            cases = {
                "embedded": ("", "embedded"),
                "override": (
                    '<material name="review-green"><color rgba="0.1 0.8 0.2 1"/></material>',
                    "override",
                ),
            }
            for name, (material, authority) in cases.items():
                with self.subTest(name=name):
                    urdf = root / f"{name}.urdf"
                    urdf.write_text(
                        '<robot name="appearance"><link name="body"><visual>'
                        f"{material}<geometry><mesh filename=\"{mesh.name}\"/></geometry>"
                        "</visual></link></robot>",
                        encoding="utf-8",
                    )
                    source = root / f"{name}.json"
                    source.write_text(json.dumps({
                        "schemaVersion": 1,
                        "lens": "articulated",
                        "assets": [{"id": "robot", "path": str(urdf), "format": "urdf",
                                    "units": "m", "upAxis": "Z"}],
                    }), encoding="utf-8")
                    output = root / f"out-{name}"
                    emitted = build(source, output)
                    emitted_mesh = next((output / "assets").glob("scene-robot-mesh-*.glb"))
                    document = glb.read(emitted_mesh).document
                    factors = [entry.get("pbrMetallicRoughness", {}).get("baseColorFactor")
                               for entry in document.get("materials", [])]
                    self.assertTrue(factors, "emitted GLB lost its material manifest")
                    self.assertAlmostEqual(factors[0][0], 204 / 255, places=3)
                    self.assertIn(emitted_mesh.name, emitted["assets"][0]["urdf"])

                    page = viewer(json.loads(source.read_text(encoding="utf-8")), root, size=(640, 480))
                    self.assertTrue(page.ready)
                    colors = page.js(
                        "(()=>{const a=window.__h.rr(0).assets.robot.root;"
                        "const c=[];a.traverse(o=>{if(o.isMesh){for(const m of "
                        "(Array.isArray(o.material)?o.material:[o.material]))if(m?.color)"
                        "c.push('#'+m.color.getHexString())}});return [...new Set(c)].sort()})()"
                    )
                    expected = page.js(
                        "(()=>{const T=window.__h.rr(0).THREE;"
                        + ("return '#'+new T.Color().setRGB(204/255,26/255,51/255).getHexString()"
                           if authority == "embedded" else
                           "return '#'+new T.Color().setRGB(0.1,0.8,0.2).getHexString()")
                        + "})()"
                    )
                    self.assertIn(expected, colors)

            # urdf-loader groups each link's visuals before collisions even when XML interleaves
            # them. Prove the per-path authority queue follows loader order, not document order.
            ordered_urdf = root / "loader-order.urdf"
            ordered_urdf.write_text(
                '<robot name="appearance"><link name="body">'
                f'<collision><geometry><mesh filename="{mesh.name}"/></geometry></collision>'
                '<visual><material name="review-green"><color rgba="0.1 0.8 0.2 1"/>'
                f'</material><geometry><mesh filename="{mesh.name}"/></geometry></visual>'
                '</link></robot>',
                encoding="utf-8",
            )
            ordered_source = root / "loader-order.json"
            ordered_source.write_text(json.dumps({
                "schemaVersion": 1, "lens": "articulated",
                "assets": [{"id": "robot", "path": str(ordered_urdf), "format": "urdf",
                            "units": "m", "upAxis": "Z"}],
            }), encoding="utf-8")
            page = viewer(json.loads(ordered_source.read_text(encoding="utf-8")), root, size=(640, 480))
            self.assertTrue(page.ready)
            colors = page.js(
                "(()=>{const a=window.__h.rr(0).assets.robot.root;"
                "const r={visual:[],collision:[]};a.traverse(o=>{if(!o.isMesh)return;let p=o.parent;"
                "while(p&&!p.isURDFVisual&&!p.isURDFCollider)p=p.parent;const k=p?.isURDFVisual?"
                "'visual':'collision';for(const m of(Array.isArray(o.material)?o.material:"
                "[o.material]))if(m?.color)r[k].push('#'+m.color.getHexString())});"
                "return {visual:[...new Set(r.visual)],collision:[...new Set(r.collision)]}})()"
            )
            expected_green = page.js(
                "(()=>{const T=window.__h.rr(0).THREE;"
                "return '#'+new T.Color().setRGB(0.1,0.8,0.2).getHexString()})()"
            )
            self.assertIn(expected_green, colors["visual"])
            self.assertNotIn(expected_green, colors["collision"])

    def test_force_refuses_folder_that_is_not_an_earlier_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-force-") as temporary:
            work = Path(temporary) / "project"
            work.mkdir()
            spec = work / "scene.json"
            shutil.copy2(ROOT / "examples" / "scene-primitives.json", spec)
            (work / "notes.txt").write_text("keep me", encoding="utf-8")
            with self.assertRaises(RenderRefusal):
                build(spec, work, force=True)
            other = Path(temporary) / "other"
            other.mkdir()
            (other / "notes.txt").write_text("keep me", encoding="utf-8")
            with self.assertRaises(RenderRefusal):
                build(spec, other, force=True)
            self.assertTrue(spec.is_file())
            self.assertEqual((work / "notes.txt").read_text(encoding="utf-8"), "keep me")
            self.assertEqual((other / "notes.txt").read_text(encoding="utf-8"), "keep me")

    def test_force_replaces_an_earlier_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-force-") as temporary:
            output = Path(temporary) / "viewer"
            build(ROOT / "examples" / "scene-primitives.json", output)
            build(ROOT / "examples" / "scene-animation.json", output, force=True)
            self.assertTrue((output / "index.html").is_file())

    def test_every_pin_is_the_one_the_code_enforces(self) -> None:
        """Every place that names an adapter's pinned release, in the plugin, NOTICES.md and the CI
        workflow, names the release `pins.PINS` enforces; formats.md, PROVENANCE.md and the CI
        workflow name each one. Every place that names the bundled three.js or urdf-loader release
        names the one scripts/vendor/package.json pins."""
        import pins

        repository = ROOT.parents[3]
        extra = [path for path in (repository / ".github" / "workflows" / "check.yml", repository / "NOTICES.md")
                 if path.is_file()]
        texts = {path: path.read_text(encoding="utf-8") for path in (
            *(path for path in ROOT.parents[1].rglob("*")
              if path.is_file() and path.suffix in {".md", ".py", ".json", ".sh", ".yaml", ".yml", ".txt"}),
            *extra)}
        required = [ROOT / "references" / "formats.md", ROOT / "PROVENANCE.md", *extra[:1]]
        for package, version in pins.PINS.items():
            with self.subTest(package=package):
                pattern = rf"{re.escape(package)}==([0-9][\w.]*)|\*\*{re.escape(package)} ([0-9][\w.]*)\*\*"
                named = {path.relative_to(repository if repository in path.parents else ROOT): {
                    first or second for first, second in re.findall(pattern, text)} for path, text in texts.items()}
                self.assertEqual({str(path): found for path, found in named.items() if found - {version}}, {})
                for path in required:
                    self.assertTrue(re.search(pattern, texts[path]), f"{path.name} does not name {package}=={version}")
        pinned = json.loads((ROOT / "scripts" / "vendor" / "package.json").read_text(encoding="utf-8"))["dependencies"]
        notices = [ROOT / "PROVENANCE.md", ROOT / "assets" / "licenses" / "NOTICE.md", *extra[1:]]
        for package, pattern in (("three", r"three\.js\s+(\d+\.\d+\.\d+)"), ("urdf-loader", r"urdf-loaders?\s+(\d+\.\d+\.\d+)")):
            for path in notices:
                with self.subTest(package=package, document=path.name):
                    self.assertEqual(set(re.findall(pattern, path.read_text(encoding="utf-8"))), {pinned[package]})

    def test_every_format_adapter_converts_only_on_its_pinned_release(self) -> None:
        """Another release of an adapter's package can read a file differently, so DAE and USD,
        like STEP, convert only on the pinned release and name the install command."""
        import trimesh
        from unittest import mock

        import conversion
        import pins

        with tempfile.TemporaryDirectory(prefix="robo-render-pins-") as temporary:
            root = Path(temporary)
            cases = []
            if importlib.util.find_spec("collada"):
                text = trimesh.creation.box(extents=[1, 1, 1]).export(file_type="dae")
                (root / "part.dae").write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
                cases.append(("pycollada", {"id": "part", "path": "part.dae", "units": "m", "upAxis": "Y"}))
            if _has_usd_and_pillow():
                _usd_textured_quad(root)
                cases.append(("usd-core", {"id": "quad", "path": "quad.usda"}))
            if not cases:
                self.skipTest("neither pycollada nor usd-core is installed")
            for package, source in cases:
                with self.subTest(package=package):
                    asset = validate_spec({"schemaVersion": 1, "assets": [source]})["assets"][0]
                    with mock.patch("importlib.metadata.version", return_value="0.0.0"), \
                            self.assertRaises(RenderRefusal) as refused:
                        conversion.convert_asset(asset, root, root)
                    self.assertEqual(refused.exception.code, "DEPENDENCY_VERSION")
                    self.assertIn(f"{package}=={pins.PINS[package]}", refused.exception.reason)
                    self.assertIn("found 0.0.0", refused.exception.reason)
                    self.assertIn(f"pip install '{package}=={pins.PINS[package]}'", refused.exception.remedy)

    def test_a_viewer_carries_the_licence_of_each_work_it_ships(self) -> None:
        """A viewer's licences folder holds the notice and the licence of each third-party work in
        the viewer (three.js, urdf-loader, Inter), and the notice names each of those files."""
        with tempfile.TemporaryDirectory(prefix="robo-render-licences-") as temporary:
            output = Path(temporary) / "viewer"
            build(ROOT / "examples" / "scene-primitives.json", output)
            licences = output / "assets" / "licenses"
            shipped = sorted(path.name for path in licences.iterdir())
            notice = (licences / "NOTICE.md").read_text(encoding="utf-8")
        self.assertEqual(shipped, ["Inter-OFL.txt", "NOTICE.md", "three-MIT.txt", "urdf-loaders-Apache-2.0.txt"])
        for name in shipped:
            if name != "NOTICE.md":
                self.assertIn(name, notice)

    def test_vendored_bundles_match_their_recorded_hashes_and_pins(self) -> None:
        """The committed browser bundle matches the SHA-256 its rebuild script recorded, and the
        versions in its banner and in PROVENANCE.md are the ones scripts/vendor/ pins; the font
        script carries exactly the woff2 bytes its header's SHA-256 names."""
        import base64
        import hashlib

        assets = ROOT / "assets"
        bundle = assets / "robo-render-vendor.iife.js"
        recorded, name = (assets / "robo-render-vendor.iife.js.sha256").read_text(encoding="utf-8").split()
        self.assertEqual(name, bundle.name)
        self.assertEqual(hashlib.sha256(bundle.read_bytes()).hexdigest(), recorded,
                         "the bundle changed without scripts/rebuild_vendor_bundle.sh")
        pins = json.loads((ROOT / "scripts" / "vendor" / "package.json").read_text(encoding="utf-8"))["dependencies"]
        lock = json.loads((ROOT / "scripts" / "vendor" / "package-lock.json").read_text(encoding="utf-8"))["packages"]
        banner = bundle.read_text(encoding="utf-8").split("\n", 1)[0]
        provenance = (ROOT / "PROVENANCE.md").read_text(encoding="utf-8")
        for package, version in pins.items():
            with self.subTest(package=package):
                self.assertEqual(lock[f"node_modules/{package}"]["version"], version)
                self.assertTrue(lock[f"node_modules/{package}"]["integrity"].startswith("sha512-"))
                self.assertIn(version, provenance)
                if package != "esbuild":
                    self.assertIn(f"{'three.js' if package == 'three' else package} {version}", banner)
        font = (assets / "robo-render-font.js").read_text(encoding="utf-8")
        named = re.search(r"woff2 SHA-256 ([0-9a-f]{64})", font).group(1)
        carried = base64.b64decode(re.search(r"atob\('([A-Za-z0-9+/=]+)'\)", font).group(1))
        self.assertEqual(hashlib.sha256(carried).hexdigest(), named)

    def test_glb_pack_is_linear_in_the_buffer_size(self) -> None:
        """5,000 blocks, 100 MB in all, pack in well under the deadline (a buffer built by repeated
        concatenation takes minutes), each block 4-byte aligned behind its own buffer view; a block
        that is a typed array is measured in bytes."""
        import time
        from array import array

        blocks = [bytes([index % 251]) * 20_001 for index in range(5000)]
        started = time.perf_counter()
        parsed = glb.parse(glb.pack({"asset": {"version": "2.0"}}, blocks), stage="test")
        self.assertLess(time.perf_counter() - started, 10.0, "packing 100 MB must take seconds at most")
        views = parsed.document["bufferViews"]
        self.assertEqual(len(views), 5000)
        for index in (0, 1, 2500, 4999):
            view = views[index]
            self.assertEqual(view["byteOffset"] % 4, 0)
            self.assertEqual(parsed.binary[view["byteOffset"]:view["byteOffset"] + view["byteLength"]], blocks[index])
        floats = array("f", [1.0, 2.0, 3.0])
        parsed = glb.parse(glb.pack({"asset": {"version": "2.0"}}, [floats, b"x"]), stage="test")
        self.assertEqual([view["byteLength"] for view in parsed.document["bufferViews"]], [12, 1])
        self.assertEqual(parsed.document["bufferViews"][1]["byteOffset"], 12)

    def test_glb_passthrough_drops_source_paths(self) -> None:
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-glb-") as temporary:
            root = Path(temporary)
            secret = "/Users/alice/secret/project/part.step"
            scene = trimesh.Scene()
            scene.add_geometry(trimesh.creation.box(extents=[0.1, 0.1, 0.1]), node_name=secret)
            scene.metadata["sourcePath"] = secret
            part_glb = root / "part.glb"
            part_glb.write_bytes(scene.export(file_type="glb"))
            self.assertIn(b"/Users/alice", part_glb.read_bytes())
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "part", "path": str(part_glb)}]}), encoding="utf-8")
            build(source, root / "output")
            for path in (root / "output" / "assets").glob("*.glb"):
                self.assertNotIn(b"/Users/alice", path.read_bytes())

    @unittest.skipUnless(HAVE_OCP, "cadquery-ocp is not installed")
    def test_step_z_up_is_rotated_and_recorded_honestly(self) -> None:
        """STEP converts to metres in the file's axes; the adapter must rotate Z-up to Y-up."""
        import conversion
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-step-") as temporary:
            root = Path(temporary)
            step = write_box_step(root / "part.step", (10.0, 20.0, 100.0))
            assets = root / "assets"
            assets.mkdir()
            asset = validate_spec({"schemaVersion": 1, "assets": [{"id": "part", "path": str(step), "upAxis": "Z"}]})["assets"][0]
            emitted, _ = conversion.convert_asset(asset, root, assets)
            norm = emitted["normalization"]
            self.assertEqual(norm["appliedAt"], "glb-root")
            self.assertEqual(norm["sourceUpAxis"], "Z")
            loaded = trimesh.load(root / emitted["uri"], force="scene")
            extents = loaded.bounds[1] - loaded.bounds[0]
            self.assertAlmostEqual(float(extents[1]), 0.1, places=6)
            self.assertAlmostEqual(float(extents[2]), 0.02, places=6)

    def test_step_frame_is_its_stated_units_and_a_declared_up_axis(self) -> None:
        """A STEP file states its units and no up axis: the spec declares the axis and may only agree on units."""
        import conversion
        import step_units

        with self.assertRaises(RenderRefusal) as caught:
            validate_spec({"schemaVersion": 1, "assets": [{"id": "part", "path": "part.step"}]})
        self.assertEqual(caught.exception.code, "FRAME_UNDECLARED")
        self.assertIn("'part'", caught.exception.reason)
        self.assertIn("up axis", caught.exception.reason)
        self.assertIn("assets[0].upAxis", caught.exception.remedy)
        inch = STEP_MM.replace(
            "#1=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));",
            "#1=(CONVERSION_BASED_UNIT('INCH',#3)LENGTH_UNIT()NAMED_UNIT(#4));\n"
            "#3=LENGTH_MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#5);\n"
            "#5=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));")
        metre = STEP_MM.replace("SI_UNIT(.MILLI.,.METRE.)", "SI_UNIT($,.METRE.)")
        both = STEP_MM.replace("ENDSEC;\nEND", "#7=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT($,.METRE.));\n"
                               "#8=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNIT_ASSIGNED_CONTEXT((#7))"
                               "REPRESENTATION_CONTEXT('',''));\nENDSEC;\nEND")
        odd = STEP_MM.replace("SI_UNIT(.MILLI.,.METRE.)", "SI_UNIT(.KILO.,.METRE.)")
        with tempfile.TemporaryDirectory(prefix="robo-render-step-units-") as temporary:
            root = Path(temporary)
            for name, text, unit in (("mm", STEP_MM, "mm"), ("inch", inch, "in"), ("metre", metre, "m")):
                with self.subTest(stated=name):
                    (root / f"{name}.step").write_text(text, encoding="utf-8")
                    self.assertEqual(step_units.length_unit(root / f"{name}.step"), unit)
            for name, text, code in (("bare", "ISO-10303-21;\nDATA;\nENDSEC;\n", "FRAME_UNDECLARED"),
                                     ("both", both, "FRAME_UNDECLARED"), ("odd", odd, "FRAME_UNSUPPORTED")):
                with self.subTest(unreadable=name), self.assertRaises(RenderRefusal) as caught:
                    (root / f"{name}.step").write_text(text, encoding="utf-8")
                    step_units.length_unit(root / f"{name}.step")
                self.assertEqual(caught.exception.code, code)
                self.assertIn(f"{name}.step", caught.exception.reason)
        asset = validate_spec({"schemaVersion": 1, "assets": [{"id": "part", "path": "part.step", "upAxis": "Z", "units": "in"}]})["assets"][0]
        self.assertEqual(conversion.stated_frame({**asset, "units": "mm"}, "units", "mm", "STEP file part.step", "step-adapter"), "mm")
        self.assertEqual(conversion.stated_frame({"id": "part"}, "units", "mm", "STEP file part.step", "step-adapter"), "mm")
        with self.assertRaises(RenderRefusal) as caught:
            conversion.stated_frame(asset, "units", "mm", "STEP file part.step", "step-adapter")
        self.assertEqual(caught.exception.code, "FRAME_CONFLICT")
        self.assertIn("'in'", caught.exception.reason)
        self.assertIn("'mm'", caught.exception.reason)

    @unittest.skipUnless(HAVE_OCP, "cadquery-ocp is not installed")
    def test_auto_lens_never_opens_on_faces(self) -> None:
        """A STEP part opens on the scene lens; only a spec that names `faces` opens on faces."""
        with tempfile.TemporaryDirectory(prefix="robo-render-lens-") as temporary:
            root = Path(temporary)
            write_box_step(root / "part.step", (10.0, 20.0, 100.0))
            asset = {"id": "part", "path": "part.step", "upAxis": "Z"}
            auto = root / "auto.json"
            auto.write_text(json.dumps({"schemaVersion": 1, "assets": [asset]}), encoding="utf-8")
            self.assertEqual(build(auto, root / "auto-out")["lens"], "scene")
            explicit = root / "explicit.json"
            explicit.write_text(json.dumps({"schemaVersion": 1, "lens": "faces", "assets": [asset]}), encoding="utf-8")
            self.assertEqual(build(explicit, root / "explicit-out")["lens"], "faces")
            plain = root / "plain.json"
            plain.write_text(json.dumps({"schemaVersion": 1, "lens": "faces", "assets": [
                {"id": "part", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}}]}), encoding="utf-8")
            with self.assertRaises(RenderRefusal) as refused:
                build(plain, root / "plain-out")
            self.assertEqual(refused.exception.code, "BREP_METADATA_MISSING")

    def test_step_without_ocp_is_refused(self) -> None:
        import conversion
        from unittest import mock

        absent = {name: None for name in [*sys.modules, "OCP"] if name == "OCP" or name.startswith("OCP.")}
        with tempfile.TemporaryDirectory(prefix="robo-render-step-ocp-") as temporary, \
                mock.patch.dict(sys.modules, absent):
            root = Path(temporary)
            (root / "part.step").write_text(STEP_MM, encoding="utf-8")
            asset = validate_spec({"schemaVersion": 1, "assets": [{"id": "part", "path": "part.step", "upAxis": "Z"}]})["assets"][0]
            with self.assertRaises(RenderRefusal) as refused:
                conversion.convert_asset(asset, root, root)
            self.assertEqual((refused.exception.code, refused.exception.stage), ("DEPENDENCY_MISSING", "step-adapter"))
            self.assertIn("cadquery-ocp", refused.exception.remedy)

    @unittest.skipUnless(HAVE_OCP, "cadquery-ocp is not installed")
    def test_step_with_another_ocp_release_is_refused(self) -> None:
        """Another OCCT release can mesh the same file differently, so only the pinned one converts."""
        from unittest import mock

        import step_glb

        with tempfile.TemporaryDirectory(prefix="robo-render-step-pin-") as temporary, \
                mock.patch("importlib.metadata.version", return_value="7.7.2"):
            step = write_box_step(Path(temporary) / "part.step", (10.0, 20.0, 30.0))
            with self.assertRaises(RenderRefusal) as refused:
                step_glb.convert(step)
        self.assertEqual(refused.exception.code, "DEPENDENCY_VERSION")
        self.assertIn(f"cadquery-ocp=={step_glb.VERSION}", refused.exception.reason)
        self.assertIn("found 7.7.2", refused.exception.reason)

    def test_face_data_that_does_not_hold_is_refused(self) -> None:
        """Face identity is never dropped to let geometry through: a GLB whose TM_brep_faces does
        not describe every triangle one to one is refused, naming the primitive and the fault."""
        import copy

        import conversion

        def second_primitive_without_faces(document: dict) -> None:
            # The shape of a cascadio 0.1.1 GLB for a part in two colours.
            primitive = copy.deepcopy(document["meshes"][0]["primitives"][0])
            primitive.pop("extensions")
            document["meshes"][0]["primitives"].append(primitive)

        def face_out_of_place(document: dict) -> None:
            document["meshes"][0]["primitives"][0]["extensions"]["TM_brep_faces"]["faces"][2]["face_index"] = 4

        with tempfile.TemporaryDirectory(prefix="robo-render-brep-invalid-") as temporary:
            root = Path(temporary)
            assets = root / "assets"
            assets.mkdir()
            brep_box_glb(root / "short.glb", face_index_count=5)
            good = brep_box_glb(root / "good.glb").read_bytes()
            (root / "two-colours.glb").write_bytes(glb.rewrite(good, second_primitive_without_faces, stage="test"))
            (root / "misplaced.glb").write_bytes(glb.rewrite(good, face_out_of_place, stage="test"))
            for name, fault in (("short", "faceIndices count 5 does not match triangle count 12"),
                                ("two-colours", "primitive 1: carries no TM_brep_faces"),
                                ("misplaced", "faces entry 2 is not the record of face 2")):
                with self.subTest(name):
                    asset = validate_spec({"schemaVersion": 1, "assets": [{"id": name, "path": f"{name}.glb"}]})["assets"][0]
                    with self.assertRaises(RenderRefusal) as refused:
                        conversion.convert_asset(asset, root, assets)
                    self.assertEqual(refused.exception.code, "BREP_FACES_INVALID")
                    self.assertIn(fault, refused.exception.reason)
                    self.assertIn("STEP source", refused.exception.remedy)

    @unittest.skipUnless(HAVE_OCP, "cadquery-ocp is not installed")
    def test_multibody_step_carries_exact_face_identity(self) -> None:
        """An assembly with a two-colour body, an instanced body and a curved body: every triangle
        names the B-rep face it was cut from, numbered in the part's face order."""
        with tempfile.TemporaryDirectory(prefix="robo-render-multibody-") as temporary:
            root = Path(temporary)
            write_multibody_step(root / "rig.step")
            (root / "rig.json").write_text(json.dumps({"schemaVersion": 1, "lens": "faces", "assets": [
                {"id": "rig", "path": "rig.step", "upAxis": "Z"}]}), encoding="utf-8")
            emitted = build(root / "rig.json", root / "out")
            path = root / "out" / emitted["assets"][0]["uri"]
            records = emitted["assets"][0]["brep"]["records"]
            document = glb.read(path).document
            primitives = [(m, p) for m, mesh in enumerate(document["meshes"]) for p, _ in enumerate(mesh["primitives"])]
            self.assertEqual(sorted((r["meshIndex"], r["primitiveIndex"]) for r in records), primitives)
            by_part: dict[str, list[dict]] = {}
            for record in records:
                by_part.setdefault(record["meshName"], []).append(record)
            self.assertEqual(sorted(by_part), ["ball", "housing", "pin"])
            # The pin is drawn twice from one mesh, so both occurrences pick the same faces.
            self.assertEqual(by_part["pin"][0]["nodeNames"], ["pin-left", "pin-right"])
            # The housing's red face is its own primitive, still numbered as the part's face 5.
            grey, red = by_part["housing"]
            parsed = glb.read(path)
            self.assertEqual(set(face_indices(parsed, grey)), {0, 1, 2, 3, 4})
            self.assertEqual(set(face_indices(parsed, red)), {HOUSING_RED_FACE})
            material = document["meshes"][red["meshIndex"]]["primitives"][red["primitiveIndex"]]["material"]
            self.assertEqual(document["materials"][material]["pbrMetallicRoughness"]["baseColorFactor"][:3], list(HOUSING_RED))
            top = red["faces"][HOUSING_RED_FACE]
            self.assertEqual((top["type"], top["face_index"]), ("plane", HOUSING_RED_FACE))
            self.assertAlmostEqual(abs(top["normal"][2]), 1.0)
            self.assertAlmostEqual(top["origin"][2], 0.02)
            # BRepPrimAPI_MakeBox numbers its faces -X, +X, -Y, +Y, -Z, +Z.
            sides = [grey["faces"][index] for index in range(5)] + [top]
            self.assertEqual([[round(abs(c)) for c in face["normal"]] for face in sides],
                             [[1, 0, 0], [1, 0, 0], [0, 1, 0], [0, 1, 0], [0, 0, 1], [0, 0, 1]])
            self.assertEqual([face and face["type"] for face in by_part["pin"][0]["faces"]], ["cylinder", "plane", "plane"])
            self.assertEqual([face["type"] for face in by_part["ball"][0]["faces"]], ["sphere"])
            checked, off = faces_off_their_surfaces(path)
            self.assertEqual(checked, sum(len(face_indices(parsed, record)) for record in records))
            self.assertEqual(off, [])

    @unittest.skipUnless(HAVE_OCP, "cadquery-ocp is needed")
    def test_a_step_part_is_meshed_relative_to_its_own_size(self) -> None:
        """A 1 m sphere and a 1 mm one mesh to the same triangle count, a few thousand, each at a
        chord height of RELATIVE_DEFLECTION of its own size, which the asset records; every vertex
        lies on the sphere."""
        import step_glb

        counts, recorded = {}, {}
        with tempfile.TemporaryDirectory(prefix="robo-render-relative-mesh-") as temporary:
            root = Path(temporary)
            for name, radius in (("large", 500.0), ("small", 0.5)):
                write_sphere_step(root / f"{name}.step", radius)
                (root / f"{name}.json").write_text(json.dumps({"schemaVersion": 1, "assets": [
                    {"id": name, "path": f"{name}.step", "upAxis": "Z"}]}), encoding="utf-8")
                asset = build(root / f"{name}.json", root / f"out-{name}")["assets"][0]
                path = root / f"out-{name}" / asset["uri"]
                document, primitives = _glb_primitives(path)
                counts[name] = sum(len(primitive["indices"]) for primitive in primitives)
                recorded[name] = asset["metadata"]["tessellation"]
                self.assertEqual(faces_off_their_surfaces(path)[1], [])
                diagonal = 2 * radius * 3 ** 0.5 / 1000
                self.assertAlmostEqual(recorded[name]["linearDeflectionM"] / diagonal, step_glb.RELATIVE_DEFLECTION, delta=1e-4)
                self.assertEqual((recorded[name]["relativeDeflection"], recorded[name]["angularDeflectionRad"]),
                                 (step_glb.RELATIVE_DEFLECTION, step_glb.ANGULAR_DEFLECTION))
        self.assertEqual(counts["large"], counts["small"])
        self.assertLess(counts["large"], 5000)
        self.assertGreater(counts["large"], 500)

    def test_the_spec_carries_face_records_and_the_glb_each_triangle_face(self) -> None:
        """The emitted spec keeps each primitive's analytic faces and its faceIndices accessor; the
        face of every triangle stays in the GLB, so the page does not grow with the triangle count."""
        with tempfile.TemporaryDirectory(prefix="robo-render-face-records-") as temporary:
            root = Path(temporary)
            brep_box_glb(root / "part.glb")
            (root / "part.json").write_text(json.dumps({"schemaVersion": 1, "lens": "faces", "assets": [
                {"id": "part", "path": "part.glb"}]}), encoding="utf-8")
            emitted = build(root / "part.json", root / "out")
            [record] = emitted["assets"][0]["brep"]["records"]
            self.assertEqual(set(record), {"meshIndex", "primitiveIndex", "accessor", "meshName", "nodeNames", "faces"})
            parsed = glb.read(root / "out" / emitted["assets"][0]["uri"])
            self.assertEqual(len(face_indices(parsed, record)), 12)
            self.assertEqual(set(face_indices(parsed, record)), set(range(6)))

    @unittest.skipUnless(HAVE_OCP and os.environ.get("ROBO_RENDER_REAL_STEP"),
                         "set ROBO_RENDER_REAL_STEP to a multi-body STEP (and install cadquery-ocp) to check it too")
    def test_real_step_carries_exact_face_identity(self) -> None:
        import conversion

        source = Path(os.environ["ROBO_RENDER_REAL_STEP"])
        with tempfile.TemporaryDirectory(prefix="robo-render-real-step-") as temporary:
            root = Path(temporary)
            asset = validate_spec({"schemaVersion": 1, "assets": [{"id": "real", "path": str(source), "upAxis": "Z"}]})["assets"][0]
            (root / "assets").mkdir()
            emitted, _ = conversion.convert_asset(asset, root, root / "assets")
            path = root / emitted["uri"]
            document = glb.read(path).document
            self.assertEqual(len(emitted["brep"]["records"]), sum(len(mesh["primitives"]) for mesh in document["meshes"]))
            checked, off = faces_off_their_surfaces(path)
            self.assertGreater(checked, 0)
            self.assertEqual(off, [])

    def test_glb_in_another_frame_keeps_its_faces_under_a_root_node(self) -> None:
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-glb-frame-") as temporary:
            root = Path(temporary)
            brep_box_glb(root / "faces.glb")
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [
                {"id": "part", "path": "faces.glb", "units": "mm", "upAxis": "Z"}]}), encoding="utf-8")
            emitted = build(source, root / "output")
            asset = emitted["assets"][0]
            self.assertEqual(asset["normalization"]["appliedAt"], "glb-root")
            self.assertEqual(asset["normalization"]["rootMatrix"], frames.flat(frames.normalization_matrix("mm", "Z")))
            self.assertEqual(len(asset["brep"]["records"]), 1)
            converted = root / "output" / asset["uri"]
            self.assertEqual(glb.read(converted).binary, glb.read(root / "faces.glb").binary)
            self.assertAlmostEqual(float(max(trimesh.load(converted, force="scene").extents)), 0.0001, places=9)
            self.assertEqual(emitted["diagnostics"], [])

    def test_every_format_carries_spec_colour_and_opacity(self) -> None:
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-colour-") as temporary:
            root = Path(temporary)
            (root / "part.stl").write_bytes(trimesh.creation.box(extents=[0.1, 0.1, 0.1]).export(file_type="stl"))
            _write_urdf(root / "arm.urdf", "part.stl")
            assets = [{"id": "arm", "path": "arm.urdf"}, {"id": "mesh", "path": "part.stl", "units": "m", "upAxis": "Y"},
                      {"id": "box", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}}]
            if _has_usd_and_pillow():
                _usd_textured_quad(root)
                assets.append({"id": "quad", "path": "quad.usda"})
            appearance = {"color": "#336699", "opacity": 0.5}
            for asset in assets:
                with self.subTest(asset=asset["id"]):
                    source = root / f"{asset['id']}.json"
                    source.write_text(json.dumps({"schemaVersion": 1, "assets": [{**asset, **appearance}]}), encoding="utf-8")
                    emitted = build(source, root / f"out-{asset['id']}")["assets"][0]
                    self.assertEqual((emitted["color"], emitted["opacity"]), ("#336699", 0.5))

    @unittest.skipUnless(_has_usd_and_pillow(), "usd-core and pillow are not installed")
    def test_usd_stage_frame_follows_the_declaration_rule(self) -> None:
        """The stage's authored frame stands, a declaration must agree with it, and the spec declares what the stage leaves out."""
        from pxr import Gf, Usd, UsdGeom

        def stage(path: Path, meters: float | None, axis: str | None) -> None:
            usd = Usd.Stage.CreateNew(str(path))
            if meters is not None:
                UsdGeom.SetStageMetersPerUnit(usd, meters)
            if axis is not None:
                UsdGeom.SetStageUpAxis(usd, axis)
            mesh = UsdGeom.Mesh.Define(usd, "/World/Tri")
            mesh.CreatePointsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(0, 1, 0)])
            mesh.CreateFaceVertexCountsAttr([3])
            mesh.CreateFaceVertexIndicesAttr([0, 1, 2])
            usd.GetRootLayer().Save()

        with tempfile.TemporaryDirectory(prefix="robo-render-usd-frame-") as temporary:
            root = Path(temporary)
            stage(root / "mm.usda", 0.001, "Z")
            stage(root / "plain.usda", None, None)
            stage(root / "odd.usda", 0.5, "Y")
            built = {
                "mm": ({}, ("mm", "Z")),
                "mm-agreed": ({"units": "mm", "upAxis": "Z"}, ("mm", "Z")),
                "plain": ({"units": "in", "upAxis": "X"}, ("in", "X")),
            }
            for name, (declared, frame) in built.items():
                with self.subTest(stage=name):
                    source = root / f"{name}.json"
                    path = f"{name.split('-')[0]}.usda"
                    source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "s", "path": path, **declared}]}), encoding="utf-8")
                    emitted = build(source, root / f"out-{name}")
                    norm = emitted["assets"][0]["normalization"]
                    self.assertEqual((norm["sourceUnits"], norm["sourceUpAxis"]), frame)
                    self.assertEqual(norm["rootMatrix"], frames.flat(frames.normalization_matrix(*frame)))
                    self.assertEqual(emitted["diagnostics"], [])
            refused = {
                "plain-units": ("plain.usda", {"upAxis": "Y"}, "FRAME_UNDECLARED", ["'s'", "units", "spans 1 x 1 x 0 file units"], "assets[0].units"),
                "plain-axis": ("plain.usda", {"units": "cm"}, "FRAME_UNDECLARED", ["'s'", "up axis"], "assets[0].upAxis"),
                "mm-units": ("mm.usda", {"units": "cm"}, "FRAME_CONFLICT", ["'cm'", "'mm'"], "assets[0].units"),
                "mm-axis": ("mm.usda", {"upAxis": "Y"}, "FRAME_CONFLICT", ["'Y'", "'Z'"], "assets[0].upAxis"),
                "odd": ("odd.usda", {"units": "in", "upAxis": "Y"}, "FRAME_UNSUPPORTED", ["0.5 m"], "cannot replace"),
            }
            for name, (path, declared, code, words, remedy) in refused.items():
                with self.subTest(refused=name), self.assertRaises(RenderRefusal) as caught:
                    source = root / f"{name}.json"
                    source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "s", "path": path, **declared}]}), encoding="utf-8")
                    build(source, root / f"out-{name}")
                self.assertEqual(caught.exception.code, code)
                for word in words:
                    self.assertIn(word, caught.exception.reason)
                self.assertIn(remedy, caught.exception.remedy)

    @unittest.skipUnless(importlib.util.find_spec("collada"), "pycollada is not installed")
    def test_dae_file_units_and_up_axis_are_applied(self) -> None:
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-dae-") as temporary:
            root = Path(temporary)
            dae = root / "part.dae"
            text = trimesh.creation.box(extents=[10, 20, 100]).export(file_type="dae")
            text = text.decode("utf-8") if isinstance(text, bytes) else text
            text = re.sub(r"<unit [^>]*/>", '<unit meter="0.001" name="millimeter"/>', text)
            text = re.sub(r"<up_axis>[A-Z]_UP</up_axis>", "<up_axis>Z_UP</up_axis>", text)
            if "<up_axis>" not in text:
                text = text.replace("</asset>", "<up_axis>Z_UP</up_axis></asset>", 1)
            if "<unit " not in text:
                text = text.replace("<asset>", '<asset><unit meter="0.001" name="millimeter"/>', 1)
            dae.write_text(text, encoding="utf-8")
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "part", "path": str(dae)}]}), encoding="utf-8")
            emitted = build(source, root / "output")
            norm = emitted["assets"][0]["normalization"]
            self.assertEqual((norm["sourceUnits"], norm["sourceUpAxis"]), ("mm", "Z"))
            converted = next((root / "output" / "assets").glob("scene-part-*.glb"))
            extents = trimesh.load(converted, force="scene").extents
            self.assertAlmostEqual(float(max(extents)), 0.1, places=5)
            self.assertAlmostEqual(float(extents[1]), 0.1, places=5)
            refused = {
                "agreeing": ({"units": "mm", "upAxis": "Z"}, text, None),
                "conflict": ({"units": "m"}, text, "FRAME_CONFLICT"),
                "malformed-unit": ({}, re.sub(r'<unit meter="0.001"', '<unit meter="one-mm"', text), "CONVERSION_FAILED"),
                "malformed-axis": ({}, text.replace("<up_axis>Z_UP</up_axis>", "<up_axis>UP</up_axis>"), "CONVERSION_FAILED"),
                "unstated": ({}, re.sub(r"<unit [^>]*/>", "", text), "FRAME_UNDECLARED"),
            }
            for name, (declared, body, code) in refused.items():
                with self.subTest(dae=name):
                    (root / f"{name}.dae").write_text(body, encoding="utf-8")
                    source = root / f"{name}.json"
                    source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "part", "path": f"{name}.dae", **declared}]}), encoding="utf-8")
                    if code is None:
                        self.assertEqual(build(source, root / f"out-{name}")["diagnostics"], [])
                        continue
                    with self.assertRaises(RenderRefusal) as caught:
                        build(source, root / f"out-{name}")
                    self.assertEqual(caught.exception.code, code)

    @unittest.skipUnless(importlib.util.find_spec("collada"), "pycollada is not installed")
    def test_dae_emission_is_folded_into_base_colour(self) -> None:
        """trimesh copies DAE <emission> into emissiveFactor, which washes parts out without lighting."""
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-emissive-") as temporary:
            root = Path(temporary)
            text = trimesh.creation.box(extents=[0.1, 0.1, 0.1]).export(file_type="dae")
            text = text.decode("utf-8") if isinstance(text, bytes) else text
            # Emission below the diffuse in red, above it in green and blue (a measured exporter pattern).
            text = re.sub(r"<emission>\s*<color>[^<]*</color>", "<emission><color>0.32 0.32 0.32 1.0</color>", text)
            text = re.sub(r"<diffuse>\s*<color>[^<]*</color>", "<diffuse><color>0.39 0.2 0.1 1.0</color>", text)
            text = re.sub(r"<shininess>.*?</shininess>", "", text, flags=re.S)
            (root / "glow.dae").write_text(text, encoding="utf-8")
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [
                {"id": "part", "path": str(root / "glow.dae"), "units": "m", "upAxis": "Y"}]}), encoding="utf-8")
            emitted = build(source, root / "output")
            document, _ = _glb_primitives(next((root / "output" / "assets").glob("scene-part-*.glb")))
            material = document["materials"][0]
            self.assertFalse(any(material.get("emissiveFactor", [0, 0, 0])), material)
            for got, want in zip(material["pbrMetallicRoughness"]["baseColorFactor"], [0.39, 0.32, 0.32, 1.0]):
                self.assertAlmostEqual(got, want, places=2)
            self.assertEqual(material["pbrMetallicRoughness"]["metallicFactor"], 0.0)
            self.assertAlmostEqual(material["pbrMetallicRoughness"]["roughnessFactor"], 0.55)
            self.assertIn("MATERIAL_EMISSIVE_FOLDED", [note["code"] for note in emitted["diagnostics"]])

    def test_glb_materials_are_normalized_without_touching_binary_or_brep(self) -> None:
        import trimesh
        from glb_utils import normalize_materials

        with tempfile.TemporaryDirectory(prefix="robo-render-glb-material-") as temporary:
            root = Path(temporary)
            box = trimesh.creation.box(extents=[0.1, 0.1, 0.1])
            box.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
                baseColorFactor=(51, 102, 204, 255), emissiveFactor=[0.5, 0.5, 0.5], metallicFactor=1.0))
            plain = trimesh.creation.box(extents=[0.05, 0.05, 0.05])
            scene = trimesh.Scene()
            scene.add_geometry(box, geom_name="glow")
            scene.add_geometry(plain, geom_name="plain")
            source_glb = root / "part.glb"
            source_glb.write_bytes(scene.export(file_type="glb"))
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "part", "path": str(source_glb)}]}), encoding="utf-8")
            emitted = build(source, root / "output")
            out = next((root / "output" / "assets").glob("scene-part-*.glb"))
            self.assertEqual(glb.read(out).binary, glb.read(source_glb).binary, "passthrough must keep the binary chunk")
            document, primitives = _glb_primitives(out)
            glow = document["materials"][primitives[0]["material"]]
            self.assertNotIn("emissiveFactor", glow)
            pbr = glow["pbrMetallicRoughness"]
            for got, want in zip(pbr["baseColorFactor"], [0.5, 0.5, 0.8, 1.0]):
                self.assertAlmostEqual(got, want, places=2)
            self.assertEqual(pbr["metallicFactor"], 0.0)
            self.assertAlmostEqual(pbr["roughnessFactor"], 0.55)
            default = document["materials"][primitives[1]["material"]]["pbrMetallicRoughness"]
            self.assertEqual((default["metallicFactor"], default["roughnessFactor"]), (0.0, 0.55))
            codes = [note["code"] for note in emitted["diagnostics"]]
            self.assertIn("MATERIAL_METALNESS_ZEROED", codes)

            brep = {"faceIndices": 7, "faces": [{"type": "plane", "origin": [0, 0, 0]}]}

            def add_brep(document: dict) -> None:
                document["meshes"][0]["primitives"][0]["extensions"] = {"TM_brep_faces": brep}
                document["extensionsUsed"] = ["TM_brep_faces"]

            with_brep = glb.rewrite(source_glb.read_bytes(), add_brep, stage="test")
            normalized, _ = normalize_materials(with_brep)
            (root / "brep.glb").write_bytes(normalized)
            document = glb.read(root / "brep.glb").document
            self.assertEqual(document["meshes"][0]["primitives"][0]["extensions"], {"TM_brep_faces": brep})
            self.assertEqual(document["extensionsUsed"], ["TM_brep_faces"])

    def test_imported_meshes_get_crease_angle_normals(self) -> None:
        """STL arrives without normals: a 20 deg fold must shade smooth, a 90 deg edge stay sharp."""
        import numpy as np

        with tempfile.TemporaryDirectory(prefix="robo-render-normals-") as temporary:
            root = Path(temporary)
            profile, triangles = _folded_strip()
            _write_stl(root / "fold.stl", triangles)
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [
                {"id": "fold", "path": str(root / "fold.stl"), "units": "m", "upAxis": "Y"}]}), encoding="utf-8")
            build(source, root / "output")
            _, primitives = _glb_primitives(next((root / "output" / "assets").glob("scene-fold-*.glb")))
            self.assertEqual(len(primitives), 1)
            primitive = primitives[0]
            self.assertIn("NORMAL", primitive, "imported STL must carry vertex normals")
            positions = primitive["POSITION"].astype(float)
            normals = primitive["NORMAL"].astype(float)
            source_points = {tuple(np.round(point, 6)) for triangle in triangles for point in triangle}
            self.assertEqual({tuple(np.round(point, 6)) for point in positions}, source_points)
            self.assertEqual(len(primitive["indices"]), len(triangles))

            def normals_at(x: float, z: float) -> list:
                hits = np.flatnonzero(np.all(np.abs(positions[:, [0, 2]] - [x, z]) < 1e-6, axis=1))
                self.assertTrue(len(hits))
                return np.unique(np.round(normals[hits], 4), axis=0)

            face_a = np.array([0.0, 0.0, -1.0])
            angle = np.radians(20)
            face_b = np.array([np.sin(angle), 0.0, -np.cos(angle)])
            face_c = np.array([np.cos(angle), 0.0, np.sin(angle)])
            smooth = normals_at(*profile[1])
            self.assertEqual(len(smooth), 1, "a 20 deg fold must share one normal")
            for face in (face_a, face_b):
                self.assertLess(np.degrees(np.arccos(np.clip(smooth[0] @ face, -1, 1))), 20)
            sharp = normals_at(*profile[2])
            self.assertEqual(len(sharp), 2, "a 90 deg edge must keep two normals")
            for face in (face_b, face_c):
                self.assertTrue(any(abs(normal @ face) > 0.9999 for normal in sharp))

    def test_smoothing_keeps_face_colours_and_positions(self) -> None:
        import numpy as np
        import trimesh
        from conversion import smooth_normals

        box = trimesh.creation.box(extents=[0.2, 0.1, 0.05])
        colours = np.tile([[200, 30, 30, 255], [30, 200, 30, 255]], (6, 1)).astype(np.uint8)
        box.visual = trimesh.visual.ColorVisuals(box, face_colors=colours)
        smooth = smooth_normals(box)
        self.assertEqual(len(smooth.faces), len(box.faces))
        np.testing.assert_array_equal(smooth.vertices[smooth.faces], box.vertices[box.faces])
        corner_colours = smooth.visual.vertex_colors[smooth.faces]
        np.testing.assert_array_equal(corner_colours, np.repeat(colours[:, None, :], 3, axis=1))
        np.testing.assert_allclose(smooth.vertex_normals[smooth.faces], np.repeat(box.face_normals[:, None, :], 3, axis=1), atol=1e-9)

    @unittest.skipUnless(_has_usd_and_pillow(), "usd-core and pillow are not installed")
    def test_usd_preview_surface_texture_reaches_glb(self) -> None:
        import io

        import numpy as np
        from PIL import Image

        with tempfile.TemporaryDirectory(prefix="robo-render-usd-") as temporary:
            root = Path(temporary)
            usd = _usd_textured_quad(root)
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "quad", "path": str(usd)}]}), encoding="utf-8")
            emitted = build(source, root / "output")
            self.assertEqual(emitted["assets"][0]["normalization"]["sourceUpAxis"], "Z")
            path = next((root / "output" / "assets").glob("scene-quad-*.glb"))
            document, primitives = _glb_primitives(path)
            binary = glb.read(path).binary
            material = document["materials"][primitives[0]["material"]]
            pbr = material["pbrMetallicRoughness"]
            self.assertIn("baseColorTexture", pbr)
            self.assertIn("metallicRoughnessTexture", pbr)
            self.assertEqual(pbr["metallicFactor"], 0.0)

            def image(texture_index: int):
                view = document["bufferViews"][document["images"][document["textures"][texture_index]["source"]]["bufferView"]]
                start = view.get("byteOffset", 0)
                return Image.open(io.BytesIO(binary[start:start + view["byteLength"]])).convert("RGB")

            base = image(pbr["baseColorTexture"]["index"])
            rough = image(pbr["metallicRoughnessTexture"]["index"])
            self.assertEqual(rough.getpixel((0, 0))[1], 77)
            expected = {(0, 0): (0, 0, 255), (1, 0): (255, 255, 255), (1, 1): (0, 255, 0), (0, 1): (255, 0, 0)}
            positions = primitives[0]["POSITION"]
            uvs = primitives[0]["TEXCOORD_0"]
            self.assertIn("NORMAL", primitives[0])
            for position, uv in zip(positions, uvs):
                # POSITION keeps stage coordinates (the up-axis turn is on the root node);
                # glTF UV origin is the image's top-left texel.
                key = (int(round(position[0])), int(round(position[1])))
                pixel = (min(int(uv[0] * base.width), base.width - 1), min(int(uv[1] * base.height), base.height - 1))
                self.assertEqual(base.getpixel(pixel), expected[key], (position, uv))
            self.assertFalse(np.any(np.isnan(primitives[0]["NORMAL"])))

    @unittest.skipUnless(_has_usd_and_pillow(), "usd-core and pillow are not installed")
    def test_usd_specular_workflow_is_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-usd-") as temporary:
            root = Path(temporary)
            usd = _usd_textured_quad(root, specular=True)
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "quad", "path": str(usd)}]}), encoding="utf-8")
            with self.assertRaises(RenderRefusal) as caught:
                build(source, root / "output")
            self.assertEqual(caught.exception.code, "USD_FEATURE_UNSUPPORTED")

    def test_urdf_dae_mesh_takes_its_unit_but_not_its_up_axis(self) -> None:
        """As RViz loads URDF meshes: a DAE's <unit meter> scales it, its <up_axis> is not applied."""
        import trimesh

        with tempfile.TemporaryDirectory(prefix="robo-render-urdf-dae-") as temporary:
            root = Path(temporary)
            text = trimesh.creation.box(extents=[10, 20, 100]).export(file_type="dae")
            text = text.decode("utf-8") if isinstance(text, bytes) else text
            text = re.sub(r"<unit [^>]*/>", "", text)
            text = re.sub(r"<up_axis>[A-Z]_UP</up_axis>", "", text)
            text = text.replace("<asset>", '<asset><unit meter="0.001" name="millimeter"/><up_axis>Y_UP</up_axis>', 1)
            (root / "link.dae").write_text(text, encoding="utf-8")
            (root / "arm.urdf").write_text(
                '<robot name="arm"><link name="base"><visual><geometry><mesh filename="link.dae"/></geometry></visual></link></robot>',
                encoding="utf-8")
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "arm", "path": "arm.urdf"}]}), encoding="utf-8")
            emitted = build(source, root / "output")
            self.assertEqual(emitted["diagnostics"], [])
            mesh = next((root / "output" / "assets").glob("*-mesh*.glb"))
            extents = trimesh.load(mesh, force="scene").extents
            # millimetres scaled to metres, and the long side stays on the file's own z (no Y_UP turn)
            self.assertEqual([round(float(value), 6) for value in extents], [0.01, 0.02, 0.1])

    def test_urdf_limits_record_what_the_file_states(self) -> None:
        import conversion

        def metadata(limit: str, kind: str = "revolute") -> dict:
            text = ('<robot name="r"><link name="a"/><link name="b"/>'
                    f'<joint name="j" type="{kind}"><parent link="a"/><child link="b"/>{limit}</joint></robot>')
            return conversion._urdf_metadata(ET.fromstring(text))

        self.assertEqual(metadata('<limit lower="-1" upper="1"/>')["joints"][0]["limit"], {"lower": -1.0, "upper": 1.0})
        self.assertEqual(metadata('<limit upper="2" effort="3" velocity="4"/>')["joints"][0]["limit"],
                         {"lower": 0.0, "upper": 2.0, "effort": 3.0, "velocity": 4.0})
        self.assertNotIn("limit", metadata("", "continuous")["joints"][0])
        self.assertEqual(metadata('<limit lower="0.5" upper="0.5"/>')["joints"][0]["limit"], {"lower": 0.5, "upper": 0.5})
        for limit, kind, text in (("", "revolute", "has no <limit>"), ("", "prismatic", "has no <limit>"),
                                  ('<limit lower="x" upper="1"/>', "revolute", "not a finite number"),
                                  ('<limit lower="1" upper="-1"/>', "revolute", "lower is above upper")):
            with self.subTest(limit=limit, kind=kind), self.assertRaises(RenderRefusal) as caught:
                metadata(limit, kind)
            self.assertEqual(caught.exception.code, "URDF_INVALID")
            self.assertIn("'j'", caught.exception.reason)
            self.assertIn(text, caught.exception.reason)

    def test_usd_empty_material_uses_display_color_or_refuses(self) -> None:
        from pxr import Gf, Usd, UsdGeom, UsdShade, Vt

        with tempfile.TemporaryDirectory(prefix="robo-render-usd-empty-") as temporary:
            root = Path(temporary)
            for name, colour in (("coloured", (0.8, 0.1, 0.1)), ("bare", None)):
                with self.subTest(name):
                    stage = Usd.Stage.CreateNew(str(root / f"{name}.usda"))
                    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.y)
                    UsdGeom.SetStageMetersPerUnit(stage, 1.0)
                    mesh = UsdGeom.Mesh.Define(stage, "/World/Quad")
                    mesh.CreatePointsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(1, 1, 0), Gf.Vec3f(0, 1, 0)])
                    mesh.CreateFaceVertexCountsAttr([4])
                    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
                    if colour:
                        mesh.CreateDisplayColorPrimvar(UsdGeom.Tokens.constant).Set(Vt.Vec3fArray([Gf.Vec3f(*colour)]))
                    empty = UsdShade.Material.Define(stage, "/World/Looks/Empty")
                    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(empty)
                    stage.Save()
                    source = root / f"{name}.json"
                    source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "quad", "path": f"{name}.usda"}]}), encoding="utf-8")
                    if colour:
                        emitted = build(source, root / f"out-{name}")
                        self.assertNotIn("USD_MATERIAL_UNDEFINED", [item["code"] for item in emitted["diagnostics"]])
                        written = glb.read(root / f"out-{name}" / emitted["assets"][0]["uri"])
                        primitive = written.document["meshes"][0]["primitives"][0]
                        self.assertEqual(list(glb.accessor(written, primitive["attributes"]["COLOR_0"])[0])[:3], [204, 26, 26])
                    else:
                        with self.assertRaises(RenderRefusal) as caught:
                            build(source, root / f"out-{name}")
                        self.assertEqual(caught.exception.code, "USD_MATERIAL_UNDEFINED")
                        self.assertIn("/World/Looks/Empty", caught.exception.reason)
                        self.assertIn("/World/Quad", caught.exception.reason)

    def test_urdf_declared_frame_is_applied_at_the_robot_root(self) -> None:

        with tempfile.TemporaryDirectory(prefix="robo-render-urdf-") as temporary:
            root = Path(temporary)
            urdf = root / "arm.urdf"
            _write_urdf(urdf)
            for declared, expected in (
                ({}, frames.normalization_matrix("m", "Z")),
                ({"units": "mm", "upAxis": "Y"}, [[0.001, 0, 0, 0], [0, 0.001, 0, 0], [0, 0, 0.001, 0], [0, 0, 0, 1]]),
            ):
                with self.subTest(declared=declared):
                    source = root / "scene.json"
                    source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "arm", "path": str(urdf), **declared}]}), encoding="utf-8")
                    emitted = build(source, root / "output", force=True)
                    norm = emitted["assets"][0]["normalization"]
                    self.assertEqual(norm["appliedAt"], "viewer-root")
                    self.assertEqual(norm["rootMatrix"], frames.flat(expected))
                    self.assertEqual((norm["sourceUnits"], norm["sourceUpAxis"]), (declared.get("units", "m"), declared.get("upAxis", "Z")))
                    self.assertEqual(emitted["diagnostics"], [])

    def test_urdf_file_uri_meshes_resolve_on_this_machine_only(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-urdf-") as temporary:
            root = Path(temporary)
            meshes = root / "mesh dir"
            meshes.mkdir()
            stl = meshes / "link #1.stl"
            _write_stl(stl, [[(0, 0, 0), (0.1, 0, 0), (0, 0.1, 0)]])
            urdf = root / "arm.urdf"
            _write_urdf(urdf, stl.resolve().as_uri())
            self.assertIn("%20", urdf.read_text(encoding="utf-8"))
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "arm", "path": str(urdf)}]}), encoding="utf-8")
            emitted = build(source, root / "output")
            mesh = re.search(r'<mesh filename="([^"]+)"', emitted["assets"][0]["urdf"]).group(1)
            self.assertTrue(mesh.startswith("assets/"), mesh)
            self.assertTrue((root / "output" / mesh).is_file())
            for spelling in _path_spellings(root):
                self.assertNotIn(spelling, (root / "output" / "index.html").read_text(encoding="utf-8"))

            _write_urdf(urdf, (root / "elsewhere" / "missing part.stl").as_uri())
            with self.assertRaises(RenderRefusal) as caught:
                build(source, root / "output-missing")
            self.assertEqual(caught.exception.code, "URDF_PACKAGE_UNRESOLVED")
            self.assertIn("does not exist on this machine", caught.exception.reason)
            _write_urdf(urdf, "file://build-host/opt/robot/link.stl")
            with self.assertRaises(RenderRefusal) as caught:
                build(source, root / "output-remote")
            self.assertEqual(caught.exception.code, "URDF_PACKAGE_UNRESOLVED")
            self.assertIn("another host", caught.exception.reason)

    def test_privacy_check_allows_ros_frames_and_refuses_machine_paths(self) -> None:
        names = [
            "/tf frame tool0", "/base_link clearance", "/robot1/base_link", "/tf",
            "frame /world/odom drifts", "see https://example.org/docs/a/b", "assets/mods/x/mod.js",
            "a 3/4 in bolt", "ratio 1/2/3",
        ]
        for text in names:
            with self.subTest(text=text):
                assert_no_source_paths({"title": text, "labels": [{"text": text}], "description": text})
        with tempfile.TemporaryDirectory(prefix="robo-render-leak-") as temporary:
            leaks = sorted(_path_spellings(Path(temporary))) + [
                "/Users/alice/robot/arm.urdf", "/home/bob/ws/src/arm.urdf", "mesh at /opt/ros/share/arm/x.stl",
                '<mesh filename="/home/bob/x.stl"/>', "C:\\Users\\carol\\arm.urdf", "D:/robots/arm.urdf",
                "\\\\server\\share\\arm.urdf", "file:///robots/arm.urdf", "~/robots/arm.urdf",
                str(Path.home()), f"{Path(__file__).resolve()}",
            ]
            for text in leaks:
                with self.subTest(text=text), self.assertRaises(RenderRefusal) as caught:
                    assert_no_source_paths({"labels": [{"text": text}]})
                self.assertEqual(caught.exception.stage, "privacy-check")
        with self.assertRaises(RenderRefusal):
            assert_no_source_paths({"jointValues": {"/Users/alice/x": 1}})
        # A path the probe cannot rule out (stat refused) counts as one, never as a name.
        from unittest import mock
        with mock.patch.object(Path, "exists", side_effect=PermissionError("denied")), self.assertRaises(RenderRefusal):
            assert_no_source_paths({"title": "/sealed/vault"})
        with tempfile.TemporaryDirectory(prefix="robo-render-ros-") as temporary:
            source = Path(temporary) / "scene.json"
            source.write_text(json.dumps({
                "schemaVersion": 1, "title": "/tf frame tool0", "description": "/base_link clearance",
                "assets": [{"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}],
                "labels": [{"target": "part", "text": "/base_link clearance"}],
            }), encoding="utf-8")
            self.assertEqual(build(source, Path(temporary) / "output")["title"], "/tf frame tool0")

    def test_a_build_validates_each_form_once(self) -> None:
        """Root and panels are validated once as source specs; the output once as emitted (panels within it)."""
        from unittest import mock

        import privacy
        import scene_spec

        forms = []
        real_validate = scene_spec.validate_spec

        def counted(spec, **kwargs):
            forms.append(("emitted" if kwargs.get("emitted") else "source", "panels" in spec or "compare" in spec))
            return real_validate(spec, **kwargs)

        with tempfile.TemporaryDirectory(prefix="robo-render-once-") as temporary, \
                mock.patch.object(scene_spec, "validate_spec", side_effect=counted), \
                mock.patch.object(scene_spec, "assert_no_source_paths", side_effect=privacy.assert_no_source_paths) as private:
            build(ROOT / "examples" / "compare.json", Path(temporary) / "out")
        self.assertEqual(forms, [("source", True), ("source", False), ("source", False),
                                 ("emitted", True), ("emitted", False), ("emitted", False)])
        self.assertEqual(private.call_count, 1)

    def test_a_mod_manifest_declares_what_the_build_packages(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-package-") as temporary:
            root = Path(temporary)

            def mod(name: str, package: object, schema: dict | None = None) -> Path:
                folder = root / name
                folder.mkdir()
                (folder / "mod.json").write_text(json.dumps({"name": name, "api": 1, "description": "Packaging probe.",
                                                             "package": package}), encoding="utf-8")
                (folder / "mod.js").write_text("export function register(on) { on('ready', () => {}); }\n", encoding="utf-8")
                schema = schema or {"type": "object", "additionalProperties": False,
                                    "properties": {"table": {"type": "string"}, "scale": {"type": "number"}}}
                (folder / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
                return folder

            mod("lookup", {"table": "file"})
            (root / "data").mkdir()
            (root / "data" / "table.csv").write_text("a,b\n1,2\n", encoding="utf-8")
            base = {"schemaVersion": 1, "assets": [{"id": "box", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}}],
                    "mods": ["./lookup"]}
            source = root / "scene.json"
            source.write_text(json.dumps({**base, "lookup": {"table": "data/table.csv", "scale": 2}}), encoding="utf-8")
            emitted = build(source, root / "out")
            self.assertEqual(emitted["lookup"], {"table": "assets/files/scene/lookup/table/table.csv", "scale": 2})
            self.assertEqual((root / "out" / emitted["lookup"]["table"]).read_text(encoding="utf-8"), "a,b\n1,2\n")
            self.assertEqual(validate_spec(load_json(root / "out" / "assets" / "scene-spec.json"), emitted=True)["lookup"],
                             emitted["lookup"])
            for name, package in (("unknown-kind", {"table": "script"}), ("not-a-field", {"other": "file"}),
                                  ("not-a-string", {"scale": "file"})):
                with self.subTest(manifest=name):
                    mod(name, package)
                    source.write_text(json.dumps({**base, "mods": [f"./{name}"]}), encoding="utf-8")
                    with self.assertRaises(RenderRefusal) as caught:
                        build(source, root / f"out-{name}")
                    self.assertEqual(caught.exception.code, "MOD_INVALID")

    def test_a_packaged_file_stays_inside_the_spec_folder(self) -> None:
        """A `file` field names a relative path inside the spec's folder; an absolute path, `~`, `..`
        or a link that leads out is refused, naming the field, and nothing is copied."""
        with tempfile.TemporaryDirectory(prefix="robo-render-package-contained-") as temporary:
            root = Path(temporary)
            project = root / "project"
            folder = project / "lookup"
            folder.mkdir(parents=True)
            (folder / "mod.json").write_text(json.dumps({"name": "lookup", "api": 1, "description": "Packaging probe.",
                                                         "package": {"table": "file"}}), encoding="utf-8")
            (folder / "mod.js").write_text("export function register(on) { on('ready', () => {}); }\n", encoding="utf-8")
            (folder / "schema.json").write_text(json.dumps({"type": "object", "properties": {"table": {"type": "string"}}}), encoding="utf-8")
            secret = root / "secret.txt"
            secret.write_text("outside the project", encoding="utf-8")
            (project / "link.txt").symlink_to(secret)
            (project / "inside.csv").write_text("a\n", encoding="utf-8")
            base = {"schemaVersion": 1, "assets": [{"id": "box", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}}],
                    "mods": ["./lookup"]}
            for case, value in (("absolute", str(secret)), ("home", "~/secret.txt"), ("parent", "../secret.txt"),
                                ("link", "link.txt"), ("dotted", "sub/../../secret.txt")):
                with self.subTest(case=case):
                    source = project / f"{case}.json"
                    source.write_text(json.dumps({**base, "lookup": {"table": value}}), encoding="utf-8")
                    with self.assertRaises(RenderRefusal) as caught:
                        build(source, root / f"out-{case}")
                    self.assertEqual((caught.exception.code, caught.exception.stage), ("SPEC_INVALID", "mod-package"))
                    self.assertIn("lookup.table", caught.exception.reason)
                    self.assertFalse((root / f"out-{case}").exists())
            source = project / "inside.json"
            source.write_text(json.dumps({**base, "lookup": {"table": "./inside.csv"}}), encoding="utf-8")
            self.assertEqual(build(source, root / "out-inside")["lookup"]["table"], "assets/files/scene/lookup/table/inside.csv")

    def test_two_packaged_fields_naming_files_of_one_name_keep_both(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-package-names-") as temporary:
            root = Path(temporary)
            folder = root / "pair"
            folder.mkdir()
            schema = {"type": "object", "properties": {name: {"type": "string"} for name in ("before", "after", "after!")}}
            (folder / "mod.json").write_text(json.dumps({"name": "pair", "api": 1, "description": "Packaging probe.",
                                                         "package": {"before": "file", "after": "file", "after!": "file"}}), encoding="utf-8")
            (folder / "mod.js").write_text("export function register(on) { on('ready', () => {}); }\n", encoding="utf-8")
            (folder / "schema.json").write_text(json.dumps(schema), encoding="utf-8")
            for side in ("old", "new"):
                (root / side).mkdir()
                (root / side / "table.csv").write_text(f"{side}\n", encoding="utf-8")
            base = {"schemaVersion": 1, "assets": [{"id": "box", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}}],
                    "mods": ["./pair"]}
            source = root / "scene.json"
            source.write_text(json.dumps({**base, "pair": {"before": "old/table.csv", "after": "new/table.csv"}}), encoding="utf-8")
            emitted = build(source, root / "out")["pair"]
            self.assertNotEqual(emitted["before"], emitted["after"])
            self.assertEqual([(root / "out" / emitted[key]).read_text(encoding="utf-8") for key in ("before", "after")],
                             ["old\n", "new\n"])
            # Two field names that differ only in punctuation share a folder name: a real collision.
            source.write_text(json.dumps({**base, "pair": {"after": "old/table.csv", "after!": "new/table.csv"}}), encoding="utf-8")
            with self.assertRaises(RenderRefusal) as caught:
                build(source, root / "out-collision")
            self.assertEqual((caught.exception.code, caught.exception.stage), ("SPEC_INVALID", "mod-package"))
            self.assertIn("pair.after!", caught.exception.reason)

    def test_a_compare_root_cannot_package_against_assets(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-compare-package-") as temporary:
            root = Path(temporary)
            for name in ("left.json", "right.json"):
                shutil.copy(ROOT / "examples" / f"compare-{name}", root / name)
            source = root / "compare.json"
            source.write_text(json.dumps({
                "schemaVersion": 1, "mods": ["measurements"], "measurements": {"factsheet": "sheet.json"},
                "compare": [{"id": "l", "spec": "left.json"}, {"id": "r", "spec": "right.json"}]}), encoding="utf-8")
            with self.assertRaises(RenderRefusal) as caught:
                build(source, root / "out")
            self.assertEqual((caught.exception.code, caught.exception.stage), ("SPEC_INVALID", "compare-builder"))
            self.assertIn("measurements.factsheet", caught.exception.reason)

    def test_validating_a_source_spec_checks_what_the_build_checks(self) -> None:
        """The validator and the build's preview resolve user mods, so their config schemas apply."""
        with tempfile.TemporaryDirectory(prefix="robo-render-preview-") as temporary:
            root = Path(temporary)
            folder = root / "tint"
            folder.mkdir()
            (folder / "mod.json").write_text(json.dumps({"name": "tint", "api": 1, "description": "Tint probe."}), encoding="utf-8")
            (folder / "mod.js").write_text("export function register(on) { on('ready', () => {}); }\n", encoding="utf-8")
            (folder / "schema.json").write_text(json.dumps({"type": "object", "properties": {"color": {"type": "string", "format": "color"}}}), encoding="utf-8")
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "mods": ["./tint"], "tint": {"color": "red"},
                                          "assets": [{"id": "box", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}}]}), encoding="utf-8")
            for script, arguments in (("validate_spec.py", [str(source)]), ("build_viewer.py", [str(source), "--out", str(root / "out")])):
                with self.subTest(script=script):
                    result = subprocess.run([sys.executable, str(ROOT / "scripts" / script), *arguments], capture_output=True, text=True,
                                            timeout=300)
                    self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                    self.assertIn("Config for mod tint is invalid", result.stderr)
            self.assertFalse((root / "out").exists())

    def test_printed_serve_command_survives_spaces(self) -> None:
        import contextlib
        import io
        import shlex

        from build_viewer import cli

        with tempfile.TemporaryDirectory(prefix="robo-render-serve-") as temporary:
            output = Path(temporary) / "my showing; $(echo x)"
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                self.assertEqual(cli([str(ROOT / "examples" / "scene-primitives.json"), "--out", str(output)]), 0)
            words = shlex.split(json.loads(stdout.getvalue())["serve"])
            self.assertEqual(words[:2], ["cd", str(output.resolve())])
            self.assertEqual(words[2], "&&")

    def test_visible_is_a_real_boolean(self) -> None:
        """`visible` on an asset or a frame overlay is true or false; a string such as "false" is
        refused, not read as truthy."""
        asset = {"id": "part", "primitive": {"type": "box", "size": [1, 1, 1]}}
        overlay = {"id": "frames", "authority": {"kind": "live_tf", "reference": "cellTf"}, "samplingClock": "simulation_time",
                   "frames": [{"id": "tool", "samples": [{"t": 0, "position": [0, 0, 0]}]}]}
        base = {"schemaVersion": 1, "assets": [asset]}
        self.assertIs(validate_spec({**base, "assets": [{**asset, "visible": False}]})["assets"][0]["visible"], False)
        self.assertIs(validate_spec({**base, "frameOverlays": [{**overlay, "visible": False}]})["frameOverlays"][0]["visible"], False)
        for value in ("false", 0, 1, None):
            for where, spec in (("assets[0].visible", {**base, "assets": [{**asset, "visible": value}]}),
                                ("frameOverlays[0].visible", {**base, "frameOverlays": [{**overlay, "visible": value}]})):
                with self.subTest(where=where, value=value), self.assertRaises(RenderRefusal) as caught:
                    validate_spec(spec)
                self.assertEqual(caught.exception.code, "SPEC_INVALID")
                self.assertIn(f"{where} must be true or false", caught.exception.reason)

    def test_a_compare_root_refuses_the_scene_fields_its_panels_hold(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-compare-root-") as temporary:
            root = Path(temporary)
            for name in ("left.json", "right.json"):
                shutil.copy(ROOT / "examples" / f"compare-{name}", root / name)
            base = {"schemaVersion": 1, "compare": [{"id": "l", "spec": "left.json"}, {"id": "r", "spec": "right.json"}]}
            overlay = {"id": "frames", "authority": {"kind": "live_tf", "reference": "cellTf"}, "samplingClock": "simulation_time",
                       "frames": [{"id": "tool", "samples": [{"t": 0, "position": [0, 0, 0]}]}]}
            for key, value in (("assets", [{"id": "extra", "primitive": {"type": "box", "size": [1, 1, 1]}}]),
                               ("frameOverlays", [overlay]), ("jointValues", {"shoulder": 0.5}),
                               ("animations", [{"target": "extra", "keys": [{"t": 0, "position": [0, 0, 0]}]}])):
                with self.subTest(key=key):
                    source = root / f"{key}.json"
                    source.write_text(json.dumps({**base, key: value}), encoding="utf-8")
                    with self.assertRaises(RenderRefusal) as caught:
                        build(source, root / f"out-{key}")
                    self.assertEqual(caught.exception.code, "SPEC_INVALID")
                    self.assertIn(f"cannot set {key}", caught.exception.reason)
                    self.assertIn("panel", caught.exception.remedy)
            source = root / "plain.json"
            source.write_text(json.dumps(base), encoding="utf-8")
            self.assertEqual(build(source, root / "out-plain")["lens"], "compare")

    def test_primitive_sizes_must_be_positive(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-primitive-") as temporary:
            root = Path(temporary)
            for index, primitive in enumerate((
                {"type": "box", "size": [1, 0, 1]},
                {"type": "box", "size": [1, -1, 1]},
                {"type": "sphere", "radius": 0},
                {"type": "cylinder", "radius": 1, "height": -0.5},
            )):
                with self.subTest(primitive=primitive):
                    source = root / f"scene-{index}.json"
                    source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "part", "primitive": primitive}]}), encoding="utf-8")
                    with self.assertRaises(RenderRefusal) as caught:
                        build(source, root / f"output-{index}")
                    self.assertEqual(caught.exception.code, "SPEC_INVALID")

    def test_interrupt_is_not_turned_into_a_refusal(self) -> None:
        import types

        import conversion

        def interrupted(*args, **kwargs):
            raise KeyboardInterrupt

        real = conversion._trimesh
        fake = types.SimpleNamespace(load=interrupted)
        conversion._trimesh = lambda: (fake, None)
        try:
            with self.assertRaises(KeyboardInterrupt):
                conversion._load_scene(Path("part.stl"), format_name="stl")
        finally:
            conversion._trimesh = real

    @unittest.skipUnless(importlib.util.find_spec("pxr"), "usd-core is not installed")
    def test_unreadable_usd_is_a_json_refusal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-usd-") as temporary:
            root = Path(temporary)
            (root / "broken.usda").write_text("#usda 1.0\n(((\n", encoding="utf-8")
            source = root / "scene.json"
            source.write_text(json.dumps({"schemaVersion": 1, "assets": [{"id": "part", "path": "broken.usda"}]}), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "build_viewer.py"), str(source), "--out", str(root / "output")],
                capture_output=True, text=True, timeout=300,
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            refusal = json.loads(result.stderr.strip().splitlines()[-1])["refusal"]
            self.assertEqual(refusal["code"], "CONVERSION_FAILED")


def _chain_urdf(extra_joint: str = "", collision: str = "") -> str:
    """base -> upper -> lower boxes on revolute joints, plus an empty `tip` link."""
    return (
        '<robot name="chain">'
        '<link name="base"><visual><geometry><box size="0.1 0.1 0.04"/></geometry></visual></link>'
        f'<link name="upper"><visual><origin xyz="0 0 0.05"/><geometry><box size="0.04 0.04 0.1"/></geometry></visual>{collision}</link>'
        '<link name="lower"><visual><origin xyz="0 0 0.05"/><geometry><box size="0.03 0.03 0.1"/></geometry></visual></link>'
        '<link name="tip"/>'
        '<joint name="shoulder" type="revolute"><parent link="base"/><child link="upper"/><origin xyz="0 0 0.02"/>'
        '<axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>'
        '<joint name="elbow" type="revolute"><parent link="upper"/><child link="lower"/><origin xyz="0 0 0.1"/>'
        '<axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>'
        '<joint name="tip_mount" type="fixed"><parent link="lower"/><child link="tip"/><origin xyz="0 0 0.1"/></joint>'
        f'{extra_joint}</robot>'
    )


# The pane's URDF robot (the articulation capability's urdf-loader robot).
ROBOT = "Object.values(window.__h.rr(%d).assets).find(a=>a.capabilities&&a.capabilities.articulation).capabilities.articulation.robot"


def robot_eval(expression: str, pane: int = 0) -> str:
    """A page expression with `r` bound to the pane's URDFRobot."""
    return f"(r=>({expression}))({ROBOT % pane})"


@unittest.skipUnless(find_chrome(), "Chrome or Chromium is unavailable")
class ViewerBrowserTests(unittest.TestCase):
    """The built-in mods in headless Chrome: joints, views, targets, bounds, layers, sync, launch."""

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="robo-render-browser-")
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def spec(self, name: str, value: dict) -> Path:
        path = self.root / f"{name}.json"
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def robot_spec(self, name: str, urdf: str, asset: dict | None = None, **extra: object) -> Path:
        (self.root / f"{name}.urdf").write_text(urdf, encoding="utf-8")
        return self.spec(name, {
            "schemaVersion": 1, "lens": "articulated",
            "assets": [{"id": "robot", "path": f"{name}.urdf", "units": "m", "upAxis": "Z", **(asset or {})}], **extra,
        })

    def test_link_target_is_the_links_own_geometry(self) -> None:
        source = self.robot_spec("chain", _chain_urdf(), highlights=[{"target": "robot/upper", "color": "#22c55e"}],
                                 labels=[{"target": "robot/tip", "text": "Tool point"}, {"target": "robot/upper", "text": "Upper"}])
        flags = robot_eval(
            "(()=>{const out={};r.traverse(o=>{if(!o.isMesh)return;let p=o.parent;while(p&&!p.isURDFLink)p=p.parent;"
            "(out[p.name]=out[p.name]||[]).push(Boolean(window.__h.accent(o).highlight))});return out})()")
        result = self.open(source, lambda page: {"flags": page.js(flags), "diagnostics": page.diagnostics(),
                                                 "tags": len(page.placements())})
        self.assertEqual(result["flags"]["upper"], [True])
        self.assertEqual(result["flags"]["lower"], [False], "a link target must not reach the links below it")
        self.assertEqual(result["flags"]["base"], [False])
        self.assertEqual(result["diagnostics"], [], "an empty link still anchors a label")
        self.assertEqual(result["tags"], 2)

    def test_urdf_primitive_shapes_join_the_mesh_list(self) -> None:
        """Links built from <box>/<cylinder>/<sphere> are meshes of the asset like GLB-backed ones."""
        source = self.robot_spec("primitives", _chain_urdf())
        counts = robot_eval("(()=>{let all=0,set=0;r.traverse(o=>{if(!o.isMesh)return;all++;if(o.castShadow&&o.receiveShadow)set++});return [all,set]})()")
        total, prepared = self.open(source, lambda page: page.js(counts))
        self.assertGreater(total, 0)
        self.assertEqual(prepared, total, "every URDF mesh, primitives included, goes through mesh setup")

    def test_continuous_joint_slider_shows_values_past_pi(self) -> None:
        spin = ('<link name="wheel"><visual><geometry><cylinder radius="0.02" length="0.01"/></geometry></visual></link>'
                '<joint name="spin" type="continuous"><parent link="tip"/><child link="wheel"/><axis xyz="0 0 1"/></joint>')
        source = self.robot_spec("spin", _chain_urdf(extra_joint=spin), jointValues={"spin": 4.0})
        slider = ("(()=>{const i=[...window.__h.panel('joints',0).querySelectorAll('input[type=range]')]"
                  ".find(i=>i.parentElement.querySelector('label').textContent==='spin');"
                  "return [Number(i.value),i.parentElement.querySelector('output').textContent,Number(i.min),Number(i.max)]})()")
        value, text, low, high = self.open(source, lambda page: page.js(slider))
        self.assertAlmostEqual(value, 4.0, places=9)
        self.assertEqual(text, "4.000")
        self.assertLessEqual(low, -math.pi)
        self.assertGreaterEqual(high, 4.0)

    def test_fit_ignores_hidden_collision_geometry(self) -> None:
        collision = '<collision><geometry><box size="2 2 2"/></geometry></collision>'
        source = self.robot_spec("collider", _chain_urdf(collision=collision))
        hidden = "window.__h.rr(0).assets.robot.capabilities.layers.collision.map(o=>o.visible)"
        result = self.open(source, lambda page: [math.dist(page.view()["position"], page.view()["target"]), page.js(hidden)])
        self.assertEqual(result[1], [False])
        self.assertLess(result[0], 1.0, "fit framed the hidden 2 m collision box")

    def test_urdf_asset_joins_its_layer(self) -> None:
        source = self.robot_spec("layered", _chain_urdf(), asset={"layer": "robot"},
                                 layers=[{"id": "robot", "label": "Robot", "visible": False}])
        shown = "window.__h.rr(0).assets.robot.root.visible"

        def toggle(page: Page) -> list:
            before = page.js(shown)
            page.toggle_layer("robot")
            return [before, page.js(shown)]
        self.assertEqual(self.open(source, toggle), [False, True])

    def test_robot_over_file_url_refuses_instead_of_claiming_ready(self) -> None:
        glb_with_color(self.root / "body.glb", (200, 30, 50, 255))
        source = self.robot_spec("meshed", '<robot name="meshed"><link name="body"><visual><geometry>'
                                           '<mesh filename="body.glb"/></geometry></visual></link></robot>')
        output = self.root / "out-meshed"
        build(source, output)
        verdict = open_page(output, size=(800, 600), file_url=True).verdict
        codes = [item["code"] for item in verdict["diagnostics"]]
        self.assertFalse(verdict["ready"])
        self.assertEqual(verdict["error"], "BROWSER_RESOURCE_BLOCKED")
        self.assertEqual(codes[0], "BROWSER_RESOURCE_BLOCKED", "the launch warning comes first")
        self.assertNotIn("MOD_HOOK_FAILED", codes, "a refusal stops the viewer, it is not a mod failure")

    def test_face_clicks_toggle_and_free_the_overlay(self) -> None:
        brep_box_glb(self.root / "part.glb")
        source = self.spec("faces", {"schemaVersion": 1, "lens": "faces", "assets": [{"id": "part", "path": "part.glb"}]})
        patch = ("(()=>{const T=window.__h.rr(0).THREE;window.__freed={geometry:0,material:0};"
                 "const g=T.BufferGeometry.prototype.dispose;T.BufferGeometry.prototype.dispose=function(){window.__freed.geometry++;return g.call(this)};"
                 "const m=T.Material.prototype.dispose;T.Material.prototype.dispose=function(){window.__freed.material++;return m.call(this)};})()")

        def script(page: Page) -> dict:
            page.js(patch)
            left, top, width, height = page.canvas_rect()
            # Five clicks on one face: select, clear, select, clear, select.
            for _ in range(5):
                page.click(left + width / 2, top + height / 2)
                page.tick()
            selected = page.js("window.__h.rr(0).parts.named('face-selection').length")
            return {"freed": page.js("window.__freed"), "overlays": selected, "card": (page.panel_model("inspect") or {}).get("kind") == "face"}

        result = self.open(source, script)
        self.assertTrue(result["card"], "the click must land on a B-rep face")
        self.assertEqual(result["overlays"], 1)
        self.assertGreaterEqual(result["freed"]["geometry"], 4, "the wash and border geometry of each cleared face")
        self.assertGreaterEqual(result["freed"]["material"], 8, "wash, border and both arrow materials per cleared face")

    def test_highlight_note_lists_the_highlight(self) -> None:
        box = {"id": "box", "primitive": {"type": "box", "size": [0.2, 0.2, 0.2]}}
        other = {"id": "other", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "pose": {"position": [0.5, 0, 0]}}
        # Sphere framing puts the orbit target exactly on the part's centre (an outline focus
        # centres its projected outline instead), so the row's target is checked to the micrometre.
        source = self.spec("noted", {"schemaVersion": 1, "assets": [box, other], "views": {"fit": {"mode": "sphere"}},
                                     "highlights": [{"target": "other", "color": "#ef4444", "note": "Pinch zone"}, {"target": "box"}]})
        legend = ("(()=>{const p=window.__h.panel('highlights',0);if(!p)return null;"
                  "const target=()=>window.__h.rr(0).controls.target.toArray();const before=target();"
                  "const rows=[...p.querySelectorAll('button')];rows[0].click();"
                  "return {rows:rows.map(b=>[b.textContent,b.title]),before,after:target()}})()")
        result = self.open(source, lambda page: page.js(legend))
        self.assertIsNotNone(result, "a highlight with a note appears in the Highlights panel")
        self.assertEqual(result["rows"], [["Pinch zone", "other"]])
        self.assertAlmostEqual(result["after"][0], 0.5, places=6)
        plain = self.spec("plain", {"schemaVersion": 1, "assets": [box], "highlights": [{"target": "box"}]})
        self.assertIsNone(self.open(plain, lambda page: page.js(legend)))

    def open(self, source: Path, script: "callable", width: int = 1000, height: int = 700) -> object:
        """Open a spec file's viewer through the shared harness and run `script(page)` on it."""
        page = viewer(json.loads(source.read_text(encoding="utf-8")), source.parent, size=(width, height))
        self.assertTrue(page.ready, page.verdict)
        result = script(page)
        self.assertEqual(page.errors, [])
        return result

    @unittest.skipUnless(HAVE_OCP, "cadquery-ocp is not installed")
    def test_every_drawn_step_mesh_picks_its_own_faces(self) -> None:
        """Each drawn primitive, instanced ones too, binds the face record of the primitive it draws:
        a click on the housing's red top names face 5 of the housing, a pin's top a pin plane."""
        write_multibody_step(self.root / "rig.step")
        source = self.spec("rig", {
            "schemaVersion": 1, "lens": "faces", "assets": [{"id": "rig", "path": "rig.step", "upAxis": "Z"}],
            "views": [{"id": "above", "position": [0.02, 0.2, -0.2], "target": [0.02, 0.02, -0.015], "fov": 30}]})

        def script(page: Page) -> dict:
            bound = page.js("window.__h.rr(0).assets.rig.capabilities.brep.meshes.length")
            page.click_world([0.02, 0.02, -0.015])
            housing = page.state("selection", "face")
            page.click_world([0.03, 0.05, -0.015])
            pin = page.state("selection", "face")
            return {"bound": bound, "housing": housing, "pin": pin, "diagnostics": page.diagnostics()}

        result = self.open(source, script)
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(result["bound"], 5, "housing (two colours), two pins, one ball")
        self.assertEqual((result["housing"]["mesh"], result["housing"]["index"]), ("housing", HOUSING_RED_FACE))
        self.assertEqual(result["pin"]["mesh"], "pin")

    def test_joint_tracks_drive_the_robot_through_the_timeline(self) -> None:
        source = write_example(self.root / "example")
        state = robot_eval("{spin:r.joints.output_spin.jointValue[0],slide:r.joints.carriage_slide.jointValue[0],"
                           "x:r.links.output.getWorldPosition(new r.position.constructor()).x}")

        def script(page: Page) -> dict:
            result = {"duration": page.js("window.__h.rr(0).time.duration"), "diagnostics": page.diagnostics()}
            for time in (0, 1, 2, 3.5, 1):
                page.js(f"window.__h.rr(0).time.set({time})")
                result.setdefault("samples", []).append(page.js(state))
            return result

        result = self.open(source, script)
        self.assertEqual(result["diagnostics"], [])
        self.assertAlmostEqual(result["duration"], 4.0)
        at0, at1, at2, at35, again = result["samples"]
        self.assertAlmostEqual(at0["spin"], 0)
        self.assertAlmostEqual(at1["spin"], math.pi, places=6)
        self.assertAlmostEqual(at1["slide"], 0.02, places=6)
        self.assertAlmostEqual(at2["slide"], 0.04, places=6)
        self.assertAlmostEqual(at35["spin"], 3.5 * math.pi, places=6)
        self.assertAlmostEqual(at2["x"] - at0["x"], 0.04, places=6)
        self.assertEqual(again, at1, "scrubbing back reproduces the same joint values")

    def test_exact_camera_presets(self) -> None:
        orbit = {"id": "orbit", "orbit": {"azimuth": 30, "elevation": 20, "fit": 0.5, "frameRadius": 0.5}, "fov": 30, "aspect": 1.5}
        tilted = {"id": "tilted", "position": [1, 0.5, 0], "target": [0, 0.1, 0], "up": [0, 0, 1], "fov": 50}

        def camera(page: Page) -> dict:
            view = page.view()
            return {key: view[key] for key in ("position", "up", "fov", "near", "far", "target")}

        def script(page: Page) -> dict:
            views = {"initial": camera(page)}
            page.chrome.viewport(700, 700)
            page.settle()
            views["resized"] = camera(page)
            page.choose("views", "preset", "tilted")
            views["tilted"] = camera(page)
            page.choose("views", "preset", "orbit")
            views["again"] = camera(page)
            return views

        big = {"schemaVersion": 1, "assets": [{"id": "box", "primitive": {"type": "box", "size": [0.2, 0.2, 0.2]}, "pose": {"position": [0, 0.1, 0]}}],
               "views": [orbit, tilted]}
        views = self.open(self.spec("big", big), script)
        centre = [0, 0.1, 0]
        distance = 0.5 / (0.5 * math.tan(math.radians(15)))
        azimuth, elevation = math.radians(30), math.radians(20)
        expected = [centre[0] + distance * math.cos(elevation) * math.cos(azimuth), centre[1] + distance * math.sin(elevation),
                    centre[2] - distance * math.cos(elevation) * math.sin(azimuth)]
        initial = views["initial"]
        for actual, wanted in zip(initial["position"], expected):
            self.assertAlmostEqual(actual, wanted, places=5)
        for actual, wanted in zip(initial["target"], centre):
            self.assertAlmostEqual(actual, wanted, places=6)
        self.assertEqual(initial["fov"], 30)
        self.assertTrue(0 < initial["near"] < math.dist(initial["position"], centre) < initial["far"], initial)
        self.assertEqual(views["resized"]["position"], initial["position"], "a resize never moves the camera")
        tilted_view = views["tilted"]
        self.assertEqual([round(v, 6) for v in tilted_view["position"]], [1, 0.5, 0])
        self.assertEqual([round(v, 6) for v in tilted_view["up"]], [0, 0, 1])
        self.assertEqual(tilted_view["fov"], 50)
        self.assertTrue(0 < tilted_view["near"] < math.dist(tilted_view["position"], centre) < tilted_view["far"], tilted_view)
        again = views["again"]
        self.assertEqual([round(v, 6) for v in again["up"]], [0, 1, 0])
        for actual, wanted in zip(again["position"], expected):
            self.assertAlmostEqual(actual, wanted, places=5)
        # A shared frameRadius and target give smaller content the very same framing.
        small = {**big, "assets": [{"id": "box", "primitive": {"type": "box", "size": [0.05, 0.05, 0.05]}, "pose": {"position": [0, 0.1, 0]}}],
                 "views": [{**orbit, "target": centre}]}
        shared = self.open(self.spec("small", small), camera)
        for actual, wanted in zip(shared["position"], expected):
            self.assertAlmostEqual(actual, wanted, places=5)

    def test_unreadable_spec_and_nonpositive_primitives_are_refused_by_validation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-load-") as temporary:
            root = Path(temporary)
            folder = root / "a-folder.json"
            folder.mkdir()
            binary = root / "binary.json"
            binary.write_bytes(b"\xff\xfe\x00{")
            for path in (folder, binary):
                with self.subTest(path=path.name), self.assertRaises(RenderRefusal):
                    load_json(path)
        for primitive in ({"type": "box", "size": [1, 0, 1]}, {"type": "sphere", "radius": -1},
                          {"type": "cylinder", "radius": 1, "height": 0}):
            with self.subTest(primitive=primitive), self.assertRaises(RenderRefusal):
                validate_spec({"schemaVersion": 1, "assets": [{"id": "p", "primitive": primitive}]})

if __name__ == "__main__":
    unittest.main(verbosity=2)
