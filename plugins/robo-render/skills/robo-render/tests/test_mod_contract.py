#!/usr/bin/env python3
"""Mod API 1 contract: manifests, packaging, and the browser bus semantics every mod relies on.

Runs every built-in mod plus two sample user mods (tests/fixtures/mods/callouts, a label
replacement, and tests/fixtures/mods/clip, a clip plane with its own config schema), and two
probe mods that exercise replace, rewrite-input, adjust-result, error isolation, single-use next,
ordering, pane scoping and mod-owned events. The opt-in section and viewcube mods, the stage's CAD ground
and the labels mod are held to their own documented behaviour on purpose-built scenes, and the
pane camera (camera.create, camera.replaced, orthographic presets and projection swaps) through
every mod that draws or picks with it. Sphere and outline fits (with what a section cut leaves out
of them), per-part opacity and colour, section cap contrast and hatching, and clean cuts through
faces that lie in the cut plane are measured on screen.
No two surfaces tie in depth (z-fighting): every scene a test opens is held to the harness's
depth-tie lint at its opening view, and every built-in style, a floor, a section cut through faces
lying in its plane and the face and frame overlays from above, grazing, below and orthographic;
depth roles and the clip planes the core fits each tick are held to what references/mods.md says.
Notices stay behind the status chip, the component tree is held to the hierarchy, interactions
and budget it promises, and selection (faces, components, tree rows) clears the way a CAD
application's does.

Every page is opened and read through tests/harness.py: one pooled Chrome, each scene built once,
frames drawn on request, and assertions through the mod API, state, events and the page hooks
references/mods.md lists.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "mods"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import mods  # noqa: E402
from build_viewer import build  # noqa: E402
from errors import RenderRefusal  # noqa: E402
from harness import (Page, box, brep_box_glb, build_scene, decode_png, make_mod, open_page,  # noqa: E402
                     requires_chrome, viewer, workdir, write)
from headless import ChromeError  # noqa: E402
from scene_spec import validate_spec  # noqa: E402

# Documented in references/mods.md: viewcube moves and the Joints panel's Reset ease along a cubic
# ease-in-out, the cube's over 350 ms and the Reset over 450 ms.
TWEEN_MS = 350
RESET_MS = 450


def ease(t: float) -> float:
    return 4 * t ** 3 if t < 0.5 else 1 - (-2 * t + 2) ** 3 / 2


def unit(vector: list[float]) -> list[float]:
    length = sum(v * v for v in vector) ** 0.5
    return [v / length for v in vector]


def dot(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b))


def angle(a: list[float], b: list[float]) -> float:
    return math.acos(max(-1.0, min(1.0, dot(unit(a), unit(b)))))


def rounded(values: list[float], places: int = 5) -> list[float]:
    return [round(value, places) for value in values]


def reddish(rgb: list[int]) -> bool:
    return rgb[0] > 40 and rgb[0] > 1.8 * rgb[1] and rgb[0] > 1.8 * rgb[2]


def greenish(rgb: list[int]) -> bool:
    return rgb[1] > 40 and rgb[1] > 1.5 * rgb[0] and rgb[1] > 1.5 * rgb[2]


def lightness(rgb: list[float], linear: bool = False) -> float:
    """CIELAB L* of an 8-bit colour (sRGB-encoded, or linear when `linear`)."""
    channels = [value / 255 for value in rgb]
    if not linear:
        channels = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    y = 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]
    f = y ** (1 / 3) if y > (6 / 29) ** 3 else y / (3 * (6 / 29) ** 2) + 4 / 29
    return 116 * f - 16


def assertBuiltinsInPlace(test: unittest.TestCase, stack: list[str], style: str) -> None:
    """The built-ins a page loaded keep the default stack's order, and every one of them loads
    except the styles the spec did not name."""
    order = [mod.name for mod in mods.resolve({}, ROOT)]
    loaded = [name for name in stack if name in order]
    test.assertEqual(loaded, [name for name in order if name in loaded], "built-ins keep their stack order")
    test.assertLessEqual(set(order) - set(loaded), set(mods.BUILTIN_STYLES) - {style}, "only styles the spec did not name stay out")
    test.assertIn(style, loaded)


def framed_share(box_: dict) -> float:
    """The larger of the content's width and height shares of the view."""
    return max((box_["right"] - box_["left"]) / box_["width"], (box_["bottom"] - box_["top"]) / box_["height"])


class ManifestAndPackagingTests(unittest.TestCase):
    def test_core_event_list_matches_browser_core(self) -> None:
        core = (ROOT / "assets" / "robo-render-core.js").read_text(encoding="utf-8")
        block = core[core.index("const EVENTS = Object.freeze({"):core.index("});", core.index("const EVENTS"))]
        self.assertEqual(sorted(re.findall(r"'([a-z.]+)':", block)), sorted(mods.CORE_EVENTS))
        self.assertEqual(len(mods.CORE_EVENTS), 21)

    def test_every_builtin_validates(self) -> None:
        names = sorted(path.name for path in (ROOT / "mods").iterdir() if path.is_dir())
        self.assertEqual(names, sorted(mods.DEFAULT_BUILTINS + mods.OPT_IN_BUILTINS))
        for name in names:
            with self.subTest(mod=name):
                mod = mods.load_mod(ROOT / "mods" / name, builtin=True)
                self.assertTrue(mod.hooks or "tokens" in mod.manifest, f"{name} hooks nothing and sets no tokens")

    def test_default_stack_order_respects_after(self) -> None:
        stack = [mod.name for mod in mods.resolve({}, ROOT)]
        self.assertEqual(len(stack), len(mods.DEFAULT_BUILTINS))
        for mod in mods.resolve({}, ROOT):
            for below in mod.manifest.get("after", []):
                self.assertLess(stack.index(below), stack.index(mod.name), f"{mod.name} must sit above {below}")
        self.assertEqual(stack[-5:-3], ["ui", "capture"])  # capture mode replaces the page chrome's root
        self.assertEqual(stack[-3:], [mods.DEFAULT_STYLE, *mods.DEFAULT_LOOK])  # the look sits on top

    def test_sample_mods_validate(self) -> None:
        clip = mods.load_mod(FIXTURES / "clip")
        self.assertIsNotNone(clip.schema)
        self.assertIn("clip.change", clip.emits)
        section = mods.load_mod(ROOT / "mods" / "section", builtin=True)
        self.assertIsNotNone(section.schema)
        self.assertIn("section.change", section.emits)
        self.assertIsNotNone(mods.load_mod(ROOT / "mods" / "labels", builtin=True).schema)
        callouts = mods.load_mod(FIXTURES / "callouts")
        self.assertEqual(callouts.hooks, ["label.create", "labels.layout"])

    def test_wrapped_module_is_a_classic_script(self) -> None:
        wrapped = mods.wrapped_source(mods.load_mod(FIXTURES / "clip"))
        self.assertTrue(wrapped.startswith('RoboRender.define("clip", function () {'))
        self.assertNotIn("export function", wrapped)

    def test_manifest_and_module_refusals(self) -> None:
        cases = {
            "api": ("export function register(on) {}\n", {"api": 2}),
            "import": ("import x from './x.js';\nexport function register(on) {}\n", None),
            "noregister": ("export function setup(on) {}\n", None),
            "typo": ("export function register(on) { on('scene.buid', (rr, e, next) => next(e)); }\n", None),
            "foreign": ("export function register(on) { on('ready', (rr, e, next) => { rr.emit('section.change', {}); return next(e); }); }\n", None),
            "unknownkey": ("export function register(on) {}\n", {"color": "red"}),
        }
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for name, (source, manifest) in cases.items():
                with self.subTest(case=name), self.assertRaises(RenderRefusal) as caught:
                    mods.load_mod(make_mod(root, name, source, manifest))
                self.assertEqual(caught.exception.code, "MOD_INVALID")
            misnamed = make_mod(root, "folder", "export function register(on) {}\n", {"name": "other"})
            with self.assertRaises(RenderRefusal):
                mods.load_mod(misnamed)

    def test_config_schema_unknown_keys_and_resolution_refusals(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = {"schemaVersion": 1, "assets": [box("a", 0.1, 0)], "mods": [str(FIXTURES / "clip")]}
            ok = write(root / "ok.json", {**base, "clip": {"normal": [0, 1, 0], "offset": 0.02}})
            emitted = build(ok, root / "out-ok")
            self.assertEqual(emitted["clip"], {"normal": [0, 1, 0], "offset": 0.02})
            self.assertTrue((root / "out-ok" / "assets" / "mods" / "clip" / "schema.json").is_file())
            self.assertEqual(emitted["mods"][-1]["name"], "clip")
            sectioned = {**base, "mods": ["section"], "section": {"normal": [0, 0, 1], "offset": 0.02, "caps": True}}
            emitted = build(write(root / "section.json", sectioned), root / "out-section")
            self.assertEqual(emitted["mods"][-1], {"name": "section", "api": 1, "builtin": True, "style": False,
                                                   "script": "assets/mods/section/mod.js"})
            label = {"target": "a", "text": "A"}
            refusals = {
                "bad-config": ({**base, "clip": {"normal": "up"}}, "SPEC_INVALID"),
                "extra-config": ({**base, "clip": {"normal": [0, 1, 0], "depth": 1}}, "SPEC_INVALID"),
                "section-normal": ({**sectioned, "section": {"normal": [0, 1]}}, "SPEC_INVALID"),
                "section-extra": ({**sectioned, "section": {"normal": [0, 1, 0], "plane": 1}}, "SPEC_INVALID"),
                "section-color": ({**sectioned, "section": {"capColor": "red"}}, "SPEC_INVALID"),
                "section-not-listed": ({**base, "section": {"normal": [0, 1, 0]}}, "SPEC_INVALID"),
                "label-priority": ({**base, "labels": [{**label, "priority": "high"}]}, "SPEC_INVALID"),
                "label-occluded": ({**base, "labels": [{**label, "occluded": "fade"}]}, "SPEC_INVALID"),
                "label-side": ({**base, "labels": [{**label, "side": "top"}]}, "SPEC_INVALID"),
                "unknown-key": ({**base, "sektion": {}}, "SPEC_INVALID"),
                "missing-mod": ({**base, "mods": ["no-such-mod"]}, "MOD_NOT_FOUND"),
                "bad-disable": ({**base, "mods": ["-no-such-mod"]}, "SPEC_INVALID"),
                "no-style": ({**base, "style": "neon"}, "SPEC_INVALID"),
                "disabled-style": ({**base, "style": "warm", "mods": ["-warm"]}, "SPEC_INVALID"),
            }
            for name, (spec, code) in refusals.items():
                with self.subTest(case=name), self.assertRaises(RenderRefusal) as caught:
                    build(write(root / f"{name}.json", spec), root / f"out-{name}")
                self.assertEqual(caught.exception.code, code)
            with self.assertRaises(RenderRefusal):
                validate_spec({**base, "sektion": {}})
            write(root / "panel.json", {"schemaVersion": 1, "assets": [box("a", 0.1, 0)], "mods": ["-labels"]})
            compare = write(root / "compare.json", {"schemaVersion": 1, "compare": [
                {"id": "l", "spec": "panel.json"}, {"id": "r", "spec": "panel.json"}]})
            with self.assertRaises(RenderRefusal) as caught:
                build(compare, root / "out-compare")
            self.assertIn("mods", caught.exception.reason)

    def test_a_style_sets_every_token_or_extends_one(self) -> None:
        # A misspelt token, a style that leaves tokens unset, and an `extends` that names no style are
        # refused at build, naming the token and listing the valid ones; a style that extends another
        # and lists only what it overrides builds, with the tokens it inherits.
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            neutral = json.loads((ROOT / "mods" / "neutral" / "mod.json").read_text(encoding="utf-8"))["tokens"]
            cases = {
                "misspelt": ({"extends": "neutral", "tokens": {"scene": {"pallete": ["#ff0000"]}}}, "STYLE_TOKEN_UNKNOWN", ["'pallete'", "palette, roughness"]),
                "unknown-ui": ({"extends": "neutral", "tokens": {"ui": {"--backdrop": "#000000"}}}, "STYLE_TOKEN_UNKNOWN", ["'--backdrop'", "--bg"]),
                "unknown-group": ({"extends": "neutral", "tokens": {"lights": {}}}, "STYLE_TOKEN_UNKNOWN", ["'lights'", "ui, scene, stage"]),
                "nothing": ({}, "STYLE_INCOMPLETE", ["--bg", '"extends"']),
                "no-palette": ({"tokens": {**neutral, "scene": {k: v for k, v in neutral["scene"].items() if k != "palette"}}},
                               "STYLE_INCOMPLETE", ["palette"]),
                "no-base": ({"extends": "plain", "tokens": {}}, "STYLE_INVALID", ["'plain'"]),
            }
            base = {"schemaVersion": 1, "assets": [box("a", 0.1, 0)]}
            for name, (manifest, code, words) in cases.items():
                with self.subTest(case=name), self.assertRaises(RenderRefusal) as caught:
                    style = make_mod(root, f"style-{name}", "export function register(on) {}\n", {"style": True, **manifest})
                    build(write(root / f"{name}.json", {**base, "style": style.name, "mods": [str(style)]}), root / f"out-{name}")
                self.assertEqual(caught.exception.code, code)
                for word in words:
                    self.assertIn(word, caught.exception.reason + caught.exception.remedy)
            style = make_mod(root, "teal", "export function register(on) {}\n",
                             {"style": True, "extends": "warm", "tokens": {"scene": {"sceneAccent": "#00aaaa"}}})
            emitted = build(write(root / "teal.json", {**base, "style": "teal", "mods": [str(style)]}), root / "out-teal")
            tokens = next(mod["tokens"] for mod in emitted["mods"] if mod["name"] == "teal")
            warm = json.loads((ROOT / "mods" / "warm" / "mod.json").read_text(encoding="utf-8"))["tokens"]
            self.assertEqual(tokens["scene"], {**warm["scene"], "sceneAccent": "#00aaaa"})
            self.assertEqual((tokens["ui"], tokens["stage"]), (warm["ui"], warm["stage"]))
            cad = next(mod for mod in mods.resolve({"style": "cad"}, root) if mod.name == "cad")
            self.assertEqual(cad.tokens["ui"], neutral["ui"], "cad extends neutral")
            self.assertEqual((cad.tokens["scene"]["palette"], cad.tokens["stage"]["lights"]), ("model", "view"))

    def test_builtin_spec_keys_are_owned_by_their_mods(self) -> None:
        for name in ("highlights", "labels", "layers", "views", "appearance"):
            with self.subTest(mod=name):
                self.assertIsNotNone(mods.load_mod(ROOT / "mods" / name, builtin=True).schema)
                self.assertNotIn(name, mods.CORE_SPEC_KEYS)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            base = {"schemaVersion": 1, "assets": [box("a", 0.1, 0)]}
            # A replacement labels mod owns the key: its shape and schema, not the built-in's.
            replacement = make_mod(root, "labels", "export function register(on) { on('label.create', () => null); }\n")
            write(replacement / "schema.json", {"type": "object", "required": ["mode"], "properties": {"mode": {"enum": ["callouts"]}}})
            own = write(root / "own.json", {**base, "mods": [str(replacement)], "labels": {"mode": "callouts"}})
            self.assertEqual(build(own, root / "out-own")["labels"], {"mode": "callouts"})
            with self.assertRaises(RenderRefusal) as caught:
                build(write(root / "own-bad.json", {**base, "mods": [str(replacement)], "labels": {"mode": "tags"}}), root / "out-bad")
            self.assertIn("labels/schema.json", caught.exception.remedy)
            refusals = {
                "disabled-owner": {**base, "mods": ["-labels"], "labels": [{"target": "a", "text": "A"}]},
                "unknown-target": {**base, "labels": [{"target": "nope", "text": "A"}]},
                "unsafe-target": {**base, "highlights": [{"target": "a/../b"}]},
                "duplicate-layer": {**base, "layers": [{"id": "v"}, {"id": "v"}]},
                "bad-color": {**base, "highlights": [{"target": "a", "color": "red"}]},
                "bad-camera-id": {**base, "views": [{"id": "1st", "position": [1, 1, 1]}]},
            }
            for case, source in refusals.items():
                with self.subTest(case=case), self.assertRaises(RenderRefusal) as caught:
                    validate_spec(source)
                self.assertEqual(caught.exception.code, "SPEC_INVALID")
            filled = validate_spec({**base, "highlights": [{"target": "a"}], "layers": [{"id": "v"}]})
            self.assertEqual(filled["highlights"][0]["color"], "#ef4444")
            self.assertIs(filled["layers"][0]["visible"], True)
            self.assertEqual(filled["labels"], [])
            self.assertNotIn("labels", validate_spec({**base, "mods": ["-labels"]}))

    def test_mods_test_keeps_a_builtin_at_its_stack_position(self) -> None:
        labels = mods.load_mod(ROOT / "mods" / "labels", builtin=mods.is_builtin(ROOT / "mods" / "labels"))
        self.assertTrue(labels.builtin)
        self.assertEqual(mods.fixture_entries(["./x", "-labels"], labels), ["./x"])
        stack = [mod.name for mod in mods.resolve({"mods": mods.fixture_entries([], labels)}, ROOT)]
        self.assertEqual(stack, [mod.name for mod in mods.resolve({}, ROOT)])
        callouts = mods.load_mod(FIXTURES / "callouts", builtin=mods.is_builtin(FIXTURES / "callouts"))
        self.assertEqual(mods.fixture_entries(["-labels"], callouts), ["-labels", str(callouts.directory)])

    def test_disable_and_replace_builtins(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            stack = [mod.name for mod in mods.resolve({"mods": ["-labels", "-dark"]}, root)]
            self.assertNotIn("labels", stack)
            self.assertNotIn("dark", stack)
            self.assertNotIn("section", stack, "section is opt-in")
            listed = mods.resolve({"mods": ["section"]}, root)[-1]
            self.assertEqual((listed.name, listed.builtin), ("section", True))
            with self.assertRaises(RenderRefusal):
                mods.resolve({"mods": ["-section"]}, root)
            replacement = make_mod(root, "labels", "export function register(on) { on('label.create', () => null); }\n")
            stack = mods.resolve({"mods": [str(replacement)]}, root)
            self.assertEqual([mod.name for mod in stack].count("labels"), 1)
            self.assertEqual(stack[-1].directory, replacement.resolve())
            style = make_mod(root, "neutral", "export function register(on) {}\n", {"style": True, "extends": "warm"})
            spec = write(root / "styled.json", {"schemaVersion": 1, "style": "neutral", "assets": [box("a", 0.1, 0)], "mods": [str(style)]})
            self.assertEqual(build(spec, root / "out-styled")["style"], "neutral")

    def test_a_mod_ships_only_what_the_viewer_needs(self) -> None:
        """mod.json, schema.json, the module and the declared `files` ship; nothing else in the folder
        does, a link is refused by name wherever it sits on a shipped path, and a shipped text file
        that names a path of this machine is refused."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = write(root / "outside" / "secret.txt", "build-machine secret")
            base = {"schemaVersion": 1, "assets": [box("a", 0.1, 0)]}
            source = "export function register(on) { on('ready', () => {}); }\n"

            def built(name: str, manifest: dict | None = None, extra=None) -> Path:
                folder = make_mod(root, name, source, manifest)
                write(folder / "schema.json", {"type": "object"})
                if extra:
                    extra(folder)
                output = root / f"out-{name}"
                build(write(root / f"{name}.json", {**base, "mods": [str(folder)]}), output)
                return output / "assets" / "mods" / name

            def tree(folder: Path) -> list[str]:
                return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*") if path.is_file())

            def clutter(folder: Path) -> None:
                (folder / "link.txt").symlink_to(outside)
                write(folder / "notes.md", "drafts")
                write(folder / "data" / "table.csv", "a,b\n")
                write(folder / "data" / "deep" / "more.csv", "c\n")

            self.assertEqual(tree(built("plain", extra=clutter)), ["mod.js", "mod.json", "schema.json"])
            self.assertEqual(tree(built("declared", {"files": ["data"]}, extra=clutter)),
                             ["data/deep/more.csv", "data/table.csv", "mod.js", "mod.json", "schema.json"])
            self.assertEqual(built("one", {"files": ["data/table.csv"]}, extra=clutter).joinpath("data/table.csv").read_text(), "a,b\n")

            def linked_folder(folder: Path) -> None:
                (folder / "data").mkdir()
                (folder / "data" / "inner").symlink_to(outside.parent, target_is_directory=True)

            def linked_module(folder: Path) -> None:
                real = write(root / "outside" / "real.js", source)
                (folder / "mod.js").unlink()
                (folder / "mod.js").symlink_to(real)

            def leaky(folder: Path) -> None:
                write(folder / "data" / "config.json", {"from": str(Path.home() / "projects" / "x.step")})

            refusals = {
                "link-declared": ({"files": ["link.txt"]}, clutter, "link.txt"),
                "link-inside": ({"files": ["data"]}, linked_folder, "data/inner"),
                "link-module": (None, linked_module, "mod.js"),
                "missing-declared": ({"files": ["nope.csv"]}, None, "nope.csv"),
                "outside-declared": ({"files": ["../outside/secret.txt"]}, None, "files"),
                "absolute-declared": ({"files": [str(outside)]}, None, "files"),
                "leaky-file": ({"files": ["data"]}, leaky, "data/config.json"),
            }
            for name, (manifest, extra, words) in refusals.items():
                with self.subTest(case=name), self.assertRaises(RenderRefusal) as caught:
                    built(name, manifest, extra)
                self.assertEqual(caught.exception.code, "MOD_INVALID")
                self.assertIn(words, caught.exception.reason)
            leaky_module = make_mod(root, "leaky-module", f"// {Path.home() / 'models'}\n{source}")
            with self.assertRaises(RenderRefusal) as caught:
                build(write(root / "leaky-module.json", {**base, "mods": [str(leaky_module)]}), root / "out-leaky-module")
            self.assertEqual((caught.exception.code, caught.exception.stage), ("MOD_INVALID", "privacy-check"))
            self.assertIn("leaky-module: mod.js", caught.exception.reason)
            self.assertFalse(any((root / "out-plain").rglob("secret.txt")))




@requires_chrome
class BrowserContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        root = workdir("contract")
        write(root / "left.json", {
            "schemaVersion": 1, "title": "Left", "style": "warm", "assets": [box("a", 0.1, -0.1, "#94a3b8"), box("b", 0.08, 0.1)],
            "labels": [{"target": "a", "text": "Alpha"}],
            "views": [{"id": "view", "position": [0.5, 0.4, 0.5], "target": [0, 0.05, 0]}],
        })
        write(root / "right.json", {
            "schemaVersion": 1, "title": "Right", "style": "warm", "assets": [box("a", 0.1, -0.1, "#94a3b8"), box("c", 0.06, 0.1)],
            "labels": [{"target": "c", "text": "Gamma"}], "clip": {"normal": [1, 0, 0], "offset": 0},
            "views": [{"id": "view", "position": [0.5, 0.4, 0.5], "target": [0, 0.05, 0], "fov": 30}],
        })
        page = viewer({
            "schemaVersion": 1, "title": "Contract", "style": "warm",
            "mods": [str(FIXTURES / name) for name in ("probe-low", "clip", "callouts", "probe")],
            "clip": {"normal": [0, -1, 0], "offset": 0.05},
            "compare": [{"id": "left", "title": "Left", "spec": "left.json"}, {"id": "right", "title": "Right", "spec": "right.json"}],
        }, root, size=(1280, 800))
        cls.verdict = page.verdict
        left, top, width, height = page.canvas_rect(0)
        page.hover(left + width / 2, top + height / 2)
        page.settle()
        cls.loadCameraEvents = page.js("window.__contract.cameraEvents.slice()")
        camera = lambda view: {"position": rounded(view["position"]), "fov": view["fov"]}  # noqa: E731
        cls.before_drag = [camera(page.view(i)) for i in (0, 1)]
        cls.clips = [[page.view(i)[key] for key in ("near", "far")] for i in (0, 1)]
        page.drag(0)
        page.settle()
        cls.after_drag = [camera(page.view(i)) for i in (0, 1)]
        cls.announced = page.announced(0)
        cls.log = page.js("window.__contract")
        cls.diagnostics = page.diagnostics()
        cls.dom = page.js(
            "({callouts:[...document.querySelectorAll('.callout')].map(c=>[c.textContent,c.style.left!=='']),"
            " labelCreates: window.__h.H.labelCreates || 0,"
            " clip:[0,1].map(i=>window.__h.meshes(i).map(m=>(m.material.clippingPlanes||[]).map(p=>p.normal.toArray()))),"
            " bColor:(m=>[m.material.type,m.material.color.getHexString()])(window.__h.meshes(0,'b')[0])})")
        cls.dom["clipPanel"] = page.panel_text("clip", 0)
        cls.errors = page.errors

    def test_the_viewer_stands_with_every_mod_keeping_the_contract(self) -> None:
        self.assertTrue(self.verdict["ready"], self.verdict)
        self.assertIsNone(self.verdict["error"])
        self.assertEqual(self.diagnostics, [])
        self.assertEqual(self.log["lights"], [3, 3])
        self.assertEqual(self.dom["bColor"][0], "MeshStandardMaterial")

    def test_replace_adjust_and_rewrite(self) -> None:
        self.assertEqual(self.dom["labelCreates"], 0, "callouts replaced label.create without calling next")
        self.assertEqual(sorted(text for text, _ in self.dom["callouts"]), ["Alpha", "Gamma"])
        self.assertTrue(all(placed for _, placed in self.dom["callouts"]))
        self.assertEqual(self.log["exposure"], [0.77, 0.77])
        for position in self.log["cameraPositions"]:
            self.assertEqual([round(value, 3) for value in position], [0.9, 0.7, 0.9])

    def test_ordering(self) -> None:
        self.assertEqual(self.log["order"], ["probe", "probe-low"])
        stack = self.log["mods"]
        self.assertEqual(stack[-4:], ["probe-low", "clip", "callouts", "probe"])
        assertBuiltinsInPlace(self, stack, style="warm")
        self.assertLess(max(stack.index(name) for name in stack if name in mods.DEFAULT_BUILTINS), stack.index("probe-low"),
                        "listed mods sit above every built-in")

    def test_pane_scoping(self) -> None:
        self.assertIsNone(self.log["registerScope"])
        self.assertEqual(sorted(pane["id"] for pane in self.log["panes"]), ["left", "right"])
        titles = {pane["id"]: pane["title"] for pane in self.log["panes"]}
        self.assertEqual(titles, {"left": "Left", "right": "Right"})
        assets = {pane["id"]: pane["assets"] for pane in self.log["panes"]}
        self.assertEqual(assets, {"left": ["a", "b"], "right": ["a", "c"]})
        self.assertEqual(self.log["readyPanes"], ["left", "right"])
        self.assertEqual(self.log["marks"], ["left", "right"])
        self.assertTrue(self.log["viewerMark"])
        self.assertTrue(self.log["distinctScenes"])
        self.assertTrue(self.log["distinctRenderers"])

    def test_orbit_drags_are_not_camera_set_events(self) -> None:
        self.assertNotEqual(self.before_drag[0]["position"], self.after_drag[0]["position"], "the drag must orbit the left pane")
        reasons = {reason for _, reason in self.log["cameraEvents"]}
        self.assertNotIn("orbit", reasons)
        self.assertLessEqual(reasons, {"preset", "fit", "focus", "sync"})
        self.assertFalse([event for event in self.log["cameraEvents"] if event[0] == "left" and event[1] != "preset"],
                         "the dragged pane itself gets no camera.set")

    def test_compare_sync_waits_for_ready_and_carries_the_lens(self) -> None:
        # Each pane opens on its own preset; once both have, the first pane's view is shared.
        self.assertEqual(sorted(self.loadCameraEvents[:2]), [["left", "preset"], ["right", "preset"]],
                         "loading must not sync one pane's opening view onto the other")
        self.assertEqual(self.loadCameraEvents[2:], [["right", "sync"]])
        self.assertEqual(self.before_drag[1], self.before_drag[0], "the shared view carries position and fov")
        self.assertTrue(all(0 < near < far for near, far in self.clips), f"each pane fits its own clip planes: {self.clips}")
        self.assertEqual(self.before_drag[1]["fov"], 42)
        # After a drag the other pane holds the view the dragged pane last announced (its orbit
        # controls' change event): position and fov.
        left, right = self.after_drag
        announced = {**self.announced, "position": rounded(self.announced["position"])}
        self.assertEqual(right, {key: announced[key] for key in right}, "the other pane follows every orbit change")
        self.assertEqual(left["fov"], right["fov"])
        self.assertLess(max(abs(a - b) for a, b in zip(left["position"], right["position"])), 2e-3,
                        "what is left after the last change is below the orbit controls' change threshold")

    def test_rr_is_frozen_and_mod_events_are_namespaced(self) -> None:
        self.assertTrue(self.log["frozen"])
        self.assertEqual(self.log["foreignEmit"], "refused")

    def test_mod_config_and_mod_events(self) -> None:
        self.assertEqual(self.log["config"]["left"], {"normal": [0, -1, 0], "offset": 0.05})
        self.assertEqual(self.log["config"]["right"], {"normal": [1, 0, 0], "offset": 0})
        self.assertEqual(self.log["clip"]["left"], {"normal": [0, -1, 0], "offset": 0.05})
        self.assertEqual(self.log["clip"]["right"]["normal"], [1, 0, 0])
        self.assertTrue(self.dom["clip"][0] and all(planes == [[0, -1, 0]] for planes in self.dom["clip"][0]))
        self.assertTrue(self.dom["clip"][1] and all(planes == [[1, 0, 0]] for planes in self.dom["clip"][1]))
        self.assertIn("Clip", self.dom["clipPanel"])

    def test_no_uncaught_errors(self) -> None:
        self.assertEqual(self.errors, [])


@requires_chrome
class ModFilesTests(unittest.TestCase):
    """rr.mods.url names a file the mod declares in `files`, which the build shipped; a path the mod
    does not declare throws, naming the remedy, so the miss stops the viewer instead of a fetch
    failing quietly."""

    SCENE = {"schemaVersion": 1, "title": "Mod files", "assets": [box("a", 0.1, 0)]}

    def reader(self, path: str) -> Page:
        root = workdir("mod-files")
        folder = make_mod(root, "reader", "export function register(on) {\n"
                          f"  on('scene.ready', (rr, e, next) => {{ window.__url = rr.mods.url({json.dumps(path)}); return next(e); }});\n}}\n",
                          {"files": ["data"]})
        write(folder / "data" / "table.json", {"rows": 2})
        return viewer({**self.SCENE, "title": f"Mod files {path}", "mods": [str(folder)]}, root, settle=False)

    def test_a_declared_file_is_served(self) -> None:
        page = self.reader("./data/table.json")
        self.assertTrue(page.ready, page.verdict)
        self.assertEqual(page.js("window.__url"), "assets/mods/reader/data/table.json")
        self.assertEqual(page.js("fetch(window.__url).then(response => response.json())"), {"rows": 2})

    def test_an_undeclared_file_stops_the_viewer(self) -> None:
        for path in ("notes.md", "data/../mod.json"):
            with self.subTest(path=path):
                page = self.reader(path)
                self.assertFalse(page.ready)
                failed = [item for item in page.diagnostics() if item["code"] == "MOD_HOOK_FAILED"]
                self.assertEqual([(item["mod"], item["event"]) for item in failed], [("reader", "scene.ready")])
                self.assertIn('mod.json "files"', failed[0]["message"])


@requires_chrome
class ModFailureTests(unittest.TestCase):
    """A mod that breaks stops the viewer: a hook that throws or breaks the hook contract, a module
    that does not register, a listed mod whose script did not load. The viewport shows the fatal
    error naming the mod, the event and the message; the verdict and diagnostics carry it, and a
    frame the page facade is asked for rejects with it."""

    SCENE = {"schemaVersion": 1, "title": "Failures", "assets": [box("a", 0.1, 0)]}
    BREAKERS = {
        "throws": ("on('scene.build', async () => { throw new Error('the stage would not build'); });",
                   "scene.build", "the stage would not build"),
        "next-twice": ("on('material.apply', (rr, e, next) => { next(e); return next(e); });",
                       "material.apply", "next() may be called once"),
        "async-sync": ("on('camera.set', async (rr, e, next) => next(e));", "camera.set", "synchronous"),
        "no-result": ("on('camera.set', () => undefined);", "camera.set", "returned nothing without calling next()"),
        "matcher": ("on('camera.set', () => { throw new Error('matcher broke'); }, (rr, e, next) => next(e));",
                    "camera.set", "matcher broke"),
        "register": ("throw new Error('could not register');", "register", "could not register"),
    }

    def fatal(self, page: Page) -> dict:
        verdict = page.js("window.RoboRender.verdict()")
        shown = page.js("(f => f && f.textContent)(document.querySelector('#viewport .viewer-fatal, .viewer-fatal'))")
        return {**verdict, "shown": shown}

    def assertStopped(self, verdict: dict, mod: str, event: str, words: str) -> None:
        self.assertFalse(verdict["ready"], verdict)
        self.assertEqual(verdict["error"], "MOD_HOOK_FAILED")
        failed = [item for item in verdict["diagnostics"] if item["code"] == "MOD_HOOK_FAILED"]
        self.assertEqual([(item["mod"], item["event"]) for item in failed], [(mod, event)])
        self.assertIn(f"{mod} failed in {event}: ", failed[0]["message"])
        self.assertIn(words, failed[0]["message"])
        self.assertEqual(failed[0]["script"], f"assets/mods/{mod}/mod.js")
        self.assertIn(f"(assets/mods/{mod}/mod.js", failed[0]["message"])
        self.assertIn(failed[0]["message"], verdict["shown"])
        self.assertIn("MOD_HOOK_FAILED", verdict["shown"])

    def test_a_mod_that_breaks_while_the_viewer_opens_stops_it(self) -> None:
        for name, (body, event, words) in self.BREAKERS.items():
            with self.subTest(breaker=name):
                page = viewer(self.SCENE, workdir("failures"), mods={name: f"export function register(on) {{\n  {body}\n}}\n"}, settle=False)
                verdict = self.fatal(page)
                self.assertStopped(verdict, name, event, words)
                if name in {"throws", "register", "matcher"}:
                    # The error's own line in the mod's module: the hook body is its line 2.
                    failed = next(item for item in verdict["diagnostics"] if item["code"] == "MOD_HOOK_FAILED")
                    self.assertEqual(failed["line"], 2, failed)
                    self.assertIn(f"assets/mods/{name}/mod.js line 2, column", failed["message"])

    def test_a_frame_that_fails_after_ready_stops_the_viewer_and_its_driver(self) -> None:
        source = ("export function register(on) {\n"
                  "  on('render', (rr, e, next) => { next(e); if (window.__break) throw new Error('the frame broke'); });\n}\n")
        page = viewer(self.SCENE, workdir("failures"), mods={"late": source})
        self.assertTrue(page.ready, page.verdict)
        page.js("window.__break = true")
        with self.assertRaises(ChromeError) as caught:
            page.js("window.__roboRender.frame(0)")
        self.assertIn("MOD_HOOK_FAILED", str(caught.exception))
        self.assertStopped(self.fatal(page), "late", "render", "the frame broke")
        with self.assertRaises(ChromeError) as caught:
            page.js("window.__roboRender.frame(0)")
        self.assertIn("MOD_HOOK_FAILED: late failed in render", str(caught.exception))

    def test_a_loop_frame_that_fails_stops_the_loop(self) -> None:
        source = ("export function register(on) {\n"
                  "  on('render', (rr, e, next) => { next(e); window.__draws = (window.__draws || 0) + 1;"
                  " if (window.__break) throw new Error('the loop broke'); });\n}\n")
        page = open_page(build_scene(self.SCENE, workdir("failures"), {"loop": source}, harness=False))
        self.assertTrue(page.ready, page.verdict)
        page.js("window.__break = true")
        # Three painted frames: the loop draws in the first and stops; the rest draw nothing.
        draws = page.js("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => requestAnimationFrame(() => r(window.__draws)))))")
        self.assertStopped(self.fatal(page), "loop", "render", "the loop broke")
        self.assertEqual(page.js("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(() => r(window.__draws))))"), draws)

    def test_a_target_the_model_lacks_stops_the_viewer(self) -> None:
        """A label, highlight or material entry whose node target resolves to nothing is a refusal
        naming the spec field and the targets there are, not a notice the viewer carries on past."""
        for key, entry, field in (
            ("labels", {"show": True, "items": [{"target": "a/missing", "text": "Gone"}]}, "labels.items[0].target"),
            ("highlights", [{"target": "a/missing", "color": "#ef4444"}], "highlights[0].target"),
            ("appearance", [{"target": "a/missing", "opacity": 0.5}], "appearance[0].target"),
        ):
            with self.subTest(key=key):
                page = viewer({**self.SCENE, "title": f"Missing {key} target", key: entry}, workdir("failures"), settle=False)
                verdict = self.fatal(page)
                self.assertFalse(verdict["ready"])
                self.assertEqual(verdict["error"], "TARGET_NOT_FOUND")
                message = verdict["diagnostics"][-1]["message"]
                self.assertIn(f'{field} "a/missing" resolves to nothing', message)
                self.assertIn("a has no named nodes", message)

    def test_a_listed_mod_whose_script_did_not_load_stops_the_viewer(self) -> None:
        output = build_scene({**self.SCENE, "title": "Missing mod"}, workdir("failures"), {"gone": "export function register(on) {}\n"})
        (output / "assets" / "mods" / "gone" / "mod.js").unlink()
        page = open_page(output)
        self.assertFalse(page.ready)
        self.assertEqual(page.verdict["error"], "MOD_MISSING")
        self.assertIn("gone", page.verdict["diagnostics"][-1]["message"])


@requires_chrome
class SectionWithPostEffectTests(unittest.TestCase):
    """Section with ambient-occlusion (a post effect that draws through its own target) and edge
    lines: the render chain below the effect still runs, caps keep their stencil mask, and the
    cut-away half adds neither occlusion nor lines. The probe sits on top of the stack and reads
    the final on-screen pixels after every mod below it has drawn."""

    PROBE = """export function register(on) {
  on('render', (rr, e, next) => {
    const result = next(e);
    if (window.__probe) {
      window.__probe = false;
      const gl = rr.renderer.getContext();
      rr.renderer.setRenderTarget(null);
      const w = gl.drawingBufferWidth, h = gl.drawingBufferHeight, data = new Uint8Array(w * h * 4);
      gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, data);
      let red = 0;
      for (let i = 0; i < data.length; i += 4) if (data[i] > 90 && data[i] > 1.4 * data[i + 1] && data[i] > 1.4 * data[i + 2]) red++;
      window.__probed = red;
      window.__pixels = data;
    }
    return result;
  });
}
"""

    def open(self, spec: dict) -> Page:
        page = viewer(spec, workdir("section-post"), mods={"probe": self.PROBE}, size=(1100, 760))
        self.assertEqual(page.verdict["diagnostics"], [], page.verdict)
        return page

    def probe(self, page: Page) -> int:
        page.settle()
        page.js("window.__probe = true")
        page.tick()
        return page.js("window.__probed")

    def test_caps_survive_ambient_occlusion(self) -> None:
        page = self.open({
            "schemaVersion": 1, "title": "Section with AO", "style": "dark",
            "mods": ["section", "ambient-occlusion"],
            "section": {"normal": [1, 0, 0], "offset": 0},
            "assets": [{"id": "block", "primitive": {"type": "box", "size": [0.2, 0.2, 0.2]},
                        "color": "#d02020", "pose": {"position": [0, 0.1, 0]}}],
            "views": [{"id": "view", "position": [0.55, 0.4, 0.45], "target": [0, 0.08, 0], "fov": 40}],
        })

        def red_pixels(caps: bool, flat: bool = False) -> int:
            page.set_state("section", "caps", caps)
            page.set_state("render", "flat", flat)
            return self.probe(page)
        with_caps, without_caps, plain = red_pixels(True), red_pixels(False), red_pixels(True, flat=True)
        self.assertGreater(with_caps, without_caps * 1.15 + 500,
                           f"caps add no red cut face with ambient occlusion on: {with_caps} vs {without_caps} red pixels")
        # Without a stencil buffer a cap fills its whole plane, not just the cut.
        self.assertLess(abs(with_caps - plain), 0.05 * plain,
                        f"caps cover a different area with ambient occlusion: {with_caps} vs {plain} red pixels without it")

    def test_cut_away_half_adds_no_occlusion_and_no_lines(self) -> None:
        page = self.open({
            "schemaVersion": 1, "title": "Cut-away neighbour", "style": "dark",
            "mods": ["section", "edge-lines", "ambient-occlusion"],
            "section": {"normal": [1, 0, 0], "offset": -0.002, "handle": False},
            "edge-lines": {"opacity": 1},
            "assets": [
                {"id": "kept", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "color": "#c8c8c8",
                 "pose": {"position": [-0.06, 0.05, 0]}},
                {"id": "pillar", "primitive": {"type": "box", "size": [0.04, 0.16, 0.04]}, "color": "#c8c8c8",
                 "pose": {"position": [0.025, 0.08, 0]}},
            ],
            "views": [{"id": "view", "position": [0.42, 0.22, 0.12], "target": [-0.04, 0.05, 0], "fov": 40}],
        })
        page.js("window.__changed = (a, b) => { let n = 0; for (let i = 0; i < a.length; i += 4) "
                "if (Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2])) > 8) n++; return n; }")

        def changed_when_hidden(asset: str) -> int:
            self.probe(page)
            page.js("window.__before = window.__pixels")
            page.js(f"window.__h.rr(0).assets[{json.dumps(asset)}].root.visible = false")
            self.probe(page)
            page.js(f"window.__h.rr(0).assets[{json.dumps(asset)}].root.visible = true")
            return page.js("window.__changed(window.__before, window.__pixels)")
        self.assertGreater(changed_when_hidden("kept"), 5000, "the probe must see the kept part")
        self.assertLess(changed_when_hidden("pillar"), 50,
                        "a part on the cut-away half still darkens or outlines what is drawn")


SECTION_SCENE = {
    "schemaVersion": 1, "title": "Section", "style": "dark",
    "mods": ["section"],
    "section": {"normal": [1, 0, 0], "offset": 0},
    "assets": [
        {"id": "block", "primitive": {"type": "box", "size": [0.2, 0.2, 0.2]}, "color": "#d02020", "pose": {"position": [0, 0.1, 0]}},
        {"id": "far", "primitive": {"type": "box", "size": [0.06, 0.06, 0.06]}, "color": "#20b040", "pose": {"position": [0.22, 0.03, 0.12]}},
    ],
    "views": [{"id": "view", "position": [0.55, 0.4, 0.45], "target": [0, 0.08, 0], "fov": 40}],
}


@requires_chrome
class SectionModTests(unittest.TestCase):
    """The opt-in section mod: a cut hides the far half, caps fill cut parts, picks ignore the
    cut-away half and land on caps, the handle drags the plane, and section.change fires."""

    def setUp(self) -> None:
        self.page = viewer(SECTION_SCENE, size=(1100, 760))

    def colours(self, points: list[list[float]]) -> list[list[int]]:
        return self.page.call("plain", points, 0)

    def set(self, key: str, value) -> None:
        self.page.set_state("section", key, value)
        self.page.tick()

    def hover(self, point: list[float]) -> dict:
        self.page.hover_world(point)
        return self.page.picks()[-1]

    def test_01_ready_without_diagnostics(self) -> None:
        self.assertTrue(self.page.verdict["ready"], self.page.verdict)
        self.assertEqual(self.page.verdict["diagnostics"], [])
        self.assertIn("Section", self.page.panel_text("section"))

    def test_02_initial_change_and_clipping_planes(self) -> None:
        first = self.page.section_changes()[0]
        self.assertEqual(first, {"normal": [1, 0, 0], "offset": 0, "enabled": True, "caps": True, "source": "config"})
        planes = self.page.js("window.__h.meshes(0).map(m => m.material.clippingPlanes.map(p => [...p.normal.toArray(), p.constant]))")
        self.assertTrue(planes and all(len(item) == 1 and item[0][:3] == [-1, 0, 0] for item in planes), planes)
        # Parts are clipped a hair inside the kept half (a face lying in the plane is cut away whole).
        self.assertTrue(all(-1e-4 < item[0][3] < 0 for item in planes), planes)

    def test_03_cut_hides_the_far_half_and_caps_fill_the_cut(self) -> None:
        cut_face, far = [0.0, 0.1, 0.0], [0.22, 0.03, 0.12]
        cap, far_colour = self.colours([cut_face, far])
        self.assertTrue(reddish(cap), f"cap missing at the cut face: {cap}")
        self.assertFalse(greenish(far_colour), f"part on the cut-away half still drawn: {far_colour}")
        self.set("caps", False)
        (open_face,) = self.colours([cut_face])
        self.assertFalse(reddish(open_face), f"caps off should leave the cut open: {open_face}")
        self.set("enabled", False)
        (whole,) = self.colours([far])
        self.assertTrue(greenish(whole), f"switching the cut off must restore the far part: {whole}")

    def test_03b_plane_shows_as_a_tinted_sheet(self) -> None:
        fill = self.page.js("(rr => {const f = rr.parts.named('section-plane')[0]; if (!f) return null;"
                            "return {visible: window.__h.shown(f), opacity: f.material.opacity, depthWrite: f.material.depthWrite}})(window.__h.rr(0))")
        self.assertIsNotNone(fill, "the cut plane has no fill")
        self.assertTrue(fill["visible"])
        self.assertTrue(0 < fill["opacity"] < 0.3, fill)
        self.assertFalse(fill["depthWrite"])

    def test_04_picks_ignore_the_cut_half_and_land_on_caps(self) -> None:
        far = self.hover([0.22, 0.03, 0.12])
        self.assertNotEqual(far["target"], "far")
        cap = self.hover([0.0, 0.1, 0.0])
        self.assertEqual((cap["target"], cap["cap"]), ("block", True))
        self.set("enabled", False)
        whole = self.hover([0.22, 0.03, 0.12])
        self.assertEqual(whole["target"], "far")

    def test_05_handle_drag_moves_the_plane_and_announces_it(self) -> None:
        page = self.page
        before = len(page.section_changes())
        base = page.js("(rr => rr.parts.named('section-handle')[0].getWorldPosition(new rr.THREE.Vector3()).toArray())(window.__h.rr(0))")
        start = page.client(base)
        end = page.client([base[0] + 0.05, base[1], base[2]])
        page.mouse("mouseMoved", *start)
        page.mouse("mousePressed", *start, 1)
        page.tick()
        page.mouse("mouseMoved", *end, 1)
        page.tick()
        page.mouse("mouseReleased", *end, 0)
        page.tick(2)
        changes = page.section_changes()[before:]
        self.assertTrue(changes and all(change["source"] == "drag" for change in changes), changes)
        self.assertAlmostEqual(changes[-1]["offset"], 0.05, delta=0.012)
        self.assertTrue(page.js("window.__h.rr(0).controls.enabled"), "orbit controls must come back after a drag")

    def test_06_state_changes_announce_section_change(self) -> None:
        page = self.page
        before = len(page.section_changes())
        self.set("normal", [0, 1, 0])
        self.set("offset", 0.15)
        self.set("normal", [0, -1, 0])
        changes = page.section_changes()[before:]
        self.assertEqual([change["normal"] for change in changes], [[0, 1, 0], [0, 1, 0], [0, -1, 0]])
        self.assertAlmostEqual(changes[0]["offset"], 0.1, places=3)   # a new axis cuts through the centre
        self.assertAlmostEqual(changes[2]["offset"], -0.15, places=6)  # a flip keeps the plane
        self.assertEqual(page.diagnostics(), [])
        self.assertFalse(page.errors, page.errors)


# Tag layout as placed (labels.layout through the harness mod): overlaps, leader crossings, and
# whether each anchor lies on its own target's visible surface (and, on a robot, which link).
LAYOUT_CHECK = """(() => {
  const H = window.__h.H; const rr = window.__h.rr(0); const T = rr.THREE;
  const placements = H.placements[0] || [];
  const visible = placements.filter(p => p.visible);
  const cross = (a, b, c, d) => {
    const k = (p, q, r) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
    const d1 = k(c, d, a), d2 = k(c, d, b), d3 = k(a, b, c), d4 = k(a, b, d);
    if (!(((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0)))) return false;
    const rx = b[0] - a[0], ry = b[1] - a[1], sx = d[0] - c[0], sy = d[1] - c[1];
    const t = ((c[0] - a[0]) * sy - (c[1] - a[1]) * sx) / (rx * sy - ry * sx);
    const x = a[0] + t * rx, y = a[1] + t * ry;
    const margin = Math.max(6, 0.14 * Math.min(Math.hypot(rx, ry), Math.hypot(sx, sy)));
    return Math.hypot(x - a[0], y - a[1]) > margin && Math.hypot(x - c[0], y - c[1]) > margin;
  };
  let overlaps = 0, crossings = 0;
  for (let i = 0; i < visible.length; i += 1) for (let j = i + 1; j < visible.length; j += 1) {
    const a = visible[i].box, b = visible[j].box;
    if (a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3]) overlaps += 1;
    if (cross(visible[i].leader[0], visible[i].leader[1], visible[j].leader[0], visible[j].leader[1])) crossings += 1;
  }
  const canvas = rr.canvas; const ray = new T.Raycaster(); rr.camera.updateMatrixWorld();
  const meshes = Object.values(rr.assets).flatMap(a => a.meshes);
  const anchors = visible.filter(p => !p.occluded).map(p => {
    const definition = H.definitions[p.id];
    const ndc = new T.Vector2((p.anchor[0] / canvas.clientWidth) * 2 - 1, -(p.anchor[1] / canvas.clientHeight) * 2 + 1);
    ray.setFromCamera(ndc, rr.camera);
    const hit = ray.intersectObjects(meshes, false)[0];
    const own = new Set(); rr.resolve(definition.target).forEach(o => o.traverse(m => { if (m.isMesh) own.add(m); }));
    let link = hit && hit.object; while (link && !link.isURDFLink) link = link.parent;
    return { id: p.id, text: definition.text, onTarget: Boolean(hit && own.has(hit.object)), link: link ? link.urdfName || link.name : null };
  });
  const placed = Object.fromEntries(placements.map(p => [p.id, p.visible ? { box: p.box, side: p.side, occluded: Boolean(p.occluded) } : null]));
  return { count: placements.length, visible: visible.length, overlaps, crossings, anchors, placed };
})()"""


def two_link_robot(root: Path) -> Path:
    """A URDF of two GLB-backed links, base and tip, on a revolute hinge."""
    import trimesh
    trimesh.creation.box(extents=[0.1, 0.1, 0.1]).export(root / "base.glb")
    trimesh.creation.box(extents=[0.05, 0.05, 0.05]).export(root / "tip.glb")
    return write(root / "robot.urdf",
                 '<robot name="two"><link name="base"><visual><geometry><mesh filename="base.glb"/></geometry></visual></link>'
                 '<link name="tip"><visual><geometry><mesh filename="tip.glb"/></geometry></visual></link>'
                 '<joint name="hinge" type="revolute"><parent link="base"/><child link="tip"/><origin xyz="0.32 0 0.12"/>'
                 '<axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint></robot>')


@requires_chrome
class LabelsModTests(unittest.TestCase):
    """The built-in labels: on a dense scene no two tags overlap, leaders do not cross away from
    their anchors, every anchor sits on its own target's visible surface, a hidden target dims,
    small camera moves barely move the tags, and a URDF link label points at that link only."""

    def open(self, spec: dict) -> Page:
        page = viewer(spec, workdir("labels"), size=(1200, 800))
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.verdict["diagnostics"], [])
        return page

    def test_dense_scene_layout(self) -> None:
        parts = []
        for index in range(16):
            x, z = (index % 4) * 0.035 - 0.0525, (index // 4) * 0.035 - 0.0525
            parts.append({"id": f"p{index}", "primitive": {"type": "box", "size": [0.022, 0.022 + 0.004 * (index % 3), 0.022]},
                          "pose": {"position": [x, 0.013, z]}})
        parts.append({"id": "cover", "primitive": {"type": "box", "size": [0.12, 0.12, 0.03]}, "color": "#64748b", "pose": {"position": [0.0, 0.06, 0.25]}})
        parts.append({"id": "hidden", "primitive": {"type": "box", "size": [0.03, 0.03, 0.03]}, "pose": {"position": [0.0, 0.05, 0.30]}})
        page = self.open({
            "schemaVersion": 1, "title": "Dense labels", "assets": parts,
            "labels": {"show": True, "items": [{"target": f"p{index}", "text": f"Part {index + 1}"} for index in range(16)]
                       + [{"target": "cover", "text": "Cover plate", "priority": 2}, {"target": "hidden", "text": "Hidden spacer"}]},
            "views": [{"id": "view", "position": [0.0, 0.32, -0.42], "target": [0, 0.03, 0.05], "fov": 40}],
        })
        layout = page.js(LAYOUT_CHECK)
        self.assertEqual(layout["count"], 18)
        self.assertGreaterEqual(layout["visible"], 17, layout)
        self.assertEqual(layout["overlaps"], 0, layout)
        self.assertEqual(layout["crossings"], 0, layout)
        off = [anchor for anchor in layout["anchors"] if not anchor["onTarget"]]
        self.assertFalse(off, f"anchors off their target's visible surface: {off}")
        self.assertTrue(layout["placed"]["label-17"] and layout["placed"]["label-17"]["occluded"], layout["placed"]["label-17"])
        # Small orbit steps: tags follow smoothly, keep their side, nothing pops in or out.
        previous = layout["placed"]
        for _ in range(4):
            page.js("(()=>{const r=window.__h.rr(0);const T=r.THREE;const c=r.controls;"
                    "const o=r.camera.position.clone().sub(c.target).applyAxisAngle(new T.Vector3(0,1,0),T.MathUtils.degToRad(0.6));"
                    "r.camera.position.copy(c.target).add(o);c.update();})()")
            page.settle()
            current = page.js(LAYOUT_CHECK)
            self.assertEqual(current["overlaps"], 0)
            for key, before in previous.items():
                after = current["placed"][key]
                self.assertEqual(bool(before), bool(after), f"{key} popped in or out")
                if before and after:
                    self.assertEqual(before["side"], after["side"], key)
                    self.assertLess(abs(before["box"][1] - after["box"][1]) + abs(before["box"][0] - after["box"][0]), 16, key)
            previous = current["placed"]
        self.assertFalse(page.errors, page.errors)

    def test_a_change_is_measured_in_the_next_frame_drawn_for_it(self) -> None:
        """No timer decides when the tags are measured: a frame drawn on request measures any change
        at once (the page clock held still, so no interval can elapse)."""
        cover = {"id": "cover", "primitive": {"type": "box", "size": [0.3, 0.3, 0.02]}, "pose": {"position": [0, 0.05, 0.2]}}
        page = self.open({
            "schemaVersion": 1, "title": "Label passes", "assets": [box("a", 0.1, 0), cover],
            "labels": {"show": True, "items": [{"target": "a", "text": "Alpha"}]},
            "views": [{"id": "front", "position": [0, 0.05, 0.8], "target": [0, 0.05, 0], "fov": 40}],
        })
        page.js("window.__h.clock.hold()")
        try:
            self.assertTrue(page.state("labels", "settled"))
            self.assertEqual({tag["text"]: tag["occluded"] for tag in page.tags()}, {"Alpha": True}, "the cover hides the part")
            page.set_state("visibility", "cover", False)
            self.assertFalse(page.state("labels", "settled"), "a part hidden is a change the tags follow")
            page.tick()
            self.assertTrue(page.state("labels", "settled"))
            self.assertEqual({tag["text"]: tag["occluded"] for tag in page.tags()}, {"Alpha": False}, "measured in that frame")
        finally:
            page.js("window.__h.clock.release()")

    def test_link_label_points_at_its_own_link(self) -> None:
        urdf = two_link_robot(workdir("labels"))
        page = self.open({
            "schemaVersion": 1, "title": "Link labels",
            "assets": [{"id": "robot", "path": str(urdf), "units": "m", "upAxis": "Z"}],
            "labels": {"show": True, "items": [{"target": "robot/base", "text": "Base link"}, {"target": "robot/tip", "text": "Tip link"}]},
            "views": [{"id": "view", "position": [0.2, 0.35, 0.7], "target": [0.16, 0.05, 0], "fov": 40}],
        })
        layout = page.js(LAYOUT_CHECK)
        links = {anchor["text"]: anchor["link"] for anchor in layout["anchors"]}
        self.assertEqual(links, {"Base link": "base", "Tip link": "tip"})
        self.assertTrue(all(anchor["onTarget"] for anchor in layout["anchors"]), layout["anchors"])


@requires_chrome
class ModToolTests(unittest.TestCase):
    """`mods.py test` on sample, built-in and opt-in mods; each distinct run happens once, all at once."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory(prefix="robo-render-modtool-")
        cls.broken = make_mod(Path(cls.temporary.name), "broken", "export function register(on) { throw new Error('nope'); }\n")
        paths = [FIXTURES / "callouts", FIXTURES / "clip", ROOT / "mods" / "section", ROOT / "mods" / "labels",
                 *(ROOT / "mods" / name for name in mods.OPT_IN_BUILTINS), cls.broken]
        unique = list(dict.fromkeys(str(path) for path in paths))
        with ThreadPoolExecutor(max_workers=4) as pool:
            cls.results = dict(zip(unique, pool.map(lambda path: subprocess.run(
                [sys.executable, str(ROOT / "scripts" / "mods.py"), "test", path], capture_output=True, text=True,
                timeout=300), unique)))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def run_tool(self, path: Path) -> subprocess.CompletedProcess[str]:
        return self.results[str(path)]

    def test_mods_test_passes_sample_mods(self) -> None:
        for path in (FIXTURES / "callouts", FIXTURES / "clip", ROOT / "mods" / "section", ROOT / "mods" / "labels"):
            with self.subTest(mod=path.name):
                result = self.run_tool(path)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["status"], "pass")

    def test_mods_test_runs_a_builtin_at_its_default_position(self) -> None:
        result = self.run_tool(ROOT / "mods" / "labels")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        assertBuiltinsInPlace(self, json.loads(result.stdout)["stack"], style=mods.DEFAULT_STYLE)

    def test_mods_test_fails_a_mod_whose_register_throws(self) -> None:
        result = self.run_tool(self.broken)
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        report = json.loads(result.stdout)
        self.assertFalse(report["ready"], "a failing mod stops the viewer")
        self.assertEqual(report["runtimeError"], "MOD_HOOK_FAILED")
        self.assertEqual((report["diagnostics"][0]["mod"], report["diagnostics"][0]["event"]), ("broken", "register"))

    def test_mods_test_passes_opt_in_builtins(self) -> None:
        for name in mods.OPT_IN_BUILTINS:
            with self.subTest(mod=name):
                result = self.run_tool(ROOT / "mods" / name)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


# ---------------------------------------------------------------------------- opt-in look mods

ARM_URDF = (
    '<robot name="arm"><link name="base"><visual><geometry><box size="0.12 0.06 0.12"/></geometry></visual></link>'
    '<joint name="lift" type="revolute"><parent link="base"/><child link="upper"/><origin xyz="0 0 0.08"/>'
    '<axis xyz="0 1 0"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>'
    '<link name="upper"><visual><geometry><box size="0.04 0.04 0.16"/></geometry></visual></link></robot>'
)
CREASE = {  # a post standing on a slab: the inside corner is where occlusion must show
    "schemaVersion": 1, "title": "Crease",
    "assets": [
        {"id": "slab", "primitive": {"type": "box", "size": [0.4, 0.04, 0.3]}, "color": "#d4d4d4", "pose": {"position": [0, 0.02, 0]}},
        {"id": "post", "primitive": {"type": "box", "size": [0.08, 0.2, 0.08]}, "color": "#d4d4d4", "pose": {"position": [0, 0.14, 0]}},
    ],
    "views": [{"id": "corner", "position": [0.42, 0.34, 0.5], "target": [0, 0.07, 0], "fov": 30}],
}
# The pane's drawn picture: mean luma and two corner pixels.
CANVAS_STATS = """(p => {
  let sum = 0; for (let i = 0; i < p.data.length; i += 4) sum += 0.2126 * p.data[i] + 0.7152 * p.data[i + 1] + 0.0722 * p.data[i + 2];
  const at = (x, y) => Array.from(p.data.slice((y * p.width + x) * 4, (y * p.width + x) * 4 + 3));
  return { mean: sum / (p.data.length / 4), corner: at(3, 3), farCorner: at(p.width - 4, 3) };
})(window.__h.picture(0))"""
# Occlusion on against the same frame drawn plain (render/flat): how many pixels it darkens.
OCCLUSION_DIFF = """(() => {
  const shaded = window.__h.picture(0).data;
  window.__roboRender.state.set('render', 'flat', true);
  const plain = window.__h.picture(0).data;
  window.__roboRender.state.set('render', 'flat', false);
  const luma = (d, i) => 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
  let darker = 0, lighter = 0, deepest = 0;
  for (let i = 0; i < plain.length; i += 4) {
    const delta = luma(plain, i) - luma(shaded, i);
    if (delta > 6) darker += 1;
    if (delta < -12) lighter += 1;
    deepest = Math.max(deepest, delta);
  }
  return { pixels: plain.length / 4, darker, lighter, deepest, corner: [Array.from(plain.slice(0, 3)), Array.from(shaded.slice(0, 3))] };
})()"""


def look_viewer(name: str, spec: dict, size: tuple[int, int] = (900, 600)) -> Page:
    return viewer(spec, workdir("looks"), size=size)


# Self-shadow banding (shadow acne) on a lit flat face: lumas along lines across the slab's top
# face, inset from its edges, and how many samples stand out from their neighbours. `before`
# first puts every shadow-casting light on biases blind to the shadow map's texel size (a depth bias of
# -0.00008, no normal bias, the key's shadow camera 2.2 content radii wide and 10 deep), draws and
# measures, then restores the stage's own setup.
ACNE = """((before) => {
  const rr = window.__h.rr(0); const T = rr.THREE;
  const slab = rr.assets.slab.root; const box = new T.Box3().setFromObject(slab);
  const sphere = new T.Box3().setFromObject(slab).getBoundingSphere(new T.Sphere()); const r = sphere.radius;
  const luma = (d, i) => 0.2126 * d[i] + 0.7152 * d[i + 1] + 0.0722 * d[i + 2];
  const measure = () => {
    const p = window.__h.picture(0); const lines = [];
    for (const fz of [0.3, 0.5, 0.7]) {
      const line = [];
      for (let k = 0; k < 160; k++) {
        const fx = 0.15 + 0.7 * k / 159;
        const v = new T.Vector3(box.min.x + fx * (box.max.x - box.min.x), box.max.y, box.min.z + fz * (box.max.z - box.min.z)).project(rr.camera);
        const x = Math.round((v.x + 1) / 2 * p.width), y = Math.round((1 - v.y) / 2 * p.height);
        line.push(luma(p.data, (y * p.width + x) * 4));
      }
      lines.push(line);
    }
    let banded = 0, samples = 0;
    lines.forEach(line => line.forEach((value, k) => {
      if (k < 3 || k > line.length - 4) return;
      const around = [line[k - 3], line[k - 2], line[k + 2], line[k + 3]];
      samples += 1;
      if (Math.abs(value - around.reduce((a, b) => a + b) / 4) > 6) banded += 1;
    }));
    return { banded, samples, spread: Math.max(...lines.flat()) - Math.min(...lines.flat()) };
  };
  const lights = []; rr.scene.traverse(o => { if (o.isDirectionalLight && o.castShadow) lights.push(o); });
  const saved = lights.map(l => ({ bias: l.shadow.bias, normalBias: l.shadow.normalBias, camera: l.shadow.camera.clone() }));
  let old = null;
  if (before) {
    lights.forEach(l => {
      l.shadow.bias = -0.00008; l.shadow.normalBias = 0;
      const c = l.shadow.camera; c.left = c.bottom = -r * 2.2; c.right = c.top = r * 2.2; c.near = r * 0.05; c.far = r * 10;
      c.updateProjectionMatrix();
    });
    old = measure();
    lights.forEach((l, i) => { Object.assign(l.shadow, { bias: saved[i].bias, normalBias: saved[i].normalBias }); l.shadow.camera.copy(saved[i].camera); l.shadow.camera.updateProjectionMatrix(); });
  }
  return { before: old, after: measure(), lights: lights.length, radius: r };
})(%s)"""


def acne_scene(size: float, style: str | None) -> dict:
    """A CAD slab `size` metres long under `style` (the default when None), seen obliquely from
    above, without the occlusion and edge lines that would mark its face themselves. A mesh source
    renders double-sided, as a converted STEP part does, so its lit faces cast into the shadow map
    themselves: the case a shadow bias has to hold."""
    import trimesh

    path = workdir("looks") / f"slab-{size}.stl"
    if not path.is_file():
        trimesh.creation.box(extents=[size, size * 0.06, size * 0.66]).export(path)
    slab = {"id": "slab", "path": str(path), "units": "m", "upAxis": "Y", "color": "#b8b8b8",
            "pose": {"position": [0, size * 0.03, 0]}}
    spec = {"schemaVersion": 1, "title": f"Acne {size} m", "assets": [slab], "mods": ["-ambient-occlusion", "-edge-lines"],
            "views": [{"id": "oblique", "orbit": {"azimuth": 35, "elevation": 38, "fit": 0.8}, "fov": 35}]}
    return {**spec, "style": style} if style else spec


@requires_chrome
class LookModTests(unittest.TestCase):
    def clean(self, page: Page) -> None:
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.diagnostics(), [])
        self.assertEqual(page.errors, [])

    def test_default_look_and_opt_in_builtins(self) -> None:
        root = workdir("looks")
        self.assertEqual((mods.DEFAULT_STYLE, mods.DEFAULT_LOOK), ("neutral", ("ambient-occlusion", "edge-lines")))
        defaults = [mod.name for mod in mods.resolve({}, ROOT)]
        self.assertEqual(defaults[-3:], ["neutral", "ambient-occlusion", "edge-lines"])
        for name in mods.OPT_IN_BUILTINS:
            self.assertNotIn(name, defaults)
        # A spec silent about its look gets the neutral style with the look on top; another style
        # keeps the look mods and loads in the neutral style's place.
        self.assertEqual(validate_spec({"schemaVersion": 1})["style"], "neutral")
        silent = build(write(root / "silent.json", CREASE), root / "out-silent")
        self.assertEqual(silent["style"], "neutral")
        self.assertEqual([mod["name"] for mod in silent["mods"]][-3:], ["neutral", "ambient-occlusion", "edge-lines"])
        warm = build(write(root / "warm.json", {**CREASE, "style": "warm"}), root / "out-warm")
        loaded = [mod["name"] for mod in warm["mods"]]
        self.assertLessEqual({"warm", "ambient-occlusion", "edge-lines"}, set(loaded))
        self.assertEqual([name for name in loaded if name in mods.BUILTIN_STYLES], ["warm"], "only the named style loads")
        plain = [mod.name for mod in mods.resolve({"mods": ["-ambient-occlusion", "-edge-lines"]}, ROOT)]
        self.assertFalse({"ambient-occlusion", "edge-lines"} & set(plain))
        # Listing a look mod by name, as older specs do, loads it once, on top.
        listed = [mod.name for mod in mods.resolve({"mods": ["neutral", "ambient-occlusion"]}, ROOT)]
        self.assertEqual(listed[-2:], ["neutral", "ambient-occlusion"])
        self.assertEqual(listed.count("neutral"), 1)
        # Leaving the default style out without naming another is refused, with the way out.
        with self.assertRaises(RenderRefusal) as caught:
            build(write(root / "unstyled.json", {**CREASE, "mods": ["-neutral"]}), root / "out-unstyled")
        self.assertIn('"-neutral"', caught.exception.remedy)
        with self.assertRaises(RenderRefusal) as caught:
            build(write(root / "bad.json", {**CREASE, "neutral": {"backdrop": "pink"}}), root / "out-bad")
        self.assertEqual(caught.exception.code, "SPEC_INVALID")

    def test_neutral_backdrop_level_and_light_rig(self) -> None:
        rig = ("({stats: %s, lights: (() => {const lights = []; window.__h.rr(0).scene.traverse(o => {if (o.isLight)"
               " lights.push([o.type, o.castShadow, o.castShadow ? o.shadow.mapSize.x : 0, +o.intensity.toFixed(4)])}); return lights})()})") % CANVAS_STATS
        # The backdrop's level, measured with the ground left out (the floor covers the corners).
        for backdrop, level in (("grey", 207), ("white", 255)):
            with self.subTest(backdrop=backdrop):
                page = look_viewer(f"neutral-{backdrop}", {**CREASE, "neutral": {"backdrop": backdrop, "ground": False}})   # the default style
                value = page.js(rig)
                self.clean(page)
                for channel in value["stats"]["corner"] + value["stats"]["farCorner"]:
                    self.assertAlmostEqual(channel, level, delta=1)
        # By default the light floor lies over the grey backdrop where the ground is in view.
        page = look_viewer("neutral-floor", CREASE)
        self.clean(page)
        corner = page.js(rig)["stats"]["corner"]
        self.assertTrue(all(channel > 207 + 8 for channel in corner), corner)
        self.assertEqual(sorted(value["lights"]), sorted([
            ["HemisphereLight", False, 0, 1.1], ["DirectionalLight", True, 4096, 0.484],
            ["DirectionalLight", False, 0, 1.716], ["DirectionalLight", True, 4096, 1.0154],
        ]))

    def test_shadows_fit_the_content_without_banding(self) -> None:
        # A clamp-sized and a robot-sized slab under a fixed-light style: a fixed-bias
        # setup bands the lit top face, the stage's shadow setup, fitted to the content, leaves it
        # smooth. The view lights (neutral, cad) leave it smooth at both sizes too.
        for size in (0.3, 1.2):
            for style in ("warm", "dark", None, "cad"):
                with self.subTest(size=size, style=style or "neutral"):
                    page = look_viewer(f"acne-{size}-{style}", acne_scene(size, style))
                    fixed = style in ("warm", "dark")
                    value = page.js(ACNE % ("true" if fixed else "false"))
                    self.clean(page)
                    self.assertGreater(value["lights"], 0)
                    if fixed:
                        self.assertGreater(value["before"]["banded"], value["before"]["samples"] * 0.05, value)
                    self.assertLessEqual(value["after"]["banded"], value["after"]["samples"] * 0.002, value)

    def test_ambient_occlusion_darkens_the_crease_only(self) -> None:
        # Same page, same camera: one frame with occlusion, one with render/flat set (plain draw).
        # The default look without its edge lines: half-transparent lines blend in linear light inside
        # the occlusion pass and in sRGB in the plain draw, which this pixel diff would count.
        # The occlusion is measured on the parts: the ground is left out, since `render`/`flat` (the plain
        # draw compared against) draws without the stage's ground.
        page = look_viewer("ao", {**CREASE, "mods": ["-edge-lines"], "neutral": {"ground": False}})
        value = page.js(OCCLUSION_DIFF)
        self.clean(page)
        self.assertEqual(value["corner"][0], value["corner"][1], "occlusion must leave the empty backdrop alone")
        self.assertGreater(value["darker"], 300, value)
        self.assertGreater(value["deepest"], 20, value)
        self.assertLess(value["lighter"], value["pixels"] * 0.003, value)  # antialiased edges only

    def test_a_wireframe_casts_no_occlusion(self) -> None:
        # The crease as a robot's collision geometry, drawn as a wireframe: lines, not surfaces, so
        # the occlusion darkens no crease between them, as it darkens none around edge lines.
        root = workdir("looks")
        write(root / "crease.urdf", """<?xml version="1.0"?>
<robot name="crease"><link name="base">
  <collision><origin xyz="0 0 0.02"/><geometry><box size="0.4 0.3 0.04"/></geometry></collision>
  <collision><origin xyz="0 0 0.14"/><geometry><box size="0.08 0.08 0.2"/></geometry></collision>
</link></robot>
""")
        spec = {**CREASE, "mods": ["-edge-lines"], "neutral": {"ground": False}, "assets": [{"id": "crease", "path": str(root / "crease.urdf")}],
                "layers": [{"id": "collision", "label": "Collision geometry"}]}
        page = look_viewer("ao-wireframe", spec)
        value = page.js(OCCLUSION_DIFF)
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.errors, [])
        self.assertLess(value["darker"], 30, value)
        root = workdir("looks")
        write(root / "arm.urdf", ARM_URDF)
        write(root / "robot.json", {"schemaVersion": 1, "edge-lines": {"targets": ["arm"]},
                                    "assets": [{"id": "arm", "path": "arm.urdf", "units": "m", "upAxis": "Z"}]})
        write(root / "parts.json", {**CREASE, "title": "Parts"})
        page = look_viewer("edges", {"schemaVersion": 1,   # edge-lines is part of the default look
                                     "compare": [{"id": "robot", "spec": "robot.json"}, {"id": "parts", "spec": "parts.json"}]})
        value = page.js("[0,1].map(i=>{const rr=window.__h.rr(i);const r={};for(const id of Object.keys(rr.assets)){"
                        "const lines=[];rr.assets[id].root.traverse(o=>{if(o.isLineSegments)lines.push("
                        "[o.geometry.attributes.position.count,'#'+o.material.color.getHexString(),o.material.opacity])});r[id]=lines}return r})")
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.errors, [])
        self.assertEqual(value[0], {"arm": []})
        self.assertEqual(set(value[1]), {"slab", "post"})
        for lines in value[1].values():
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0][0], 24, "a box has 12 feature edges at 30 degrees")
            self.assertEqual(lines[0][1:], ["#11191d", 0.5])
        self.assertEqual([item["code"] for item in page.diagnostics()], ["EDGE_LINES_ROBOT"])

    def test_id_pass_gives_one_flat_colour_per_asset(self) -> None:
        spec = {**CREASE, "assets": CREASE["assets"] + [
            {"id": "pin", "primitive": {"type": "cylinder", "radius": 0.02, "height": 0.1}, "pose": {"position": [0.12, 0.09, 0.06]}}],
            "mods": ["id-pass"], "style": "warm"}   # with the default look's occlusion and edge lines
        page = look_viewer("ids", spec)
        value = page.js("(()=>{const api=window.__roboRender;const rr=window.__h.rr(0);const post=()=>rr.assets.post.meshes[0].material.type;"
                        "const before=post();api.state.set('id-pass','enabled',true);const on=api.state.get('id-pass','result');"
                        "const flat=api.state.get('render','flat');const during=post();api.state.set('id-pass','enabled',false);"
                        "return {before,during,after:post(),on,flat,flatAfter:api.state.get('render','flat'),background:rr.scene.background}})()")
        self.clean(page)
        result = value["on"]
        self.assertEqual(set(result["legend"]), {"slab", "post", "pin"})
        self.assertEqual(len(set(result["legend"].values())), 3)
        self.assertTrue(all(count > 0 for count in result["pixels"].values()), result)
        self.assertEqual(result["otherPixels"], 0, "every pixel is an asset colour or the background")
        self.assertEqual(sum(result["pixels"].values()) + result["backgroundPixels"], result["width"] * result["height"])
        self.assertEqual((value["before"], value["during"], value["after"]),
                         ("MeshStandardMaterial", "MeshBasicMaterial", "MeshStandardMaterial"))
        self.assertTrue(value["flat"])
        self.assertFalse(value["flatAfter"])
        self.assertIsNone(value["background"], "the style's transparent stage comes back")


# ---------------------------------------------------------------------------- the stage's CAD ground and viewcube

GROUND_BOX = {"id": "block", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "color": "#303030",
              "pose": {"position": [0.3, 0.05, 0.3]}}
TOP_DOWN = {"id": "down", "position": [0, 1.6, 0.0016], "target": [0, 0, 0], "fov": 40}

# The cad style's stage token (mods/cad/mod.js): what a style turns the CAD ground's options on with.
# A stage option turned off, by option.
STAGE_OFF = {"canvas": "none", "grid": "none", "shadow": "none", "axes": False, "reflection": False}


def stage_style(options: dict, root: Path | None = None, tokens: dict | None = None) -> str:
    """A user style, as the mod API offers it: it extends the cad style and overrides stage
    `options` (None turns an option off), or sets `tokens` as given. Returns its path for a
    spec's mods."""
    stage = {key: STAGE_OFF[key] if value is None else value for key, value in options.items()}
    manifest = {"style": True, "extends": "cad", "tokens": {"stage": stage}} if tokens is None else {"style": True, **tokens}
    name = "stage-" + hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()[:10]
    return str(make_mod(root or workdir("looks"), name, "export function register(on) {}\n", manifest))


def styled(options: dict, spec: dict) -> dict:
    """`spec` in a user style whose stage token is the cad style's with `options`."""
    path = stage_style(options)
    return {**spec, "style": Path(path).name, "mods": [*spec.get("mods", []), path]}


def ground_viewer(name: str, spec: dict, points: list) -> tuple[Page, dict]:
    """What a person sees at canvas pixels: the canvas over the pane's CSS stage, at world points or [x, y] pixels."""
    page = look_viewer(name, spec)
    return page, page.call("composite", points, 0)


@requires_chrome
class StageGroundTests(unittest.TestCase):
    """The stage's CAD ground options against levels measured on a CAD application's own canvas: a
    white or #2e3440 canvas, grid ink, axis colours, a top-down shadow that keeps 80 % of the ground."""

    def clean(self, page: Page) -> None:
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.diagnostics(), [])
        self.assertEqual(page.errors, [])

    def spec(self, options: dict, **extra) -> dict:
        return styled(options, {"schemaVersion": 1, "title": "Ground", "assets": [GROUND_BOX], "views": [TOP_DOWN], **extra})

    def test_canvas_levels(self) -> None:
        corners = [[3, 3], [400, 3], [3, 300]]
        for canvas, level in (("light", [255, 255, 255]), ("dark", [46, 52, 64])):
            with self.subTest(canvas=canvas):
                page, value = ground_viewer(f"stage-{canvas}", self.spec({"canvas": canvas, "grid": None, "axes": None}), corners)
                self.clean(page)
                self.assertEqual(value["stage"], level)
                for sample in value["samples"]:
                    for got, want in zip(sample, level):
                        self.assertAlmostEqual(got, want, delta=1)

    def test_grid_lines_present_or_absent(self) -> None:
        # A row of pixels across open ground, away from the axes: every 5 mm-to-metres level
        # leaves lines; with the grid off the row is flat canvas.
        row = [[x, 120] for x in range(20, 420)]
        counts = {}
        for grid in ("adaptive", None):
            page, value = ground_viewer(f"grid-{grid}", self.spec({"grid": grid, "axes": None, "shadow": None}), row)
            self.clean(page)
            counts[grid] = sum(1 for sample in value["samples"] if max(255 - channel for channel in sample) > 3)
        self.assertGreater(counts["adaptive"], 8, counts)
        self.assertEqual(counts[None], 0, counts)

    def test_axis_lines_follow_the_source_convention(self) -> None:
        # Top-down, internal +X runs right and internal -Z runs up the screen. A Z-up source (URDF)
        # puts its X axis red along internal X and its Y axis green along internal -Z; a Y-up source
        # (primitives) puts X red along internal X and Z blue along internal Z.
        write(workdir("looks") / "arm.urdf", ARM_URDF)
        urdf = {"id": "arm", "path": "arm.urdf", "units": "m", "upAxis": "Z", "pose": {"position": [0.3, 0, 0.3]}}
        points = [[-0.4, 0, 0], [0, 0, -0.4]]
        cases = {"Z": ({"lens": "articulated", "assets": [urdf]}, ("red", "green")),
                 "Y": ({"assets": [GROUND_BOX]}, ("red", "blue"))}
        for up, (assets, expected) in cases.items():
            with self.subTest(source_up=up):
                spec = {**self.spec({"grid": None, "shadow": None}), **assets}
                page, value = ground_viewer(f"axes-{up}", spec, points)
                self.clean(page)
                names = []
                for r, g, b in value["samples"]:
                    hue = {"red": r - max(g, b), "green": g - max(r, b), "blue": b - max(r, g)}
                    names.append(max(hue, key=hue.get))
                    self.assertLess(min(r, g, b), 235, f"no line at the sampled pixel: {value['samples']}")
                self.assertEqual(tuple(names), expected)

    def test_top_down_shadow_under_a_box_keeps_80_percent_of_the_ground(self) -> None:
        floating = {**GROUND_BOX, "pose": {"position": [0, 0.25, 0]}}
        camera = {"id": "oblique", "position": [0, 0.8, 0.8], "target": [0, 0, 0], "fov": 40}
        points = [[0, 0, 0], [0.45, 0, 0.2]]
        levels = {}
        for shadow in ("top-down", None):
            spec = {**self.spec({"grid": None, "axes": None, "shadow": shadow, "groundAt": "origin"}),
                    "assets": [floating], "views": [camera]}
            page, value = ground_viewer(f"shadow-{shadow}", spec, points)
            self.clean(page)
            levels[shadow] = [sum(sample) / 3 for sample in value["samples"]]
        under, open_ground = levels["top-down"]
        self.assertAlmostEqual(open_ground, 255, delta=1)
        self.assertAlmostEqual(under / open_ground, 0.8, delta=0.02)
        self.assertAlmostEqual(levels[None][0], 255, delta=1, msg="no shadow when it is off")

    def test_the_top_down_shadow_follows_the_content_and_not_the_view(self) -> None:
        # The silhouette is drawn again when a part moves or hides, and not when only the view
        # changes. Its draw is the one render with a material over the whole scene (the occlusion's
        # normal pass is another, so the occlusion stays off here).
        floating = {**GROUND_BOX, "pose": {"position": [0, 0.25, 0]}}
        camera = {"id": "oblique", "position": [0, 0.8, 0.8], "target": [0, 0, 0], "fov": 40}
        spec = {**self.spec({"grid": None, "axes": None, "groundAt": "origin"}), "assets": [floating], "views": [camera]}
        spec["mods"] = [*spec["mods"], "-ambient-occlusion"]
        page = look_viewer("shadow-follows", spec)
        self.clean(page)
        page.js("""(() => { const r = window.__h.rr(0).renderer; const render = r.render.bind(r); window.__silhouettes = 0;
          r.render = (scene, camera) => { if (scene.overrideMaterial) window.__silhouettes += 1; return render(scene, camera); };
          return true; })()""")
        silhouettes = lambda: page.js("window.__silhouettes")
        here, there = [-0.035, 0, 0], [0.065, 0, 0]   # under the box, and under it once moved 0.06 along x
        shade = lambda: [sum(sample) / 3 / 255 for sample in page.call("composite", [here, there], 0)["samples"]]
        self.assertAlmostEqual(shade()[0], 0.8, delta=0.02)
        page.drag()
        page.settle()
        self.assertEqual(silhouettes(), 0, "the view moved, the content did not: the shadow is not drawn again")
        page.js("window.__h.rr(0).assets.block.root.position.x += 0.06")
        page.settle()
        self.assertEqual(silhouettes(), 1)
        page.preset("oblique")
        page.settle()
        drawn = silhouettes()
        under_old, under_new = shade()
        self.assertAlmostEqual(under_old, 1, delta=0.01, msg="no shadow where the part was")
        self.assertAlmostEqual(under_new, 0.8, delta=0.02, msg="the shadow under the part where it is now")
        page.js("window.__h.rr(0).assets.block.root.visible = false")
        page.settle()
        self.assertEqual(silhouettes(), drawn + 1)
        self.assertAlmostEqual(shade()[1], 1, delta=0.01, msg="a hidden part casts no shadow")

    def test_reflection_darkens_the_ground_under_a_dark_part(self) -> None:
        sitting = {**GROUND_BOX, "color": "#101010", "pose": {"position": [0, 0.05, 0]}}
        camera = {"id": "oblique", "position": [0, 0.5, 0.9], "target": [0, 0.03, 0], "fov": 30}
        point = [[0, -0.004, 0.05]]   # the box's front face just above the ground, mirrored
        levels = {}
        for reflection in (True, False):
            spec = {**self.spec({"grid": None, "axes": None, "shadow": None, "reflection": reflection}),
                    "assets": [sitting], "views": [camera]}
            page, value = ground_viewer(f"reflection-{reflection}", spec, point)
            self.clean(page)
            levels[reflection] = sum(value["samples"][0]) / 3
        self.assertAlmostEqual(levels[False], 255, delta=1)
        self.assertLess(levels[True], levels[False] - 2)
        self.assertGreater(levels[True], 200, "a faint reflection, not a mirror")

    def test_a_floor_reaches_the_horizon_at_any_zoom(self) -> None:
        # The floor ends only where the grid's horizon fade ends, which follows the camera's distance:
        # seen from above, near or far out, every floor point in view is the floor's colour (no
        # disc around the content); seen low, the floor meets the background at the horizon.
        floor = {"floor": "#808080", "grid": None, "axes": None, "shadow": None}
        views = {"near": (TOP_DOWN, [[0.23, 0, 0.3], [0.0, 0, 0.3], [-0.4, 0, -0.4]]),
                 "far": ({"id": "far", "position": [0, 8, 0.008], "target": [0, 0, 0], "fov": 40},
                         [[0.23, 0, 0.3], [-1.5, 0, -1.5], [2.0, 0, 1.0]])}
        for name, (camera, points) in views.items():
            with self.subTest(view=name):
                page, value = ground_viewer(f"floor-{name}", self.spec(floor, views=[camera]), points)
                self.clean(page)
                for point, sample in zip(points, value["samples"]):
                    self.assertAlmostEqual(sum(sample) / 3, 128, delta=2, msg=(point, sample))
        low = {"id": "low", "position": [0, 0.25, 2.5], "target": [0, 0.05, 0], "fov": 40}
        page, value = ground_viewer("floor-horizon", self.spec(floor, views=[low]), [[0, 0, 1.5], [200, 3]])
        self.clean(page)
        near, sky = (sum(sample) / 3 for sample in value["samples"])
        self.assertAlmostEqual(near, 128, delta=2, msg=value["samples"])
        self.assertAlmostEqual(sky, 255, delta=1, msg="beyond the horizon is the background")

    def test_from_below_the_floor_shadow_and_reflection_are_gone_and_the_grid_stays(self) -> None:
        # Every canvas pixel (colour or alpha) the ground changes: with it drawn against with it hidden.
        changed = """(() => { const p = window.__h.rr(0); const ground = p.parts.named('ground')[0];
          const shown = window.__h.picture(0).data; ground.visible = false; const bare = window.__h.picture(0).data; ground.visible = true;
          let n = 0; for (let i = 0; i < shown.length; i += 4) if ([0, 1, 2, 3].some(k => Math.abs(shown[i + k] - bare[i + k]) > 2)) n++;
          return n; })()"""
        target = [0.3, 0.05, 0.3]
        views = {"above": [0.8, 0.45, 0.9], "below": [0.8, -0.35, 0.9]}
        found = {}
        for grid in (None, "adaptive"):
            for name, position in views.items():
                spec = self.spec({"floor": "#808080", "grid": grid, "axes": None, "shadow": "top-down", "reflection": True},
                                 views=[{"id": name, "position": position, "target": target, "fov": 40}])
                page = look_viewer(f"floor-{name}-{grid}", spec)
                self.clean(page)
                found[(name, grid)] = page.js(changed)
        self.assertGreater(found[("above", None)], 10000, found)
        self.assertEqual(found[("below", None)], 0, f"from below the ground leaves the picture alone: {found}")
        self.assertGreater(found[("below", "adaptive")], 200, f"the grid stays from below: {found}")

    def test_the_floor_fades_as_the_camera_crosses_the_ground(self) -> None:
        # Lowering the camera through the ground plane in steps of half a degree or so: the floor at
        # a point beside the block fades into the canvas without a jump.
        spec = self.spec({"floor": "#808080", "grid": None, "axes": None, "shadow": None},
                         views=[{"id": "low", "position": [1.3, 0.2, 0.3], "target": [0.3, 0, 0.3], "fov": 40}])
        page = look_viewer("floor-crossing", spec)
        self.clean(page)
        levels = page.js("""(() => { const p = window.__h.rr(0); const out = [];
          for (const degrees of [6, 4, 3, 2.5, 2, 1.5, 1, 0.5, -0.5, -2]) {
            const a = degrees * Math.PI / 180;
            p.emit('camera.set', {reason: 'focus', camera: {position: [0.3 + Math.cos(a), Math.sin(a), 0.3], up: [0, 1, 0]}, target: [0.3, 0, 0.3]});
            out.push(window.__h.composite([[0.3, 0, 0.37]], 0).samples[0].reduce((x, y) => x + y) / 3);
          }
          return out; })()""")
        steps = [b - a for a, b in zip(levels, levels[1:])]
        self.assertLess(levels[0], 140, levels)
        self.assertAlmostEqual(levels[-1], 255, delta=1, msg=levels)
        self.assertTrue(all(step >= -1 for step in steps), f"the floor only fades as the camera lowers: {levels}")
        self.assertLess(max(steps), 50, f"no jump: {levels}")

    def test_cad_style_dresses_one_ground_beside_section_and_occlusion(self) -> None:
        script = ("(()=>{const rr=window.__h.rr(0);const shown=[];"
                  "rr.parts.dressing().forEach(o=>{if(o.parent===rr.scene&&o.visible&&o.name!=='section-outline')shown.push(o.name||o.type)});"
                  "return {shown,background:rr.scene.background,stage:getComputedStyle(rr.ui.slots.pane).backgroundColor,"
                  "lights:rr.scene.children.filter(o=>o.isLight).map(o=>o.type)}})()")
        page = look_viewer("stack", {"schemaVersion": 1, "title": "Ground", "style": "cad", "mods": ["section"],
                                     "assets": [GROUND_BOX], "views": [TOP_DOWN],
                                     "section": {"normal": [1, 0, 0], "offset": 0.3}})
        value = page.js(script)
        self.clean(page)
        # The stage's dressing at the scene's root (the cut's own outline aside): one ground.
        self.assertEqual(value["shown"], ["stage-ground"], "one ground: no grid of lines, no contact ground")
        self.assertIsNone(value["background"])
        self.assertEqual(value["stage"], "rgb(255, 255, 255)")
        self.assertEqual(value["lights"], ["HemisphereLight", "DirectionalLight", "DirectionalLight", "DirectionalLight"],
                         "the neutral style's view lights")
        page = look_viewer("stack-dark-canvas", self.spec({"canvas": "dark"}, mods=["section"],
                                                           section={"normal": [1, 0, 0], "offset": 0.3}))
        value = page.js(script)
        self.clean(page)
        self.assertEqual(value["stage"], "rgb(46, 52, 64)")

    def test_the_cad_style_keeps_the_models_own_colours(self) -> None:
        # A primitive's colour stands; one without a colour is the STEP converter's uncoloured grey;
        # under the neutral style the same uncoloured part takes a palette colour.
        assets = [GROUND_BOX, {"id": "plain", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "pose": {"position": [-0.3, 0.05, 0]}}]
        colours = "Object.fromEntries(Object.entries(window.__h.rr(0).assets).map(([id,r])=>[id,'#'+r.meshes[0].material.color.getHexString()]))"
        cad = look_viewer("own-colours", {"schemaVersion": 1, "style": "cad", "assets": assets}).js(colours)
        self.assertEqual(cad, {"block": "#303030", "plain": "#cccccc"})
        neutral = look_viewer("palette-colours", {"schemaVersion": 1, "assets": assets}).js(colours)
        self.assertEqual(neutral["block"], "#303030")
        self.assertNotEqual(neutral["plain"], "#cccccc")

    def test_a_stage_token_the_stage_cannot_build_is_refused_at_build(self) -> None:
        cases = (({"grid": "lines"}, "STYLE_INCOMPLETE", "gridColor"), ({"canvas": None}, "STYLE_INVALID", "canvas"),
                 ({"shadow": "under"}, "STYLE_INVALID", "'contact'"), ({"lights": "spot"}, "STYLE_INVALID", "'fixed'"),
                 ({"gridColour": "#ffffff"}, "STYLE_TOKEN_UNKNOWN", "gridColor"), ({"floor": "grey"}, "STYLE_INVALID", "floor"))
        for options, code, words in cases:
            with self.subTest(options=options), self.assertRaises(RenderRefusal) as caught:
                look_viewer(f"bad-token-{code}-{words}", self.spec(options))
            self.assertEqual(caught.exception.code, code)
            self.assertIn(words, caught.exception.reason + caught.exception.remedy)


# The cube's faces in the model's source convention, as directions in the Y-up internal frame
# (references/mods.md, viewcube): TOP +Y, FRONT +Z, RIGHT +X.
FACE = {"TOP": [0, 1, 0], "BOTTOM": [0, -1, 0], "FRONT": [0, 0, 1], "BACK": [0, 0, -1], "RIGHT": [1, 0, 0], "LEFT": [-1, 0, 0]}
STEP_ACTIONS = ("step-up", "step-down", "step-left", "step-right")

# The cube draws on its own canvas, and its tests read the camera, the cube's controls and that
# canvas, never the pane's shading: the pane draws without ambient occlusion, which is most of
# what a frame costs where WebGL runs in software.
CUBE_SCENE = {
    "schemaVersion": 1, "title": "Cube", "style": "cad", "mods": ["viewcube", "-ambient-occlusion"],
    "assets": [{"id": "block", "primitive": {"type": "box", "size": [0.2, 0.1, 0.12]}, "pose": {"position": [0, 0.05, 0]}}],
    "views": [{"id": "start", "orbit": {"azimuth": -50, "elevation": 28, "fit": 0.8}, "fov": 35}],
}


def cube_viewer(spec: dict = CUBE_SCENE, query: str = "", reduced: bool = False) -> Page:
    return viewer(spec, workdir("cube"), query=query, size=(1100, 760), reduced=reduced)


def click_region_clocked(page: Page, name: str, fractions: tuple[float, ...], pane: int = 0) -> tuple[list[dict], dict[float, dict]]:
    """Click a cube region with the page clock held still, then step the clock through the tween.

    Holding the clock makes every pose a function of the clock alone, so neither machine load nor
    frame rate changes what the test sees. Returns every camera.set of the move and the last one at
    each clock step (a fraction of the tween).
    """
    where = page.cube_regions(pane)
    if name not in where:
        raise AssertionError(f"region {name} not on screen; visible: {sorted(where)}")
    start = page.js("window.__h.clock.hold()")
    before = len(page.camera_sets())
    try:
        page.click(*where[name])
        steps = {}
        for fraction in (*fractions, 1.0):
            page.js(f"window.__h.clock.set({start + fraction * TWEEN_MS})")
            page.tick()
            steps[fraction] = page.camera_sets()[-1]
    finally:
        page.js("window.__h.clock.release()")
    page.settle()
    return page.camera_sets()[before:], steps


def last_direction(events: list[dict]) -> list[float]:
    final = events[-1]
    return [p - t for p, t in zip(final["position"], final["target"])]


@requires_chrome
class ViewCubeModTests(unittest.TestCase):
    """The opt-in viewcube mod: its own canvas, hover regions picked by its own raycast, clicks
    that turn the camera through camera.set, drag-to-orbit, home, turn arrows, captures."""

    def setUp(self) -> None:
        self.page = cube_viewer()
        self.start = self.page.view()

    def assertDirection(self, got: list[float], want: list[float], tolerance: float = 1e-4) -> None:
        self.assertGreater(dot(unit(got), unit(want)), 1 - tolerance, (got, want))

    def test_01_ready_and_cube_on_its_own_canvas(self) -> None:
        s = self.page
        self.assertTrue(s.verdict["ready"], s.verdict)
        self.assertEqual(s.diagnostics(), [])
        self.assertEqual(s.errors, [])
        same = s.js("document.querySelector('canvas' + window.__h.cube(0)) === window.__h.rr(0).canvas")
        self.assertFalse(same, "the cube draws on its own canvas, never the pane's")
        self.assertEqual(s.cube_count(), 1)

    def test_02_hover_finds_faces_edges_and_corners(self) -> None:
        found = self.page.cube_regions()
        kinds = {name.count("-") for name in found}
        self.assertEqual(kinds, {0, 1, 2}, sorted(found))
        self.assertTrue({"top", "front", "right", "front-right", "top-front-right"} <= set(found), sorted(found))

    def test_03_edge_corner_and_face_clicks_turn_the_camera(self) -> None:
        s = self.page
        fractions = (0.25, 0.5, 0.75)
        for region, direction in (("front-right", [1, 0, 1]), ("top-front-right", [1, 1, 1]), ("top", [0, 1, 0])):
            with self.subTest(region=region):
                start = s.view()["direction"]
                events, steps = click_region_clocked(s, region, fractions)
                self.assertEqual({event["reason"] for event in events}, {"viewcube"})
                self.assertDirection(last_direction(events), direction, 1e-5)
                self.assertDirection(s.view()["direction"], direction)
                # Eased, not a jump: at each clock step the view has turned ease(t) of the way.
                whole = angle(start, last_direction(events))
                self.assertGreater(whole, 0.1)
                for fraction in fractions:
                    turned = angle(start, last_direction([steps[fraction]]))
                    self.assertAlmostEqual(turned / whole, ease(fraction), delta=1e-3, msg=(region, fraction))
                distinct = {tuple(round(v, 6) for v in event["position"]) for event in events}
                self.assertGreaterEqual(len(distinct), len(fractions) + 1, "one camera.set per eased step")
        view = s.view()
        self.assertDirection(view["screenUp"], [0, 0, -1], 1e-3)   # top view: BACK is up the screen
        self.assertEqual(view["up"], [0, 1, 0])

    def test_04_turn_arrows_in_an_orthogonal_view(self) -> None:
        s = self.page
        s.click_region("top")
        controls = ("home", "turn-left", "turn-right", "menu", *STEP_ACTIONS)
        self.assertEqual({action: s.cube_control(action)["shown"] for action in controls}, dict.fromkeys(controls, True))
        before = s.view()
        s.cube_press("turn-left")
        s.settle()
        after = s.view()
        self.assertDirection(after["direction"], [0, 1, 0], 1e-5)
        self.assertLess(abs(dot(before["screenUp"], after["screenUp"])), 1e-3, "a quarter turn about the line of sight")
        s.click_region("top-front-right")
        self.assertEqual({action: s.cube_control(action)["shown"] for action in controls},
                         {"home": True, "turn-left": False, "turn-right": False, "menu": True, **dict.fromkeys(STEP_ACTIONS, False)})

    def face(self, region: str) -> None:
        """Look from a face of the cube, from the home view, where the front, top and right show."""
        self.page.cube_press("home")
        self.page.settle()
        self.page.click_region(region)

    def step(self, action: str) -> list[dict]:
        s = self.page
        count = len(s.camera_sets())
        s.cube_press(action)
        s.settle()
        events = s.camera_sets()[count:]
        self.assertEqual({event["reason"] for event in events}, {"viewcube"})
        self.assertGreater(len(events), 1, "eased, not a jump")
        return events

    def test_04b_step_triangles_land_on_the_face_beside(self) -> None:
        s = self.page
        for action, face in (("step-up", "TOP"), ("step-down", "BOTTOM"), ("step-left", "LEFT"), ("step-right", "RIGHT")):
            with self.subTest(action=action):
                self.face("front")
                self.step(action)
                self.assertDirection(s.view()["direction"], FACE[face])
                self.assertTrue(s.cube_control(action)["shown"], "a face view again: the triangles stay")
        # The opposite triangle steps back to the same view, screen up included.
        self.face("front")
        start = s.view()
        for there, back in (("step-up", "step-down"), ("step-down", "step-up"), ("step-left", "step-right"), ("step-right", "step-left")):
            with self.subTest(there=there):
                self.step(there)
                self.step(back)
                self.assertDirection(s.view()["direction"], start["direction"])
                self.assertDirection(s.view()["screenUp"], start["screenUp"])
        # Up from FRONT rolls over the top edge: the top view has FRONT at the bottom of the screen,
        # kept on world up a hair off the pole as a face click leaves it.
        self.step("step-up")
        self.assertDirection(s.view()["screenUp"], FACE["BACK"], 1e-3)
        self.assertEqual(s.view()["up"], [0, 1, 0])

    def test_04c_step_triangles_follow_a_quarter_turn(self) -> None:
        # FRONT turned a quarter counter-clockwise: RIGHT is up the screen, TOP on its left.
        s = self.page
        for action, face in (("step-up", "RIGHT"), ("step-down", "LEFT"), ("step-left", "TOP"), ("step-right", "BOTTOM")):
            with self.subTest(action=action):
                self.face("front")
                s.cube_press("turn-left")
                s.settle()
                self.assertDirection(s.view()["screenUp"], FACE["RIGHT"], 1e-3)
                self.step(action)
                self.assertDirection(s.view()["direction"], FACE[face])
        # From a turned top view too: each triangle lands on the face its screen side shows.
        self.face("top")
        s.cube_press("turn-right")
        s.settle()
        view = s.view()
        right = [view["screenUp"][1] * view["direction"][2] - view["screenUp"][2] * view["direction"][1],
                 view["screenUp"][2] * view["direction"][0] - view["screenUp"][0] * view["direction"][2],
                 view["screenUp"][0] * view["direction"][1] - view["screenUp"][1] * view["direction"][0]]   # up x toward the camera
        sides = {"step-up": view["screenUp"], "step-down": [-v for v in view["screenUp"]], "step-right": right, "step-left": [-v for v in right]}
        for action, toward in sides.items():
            with self.subTest(top_action=action):
                self.face("top")
                s.cube_press("turn-right")
                s.settle()
                self.step(action)
                self.assertDirection(s.view()["direction"], [round(v) for v in toward])

    def test_05_drag_orbits_without_snapping(self) -> None:
        s = self.page
        s.click_region("top-front-right")
        x, y, w, h = s.cube_rect()
        before = s.view()
        count = len(s.camera_sets())
        s.drag_from(x + w / 2, y + h / 2, 40, 0)
        s.settle()
        events = s.camera_sets()[count:]
        self.assertGreaterEqual(len(events), 4)
        self.assertEqual({event["reason"] for event in events}, {"viewcube"})
        after = s.view()
        self.assertLess(dot(before["direction"], after["direction"]), 0.99, "the camera orbited")
        self.assertAlmostEqual(before["direction"][1], after["direction"][1], delta=0.02, msg="a horizontal drag keeps the elevation")

    def test_06_home_returns_to_the_first_preset(self) -> None:
        s = self.page
        s.click_region("front")
        self.assertDirection(s.view()["direction"], [0, 0, 1])
        s.click_region("top-front")
        self.assertDirection(s.view()["direction"], [0, 1, 1])
        count = len(s.camera_sets())
        s.cube_press("home")
        s.settle()
        events = s.camera_sets()[count:]
        self.assertIn(("preset", "start"), {(event["reason"], event["subject"]) for event in events})
        for got, want in zip(s.view()["position"], self.start["position"]):
            self.assertAlmostEqual(got, want, places=4)


@requires_chrome
class ViewCubeSessionTests(unittest.TestCase):
    """Reduced motion, compare sync and captures, each on its own page."""

    def test_home_without_presets_is_upright_after_rolls(self) -> None:
        # No preset to go home to: Home turns back to the opening view's direction and up, however
        # the view was rolled since, and frames the content.
        page = cube_viewer({key: value for key, value in CUBE_SCENE.items() if key != "views"})
        opening = page.view()
        page.click_region("front")
        for _ in range(3):
            page.cube_press("turn-right")
            page.settle()
        self.assertLess(page.view()["screenUp"][1], 0.5, "the view is rolled before Home")
        page.cube_press("home")
        page.settle()
        home = page.view()
        self.assertGreater(dot(home["direction"], opening["direction"]), 1 - 1e-6, (home, opening))
        self.assertGreater(dot(home["screenUp"], opening["screenUp"]), 1 - 1e-6, (home, opening))

    def test_reduced_motion_moves_in_one_camera_set(self) -> None:
        page = cube_viewer(reduced=True)
        events = page.click_region("top-front-right")
        self.assertEqual(len(events), 1)
        self.assertGreater(dot(unit([p - t for p, t in zip(events[0]["position"], events[0]["target"])]), unit([1, 1, 1])), 1 - 1e-6)

    def test_compare_panes_follow_a_cube_click(self) -> None:
        root = workdir("cube")
        pane = {key: value for key, value in CUBE_SCENE.items() if key not in ("mods", "title")}
        write(root / "left.json", {**pane, "title": "Left"})
        write(root / "right.json", {**pane, "title": "Right"})
        page = cube_viewer({"schemaVersion": 1, "title": "Compare", "mods": ["viewcube"],
                            "compare": [{"id": "left", "spec": "left.json"}, {"id": "right", "spec": "right.json"}]})
        self.assertEqual(page.cube_count(), 2)
        page.click_region("top", pane=0)
        for index in (0, 1):
            self.assertGreater(dot(unit(page.view(index)["direction"]), [0, 1, 0]), 1 - 1e-5, index)

    def cube_pixels_in_capture(self, capture: bool) -> int:
        page = cube_viewer(styled({"grid": None, "axes": None}, {**CUBE_SCENE, "viewcube": {"capture": capture}}), query="?capture")
        page.capture_frame("start", 0)
        # The cube's corner (top-right, default size), whether or not the cube is shown.
        left, top, width, _ = page.canvas_rect()
        png = page.screenshot({"x": left + width - 12 - 130, "y": top + 44, "width": 130, "height": 130})
        _, _, rows = decode_png(png)
        return sum(1 for row in rows for pixel in row if max(pixel[:3]) - min(pixel[:3]) > 40 or max(pixel[:3]) < 200)

    def test_captures_leave_the_cube_out_unless_asked(self) -> None:
        self.assertEqual(self.cube_pixels_in_capture(False), 0, "a capture shows the stage, not the cube")
        self.assertGreater(self.cube_pixels_in_capture(True), 200, "config capture: true puts it back")


# ---------------------------------------------------------------------------- navigation layout

@requires_chrome
class CubeLayoutTests(unittest.TestCase):
    """Home on the cube, shown on hover; the cube's menu: home, projection, a home of one's own, fit."""

    def setUp(self) -> None:
        self.page = cube_viewer()

    def cube(self) -> list[float]:
        x, y, w, h = self.page.cube_rect()
        return [x, y, x + w, y + h]

    def test_01_controls_stay_on_the_cube_square_and_show_on_hover(self) -> None:
        s = self.page
        s.click_region("top")   # an orthogonal view, so the quarter-turn arrows show too
        cube = self.cube()
        # Nothing hangs below or beside the cube: every control lies on its square.
        for action in ("home", "menu", "turn-left", "turn-right", *STEP_ACTIONS):
            box_ = s.cube_control(action)["rect"]
            with self.subTest(action=action):
                self.assertGreaterEqual(box_[0], cube[0] - 4)
                self.assertLessEqual(box_[2], cube[2] + 4)
                self.assertGreaterEqual(box_[1], cube[1] - 4)
                self.assertLessEqual(box_[3], cube[3] + 4)
        opacity = "getComputedStyle(window.__h.cubeControl('home', 0)).opacity"
        s.hover(5, 300)
        self.assertTrue(s.until(f"{opacity} === '0'", 10), "hidden while the pointer is away")
        s.hover((cube[0] + cube[2]) / 2, (cube[1] + cube[3]) / 2)
        self.assertTrue(s.until(f"{opacity} === '1'", 10))
        s.hover(5, 300)

    def test_01b_every_icon_sits_centred_in_its_button(self) -> None:
        s = self.page
        s.click_region("front")   # a face view, so the roll arrows and step triangles show too
        for action in ("home", "menu", "turn-left", "turn-right", *STEP_ACTIONS):
            with self.subTest(action=action):
                got = s.cube_icon(action)
                button, icon = got["button"], got["icon"]
                self.assertGreater(icon[2] - icon[0], 4, got)
                for axis in (0, 1):
                    self.assertAlmostEqual((icon[axis] + icon[axis + 2]) / 2, (button[axis] + button[axis + 2]) / 2, delta=0.5,
                                           msg=(action, "xy"[axis], got))

    def test_01c_face_view_controls_show_on_hover_and_not_while_moving(self) -> None:
        s = self.page
        s.click_region("front")
        controls = ("turn-left", "turn-right", *STEP_ACTIONS)
        x, y, w, h = s.cube_rect()
        opacity = "getComputedStyle(window.__h.cubeControl('step-up', 0)).opacity"
        s.hover(5, 300)
        self.assertTrue(s.until(f"{opacity} === '0'", 10), "hidden while the pointer is away")
        s.hover(x + w * 0.12, y + h * 0.55)
        self.assertTrue(s.until(f"{opacity} === '1'", 10), "shown with the pointer over the cube")
        # Mid-move none of them shows; once the view lands on a face they are back.
        start = s.js("window.__h.clock.hold()")
        try:
            s.cube_press("step-up")
            s.js(f"window.__h.clock.set({start + TWEEN_MS / 2})")
            s.tick()
            self.assertEqual({action: s.cube_control(action)["shown"] for action in controls}, dict.fromkeys(controls, False))
        finally:
            s.js("window.__h.clock.release()")
        s.settle()
        self.assertEqual({action: s.cube_control(action)["shown"] for action in controls}, dict.fromkeys(controls, True))
        s.hover(5, 300)

    def test_02_menu_items(self) -> None:
        s = self.page
        s.cube_press("menu")
        self.assertEqual(s.cube_menu()["items"], ["Go home", "Perspective", "Orthographic", "Set current view as home", "Fit"])
        self.assertEqual(s.cube_control("projection-perspective")["checked"], "true")
        s.cube_press("menu-fit")
        s.settle()
        self.assertFalse(s.cube_menu()["open"])
        self.assertEqual(s.camera_sets()[-1]["reason"], "fit")

    def test_03_set_current_view_as_home(self) -> None:
        s = self.page
        s.click_region("top-front-right")
        home = s.view()
        s.cube_press("set-home")
        self.assertFalse(s.cube_control("reset-home")["hidden"])
        s.click_region("front")
        s.cube_press("menu-home")
        s.settle()
        for got, want in zip(s.view()["position"], home["position"]):
            self.assertAlmostEqual(got, want, places=4)
        # Reset home: home is the first preset again.
        s.cube_press("reset-home")
        count = len(s.camera_sets())
        s.cube_press("home")
        s.settle()
        self.assertIn(("preset", "start"), {(event["reason"], event["subject"]) for event in s.camera_sets()[count:]})


# Fusion's own ViewCube, measured off the live app: each control's glyph box in a face view, in
# half-faces about the face's centre (the face spans -1..1, y up): [centre x, centre y, width, height].
FUSION_GLYPHS = {
    "step-up": [0, 1.349, 0.448, 0.224], "step-down": [0, -1.349, 0.448, 0.224],
    "step-left": [-1.349, 0, 0.224, 0.448], "step-right": [1.349, 0, 0.224, 0.448],
    "turn-left": [1.130, 1.966, 1.099, 0.575], "turn-right": [2.009, 1.087, 0.575, 1.099],
    "home": [-1.728, 1.815, 0.674, 0.630], "menu": [1.815, -1.756, 0.478, 0.381],
}
# Ours draws home 0.3 half-faces further up and left than Fusion's, where no triad letter reaches
# it in any orientation (Fusion's touches its Z letter in the isometric view).
OUR_GLYPHS = {**FUSION_GLYPHS, "home": [-1.728 - 0.212, 1.815 + 0.212, 0.674, 0.630]}
# The views a person sees most, by the direction looked from (Y-up internal frame, Z-up source):
# Fusion's isometric Home view, two corners, an edge and a face.
VIEWS = {"isometric": [1, 1, 1], "corner top-back-left": [-1, 1, -1], "corner bottom-front-right": [1, -1, 1],
         "edge front-top": [0, 1, 1], "face front": [0, 0, 1]}
# Its glyph colours by page colour scheme: fill and outline, then under the pointer.
FUSION_COLOURS = {
    "light": {
        "step-up": ("rgb(227, 227, 227)", "rgb(112, 112, 112)", "rgb(181, 214, 242)", "rgb(0, 97, 191)"),
        "turn-right": ("rgb(255, 255, 255)", "rgb(117, 117, 117)", "rgb(187, 216, 243)", "rgb(5, 99, 193)"),
        "home": ("rgb(255, 255, 255)", "rgb(117, 117, 117)", "rgb(187, 216, 243)", "rgb(5, 99, 193)"),
        "menu": ("rgb(255, 255, 255)", "rgb(117, 117, 117)", "rgb(187, 216, 243)", "rgb(5, 99, 193)"),
    },
    "dark": {
        "step-up": ("rgb(227, 227, 227)", "rgb(63, 67, 76)", "rgb(181, 214, 242)", "rgb(0, 97, 191)"),
        "turn-right": ("rgb(240, 242, 246)", "rgb(27, 30, 37)", "rgb(187, 216, 243)", "rgb(5, 99, 193)"),
        "home": ("rgb(231, 233, 237)", "rgb(21, 24, 30)", "rgb(187, 216, 243)", "rgb(5, 99, 193)"),
        "menu": ("rgb(235, 237, 241)", "rgb(32, 37, 45)", "rgb(187, 216, 243)", "rgb(5, 99, 193)"),
    },
}
# Fusion's cube in its Home (isometric) view, measured off the live app: each axis letter's centre,
# half-faces about the cube's centre (y up).
FUSION_ISO_LETTERS = {"Z": (-1.47, 1.345), "X": (0.47, -2.01)}


@requires_chrome
class FusionCubeTests(unittest.TestCase):
    """The cube's controls, triad and shadow as Fusion's own cube draws them: placement in
    half-faces, colours on a light and a dark page, far triad rods behind the face, and the soft
    shadow under the cube's bottom edge in a face view."""

    @classmethod
    def setUpClass(cls) -> None:
        import trimesh
        cls.root = workdir("fusion-cube")
        trimesh.creation.box(extents=[0.2, 0.15, 0.1]).export(cls.root / "block.stl")
        # A Z-up source, as Fusion's model; no ambient occlusion, as in CUBE_SCENE.
        cls.spec = {"schemaVersion": 1, "title": "Fusion cube", "mods": ["viewcube", "-ambient-occlusion"],
                    "assets": [{"id": "block", "path": str(cls.root / "block.stl"), "units": "m", "upAxis": "Z"}],
                    "views": [{"id": "start", "orbit": {"azimuth": -50, "elevation": 28, "fit": 0.8}, "fov": 35}]}

    def open(self, style: str | None = None, plain: bool = False) -> Page:
        spec = {**self.spec, "style": style} if style else self.spec
        if plain:
            spec = styled({"grid": None, "axes": None}, spec)
        return viewer(spec, self.root, size=(1100, 760))

    def face(self, page: Page, region: str) -> tuple[float, float, float]:
        """Look from a face; the face's centre on screen and its half-width, px."""
        page.cube_press("home")
        page.settle()
        page.click_region(region)
        left, top, right, bottom = page.cube_face_box()
        self.assertAlmostEqual(right - left, bottom - top, delta=0.5, msg="a face view draws the face square")
        return (left + right) / 2, (top + bottom) / 2, (right - left) / 2

    def test_glyphs_sit_where_fusion_draws_them(self) -> None:
        s = self.open()
        cx, cy, half = self.face(s, "front")
        for action, (x, y, width, height) in OUR_GLYPHS.items():
            with self.subTest(action=action):
                left, top, right, bottom = s.cube_icon(action)["icon"]
                got = [((left + right) / 2 - cx) / half, (cy - (top + bottom) / 2) / half, (right - left) / half, (bottom - top) / half]
                for name, value, want in zip(("x", "y", "width", "height"), got, (x, y, width, height)):
                    self.assertAlmostEqual(value, want, delta=0.03, msg=(action, name, [round(v, 3) for v in got]))
        # Each is a real button: focusable, its page hook kept, no box drawn round the glyph.
        for action in FUSION_GLYPHS:
            with self.subTest(button=action):
                style = s.js(f"(b => [b.tagName, b.tabIndex, getComputedStyle(b).backgroundColor, getComputedStyle(b).borderTopWidth])"
                             f"(window.__h.cubeControl({json.dumps(action)}, 0))")
                self.assertEqual(style, ["BUTTON", 0, "rgba(0, 0, 0, 0)", "0px"])

    def test_colours_match_fusion_on_light_and_dark_pages(self) -> None:
        for style, scheme in (("dark", "dark"), ("neutral", "light")):
            s = self.open(style)
            cx, cy, half = self.face(s, "front")
            x, y, w, h = s.cube_rect()
            for action, (fill, stroke, hover_fill, hover_stroke) in FUSION_COLOURS[scheme].items():
                paint = f"(p => [getComputedStyle(p).fill, getComputedStyle(p).stroke])(window.__h.cubeControl({json.dumps(action)}, 0).querySelector('path'))"
                with self.subTest(style=style, action=action):
                    s.hover(x + w * 0.12, y + h * 0.55)
                    self.assertTrue(s.until(f"{paint}[0] === {json.dumps(fill)}", 5), s.js(paint))
                    self.assertEqual(s.js(paint), [fill, stroke])
                    s.hover(*s.js(f"window.__h.centreOf(window.__h.cubeControl({json.dumps(action)}, 0))"))
                    self.assertTrue(s.until(f"{paint}[0] === {json.dumps(hover_fill)}", 5), s.js(paint))
                    self.assertEqual(s.js(paint), [hover_fill, hover_stroke])
            s.hover(5, 300)

    def hued(self, seen: list, channel: int) -> list[tuple[float, float]]:
        """Points whose colour is strongly one channel: a triad rod or letter (the rods are about a
        pixel wide, so their pixels blend with the page)."""
        return [(x, y) for x, y, rgb in seen if rgb[channel] - max(v for i, v in enumerate(rgb) if i != channel) > 60]

    def look(self, page: Page, direction: list[float]) -> None:
        """Turn the pane's camera to look from `direction`, world up kept, as a view preset would."""
        page.js(f"""(() => {{ const rr = window.__h.rr(0); const T = rr.THREE; const t = rr.controls.target.clone();
          const d = rr.camera.position.distanceTo(t); const dir = new T.Vector3(...{json.dumps(direction)}).normalize();
          rr.emit('camera.set', {{ camera: {{ position: t.clone().addScaledVector(dir, d).toArray(), up: [0, 1, 0] }},
                                   target: t.toArray(), reason: 'test' }}); return true; }})()""")
        page.settle()

    def shown_controls(self, page: Page) -> list[str]:
        return page.js("['home', 'menu', 'turn-left', 'turn-right', 'step-up', 'step-down', 'step-left', 'step-right']"
                       ".filter(a => getComputedStyle(window.__h.cubeControl(a, 0)).display !== 'none')")

    def test_isometric_letters_sit_as_fusions(self) -> None:
        # Fusion's Home view is isometric from the top-front-right corner: the view people see most.
        for style in ("neutral", "dark"):
            with self.subTest(style=style):
                s = self.open(style, plain=style == "neutral")
                cx, cy, half = self.face(s, "front")   # the cube's centre stays at the canvas centre in every view
                self.look(s, VIEWS["isometric"])
                x, y, w, h = s.cube_rect()
                s.hover(x + w * 0.12, y + h * 0.62)   # over the cube's box, off the cube: controls shown, none lit
                s.until("getComputedStyle(window.__h.cubeControl('home', 0)).opacity === '1'", 5)
                seen = self.pixels(s, cx, cy, half)
                for name, channel in (("Z", 2), ("X", 0)):
                    want = FUSION_ISO_LETTERS[name]
                    near = [(px, py) for px, py in self.hued(seen, channel) if abs(px - want[0]) < 0.3 and abs(py - want[1]) < 0.3]
                    self.assertGreater(len(near), 15, (name, "its letter is where Fusion's is"))
                    got = (sum(p[0] for p in near) / len(near), sum(p[1] for p in near) / len(near))
                    self.assertAlmostEqual(got[0], want[0], delta=0.1, msg=(name, got))
                    self.assertAlmostEqual(got[1], want[1], delta=0.1, msg=(name, got))
                s.hover(5, 300)

    def test_no_control_overlaps_the_triad_in_any_view(self) -> None:
        # Not a pixel of a triad letter or rod inside a shown control's glyph box, in the isometric,
        # corner, edge and face views; and none inside home in the face view rolled each way round.
        s = self.open(plain=True)
        cx, cy, half = self.face(s, "front")
        x, y, w, h = s.cube_rect()

        def check(view: str, controls: list[str]) -> None:
            s.hover(x + w * 0.12, y + h * 0.62)
            s.until("getComputedStyle(window.__h.cubeControl('home', 0)).opacity === '1'", 5)
            seen = self.pixels(s, cx, cy, half)
            triad = self.hued(seen, 0) + self.hued(seen, 1) + self.hued(seen, 2)
            for action in controls:
                left, top, right, bottom = s.cube_icon(action)["icon"]
                box_ = ((left - cx) / half, (cy - bottom) / half, (right - cx) / half, (cy - top) / half)
                inside = [p for p in triad if box_[0] <= p[0] <= box_[2] and box_[1] <= p[1] <= box_[3]]
                with self.subTest(view=view, control=action):
                    self.assertEqual(inside, [], box_)

        for view, direction in VIEWS.items():
            self.look(s, direction)
            check(view, self.shown_controls(s))
        for turn in (1, 2, 3):
            s.cube_press("turn-right")
            s.settle()
            check(f"face front rolled {turn}", ["home"])
        s.hover(5, 300)

    def test_faces_look_as_fusions_and_the_cube_fades_away_from_the_pointer(self) -> None:
        s = self.open(plain=True)
        cx, cy, half = self.face(s, "front")
        x, y, w, h = s.cube_rect()
        canvas = "getComputedStyle(document.querySelector('canvas' + window.__h.cube(0))).opacity"
        s.hover(x + w * 0.12, y + h * 0.62)
        self.assertTrue(s.until(f"{canvas} === '1'", 5), "full strength with the pointer over the cube")
        seen = self.pixels(s, cx, cy, half)
        def at(px, py):
            near = [rgb for qx, qy, rgb in seen if abs(qx - px) < 0.04 and abs(qy - py) < 0.04]
            return [sum(c[i] for c in near) / len(near) for i in range(3)]
        for got, want, where in ((at(0.85, 0.85), (227, 227, 227), "the face, light grey"),
                                 (at(0.5, 0.5), (189, 196, 207), "the region looked from, the darker square"),
                                 (at(-0.5, -0.5), (189, 196, 207), "the darker square")):
            for value, target in zip(got, want):
                self.assertAlmostEqual(value, target, delta=6, msg=(where, got))
        # The face's name: dark grey bold capitals about 0.41 half-faces tall, FRONT about 1.43 wide.
        ink = [(px, py) for px, py, rgb in seen if max(rgb) < 130 and abs(px) < 0.9 and abs(py) < 0.5]
        self.assertAlmostEqual(max(p[0] for p in ink) - min(p[0] for p in ink), 1.425, delta=0.1)
        self.assertAlmostEqual(max(p[1] for p in ink) - min(p[1] for p in ink), 0.413, delta=0.06)
        s.hover(5, 300)
        self.assertTrue(s.until(f"{canvas} === '0.5'", 5), "half strength away from it, as Fusion's")

    def pixels(self, page: Page, cx: float, cy: float, half: float) -> list[tuple[float, float, tuple[int, ...]]]:
        """The cube's corner at 1 px a pixel: (x, y in half-faces about the face's centre, y up; rgb)."""
        reach = 2.6 * half
        png = page.screenshot({"x": cx - reach, "y": cy - reach, "width": 2 * reach, "height": 2 * reach})
        width, height, rows = decode_png(png)
        return [((i + 0.5) * 2 * reach / width / half - 2.6, 2.6 - (j + 0.5) * 2 * reach / height / half, rows[j][i][:3])
                for j in range(height) for i in range(width)]

    def test_triad_runs_as_fusions_and_its_far_rods_hide_behind_the_face(self) -> None:
        s = self.open(plain=True)
        # The rods are about a pixel wide, so their pixels blend with the page: tell them by hue.
        red = lambda rgb: rgb[0] - max(rgb[1], rgb[2]) > 60
        green = lambda rgb: rgb[1] - max(rgb[0], rgb[2]) > 60
        # FRONT: the X rod runs along the bottom edge to about 1.37 half-faces right of the centre,
        # its letter centred about 1.66 out.
        cx, cy, half = self.face(s, "front")
        seen = [(x, y) for x, y, rgb in self.pixels(s, cx, cy, half) if red(rgb) and abs(y + 1.07) < 0.3]
        rod = [x for x, y in seen if abs(y + 1.07) < 0.05 and x < 1.45]
        letter = [x for x, y in seen if x > 1.45]
        self.assertTrue(rod and letter, "the X rod and its letter show along the bottom edge")
        self.assertAlmostEqual(max(rod), 1.37, delta=0.06)
        self.assertAlmostEqual((min(letter) + max(letter)) / 2, 1.66, delta=0.06)
        # TOP: the X and Y rods lie under the cube, behind the face; only their ends show past it.
        cx, cy, half = self.face(s, "top")
        seen = self.pixels(s, cx, cy, half)
        inside = [(x, y) for x, y, rgb in seen if (red(rgb) or green(rgb)) and abs(x) < 0.95 and abs(y) < 0.95]
        self.assertEqual(inside, [], "no rod crosses the face")
        stub = [y for x, y, rgb in seen if red(rgb) and 1.0 < x < 1.25]
        self.assertTrue(stub, "the X rod's end shows past the right edge")
        self.assertAlmostEqual(sum(stub) / len(stub), -0.85, delta=0.06, msg="set in from the bottom edge, as Fusion's")

    def test_soft_shadow_under_the_bottom_edge_in_a_face_view(self) -> None:
        s = self.open(plain=True)
        cx, cy, half = self.face(s, "front")
        luma = lambda rgb: 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        seen = self.pixels(s, cx, cy, half)
        def at(x, y):
            near = [luma(rgb) for px, py, rgb in seen if abs(px - x) < 0.06 and abs(py - y) < 0.03]
            return sum(near) / len(near)
        band, ground = at(-0.5, -1.15), at(-0.5, -1.9)
        self.assertLess(band, 0.85 * ground, (band, ground))
        # Rolled a quarter turn, the band follows the cube's bottom edge to the side of the screen.
        s.cube_press("turn-right")
        s.settle()
        seen = self.pixels(s, cx, cy, half)
        view = s.view()
        right = [view["screenUp"][1] * view["direction"][2] - view["screenUp"][2] * view["direction"][1],
                 view["screenUp"][2] * view["direction"][0] - view["screenUp"][0] * view["direction"][2],
                 view["screenUp"][0] * view["direction"][1] - view["screenUp"][1] * view["direction"][0]]
        down = [-dot(FACE["TOP"], right), -dot(FACE["TOP"], view["screenUp"])]   # the cube's bottom on screen
        side = [round(v) for v in down]
        band = at(side[0] * 1.15 + side[1] * 0.5, side[1] * 1.15 - side[0] * 0.5)
        ground = at(side[0] * 1.9 + side[1] * 0.5, side[1] * 1.9 - side[0] * 0.5)
        self.assertLess(band, 0.85 * ground, (side, band, ground))


PRESET_SCENE = {
    "schemaVersion": 1, "title": "Toolbar",
    "assets": [box("a", 0.1, 0, "#4f86c6"), box("b", 0.06, 0.2, "#303030")],
    "views": [{"id": "iso", "label": "Isometric", "orbit": {"azimuth": -40, "elevation": 30}},
                {"id": "side", "orbit": {"azimuth": 0, "elevation": 0}}],
}


@requires_chrome
class ToolbarTests(unittest.TestCase):
    """The navigation toolbar: bottom centre, Fit, Zoom to selection, Views; a ui.render slot; never in captures."""

    def setUp(self) -> None:
        self.page = viewer(PRESET_SCENE, workdir("toolbar"))

    def test_01_bottom_centre_clear_of_the_model_middle(self) -> None:
        s = self.page
        self.assertTrue(s.verdict["ready"], s.verdict)
        self.assertEqual(s.verdict["diagnostics"], [])
        pane = s.js("window.__h.rect(window.__h.rr(0).ui.slots.pane)")
        bar = s.js("window.__h.rect(window.__h.toolbar(0))")
        self.assertLess(abs((bar[0] + bar[2]) / 2 - (pane[0] + pane[2]) / 2), 2, (bar, pane))
        self.assertLess(pane[3] - bar[3], 24, "it sits at the bottom")
        self.assertGreater(bar[1], pane[1] + 0.85 * (pane[3] - pane[1]), "it never reaches the middle")
        self.assertLess(bar[2] - bar[0], 0.5 * (pane[2] - pane[0]), "compact")
        actions = s.toolbar_actions()
        self.assertEqual(actions, ["fit", "focus", "views", "filter"])
        self.assertTrue(all(s.toolbar_button(action)["title"] for action in actions), "every button has a tooltip")
        self.assertNotIn("views", s.panels(), "no Views side panel")

    def test_02_fit(self) -> None:
        s = self.page
        s.preset("side")
        s.press("fit")
        self.assertEqual(s.camera_sets()[-1]["reason"], "fit")

    def test_03_views_lists_the_presets(self) -> None:
        s = self.page
        s.press("views")
        items = s.menu_items("views")
        self.assertEqual([[item["data"]["preset"], item["text"]] for item in items], [["iso", "Isometric"], ["side", "side"]])
        s.js("window.__h.toolbar(0).querySelector('[data-menu=views] [data-preset=side]').click()")
        last = s.camera_sets()[-1]
        self.assertEqual((last["reason"], last["subject"]), ("preset", "side"))
        self.assertFalse(s.menu_open("views"))

    def test_04_zoom_to_selection_needs_a_selection(self) -> None:
        s = self.page
        s.set_state("selection", "target", None)
        self.assertTrue(s.toolbar_button("focus")["disabled"])
        s.set_state("selection", "target", "b")
        self.assertFalse(s.toolbar_button("focus")["disabled"])
        s.press("focus")
        last = s.camera_sets()[-1]
        self.assertEqual((last["reason"], last["subject"]), ("focus", "b"))

    def test_05_no_views_without_presets(self) -> None:
        page = viewer({**PRESET_SCENE, "views": []}, workdir("toolbar"))
        self.assertEqual(page.toolbar_actions(), ["fit", "focus", "filter"])

    def test_06_a_slot_a_layout_mod_can_replace_or_drop(self) -> None:
        own = """export function register(on) {
  on('ui.render', { slot: 'toolbar' }, (rr, e) => {
    const b = document.createElement('button'); b.id = 'my-fit'; b.textContent = 'Fit ' + e.model.views.length;
    b.addEventListener('click', () => e.actions.fit()); e.mount.append(b); return {};
  });
}"""
        drop = "export function register(on) { on('ui.render', { slot: 'toolbar' }, () => null); }"
        page = viewer(PRESET_SCENE, workdir("toolbar"), mods={"own-bar": own})
        self.assertEqual(page.toolbar_actions(), [], "the layout mod drew the bar instead of the built-in")
        self.assertEqual(page.js("document.getElementById('my-fit').textContent"), "Fit 2")
        page.js("document.getElementById('my-fit').click()")
        self.assertEqual(page.camera_sets()[-1]["reason"], "fit")
        page = viewer(PRESET_SCENE, workdir("toolbar"), mods={"drop-bar": drop})
        self.assertFalse(page.toolbar_exists())

    def test_07_never_in_captures(self) -> None:
        page = viewer({**PRESET_SCENE, "mods": ["viewcube"]}, workdir("toolbar"), query="?capture", size=(900, 600))
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertFalse(page.toolbar_exists())
        self.assertFalse(page.cube_shown())


# ---------------------------------------------------------------------------- selection filter

TWO_BODY_URDF = """<?xml version="1.0"?>
<robot name="bench">
  <link name="base">
    <visual><origin xyz="-0.1 0 0"/><geometry><box size="0.08 0.08 0.08"/></geometry></visual>
    <visual><origin xyz="0.1 0 0"/><geometry><box size="0.08 0.08 0.08"/></geometry></visual>
  </link>
  <link name="arm"><visual><origin xyz="0 0.12 0"/><geometry><box size="0.03 0.1 0.03"/></geometry></visual></link>
  <joint name="mount" type="fixed"><parent link="base"/><child link="arm"/></joint>
</robot>
"""

# The faces mod's overlays now drawn (its named stage dressing): per overlay its kind, wash
# opacity, depth test and border.
FACE_OVERLAYS = """(() => { const rr = window.__h.rr(0); const out = [];
['face-selection', 'face-hover'].forEach(kind => rr.parts.named(kind).forEach(o => {
  const wash = o.children.find(c => c.isMesh);
  out.push({ kind, opacity: wash.material.opacity, depthTest: wash.material.depthTest, border: o.children.some(c => c.isLineSegments) });
})); return out; })()"""


def face_overlays(page: Page, kind: str | None = None) -> list[dict]:
    return [item for item in page.js(FACE_OVERLAYS) if kind is None or item["kind"] == kind]


@requires_chrome
class SelectionFilterTests(unittest.TestCase):
    """The toolbar's selection filter: components (the default), bodies (one mesh) or faces (an
    analytic face, only with face identity); hover follows it and the tree lights the holding row."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = root = workdir("filter")
        write(root / "bench.urdf", TWO_BODY_URDF)
        brep_box_glb(root / "plate.glb")
        cls.plate = {"id": "plate", "path": str(root / "plate.glb"), "units": "m", "upAxis": "Y"}
        cls.front = [{"id": "front", "position": [0, 0.05, 1.1], "target": [0, 0.05, 0], "fov": 40}]
        cls.bench = {"schemaVersion": 1, "title": "Filter", "tree": {"expand": 9}, "views": cls.front,
                     "assets": [{"id": "bench", "path": str(root / "bench.urdf")}]}

    def setUp(self) -> None:
        self.page = viewer(self.bench, self.root)

    def selection(self, page: Page, key: str = "target"):
        return page.state("selection", key)

    def choose(self, page: Page, value: str) -> None:
        page.choose("filter", "filter", value)

    def test_01_components_by_default(self) -> None:
        s = self.page
        self.assertTrue(s.verdict["ready"], s.verdict)
        self.assertEqual(s.verdict["diagnostics"], [])
        self.assertEqual(s.state("selection", "filter"), "components")
        self.assertEqual(s.toolbar_button("filter")["text"], "Components")
        s.click_world([-0.1, 0, 0.04])
        self.assertEqual(self.selection(s), "bench/base")
        s.hover_world([0.1, 0, 0.04])
        self.assertEqual(s.state("hover", "target"), "bench/base")

    def test_02_bodies_select_one_mesh_and_light_the_holding_row(self) -> None:
        s = self.page
        self.choose(s, "bodies")
        self.assertEqual(s.state("selection", "filter"), "bodies")
        s.click_world([-0.1, 0, 0.04])
        left = self.selection(s)
        resolved = s.centre(left)
        self.assertEqual(resolved["meshes"], 1, left)
        self.assertAlmostEqual(resolved["centre"][0], -0.1, places=3)
        self.assertEqual([row["target"] for row in s.tree_rows() if row["active"]], ["bench/base"])
        s.click_world([0.1, 0, 0.04])
        right = self.selection(s)
        self.assertNotEqual(left, right)
        self.assertAlmostEqual(s.centre(right)["centre"][0], 0.1, places=3)
        s.hover_world([-0.1, 0, 0.04])
        self.assertEqual(s.state("hover", "target"), left)

    def test_03_faces_unavailable_without_face_identity(self) -> None:
        s = self.page
        s.press("filter")
        options = [[item["data"]["filter"], item["disabled"], item["checked"]] for item in s.menu_items("filter")]
        self.assertEqual(options, [["components", False, "true"], ["bodies", False, "false"], ["faces", True, "false"]])
        self.assertIn("face identity", s.menu_items("filter")[2]["title"])
        s.press("filter")
        s.set_state("selection", "filter", "faces")
        self.assertEqual(s.state("selection", "filter"), "components")

    def test_04_faces_select_an_analytic_face(self) -> None:
        s = viewer({"schemaVersion": 1, "title": "Faces filter", "lens": "scene", "views": self.front,
                    "assets": [{**self.plate, "pose": {"position": [0.1, 0.05, 0]}}, box("block", 0.08, -0.12, "#303030")]}, self.root)
        self.assertEqual(s.verdict["diagnostics"], [])
        self.assertEqual(s.state("selection", "filter"), "components", "the scene lens opens on components")
        s.click_world([-0.12, 0.04, 0.04])
        self.assertEqual(self.selection(s), "block")
        self.choose(s, "faces")
        self.assertEqual(s.state("selection", "filter"), "faces")
        self.assertEqual(s.panel_model("inspect"), {"filter": "faces", "kind": None}, "the Inspect panel waits for a face")
        s.hover_world([0.1, 0.05, 0.05])
        self.assertIsNone(s.state("hover", "target"))
        self.assertEqual(len(face_overlays(s, "face-hover")), 1, "the face under the pointer is lit")
        s.click_world([0.1, 0.05, 0.05])
        self.assertIn("plane", s.panel_text("inspect"))
        self.assertEqual(len(face_overlays(s, "face-selection")), 1, "the clicked face is marked")
        self.assertIsNone(self.selection(s), "a face and a part are never selected together")
        self.assertIsNotNone(self.selection(s, "face"))
        self.choose(s, "components")
        self.assertNotEqual(s.panel_model("inspect")["kind"], "face")
        self.assertEqual(face_overlays(s), [])

    def test_05_the_faces_lens_opens_on_faces(self) -> None:
        page = viewer({"schemaVersion": 1, "title": "Faces", "lens": "faces", "assets": [self.plate]}, self.root)
        self.assertEqual(page.state("selection", "filter"), "faces")
        self.assertEqual(page.toolbar_button("filter")["text"], "Faces")
        self.assertEqual(page.state("selection", "filters"), ["components", "bodies", "faces"])

    def test_06_bodies_and_visibility_without_the_tree(self) -> None:
        spec = {key: value for key, value in self.bench.items() if key != "tree"}
        s = viewer({**spec, "mods": ["-tree"]}, self.root)
        self.assertEqual(s.state("selection", "filters"), ["components", "bodies"])
        self.choose(s, "bodies")
        s.click_world([-0.1, 0, 0.04])
        body = self.selection(s)
        self.assertEqual(s.centre(body)["meshes"], 1, body)
        s.set_state("visibility", "bench", False)
        self.assertFalse(s.js("(rr => rr.parts.shown(rr.assets.bench.root))(window.__h.rr(0))"))
        self.assertIsNone(self.selection(s), "a selection that stops showing is cleared")
        s.set_state("visibility", "bench", True)
        self.assertTrue(s.js("(rr => rr.parts.shown(rr.assets.bench.root))(window.__h.rr(0))"))


# ---------------------------------------------------------------------------- layers and joints

ROBOT_URDF = """<?xml version="1.0"?>
<robot name="bench">
  <link name="base">
    <visual><geometry><box size="0.2 0.2 0.05"/></geometry></visual>
    <collision><geometry><box size="0.22 0.22 0.06"/></geometry></collision>
  </link>
  <link name="arm"><visual><origin xyz="0 0 0.1"/><geometry><box size="0.04 0.04 0.2"/></geometry></visual></link>
  <link name="slide"><visual><geometry><box size="0.05 0.05 0.05"/></geometry></visual></link>
  <joint name="shoulder" type="revolute"><parent link="base"/><child link="arm"/><origin xyz="0 0 0.05"/>
    <axis xyz="0 0 1"/><limit lower="-1.5" upper="1.5" effort="1" velocity="1"/></joint>
  <joint name="rail" type="prismatic"><parent link="base"/><child link="slide"/><origin xyz="0.15 0 0"/>
    <axis xyz="1 0 0"/><limit lower="0" upper="0.1" effort="1" velocity="1"/></joint>
</robot>
"""


@requires_chrome
class LayersPanelTests(unittest.TestCase):
    """The Layers panel shows only where there is a choice, labelled by what each layer holds."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = workdir("layers")
        write(cls.root / "bench.urdf", ROBOT_URDF)

    def rows(self, name: str, spec: dict) -> list:
        page = viewer({"schemaVersion": 1, "title": name, **spec}, self.root)
        self.assertTrue(page.verdict["ready"], page.verdict)
        return page.layer_rows()

    def test_a_plain_scene_has_no_layers_panel(self) -> None:
        self.assertEqual(self.rows("plain", {"assets": [box("a", 0.1, 0), box("b", 0.1, 0.2)]}), [])
        one = {"assets": [box("a", 0.1, 0)], "layers": [{"id": "visual", "label": "Everything"}]}
        self.assertEqual(self.rows("one-layer", one), [])

    def test_spec_layers_by_their_labels(self) -> None:
        spec = {"assets": [{**box("a", 0.1, 0), "layer": "fixture"}, {**box("b", 0.1, 0.2), "layer": "part"}],
                "layers": [{"id": "fixture", "label": "Fixture"}, {"id": "part", "label": "Workpiece", "visible": False}]}
        self.assertEqual(self.rows("two-layers", spec), [["Fixture", True], ["Workpiece", False]])

    def test_a_robot_offers_visual_and_collision_geometry(self) -> None:
        asset = {"id": "bench", "path": str(self.root / "bench.urdf"), "units": "m", "upAxis": "Z"}
        page = viewer({"schemaVersion": 1, "title": "Robot", "assets": [asset]}, self.root)
        self.assertEqual(page.layer_rows(), [["Visual geometry", True], ["Collision geometry", False]])
        colliders = "window.__h.rr(0).assets.bench.capabilities.layers.collision.map(o => o.visible)"
        self.assertEqual(page.js(colliders), [False])
        page.toggle_layer("collision")
        self.assertEqual(page.js(colliders), [True])

    def test_collision_wireframe_on_the_visual_surface_does_not_tie_with_it(self) -> None:
        # Collision geometry is often the visual mesh simplified, lying on the visual surface.
        write(self.root / "coincident.urdf", """<?xml version="1.0"?>
<robot name="block"><link name="base">
  <visual><geometry><box size="0.2 0.2 0.05"/></geometry></visual>
  <collision><geometry><box size="0.2 0.2 0.05"/></geometry></collision>
</link></robot>
""")
        asset = {"id": "block", "path": str(self.root / "coincident.urdf"), "units": "m", "upAxis": "Z"}
        page = viewer({"schemaVersion": 1, "title": "Coincident collision", "assets": [asset]}, self.root)
        page.toggle_layer("collision")
        page.settle()
        self.assertEqual([row for row in page.tie_sweep() if row["ties"]], [], "the wireframe ties with the surface it lies on")
        self.assertEqual(page.js("(rr => rr.assets.block.capabilities.layers.collision.map(o => rr.parts.depthOf(o)))"
                                 "(window.__h.rr(0))"), ["on"])
        # An overlay, not a second body: no shadow of the wireframe's hull on the ground or the robot.
        shadows = "(rr => { const out = []; rr.scene.traverse(o => { if (o.isMesh && rr.parts.kind(o) === 'collider') out.push([o.castShadow, o.receiveShadow]); }); return out; })"
        self.assertEqual(page.js(f"{shadows}(window.__h.rr(0))"), [[False, False]])


@requires_chrome
class JointResetTests(unittest.TestCase):
    """The Joints panel's Reset: every slider joint back to the start pose through state.set."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = workdir("joints")
        write(cls.root / "bench.urdf", ROBOT_URDF)
        cls.spec = {"schemaVersion": 1, "title": "Reset", "lens": "articulated",
                    "assets": [{"id": "bench", "path": str(cls.root / "bench.urdf"), "units": "m", "upAxis": "Z"}],
                    "jointValues": {"shoulder": 0.5}}

    def joint_steps(self, page: Page, since: int) -> list[list]:
        return [[key, value] for _, _, key, value in page.states("joints")[since:]]

    def test_reset_eases_back_to_the_start_pose(self) -> None:
        page = viewer(self.spec, self.root)
        self.assertTrue(page.verdict["ready"], page.verdict)
        page.set_state("joints", "shoulder", -1.2)
        page.set_state("joints", "rail", 0.08)
        self.assertEqual(page.joint_readout()["shoulder"][0], -1.2)
        before = len(page.states("joints"))
        # The page clock held still and stepped through the reset, so load cannot change what is seen.
        start = page.js("window.__h.clock.hold()")
        try:
            page.reset_joints()
            seen = {}
            for fraction in (0.25, 0.5, 0.75, 1.0):
                page.js(f"window.__h.clock.set({start + fraction * RESET_MS})")
                page.tick()
                seen[fraction] = page.state("joints", "shoulder")
        finally:
            page.js("window.__h.clock.release()")
        for fraction in (0.25, 0.5, 0.75):
            self.assertAlmostEqual(seen[fraction], -1.2 + 1.7 * ease(fraction), places=6, msg=seen)
        self.assertEqual(seen[1.0], 0.5)
        steps = self.joint_steps(page, before)
        self.assertEqual([value for key, value in steps if key == "rail"][-1], 0)
        self.assertEqual(page.state("joints", "shoulder"), 0.5)
        readout = page.joint_readout()
        self.assertAlmostEqual(readout["shoulder"][0], 0.5, places=3)
        self.assertAlmostEqual(readout["shoulder"][1], 0.5, places=2)
        self.assertAlmostEqual(readout["rail"][0], 0, places=3)
        joint = page.js("window.__h.rr(0).assets.bench.capabilities.articulation.joint('shoulder').value")
        self.assertAlmostEqual(joint, 0.5, places=9)

    def test_a_locked_joint_shows_a_locked_slider_and_zero_reads_plain(self) -> None:
        # Equal limits lock a joint: its slider is disabled at that value, with no range invented
        # for it. A joint at zero reads 0.000, never -0.000.
        locked = ROBOT_URDF.replace('<limit lower="0" upper="0.1"', '<limit lower="0.05" upper="0.05"')
        write(self.root / "locked.urdf", locked)
        spec = {**self.spec, "assets": [{"id": "bench", "path": str(self.root / "locked.urdf"), "units": "m", "upAxis": "Z"}],
                "jointValues": {"shoulder": 0, "rail": 0.05}}
        page = viewer(spec, self.root)
        self.assertTrue(page.verdict["ready"], page.verdict)
        rail = page.js("(p => { const i = [...p.querySelectorAll('input[type=range]')].find(i => i.parentElement.querySelector('label').textContent === 'rail');"
                       " return {disabled: i.disabled, min: Number(i.min), max: Number(i.max), value: Number(i.value)}; })(window.__h.panel('joints', 0))")
        self.assertEqual(rail, {"disabled": True, "min": 0.05, "max": 0.05, "value": 0.05})
        page.set_state("joints", "shoulder", -0.0000001)
        shown = page.js("(p => [...p.querySelectorAll('output')].map(o => o.textContent))(window.__h.panel('joints', 0))")
        self.assertNotIn("-0.000", shown, shown)

    def test_reduced_motion_resets_at_once(self) -> None:
        page = viewer(self.spec, self.root, reduced=True)
        page.set_state("joints", "shoulder", -1.2)
        before = len(page.states("joints"))
        page.reset_joints()
        self.assertEqual(sorted(self.joint_steps(page, before)), [["rail", 0], ["shoulder", 0.5]])


# ---------------------------------------------------------------------------- labels: shown or hidden

def urdf_link_labels(urdf: Path, asset: str) -> list[dict]:
    """A label on every link that has visual geometry."""
    import xml.etree.ElementTree as ElementTree
    links = [link.get("name") for link in ElementTree.parse(urdf).getroot().iter("link") if link.find("visual") is not None]
    return [{"target": f"{asset}/{name}", "text": name.replace("_", " ")} for name in links]


@requires_chrome
class LabelsShownTests(unittest.TestCase):
    """Name tags start hidden; the toolbar's Labels button (state labels/shown) shows them, and a
    spec's `labels: {show: true, items}` shows them from the start."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tags = [{"target": "a", "text": "Alpha"}, {"target": "b", "text": "Beta"}]
        cls.base = {"schemaVersion": 1, "title": "Tags", "assets": [box("a", 0.1, 0), box("b", 0.1, 0.25)]}

    def visible_tags(self, page: Page) -> list[str]:
        page.settle()
        return sorted(tag["text"] for tag in page.tags())

    def test_hidden_by_default_and_the_toggle_shows_them(self) -> None:
        page = viewer({**self.base, "labels": self.tags})
        self.assertEqual(page.verdict["diagnostics"], [])
        self.assertIs(page.state("labels", "shown"), False)
        self.assertEqual(len(page.placements()), 2, "both tags exist, hidden")
        self.assertEqual(self.visible_tags(page), [])
        self.assertEqual(page.toolbar_button("labels")["pressed"], "false")
        page.press("labels")
        self.assertIs(page.state("labels", "shown"), True)
        self.assertEqual(self.visible_tags(page), ["Alpha", "Beta"])
        self.assertEqual(page.toolbar_button("labels")["pressed"], "true")
        page.set_state("labels", "shown", False)
        self.assertEqual(self.visible_tags(page), [])
        self.assertEqual(page.toolbar_button("labels")["pressed"], "false")

    def test_show_true_shows_them_from_the_start(self) -> None:
        page = viewer({**self.base, "labels": {"show": True, "items": self.tags}})
        self.assertEqual(page.verdict["diagnostics"], [])
        self.assertEqual(self.visible_tags(page), ["Alpha", "Beta"])
        # Measured on the drawn scene: two parts in plain view, neither tag marked hidden behind another.
        self.assertEqual([tag["occluded"] for tag in page.tags()], [False, False])
        self.assertEqual(page.toolbar_button("labels")["pressed"], "true")

    def test_no_labels_no_button(self) -> None:
        page = viewer(self.base)
        self.assertNotIn("labels", page.toolbar_actions())

    def test_spec_shapes(self) -> None:
        base = {**self.base, "schemaVersion": 1}
        self.assertEqual([tag["text"] for tag in validate_spec({**base, "labels": self.tags})["labels"]], ["Alpha", "Beta"])
        filled = validate_spec({**base, "labels": {"show": True, "items": self.tags}})["labels"]
        self.assertEqual(filled["show"], True)
        self.assertEqual([tag["text"] for tag in filled["items"]], ["Alpha", "Beta"])
        self.assertEqual(validate_spec({**base, "labels": {"items": self.tags}})["labels"]["show"], False)
        for name, labels in {"show-type": {"show": "yes", "items": self.tags},
                             "unknown-field": {"show": True, "tags": self.tags},
                             "unknown-target": {"show": True, "items": [{"target": "nope", "text": "A"}]}}.items():
            with self.subTest(name=name), self.assertRaises(RenderRefusal) as caught:
                validate_spec({**base, "labels": labels})
            self.assertEqual(caught.exception.code, "SPEC_INVALID")


@requires_chrome
class LabelColumnFitTests(unittest.TestCase):
    """With tags shown, the opening fit and Fit leave each tag column clear of the model's outline."""

    def assertColumnsClear(self, page: Page, where: str) -> None:
        page.settle()
        tags = page.tags()
        self.assertTrue(tags, where)
        outline = page.outline(shown=True)
        left, right = outline["left"], outline["right"]
        for tag in tags:
            if tag["side"] == "left":
                self.assertLessEqual(tag["box"][2], left + 0.5, (where, tag, left))
            else:
                self.assertGreaterEqual(tag["box"][0], right - 0.5, (where, tag, right))

    def check(self, urdf: Path, name: str, spec_extra: dict | None = None) -> None:
        labels = urdf_link_labels(urdf, "robot")
        page = viewer({"schemaVersion": 1, "title": name, "lens": "articulated",
                       "assets": [{"id": "robot", "path": str(urdf)}], **(spec_extra or {}),
                       "labels": {"show": True, "items": labels}}, workdir("label-fit"))
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertColumnsClear(page, "opening fit")
        page.fit()
        self.assertColumnsClear(page, "fit")
        shown = page.outline(shown=True)
        # Without tags the same fit spreads the model wider: the columns were reserved.
        page.set_state("labels", "shown", False)
        page.fit()
        page.settle()
        bare = page.outline(shown=True)
        self.assertGreater(bare["right"] - bare["left"], (shown["right"] - shown["left"]) * 1.05)

    def test_arm(self) -> None:
        # A long boom, so the fit is limited by the view's width and the columns cost it room.
        boom = ARM_URDF.replace('<box size="0.12 0.06 0.12"/>', '<box size="0.6 0.06 0.08"/>')
        self.check(write(workdir("label-fit") / "arm.urdf", boom), "arm-fit", {"jointValues": {"lift": 0.6}})

    @unittest.skipUnless(os.environ.get("ROBO_RENDER_REAL_URDF"), "set ROBO_RENDER_REAL_URDF to a robot to check it too")
    def test_real_robot(self) -> None:
        self.check(Path(os.environ["ROBO_RENDER_REAL_URDF"]), "real-fit")


# ---------------------------------------------------------------------------- views: projection

# A mod that supplies the camera itself: its own object, which the pane must then use everywhere.
OWN_CAMERA = """export function register(on) {
  on('camera.create', { reason: 'initial' }, (rr, e) => {
    const camera = new rr.THREE.PerspectiveCamera(24, e.aspect, 0.01, 100);
    camera.position.set(0.6, 0.5, 0.7);
    camera.userData.fromMod = true;
    return camera;
  });
}
"""

BAR = {"id": "bar", "primitive": {"type": "box", "size": [0.6, 0.05, 0.05]}, "color": "#303030", "pose": {"position": [0, 0.025, 0]}}
BLOCK = {"id": "block", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "color": "#4f86c6", "pose": {"position": [0.15, 0.05, 0.2]}}
ORTHO_SCENE = {
    "schemaVersion": 1, "title": "Orthographic", "style": "neutral", "mods": ["neutral", "viewcube"],
    "assets": [BAR, BLOCK],
    "labels": {"show": True, "items": [{"target": "bar", "text": "Bar"}, {"target": "block", "text": "Block"}]},
    "views": {"projection": "orthographic", "presets": [
        {"id": "iso", "orbit": {"azimuth": 30, "elevation": 30, "fit": 0.8}},
        {"id": "side", "orbit": {"azimuth": 30, "elevation": 0, "fit": 0.8}},
        {"id": "side-perspective", "projection": "perspective", "orbit": {"azimuth": 30, "elevation": 0, "fit": 0.8}},
    ]},
}

# Screen-space (CSS px) end points of the bar's four long edges, through the pane camera.
BAR_EDGES = """(() => {
  const edges = [];
  const r = window.__h.rr(0).canvas.getBoundingClientRect();
  const px = p => { const v = window.__h.project(p, 0); return [(v.x + 1) / 2 * r.width, (1 - v.y) / 2 * r.height]; };
  for (const y of [0, 0.05]) for (const z of [-0.025, 0.025]) edges.push([px([-0.3, y, z]), px([0.3, y, z])]);
  return edges;
})()"""

# Dark (bar) pixels per canvas column, at two columns a fifth of the way in from each end of the bar.
BAR_HEIGHTS = """(() => {
  const p = window.__h.picture(0); const d = p.data;
  const dark = x => { let n = 0; for (let y = 0; y < p.height; y++) { const i = (y * p.width + x) * 4; if (d[i] + d[i + 1] + d[i + 2] < 300) n++; } return n; };
  const ends = [-0.3, 0.3].map(x => (window.__h.project([x, 0.025, 0], 0).x + 1) / 2 * p.width);
  const at = k => Math.round(ends[0] + (ends[1] - ends[0]) * k);
  return [dark(at(0.2)), dark(at(0.8))];
})()"""


def parallel_error(edges: list) -> float:
    """Largest difference, in px, between the screen vectors of edges that are parallel in the world."""
    vectors = [[end[0] - start[0], end[1] - start[1]] for start, end in edges]
    return max(abs(a[k] - b[k]) for a in vectors for b in vectors for k in (0, 1))


# [what depth-writing surfaces cover with the pane camera's clip planes, the same with planes
# that hold everything]: equal when the fitted planes clip nothing drawn.
UNCLIPPED = """(() => { const c = window.__h.rr(0).camera; const near = c.near, far = c.far;
  const fitted = window.__ties.scan(0, true).front;
  c.near = c.isOrthographicCamera ? -1e3 : 1e-5; c.far = 1e3; c.updateProjectionMatrix();
  const wide = window.__ties.scan(0, true).front;
  c.near = near; c.far = far; c.updateProjectionMatrix();
  return [fitted, wide]; })()"""


@requires_chrome
class ProjectionTests(unittest.TestCase):
    """camera.create and camera.replaced in the core; orthographic presets, zoom, fit and projection
    swaps in the views mod; the viewcube's projection menu; picks and labels through any camera."""

    def setUp(self) -> None:
        self.page = viewer(ORTHO_SCENE, workdir("projection"))

    def assertSameDirection(self, got: list[float], want: list[float]) -> None:
        self.assertGreater(dot(unit(got), unit(want)), 1 - 1e-9, (got, want))

    def test_01_opening_view_is_the_spec_projection(self) -> None:
        s = self.page
        self.assertTrue(s.verdict["ready"], s.verdict)
        self.assertEqual(s.diagnostics(), [])
        self.assertEqual(s.errors, [])
        view = s.view()
        self.assertEqual((view["type"], view["projection"], view["zoom"]), ("OrthographicCamera", "orthographic", 1))
        self.assertTrue(view["controlsCamera"])
        initial = [item for item in s.camera_log() if item["event"] == "create" and item["reason"] == "initial"]
        self.assertEqual(initial, [{"event": "create", "pane": "main", "reason": "initial", "asked": "perspective", "got": "OrthographicCamera"}])
        self.assertEqual(s.cube_control("projection-orthographic")["checked"], "true")

    def test_02_parallel_edges_stay_parallel(self) -> None:
        s = self.page
        self.assertLess(parallel_error(s.js(BAR_EDGES)), 0.5)
        s.preset("side-perspective")
        self.assertGreater(parallel_error(s.js(BAR_EDGES)), 2, "perspective converges, so the check can see it")
        perspective = s.js(BAR_HEIGHTS)
        self.assertGreater(abs(perspective[0] - perspective[1]), 2, perspective)
        s.preset("side")
        self.assertEqual(s.view()["type"], "OrthographicCamera")
        near, far = s.js(BAR_HEIGHTS)
        self.assertGreater(min(near, far), 10)
        self.assertLessEqual(abs(near - far), 1, (near, far))

    def test_03_zoom_changes_zoom_not_distance(self) -> None:
        s = self.page
        before = s.view()
        s.wheel(-400)
        s.settle()
        after = s.view()
        self.assertGreater(after["zoom"], before["zoom"] * 1.1)
        for got, want in zip(after["position"] + after["target"], before["position"] + before["target"]):
            self.assertAlmostEqual(got, want, places=9)
        self.assertEqual(*s.js(UNCLIPPED), "the clip planes hold everything drawn")
        self.assertLess(after["height"], before["height"])

    def test_04_projection_round_trip_keeps_direction_and_size(self) -> None:
        s = self.page
        s.wheel(-250)   # a zoomed view, so the size carried over is not the preset's
        s.settle()
        start = s.view()
        s.set_state("camera", "projection", "perspective")
        perspective = s.view()
        s.set_state("camera", "projection", "orthographic")
        back = s.view()
        self.assertEqual((perspective["type"], back["type"]), ("PerspectiveCamera", "OrthographicCamera"))
        self.assertTrue(perspective["controlsCamera"] and back["controlsCamera"])
        for view in (perspective, back):
            self.assertSameDirection(view["direction"], start["direction"])
            self.assertAlmostEqual(view["height"] / start["height"], 1, places=6)
            for got, want in zip(view["target"], start["target"]):
                self.assertAlmostEqual(got, want, places=9)
        replaced = [item for item in s.camera_log() if item["event"] == "replaced"][-2:]
        self.assertEqual(replaced, [
            {"event": "replaced", "pane": "main", "projection": "perspective", "previous": "OrthographicCamera", "current": True},
            {"event": "replaced", "pane": "main", "projection": "orthographic", "previous": "PerspectiveCamera", "current": True},
        ])

    def test_05_viewcube_menu_switches_projection_and_faces_are_true_views(self) -> None:
        s = self.page
        start = s.view()
        centre = lambda action: ((lambda r: ((r[0] + r[2]) / 2, (r[1] + r[3]) / 2))(s.cube_control(action)["rect"]))  # noqa: E731
        s.click(*centre("menu"))
        self.assertTrue(s.cube_menu()["open"])
        s.click(*centre("projection-perspective"))
        view = s.view()
        self.assertEqual(view["type"], "PerspectiveCamera")
        self.assertSameDirection(view["direction"], start["direction"])
        self.assertAlmostEqual(view["height"] / start["height"], 1, places=6)
        self.assertFalse(s.cube_menu()["open"])
        s.click(*centre("menu"))
        s.click(*centre("projection-orthographic"))
        self.assertEqual(s.view()["type"], "OrthographicCamera")
        self.assertEqual(s.cube_control("projection-orthographic")["checked"], "true")
        # A face click in an orthographic pane: the top view looks straight down.
        s.click_region("top")
        self.assertGreater(dot(unit(s.view()["direction"]), [0, 1, 0]), 1 - 1e-11)

    def test_06_picks_and_label_anchors_through_the_orthographic_camera(self) -> None:
        s = self.page
        s.click_world([0.15, 0.1, 0.2])
        self.assertEqual(s.state("selection", "target"), "block")
        s.settle()
        anchors = s.js("""(() => {
          const rr = window.__h.rr(0); const r = rr.canvas.getBoundingClientRect(); const ray = new rr.THREE.Raycaster();
          const meshes = window.__h.meshes(0);
          return window.__h.tags(0).map(tag => {
            ray.setFromCamera(new rr.THREE.Vector2(tag.anchor[0] / r.width * 2 - 1, 1 - tag.anchor[1] / r.height * 2), rr.camera);
            const hit = ray.intersectObjects(meshes, false)[0];
            return {text: tag.text, hit: hit ? window.__h.assetOf(hit.object, 0) : null};
          });
        })()""")
        self.assertEqual(sorted(anchors, key=lambda item: item["text"]),
                         [{"text": "Bar", "hit": "bar"}, {"text": "Block", "hit": "block"}])

    def test_07_fit_frames_the_content_in_the_current_projection(self) -> None:
        s = self.page
        s.fit()
        view = s.view()
        self.assertEqual(view["type"], "OrthographicCamera")
        self.assertEqual(view["zoom"], 1)
        edges = s.js(BAR_EDGES)
        width = s.canvas_rect()[2]
        xs = [point[0] for edge in edges for point in edge]
        self.assertGreater(min(xs), 0)
        self.assertLess(max(xs), width)


@requires_chrome
class CameraCreateTests(unittest.TestCase):
    """The core's camera.create default, a mod's own camera, compare sync and orthographic looks."""

    def test_default_camera_is_the_fixed_perspective_camera(self) -> None:
        page = viewer({"schemaVersion": 1, "mods": ["-views"], "assets": [box("a", 0.1, 0)]})
        self.assertTrue(page.verdict["ready"], page.verdict)
        view = page.view()
        # The style's floor reaches the horizon, so the far plane follows it out.
        self.assertGreater(view["far"], math.dist(view["position"], [0, 0.05, 0]) * 3, view)
        page = viewer({"schemaVersion": 1, "mods": ["-views"], "assets": [box("a", 0.1, 0)], "neutral": {"ground": False}})
        self.assertTrue(page.verdict["ready"], page.verdict)
        view = page.view()
        _, _, width, height = page.canvas_rect()
        self.assertEqual([view["type"], view["fov"], view["zoom"], rounded(view["position"], 9), round(view["aspect"] - width / height, 9)],
                         ["PerspectiveCamera", 42, 1, [1.1, 0.8, 1.1], 0])
        # Its clip planes are the core's fit to what it draws (references/mods.md, Clip planes): with the
        # ground left out, the box alone.
        distance = math.dist(view["position"], [0, 0.05, 0])
        self.assertTrue(distance * 0.5 < view["near"] < distance < view["far"] < distance * 2, view)

    def test_examples_open_on_their_recorded_views(self) -> None:
        golden = json.loads((ROOT / "tests" / "fixtures" / "opening-views.json").read_text(encoding="utf-8"))
        sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
        import articulated_example
        examples = workdir("camera") / "examples"
        if not examples.is_dir():
            shutil.copytree(ROOT / "examples", examples)
            (examples / "articulated-joint-animation.urdf").write_text(articulated_example.URDF, encoding="utf-8")
        state = ("window.__h.panes().map(rr=>{const c=rr.camera;c.updateMatrixWorld();const fresh=new rr.THREE.PerspectiveCamera(c.fov,c.aspect,c.near,c.far);"
                 "return {type:c.type,fov:c.fov,matrixWorld:c.matrixWorld.elements.map(v=>+v.toFixed(6)),"
                 "plain:c.projectionMatrix.elements.every((v,k)=>Math.abs(v-fresh.projectionMatrix.elements[k])<1e-12)}})")
        for name, panes in golden.items():
            if name.startswith("_"):
                continue
            with self.subTest(example=name):
                page = viewer(json.loads((examples / f"{name}.json").read_text(encoding="utf-8")), examples)
                got = page.js(state)
                self.assertEqual([{key: pane[key] for key in pane if key != "plain"} for pane in got], panes)
                self.assertTrue(all(pane["plain"] for pane in got))

    def test_a_mod_supplies_the_camera_and_the_pane_uses_it(self) -> None:
        page = viewer({"schemaVersion": 1, "mods": ["-views"], "assets": [box("a", 0.1, 0, "#2563eb")]},
                      workdir("camera"), mods={"own-camera": OWN_CAMERA})
        self.assertTrue(page.verdict["ready"], page.verdict)
        before = page.view()
        self.assertEqual([before["fromMod"], before["fov"], before["controlsCamera"]], [True, 24, True])
        page.drag(0)
        page.settle()
        after = page.view()
        self.assertNotEqual(rounded(after["position"], 6), rounded(before["position"], 6), "orbit drags move the mod's camera")
        page.click_world([0, 0.05, 0])
        self.assertEqual(page.state("selection", "target"), "a")

    def test_a_mod_supplies_the_controller_and_the_pane_uses_it(self) -> None:
        still = """export function register(on) {
  on('controls.create', (rr, e) => {
    const listeners = new Set();
    return { still: true, object: e.camera, target: new rr.THREE.Vector3(), enabled: true,
             update() { return false; }, dispose() {},
             addEventListener(type, fn) { listeners.add(fn); }, removeEventListener(type, fn) { listeners.delete(fn); } };
  });
}
"""
        page = viewer({"schemaVersion": 1, "assets": [box("a", 0.1, 0, "#2563eb")]}, workdir("camera"), mods={"still": still})
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.diagnostics(), [])
        self.assertTrue(page.js("window.__h.rr(0).controls.still === true"))
        before = page.view()
        self.assertGreater(before["target"][1], 0.01, "the opening fit moves the controller's target onto the part")
        page.drag(0)
        page.settle()
        self.assertEqual(rounded(page.view()["position"], 9), rounded(before["position"], 9), "a still controller ignores drags")

    def test_compare_panes_share_zoom_and_projection(self) -> None:
        root = workdir("camera")
        pane = {"schemaVersion": 1, "assets": [BAR],
                "views": {"projection": "orthographic", "presets": [{"id": "iso", "orbit": {"azimuth": 30, "elevation": 30}}]}}
        write(root / "left.json", {**pane, "title": "Left"})
        write(root / "right.json", {**pane, "title": "Right"})
        page = viewer({"schemaVersion": 1, "title": "Compare",
                       "compare": [{"id": "left", "spec": "left.json"}, {"id": "right", "spec": "right.json"}]}, root)
        self.assertEqual([page.view(i)["type"] for i in (0, 1)], ["OrthographicCamera"] * 2)
        page.wheel(-400, pane=0)
        page.settle()
        left, right = page.view(0), page.view(1)
        self.assertGreater(left["zoom"], 1.1)
        self.assertAlmostEqual(right["zoom"], left["zoom"], places=9)
        self.assertAlmostEqual(right["height"], left["height"], places=9)
        page.set_state("camera", "projection", "perspective", 0)
        self.assertEqual([page.view(i)["type"] for i in (0, 1)], ["PerspectiveCamera"] * 2)
        self.assertAlmostEqual(page.view(1)["height"], page.view(0)["height"], places=9)

    def test_ambient_occlusion_and_id_pass_in_orthographic(self) -> None:
        crease = {**CREASE, "views": [{"id": "corner", "projection": "orthographic", "position": [0.42, 0.34, 0.5],
                                         "target": [0, 0.07, 0], "fov": 30}]}
        page = look_viewer("ao-ortho", {**crease, "style": "neutral", "mods": ["neutral", "ambient-occlusion", "id-pass"]})
        value = page.js(OCCLUSION_DIFF)
        ids = page.js("(() => {const api = window.__roboRender; api.state.set('id-pass', 'enabled', true);"
                      "const ids = api.state.get('id-pass', 'result'); api.state.set('id-pass', 'enabled', false); return ids})()")
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual((page.diagnostics(), page.errors), ([], []))
        self.assertEqual(page.view()["type"], "OrthographicCamera")
        self.assertGreater(value["darker"], 300, value)
        self.assertGreater(value["deepest"], 20, value)
        self.assertTrue(all(count > 0 for count in ids["pixels"].values()), ids)
        self.assertEqual(ids["otherPixels"], 0)

    def test_stage_ground_options_in_orthographic(self) -> None:
        # Top-down: the grid's minor spacing on screen follows the view's height, not where the
        # camera sits on its line of sight; the reflection darkens the ground under a dark part.
        spacing = """(() => {
          const rr = window.__h.rr(0);
          const css = rr.canvas.getBoundingClientRect().height;
          const perPixel = (rr.camera.top - rr.camera.bottom) / rr.camera.zoom / css;
          const level = 0.01 * 5 ** Math.floor(Math.log(perPixel * 42 / 0.01) / Math.log(5));
          const expected = level / perPixel * (rr.canvas.height / css);
          const lines = () => {
            const p = window.__h.picture(0); const y = Math.round(p.height * 0.15); const xs = [];
            const alpha = x => p.data[(y * p.width + x) * 4 + 3];
            for (let x = 1; x < p.width - 1; x++) { const a = alpha(x); if (a > 4 && a >= alpha(x - 1) && a > alpha(x + 1)) xs.push(x); }
            const gaps = xs.slice(1).map((x, i) => x - xs[i]).sort((a, b) => a - b);
            return gaps[Math.floor(gaps.length / 2)];
          };
          const near = lines();
          const t = rr.controls.target.clone();
          rr.camera.position.copy(rr.camera.position.clone().sub(t).multiplyScalar(3).add(t));
          rr.controls.update();
          const moved = lines();
          return {near, moved, expected, type: rr.camera.type};
        })()"""
        top = {"id": "down", "projection": "orthographic", "position": [0, 1.6, 0.0000016], "target": [0, 0, 0], "height": 1.2}
        page = look_viewer("ground-ortho", styled({"axes": None, "shadow": None},
                                                  {"schemaVersion": 1, "assets": [GROUND_BOX], "views": [top]}))
        value = page.js(spacing)
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual((page.diagnostics(), page.errors), ([], []))
        self.assertEqual(value["type"], "OrthographicCamera")
        # The minor level is the 1 cm x 5^k step that keeps lines at most 42 CSS px apart.
        self.assertAlmostEqual(value["near"], value["expected"], delta=1)
        self.assertAlmostEqual(value["moved"], value["near"], delta=0)
        sitting = {**GROUND_BOX, "color": "#101010", "pose": {"position": [0, 0.05, 0]}}
        camera = {"id": "oblique", "projection": "orthographic", "position": [0, 0.5, 0.9], "target": [0, 0.03, 0], "height": 0.5}
        levels = {}
        for reflection in (True, False):
            spec = styled({"grid": None, "axes": None, "shadow": None, "reflection": reflection},
                          {"schemaVersion": 1, "assets": [sitting], "views": [camera]})
            page, value = ground_viewer(f"reflection-ortho-{reflection}", spec, [[0, -0.004, 0.05]])
            self.assertTrue(page.verdict["ready"], page.verdict)
            self.assertEqual((page.diagnostics(), page.errors), ([], []))
            levels[reflection] = sum(value["samples"][0]) / 3
        self.assertAlmostEqual(levels[False], 255, delta=1)
        self.assertLess(levels[True], levels[False] - 2)
        self.assertGreater(levels[True], 200)


# An L of two long bars: its bounding sphere is far larger than what it covers on screen.
L_SHAPE = [
    {"id": "long", "primitive": {"type": "box", "size": [0.9, 0.04, 0.04]}, "color": "#303030", "pose": {"position": [0.45, 0.02, 0]}},
    {"id": "short", "primitive": {"type": "box", "size": [0.04, 0.04, 0.3]}, "color": "#4f86c6", "pose": {"position": [0.02, 0.02, 0.17]}},
]
OUTLINE_SCENE = {
    "schemaVersion": 1, "title": "Outline fit", "style": "neutral", "mods": ["neutral"], "assets": L_SHAPE,
    "views": {"fit": {"mode": "outline", "margin": 0.08}, "presets": []},
}


@requires_chrome
class OutlineFitTests(unittest.TestCase):
    """views.fit: outline mode, the default, frames the content's projected outline (tighter side
    filled to the margin, centred both ways) for the opening fit, the Fit button, orbit presets and
    a focus on one part, in both projections; see-through parts do not stretch the framing unless
    everything is see-through; sphere mode frames the bounding sphere; nothing re-frames while
    orbiting."""

    def open(self, spec: dict) -> Page:
        return viewer(spec, workdir("outline"))

    def fitted(self) -> Page:
        """The outline scene after a press on Fit."""
        page = self.open(OUTLINE_SCENE)
        page.fit()
        return page

    def assertFramed(self, box_: dict, fill: float, centred: bool = True) -> None:
        shares = ((box_["right"] - box_["left"]) / box_["width"], (box_["bottom"] - box_["top"]) / box_["height"])
        self.assertAlmostEqual(max(shares), fill, delta=0.004, msg=box_)
        self.assertLessEqual(min(shares), fill + 0.004, box_)
        if centred:
            self.assertAlmostEqual(box_["left"], box_["width"] - box_["right"], delta=1.0, msg=box_)
            self.assertAlmostEqual(box_["top"], box_["height"] - box_["bottom"], delta=1.0, msg=box_)

    def test_01_opening_and_fit_button_frame_the_outline(self) -> None:
        s = self.open(OUTLINE_SCENE)
        self.assertTrue(s.verdict["ready"], s.verdict)
        self.assertEqual(s.diagnostics(), [])
        self.assertFramed(s.outline(), 0.84)
        s.drag(0)
        s.settle()
        s.fit()
        self.assertFramed(s.outline(), 0.84)

    def test_02_orbiting_never_reframes(self) -> None:
        s = self.fitted()
        before = s.view()
        s.drag(0, dx=160, dy=-40)
        s.settle()
        after = s.view()
        self.assertNotEqual(after["direction"], before["direction"])
        self.assertAlmostEqual(after["height"], before["height"], places=9)
        for got, want in zip(after["target"], before["target"]):
            self.assertAlmostEqual(got, want, places=9)

    def test_03_orthographic_fit_frames_the_outline(self) -> None:
        s = self.open(OUTLINE_SCENE)
        s.set_state("camera", "projection", "orthographic")
        s.fit()
        self.assertEqual(s.view()["type"], "OrthographicCamera")
        self.assertFramed(s.outline(), 0.84)

    def test_04_orbit_presets_fill_their_fit_share(self) -> None:
        presets = [
            {"id": "persp", "orbit": {"azimuth": 20, "elevation": 25, "fit": 0.8}, "fov": 30},
            {"id": "ortho", "projection": "orthographic", "orbit": {"azimuth": 120, "elevation": 35, "fit": 0.7}},
            {"id": "pinned", "orbit": {"azimuth": 20, "elevation": 25, "fit": 0.8}, "target": [0.1, 0.02, 0.05]},
            {"id": "shared", "orbit": {"azimuth": 20, "elevation": 25, "fit": 0.8, "frameRadius": 0.6}},
        ]
        page = self.open({"schemaVersion": 1, "title": "Outline presets", "assets": L_SHAPE,
                          "views": {"fit": {"mode": "outline"}, "presets": presets}})
        self.assertFramed(page.outline(), 0.8)
        page.preset("ortho")
        self.assertFramed(page.outline(), 0.7)
        # A pinned target stays put; the side furthest from it reaches the fit share.
        page.preset("pinned")
        view, box_ = page.view(), page.outline()
        for got, want in zip(view["target"], [0.1, 0.02, 0.05]):
            self.assertAlmostEqual(got, want, places=9)
        reach = max(max(box_["width"] - box_["left"] * 2, box_["right"] * 2 - box_["width"]) / box_["width"],
                    max(box_["height"] - box_["top"] * 2, box_["bottom"] * 2 - box_["height"]) / box_["height"])
        self.assertAlmostEqual(reach, 0.8, delta=0.004)
        # frameRadius frames that sphere, outline mode or not: dist = r / (fit tan(fovMin / 2)).
        page.preset("shared")
        view = page.view()
        distance = sum((a - b) ** 2 for a, b in zip(view["position"], view["target"])) ** 0.5
        aspect = box_["width"] / box_["height"]
        fov_min = min(42.0, 2 * math.degrees(math.atan(math.tan(math.radians(21)) * aspect)))
        self.assertAlmostEqual(distance, 0.6 / (0.8 * math.tan(math.radians(fov_min / 2))), places=6)

    def test_05_outline_is_the_default_and_sphere_frames_the_sphere(self) -> None:
        views = {}
        for name, config in (("absent", None), ("sphere", {"fit": {"mode": "sphere"}, "presets": []})):
            page = self.open({"schemaVersion": 1, "title": name, "assets": L_SHAPE, **({"views": config} if config else {})})
            views[name] = (page.view(), page.outline())
        # A spec that names no fit mode opens exactly as the explicit outline fit does.
        outline = self.fitted().view()
        for key in ("position", "target"):
            for a, b in zip(views["absent"][0][key], outline[key]):
                self.assertAlmostEqual(a, b, places=12, msg=key)
        self.assertFramed(views["absent"][1], 0.84)
        # The sphere fit: the bounding sphere at padding 1.2 along the fixed fit direction, so this
        # long L covers well under the outline fit's share.
        self.assertLess(framed_share(views["sphere"][1]), 0.75)

    def test_06_see_through_parts_leave_the_framing_alone(self) -> None:
        # A large keep-out volume around the L, see-through (0.15), through an asset's opacity and
        # through an appearance entry: the fit frames the L as if the volume were absent.
        volume = {"id": "volume", "primitive": {"type": "box", "size": [1.6, 0.8, 1.2]}, "pose": {"position": [0.3, 0.4, 0.1]}}
        want = self.fitted().view()
        for name, extra in (("asset-opacity", {"assets": [*L_SHAPE, {**volume, "opacity": 0.15}]}),
                            ("appearance", {"assets": [*L_SHAPE, volume], "appearance": [{"target": "volume", "opacity": 0.15}]})):
            with self.subTest(through=name):
                got = self.open({"schemaVersion": 1, "title": name, **extra}).view()
                for key in ("position", "target"):
                    for a, b in zip(got[key], want[key]):
                        self.assertAlmostEqual(a, b, places=9, msg=key)
                # The clip planes still reach the whole volume.
                corners = [[0.3 + x * 0.8, 0.4 + y * 0.4, 0.1 + z * 0.6] for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]
                farthest = max(sum((c - e) ** 2 for c, e in zip(corner, got["position"])) ** 0.5 for corner in corners)
                self.assertGreater(got["far"], farthest)
                # A part at 0.5 or more is solid and stretches the framing.
                if name == "appearance":
                    solid = self.open({"schemaVersion": 1, "title": "half", **extra,
                                       "appearance": [{"target": "volume", "opacity": 0.5}]})
                    self.assertNotAlmostEqual(solid.view()["position"][0], want["position"][0], places=3)
        # Everything see-through: the fit frames all of it.
        faded = [{**asset, "opacity": 0.3} for asset in L_SHAPE]
        self.assertFramed(self.open({"schemaVersion": 1, "title": "faded", "assets": faded}).outline(), 0.84)

    def test_07_focus_frames_the_part_in_the_fit_mode(self) -> None:
        # Focusing the short bar (a double-click on its tree row) frames it exactly as a fit frames
        # a scene of that bar alone: the same mode, margin and direction.
        s = self.open(OUTLINE_SCENE)
        s.row_action("short", event="dblclick")
        focused = s.view()
        want = self.open({"schemaVersion": 1, "title": "short", "assets": [L_SHAPE[1]]}).view()
        for key in ("position", "target"):
            for a, b in zip(focused[key], want[key]):
                self.assertAlmostEqual(a, b, places=9, msg=key)


# Two cubes 0.6 m apart along X; the section keeps x <= 0.3, so the far cube is cut away whole.
SECTION_PAIR = [box("near", 0.1, 0.0, "#303030"), box("far", 0.1, 0.6, "#4f86c6")]
SECTION_FIT = {"schemaVersion": 1, "title": "Section fit", "assets": SECTION_PAIR,
               "mods": ["section"], "section": {"normal": [1, 0, 0], "offset": 0.3, "handle": False}}


@requires_chrome
class SectionFitTests(unittest.TestCase):
    """With a section cut on, framing (the opening fit, the Fit button, a preset that frames by
    `fit`, a focus) leaves out what the cut removes, so the kept geometry sits centred; with the cut
    off it frames everything. Moving the plane never re-frames, and a cut that removes everything
    frames the uncut content."""

    def setUp(self) -> None:
        self.page = viewer(SECTION_FIT, workdir("section-fit"))

    def offset(self, box_: dict) -> tuple[float, float]:
        """How far the box's centre sits from the viewport centre, in CSS pixels."""
        return ((box_["left"] + box_["right"]) / 2 - box_["width"] / 2, (box_["top"] + box_["bottom"]) / 2 - box_["height"] / 2)

    def assertCentred(self, box_: dict, within: float = 2.0) -> None:
        dx, dy = self.offset(box_)
        self.assertLessEqual(math.hypot(dx, dy), within, box_)

    def section(self, key: str, value) -> None:
        self.page.set_state("section", key, value)
        self.page.settle()

    def test_01_opening_fit_and_fit_button_centre_the_kept_part(self) -> None:
        s = self.page
        self.assertTrue(s.verdict["ready"], s.verdict)
        self.assertEqual(s.diagnostics(), [])
        near = s.outline("near")
        self.assertCentred(near)
        # The kept cube fills the outline fit's share of the tighter side, as if alone.
        self.assertAlmostEqual(framed_share(near), 0.84, delta=0.004)
        s.drag(0)
        s.settle()
        s.fit()
        self.assertCentred(s.outline("near"))

    def test_02_without_the_cut_framing_includes_both_parts(self) -> None:
        s = self.page
        self.section("enabled", False)
        s.fit()
        self.assertCentred(s.outline())
        self.assertGreater(math.hypot(*self.offset(s.outline("near"))), 50)

    def test_03_moving_the_plane_never_reframes(self) -> None:
        s = self.page
        s.fit()
        before = s.view()
        self.section("offset", 0.7)
        after = s.view()
        self.assertEqual((after["position"], after["target"]), (before["position"], before["target"]))

    def test_04_a_cut_that_removes_everything_frames_the_uncut_content(self) -> None:
        s = self.page
        self.section("offset", -1)
        s.fit()
        self.assertCentred(s.outline())

    def test_05_sphere_fits_presets_and_focus_frame_the_kept_side(self) -> None:
        # A bar straddles the plane: its kept half (x 0.15..0.3) is framed, not the whole bar.
        bar = {"id": "bar", "primitive": {"type": "box", "size": [0.3, 0.04, 0.04]}, "pose": {"position": [0.3, 0.02, 0]}}
        page = viewer({**SECTION_FIT, "title": "Section sphere", "assets": [*SECTION_PAIR, bar],
                       "views": {"fit": {"mode": "sphere"}, "presets": []}}, workdir("section-fit"))
        self.assertEqual(page.diagnostics(), [])
        for got, want in zip(page.view()["target"], [0.125, 0.05, 0]):
            self.assertAlmostEqual(got, want, places=6)
        # Focus-zoom from the component tree: a double-click on the part's row.
        self.assertTrue(page.has_row("bar"))
        page.row_action("bar", event="dblclick")
        for got, want in zip(page.view()["target"], [0.225, 0.02, 0]):
            self.assertAlmostEqual(got, want, places=6)
        presets = [{"id": "orbit", "orbit": {"azimuth": 30, "elevation": 20, "fit": 0.8}}]
        page = viewer({**SECTION_FIT, "title": "Section preset", "views": presets}, workdir("section-fit"))
        self.assertCentred(page.outline("near"))


# Each asset mesh's material, by mesh name, with the base colour its appearance entry asked for.
MESH_STATE = """(() => {
  const out = {};
  window.__h.meshes(0).forEach(o => {
    const m = Array.isArray(o.material) ? o.material[0] : o.material;
    out[o.name] = {opacity: m.opacity, transparent: m.transparent, depthWrite: m.depthWrite, castShadow: o.castShadow,
                   base: window.__h.accent(o).color || null};
  });
  return out;
})()"""


@requires_chrome
class PartAppearanceTests(unittest.TestCase):
    """The appearance mod's `appearance` key: opacity and colour per part target (a GLB node, by
    node or mesh name, or a URDF link). A see-through part shows what lies behind it, writes no
    depth, casts no shadow, gets no section cap, stays out of ambient occlusion, and is still
    picked and labelled."""

    @classmethod
    def setUpClass(cls) -> None:
        import trimesh
        cls.root = root = workdir("appearance")
        scene = trimesh.Scene()
        body = trimesh.creation.box(extents=[0.1, 0.1, 0.1])
        body.apply_translation([0, 0.05, 0])
        volume = trimesh.creation.box(extents=[0.3, 0.2, 0.04])
        volume.apply_translation([0, 0.1, 0.15])
        # Node names carry only occurrence ids, as a STEP assembly's do; the meshes carry the part names.
        scene.add_geometry(body, node_name="NAUO1", geom_name="body_part")
        scene.add_geometry(volume, node_name="NAUO2", geom_name="view volume")
        scene.export(root / "rig.glb")
        cls.base = {
            "schemaVersion": 1, "title": "Appearance", "style": "dark", "mods": ["section"],
            "section": {"normal": [1, 0, 0], "offset": 0, "handle": False},
            "assets": [{"id": "rig", "path": str(root / "rig.glb"), "units": "m", "upAxis": "Y"}],
            "labels": {"show": True, "items": [{"target": "rig/view_volume", "text": "Field of view"}]},
            "views": [{"id": "view", "position": [0.12, 0.32, 0.9], "target": [-0.02, 0.06, 0], "fov": 40}],
        }
        cls.colours = [{"target": "rig/body_part", "color": "#d02020"}, {"target": "rig/view volume", "color": "#20b040"}]

    def open(self, spec: dict) -> Page:
        page = viewer(spec, self.root, size=(1100, 760))
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.verdict["diagnostics"], [])
        return page

    def test_see_through_part(self) -> None:
        # The body seen through the volume: hidden behind it when solid, shown through it at 0.15.
        behind = [-0.03, 0.05, 0.05]
        solid = self.open({**self.base, "appearance": self.colours})
        (through_solid,) = solid.call("plain", [behind], 0)
        self.assertTrue(greenish(through_solid), through_solid)
        # A solid cut volume gets a cap in its own hue (darker: the part is light).
        (volume_solid_cut,) = solid.call("plain", [[0, 0.1, 0.15]], 0)
        self.assertTrue(volume_solid_cut[1] > 1.5 * volume_solid_cut[0] and volume_solid_cut[1] > 1.5 * volume_solid_cut[2], volume_solid_cut)
        clear = self.open({**self.base, "appearance": [*self.colours, {"target": "rig/view_volume", "opacity": 0.15}]})
        (through_clear,) = clear.call("plain", [behind], 0)
        self.assertTrue(reddish(through_clear), through_clear)
        state = clear.js(MESH_STATE)
        self.assertEqual(state["NAUO2"], {"opacity": 0.15, "transparent": True, "depthWrite": False, "castShadow": False, "base": "#20b040"})
        self.assertEqual(state["NAUO1"], {"opacity": 1, "transparent": False, "depthWrite": True, "castShadow": True, "base": "#d02020"})
        # The cut: the body's cut face is capped in its own colour; the volume's is not.
        (body_cut, volume_cut) = clear.call("plain", [[0, 0.05, 0], [0, 0.1, 0.15]], 0)
        self.assertTrue(reddish(body_cut), body_cut)
        self.assertFalse(greenish(volume_cut), volume_cut)
        # Still picked (the component tree lands the pick on the volume's own node), and its name
        # tag is placed and not dimmed.
        clear.hover_world([-0.1, 0.17, 0.17])
        pick = clear.picks()[-1]
        self.assertEqual((pick["target"], pick["hit"]), ("rig/NAUO2", "NAUO2"))
        placement = next(p for p in clear.placements() if p["id"] == "label-0")
        self.assertTrue(placement["visible"], placement)
        self.assertFalse(placement.get("occluded"), placement)
        self.assertEqual(clear.diagnostics(), [])
        self.assertFalse(clear.errors, clear.errors)

    def test_ambient_occlusion_leaves_see_through_parts_out(self) -> None:
        page = self.open({**self.base, "mods": ["section", "ambient-occlusion"],
                          "appearance": [*self.colours, {"target": "rig/view_volume", "opacity": 0.15}]})
        # What ambient-occlusion leaves out of its normal/depth pass: meshes whose materials are all
        # see-through (transparent, no depth write).
        see_through = page.js("window.__h.meshes(0).filter(o => o.material.transparent && !o.material.depthWrite).map(o => o.name)")
        self.assertEqual(see_through, ["NAUO2"])
        # On screen, through the whole render chain (occlusion composer included), the body still
        # shows through the volume.
        (on_screen,) = page.call("composite", [[-0.03, 0.05, 0.05]], 0)["samples"]
        self.assertTrue(reddish(on_screen), on_screen)

    def test_link_target_and_unknown_target(self) -> None:
        urdf = two_link_robot(self.root)
        robot = {"schemaVersion": 1, "title": "Link appearance",
                 "assets": [{"id": "robot", "path": str(urdf), "units": "m", "upAxis": "Z"}],
                 "appearance": [{"target": "robot/tip", "opacity": 0.3, "color": "#2040d0"}],
                 "views": [{"id": "view", "position": [0.2, 0.35, 0.7], "target": [0.16, 0.05, 0], "fov": 40}]}
        page = self.open(robot)
        links = page.js("""(() => {
          const own = target => window.__h.meshesUnder(target, 0).map(o =>
            [o.material.opacity, window.__h.accent(o).color || '#' + o.material.color.getHexString()]);
          return {tip: own('robot/tip'), base: own('robot/base')};
        })()""")
        self.assertTrue(links["tip"] and all(item == [0.3, "#2040d0"] for item in links["tip"]), links)
        self.assertTrue(links["base"] and all(item[0] == 1 and item[1] != "#2040d0" for item in links["base"]), links)
        with self.assertRaises(RenderRefusal) as caught:
            validate_spec({**robot, "appearance": [{"target": "nope/tip", "opacity": 0.5}]})
        self.assertEqual(caught.exception.code, "SPEC_INVALID")
        with self.assertRaises(RenderRefusal):
            validate_spec({**robot, "appearance": [{"target": "robot/tip", "opacity": 1.5}]})

    def test_a_robot_asset_takes_its_colour_and_opacity(self) -> None:
        urdf = two_link_robot(self.root)
        page = self.open({"schemaVersion": 1, "title": "Robot appearance",
                          "assets": [{"id": "robot", "path": str(urdf), "units": "m", "upAxis": "Z", "color": "#c03020", "opacity": 0.4}],
                          "views": [{"id": "view", "position": [0.2, 0.35, 0.7], "target": [0.16, 0.05, 0], "fov": 40}]})
        looks = page.js("window.__h.meshes(0).map(o => [o.material.opacity, o.material.depthWrite, '#' + o.material.color.getHexString()])")
        self.assertTrue(looks and all(item == [0.4, False, "#c03020"] for item in looks), looks)


# Each cap quad's colour (the section's named `section-cap` objects), as 8-bit sRGB.
CAP_COLOURS = """(() => window.__h.rr(0).parts.named('section-cap').map(o => {
  const c = o.material.color.clone().convertLinearToSRGB(); return [c.r * 255, c.g * 255, c.b * 255]; }))()"""


@requires_chrome
class SectionCapContrastTests(unittest.TestCase):
    """Section caps stay per part but read on one-colour assemblies: each cap is its part's hue
    shifted by capContrast in CIELAB L* (darker on a light part, lighter on a dark one), capColor
    still sets one colour for all, and 45° hatch lines lie over the caps unless capHatch is false.
    The pages leave the default look's occlusion and edge lines out, so cap pixels are cap colour."""

    PARTS = [
        {"id": "light", "primitive": {"type": "box", "size": [0.2, 0.2, 0.2]}, "color": "#8fa3ad", "pose": {"position": [0, 0.1, 0]}},
        {"id": "dark", "primitive": {"type": "box", "size": [0.1, 0.1, 0.1]}, "color": "#303848", "pose": {"position": [0, 0.05, 0.25]}},
        # An uncut twin of the light part whose +X face is parallel to the cut, so lit like a cap.
        {"id": "twin", "primitive": {"type": "box", "size": [0.08, 0.08, 0.08]}, "color": "#8fa3ad", "pose": {"position": [-0.06, 0.04, -0.3]}},
    ]

    def open(self, section: dict) -> Page:
        page = viewer({"schemaVersion": 1, "title": "Caps", "style": "dark",
                       "mods": ["-ambient-occlusion", "-edge-lines", "section"],
                       "section": {"normal": [1, 0, 0], "offset": 0, "handle": False, **section}, "assets": self.PARTS,
                       "views": [{"id": "view", "position": [0.7, 0.35, 0.3], "target": [-0.03, 0.08, -0.02], "fov": 45}]},
                      workdir("caps"), size=(1100, 760))
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual(page.verdict["diagnostics"], [])
        return page

    def row(self, page: Page, point: list[float], count: int) -> list[list[int]]:
        return page.call("plainRow", point, count, 0)

    def test_caps_shift_lightness_per_part(self) -> None:
        page = self.open({"capHatch": False})
        caps = sorted(lightness(colour) for colour in page.js(CAP_COLOURS))
        light, dark = lightness([0x8f, 0xa3, 0xad]), lightness([0x30, 0x38, 0x48])
        self.assertEqual(len(caps), 2, caps)
        self.assertAlmostEqual(caps[0], light - 30, delta=0.6)   # the light part's cap is darker
        self.assertAlmostEqual(caps[1], dark + 30, delta=0.6)    # the dark part's cap is lighter
        # On screen: the light part's cap against its uncut twin's face in the same orientation.
        cap = self.row(page, [0, 0.1, -0.02], 1)[0]
        face = self.row(page, [-0.02, 0.04, -0.3], 1)[0]
        self.assertGreater(abs(lightness(cap, linear=True) - lightness(face, linear=True)), 12, (cap, face))
        row = self.row(page, [0, 0.1, -0.02], 24)
        self.assertLess(max(abs(lightness(a, True) - lightness(b, True)) for a in row for b in row), 2, "an unhatched cap is even")

    def test_cap_color_and_contrast_settings(self) -> None:
        page = self.open({"capColor": "#ff8000"})
        self.assertEqual([[round(v) for v in colour] for colour in page.js(CAP_COLOURS)], [[255, 128, 0]])
        page = self.open({"capContrast": 0})
        caps = sorted(lightness(colour) for colour in page.js(CAP_COLOURS))
        self.assertAlmostEqual(caps[0], lightness([0x30, 0x38, 0x48]), delta=0.6)
        self.assertAlmostEqual(caps[1], lightness([0x8f, 0xa3, 0xad]), delta=0.6)

    def test_hatch_is_on_by_default(self) -> None:
        page = self.open({})
        levels = [lightness(pixel, linear=True) for pixel in self.row(page, [0, 0.1, -0.02], 28)]
        self.assertGreater(max(levels) - min(levels), 4, levels)
        dark = [index for index, level in enumerate(levels) if level < (max(levels) + min(levels)) / 2]
        # Lines at a fixed pitch on screen: dark runs repeat every 7 CSS pixels along a row.
        pitch = 7 * page.js("window.__h.rr(0).renderer.getPixelRatio()")
        starts = [index for index in dark if index - 1 not in dark]
        self.assertGreaterEqual(len(starts), 3, levels)
        self.assertTrue(all(abs(b - a - pitch) <= 1 for a, b in zip(starts, starts[1:])), (starts, pitch))


def coplanar_glb(path: Path) -> Path:
    """One mesh of two 0.1 m boxes side by side along X: a box whose inside holds a face pair at x = 0."""
    import trimesh
    halves = [trimesh.creation.box(extents=[0.1, 0.1, 0.1], transform=trimesh.transformations.translation_matrix([x, 0.05, 0]))
              for x in (-0.05, 0.05)]
    scene = trimesh.Scene()
    scene.add_geometry(trimesh.util.concatenate(halves), node_name="split", geom_name="split")
    scene.export(path)
    return path


# The final on-screen frame (after every mod below has drawn) at a section offset, and how much of
# it is a mix of the frames a hair below and a hair above that offset.
COPLANAR_PROBE = """export function register(on) {
  on('render', (rr, e, next) => {
    const result = next(e);
    if (window.__grab) {
      window.__grab = false;
      const gl = rr.renderer.getContext();
      rr.renderer.setRenderTarget(null);
      const data = new Uint8Array(gl.drawingBufferWidth * gl.drawingBufferHeight * 4);
      gl.readPixels(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight, gl.RGBA, gl.UNSIGNED_BYTE, data);
      window.__frame = data;
    }
    return result;
  });
}
"""
COPLANAR_HELPERS = """window.__cut = (() => {
  const rr = window.__h.rr(0);
  const grab = offset => { rr.state.set('section', 'offset', offset); window.__grab = true; window.__h.tick(); return window.__frame; };
  const apart = (a, b, i) => Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2])) > 24;
  const count = (a, b, mask) => { let n = 0; for (let i = 0; i < a.length; i += 4) if ((!mask || mask[i]) && apart(a, b, i)) n++; return n; };
  // A consistent cut at o looks like the cut a hair below o or the one a hair above it; a speckle
  // of clipped and kept pixels, or blocks of tint, looks like neither.
  const mixed = (o, d) => { const below = grab(o - d), above = grab(o + d), at = grab(o); return { offset: o, mixed: Math.min(count(at, below), count(at, above)), span: count(below, above) }; };
  // Pixels the plane's tinted sheet changes inside the caps (cap pixels: caps on vs off).
  const tintOnCaps = o => {
    const fill = %s;
    rr.state.set('section', 'caps', false); const open = grab(o);
    rr.state.set('section', 'caps', true); const tinted = grab(o);
    const opacity = fill.material.opacity; fill.material.opacity = 0; const clear = grab(o); fill.material.opacity = opacity;
    const mask = new Uint8Array(open.length); let caps = 0;
    for (let i = 0; i < open.length; i += 4) if (apart(open, clear, i)) { mask[i] = 1; caps++; }
    return { caps, tinted: count(tinted, clear, mask) };
  };
  return { mixed, tintOnCaps };
})(); true""" % "rr.parts.named('section-plane')[0]"


@requires_chrome
class SectionCoplanarFaceTests(unittest.TestCase):
    """A cut that lands on faces lying in its plane (two boxes sharing a face, one mesh with a face
    pair inside it, the outer faces of a part) draws one consistent cut, never a speckle of
    clipped and kept pixels, and the plane's tinted sheet never lands on a cap. The page runs the
    default look (occlusion and edge lines on) with the plane's sheet and handle shown."""

    OFFSETS = [-0.1, -0.05, 0.0, 0.05, 0.1, -0.0731, 0.0283, 0.0617]

    def setUp(self) -> None:
        root = workdir("coplanar")
        split = root / "split.glb"
        if not split.is_file():
            coplanar_glb(split)
        self.page = viewer({
            "schemaVersion": 1, "title": "Coplanar faces",
            "mods": ["section"], "section": {"normal": [1, 0, 0], "offset": 0},
            "assets": [
                box("left", 0.1, -0.05, "#c8c8c8"),
                box("right", 0.1, 0.05, "#4a7bd0"),
                {"id": "split", "path": str(split), "units": "m", "upAxis": "Y", "color": "#c8c8c8", "pose": {"position": [0, 0, -0.2]}},
            ],
            "views": [{"id": "view", "position": [0.42, 0.26, 0.16], "target": [0, 0.05, -0.1], "fov": 45}],
        }, root, mods={"probe": COPLANAR_PROBE}, size=(900, 640))
        self.page.js(COPLANAR_HELPERS)

    def test_01_ready(self) -> None:
        self.assertTrue(self.page.verdict["ready"], self.page.verdict)
        self.assertEqual(self.page.verdict["diagnostics"], [])

    def test_02_sweep_over_coplanar_faces_never_mixes_two_cuts(self) -> None:
        rows = [self.page.js(f"window.__cut.mixed({offset}, 2e-5)") for offset in self.OFFSETS]
        # The boxes' faces at -0.1, 0 and 0.1 change the picture across the 40 µm step; the others do not.
        self.assertGreater(max(row["span"] for row in rows), 2000, rows)
        # A mixed cut leaves thousands of pixels from each side; a clean one, a few hundred edge pixels at most.
        mixed = [row for row in rows if row["mixed"] > 200]
        self.assertEqual(mixed, [], f"cuts that are a mix of the cut just below and just above: {mixed}")
        self.assertFalse(self.page.errors, self.page.errors)

    def test_03_the_plane_sheet_never_tints_a_cap(self) -> None:
        for offset in (-0.0731, 0.0283):
            result = self.page.js(f"window.__cut.tintOnCaps({offset})")
            self.assertGreater(result["caps"], 3000, result)
            self.assertLess(result["tinted"], 0.005 * result["caps"], f"offset {offset}: {result}")


# ---------------------------------------------------------------------------- depth ties

def footed(x: float = 0.0) -> dict:
    """A flat-bottomed cylinder standing on the ground: its bottom is a triangle fan, as a robot
    base's is, lying exactly in the ground plane."""
    return {"id": "base", "primitive": {"type": "cylinder", "radius": 0.075, "height": 0.09}, "color": "#9aa3ad",
            "pose": {"position": [x, 0.045, 0]}}


FOOTED_ASSETS = [footed(), box("block", 0.1, 0.2, "#c04040")]
# A floor style as the floor candidates set it: the cad stage on no canvas, with a floor and a reflection.
FLOOR_OPTIONS = {"floor": "#d8dce0", "canvas": "none", "reflection": True}
# A user mod that lays a 6 cm square sheet on the top face of a 0.1 m box at the origin, with the
# depth role ROLE (null: none).
SHEET_MOD = """export function register(on) {
  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const T = rr.THREE; const role = ROLE;
    const sheet = new T.Mesh(new T.PlaneGeometry(0.06, 0.06), new T.MeshBasicMaterial({ color: 0xff00ff, transparent: true, opacity: 0.5, depthWrite: false }));
    sheet.rotation.x = -Math.PI / 2; sheet.position.y = 0.1; sheet.name = 'sheet';
    rr.scene.add(rr.parts.dress(sheet, 'sheet'));
    if (role) rr.parts.depth(sheet, role);
  });
}
"""


@requires_chrome
class DepthTieTests(unittest.TestCase):
    """The depth-tie lint (tests/harness.py TIE_LIB) over every built-in style, a floor, a section cut
    through faces lying in its plane, face and frame overlays, from above, grazing, below and
    orthographic: no two surfaces tie in depth anywhere. And the lint itself: it names both
    surfaces of a tie and its pixels, and a depth role a user mod declares clears it."""

    def assertNoTies(self, page: Page, what: str) -> None:
        self.assertTrue(page.ready, page.verdict)
        found = [row for row in page.tie_sweep() if row["ties"]]
        self.assertEqual(found, [], f"{what}: surfaces that tie in depth, by view")
        self.assertEqual(page.errors, [])

    def test_a_flat_bottom_on_the_ground_in_every_style(self) -> None:
        for style in mods.BUILTIN_STYLES:
            with self.subTest(style=style):
                page = viewer({"schemaVersion": 1, "title": f"Footed {style}", "style": style, "assets": FOOTED_ASSETS},
                              workdir("ties"))
                self.assertNoTies(page, style)
        with self.subTest(style="floor"):
            self.assertNoTies(viewer(styled(FLOOR_OPTIONS, {"schemaVersion": 1, "title": "Footed floor", "assets": FOOTED_ASSETS}),
                                     workdir("ties")), "floor")

    def test_a_section_cut_through_faces_in_its_plane(self) -> None:
        root = workdir("ties")
        split = root / "split.glb"
        if not split.is_file():
            coplanar_glb(split)
        for offset in (0.0, 0.05, 0.0283):
            with self.subTest(offset=offset):
                page = viewer({
                    "schemaVersion": 1, "title": f"Coplanar cut {offset}", "style": "cad",
                    "mods": ["section"], "section": {"normal": [1, 0, 0], "offset": offset},
                    "assets": [box("left", 0.1, -0.05, "#c8c8c8"), box("right", 0.1, 0.05, "#4a7bd0"),
                               {"id": "split", "path": str(split), "units": "m", "upAxis": "Y", "color": "#c8c8c8",
                                "pose": {"position": [0, 0, -0.2]}}],
                }, root)
                self.assertNoTies(page, f"section at {offset}")

    def test_face_and_frame_overlays(self) -> None:
        root = workdir("ties")
        plate = brep_box_glb(root / "plate.glb")
        spec = {"schemaVersion": 1, "title": "Overlays", "lens": "scene", "style": "cad",
                "views": [{"id": "front", "position": [0.2, 0.3, 0.6], "target": [0.1, 0.05, 0], "fov": 40}],
                "assets": [{"id": "plate", "path": str(plate), "units": "m", "upAxis": "Y", "pose": {"position": [0.1, 0.05, 0]}}],
                "frameOverlays": [{"id": "tf", "label": "Tool frames", "authority": {"kind": "declared_graph", "reference": "g"},
                                   "samplingClock": "static", "axisLength": 0.05, "lineWidth": 0.004,
                                   "frames": [{"id": "tool0", "samples": [{"t": 0, "position": [0.1, 0.1, 0], "quaternion": [0, 0, 0, 1]}]}]}]}
        page = viewer(spec, root)
        page.choose("filter", "filter", "faces")
        page.click_world([0.1, 0.1, 0.0])
        page.hover_world([0.1, 0.05, 0.05])
        self.assertEqual(len(face_overlays(page, "face-selection")), 1)
        self.assertEqual(len(face_overlays(page, "face-hover")), 1)
        self.assertNoTies(page, "face washes, borders and a frame triad")

    def test_the_lint_names_a_tie_and_a_role_clears_it(self) -> None:
        root = workdir("ties")
        twin = box("twin", 0.1, 0.0, "#2040a0")
        page = viewer({"schemaVersion": 1, "title": "Twins", "assets": [box("block", 0.1, 0.0), twin]}, root, settle=False)
        page.settle()
        ties = page.ties()
        self.assertEqual([(row["a"], row["b"]) for row in ties], [("block/block#2", "twin/twin#2")], ties)
        self.assertGreater(ties[0]["pixels"], 1000)
        sheet = {"schemaVersion": 1, "title": "Sheet", "assets": [box("block", 0.1, 0.0)]}
        for role, expected in ((None, [("block/block#2", "sheet")]), ("on", []), ("below", [])):
            with self.subTest(role=role):
                page = viewer({**sheet, "title": f"Sheet {role}"}, root, mods={"sheet": SHEET_MOD.replace("ROLE", json.dumps(role))},
                              settle=False)
                page.settle()
                found = [(row["a"], row["b"]) for row in page.ties()]
                self.assertEqual(found, expected)
                if role:
                    self.assertEqual(page.js("window.__h.rr(0).parts.depthOf(window.__h.rr(0).parts.named('sheet')[0])"), role)


@requires_chrome
class DepthRoleTests(unittest.TestCase):
    """rr.parts.depth: a role reaches every material under the object, and later ones; `over` draws
    through what is in front; a role refuses a material that sets its own polygonOffset."""

    ROLE_PROBE = """export function register(on) {
  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const T = rr.THREE;
    window.__roles = {
      make: (role, line, offset) => {
        const object = line === true ? new T.LineSegments(new T.BufferGeometry().setFromPoints([new T.Vector3(), new T.Vector3(0, 0.1, 0)]), new T.LineBasicMaterial())
          : new T.Mesh(new T.PlaneGeometry(0.05, 0.05), new T.MeshBasicMaterial({ polygonOffset: Boolean(offset), polygonOffsetUnits: offset || 0,
                                                                              wireframe: line === 'wireframe' }));
        const group = new T.Group(); group.add(object); rr.scene.add(group);
        try { rr.parts.depth(group, role); } catch (error) { return { error: error.message }; }
        const m = object.material;
        return { depthOf: rr.parts.depthOf(object), polygonOffset: m.polygonOffset, factor: m.polygonOffsetFactor, units: m.polygonOffsetUnits,
                 depthTest: m.depthTest, depthWrite: m.depthWrite, transparent: m.transparent, renderOrder: object.renderOrder,
                 key: m.customProgramCacheKey() };
      },
      swap: () => {
        const group = new T.Group(); const mesh = new T.Mesh(new T.PlaneGeometry(0.05, 0.05), new T.MeshBasicMaterial());
        group.add(mesh); rr.scene.add(group); rr.parts.depth(group, 'below');
        mesh.material = new T.MeshBasicMaterial(); const child = new T.Mesh(new T.PlaneGeometry(0.01, 0.01), new T.MeshBasicMaterial()); group.add(child);
        rr.renderNow();
        return [mesh.material.polygonOffsetUnits, child.material.polygonOffsetUnits];
      },
    };
  });
}
"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.page = viewer({"schemaVersion": 1, "title": "Roles", "assets": [box("block", 0.1, 0.0)]}, workdir("roles"),
                          mods={"roles": cls.ROLE_PROBE})

    def make(self, role: str, line: bool | str = False, offset: float = 0) -> dict:
        return self.page.js(f"window.__roles.make({json.dumps(role)}, {json.dumps(line)}, {json.dumps(offset)})")

    def test_polygon_roles_offset_depth(self) -> None:
        below, on = self.make("below"), self.make("on")
        self.assertEqual((below["depthOf"], below["polygonOffset"], below["factor"], below["units"]), ("below", True, 1, 64))
        self.assertEqual((on["depthOf"], on["polygonOffset"], on["factor"], on["units"]), ("on", True, -1, -64))

    def test_a_line_is_pulled_in_its_vertex_shader(self) -> None:
        line = self.make("on", line=True)
        self.assertEqual((line["depthOf"], line["polygonOffset"]), ("on", False))
        self.assertIn("robo-render-depth-pull", line["key"])

    def test_a_wireframe_mesh_is_pulled_like_a_line(self) -> None:
        # WebGL draws a wireframe material as lines, which polygonOffset does not reach.
        wireframe = self.make("on", line="wireframe")
        self.assertEqual((wireframe["depthOf"], wireframe["polygonOffset"]), ("on", False))
        self.assertIn("robo-render-depth-pull", wireframe["key"])

    def test_over_draws_without_depth_after_everything(self) -> None:
        over = self.make("over")
        self.assertEqual((over["depthTest"], over["depthWrite"], over["transparent"], over["renderOrder"]), (False, False, True, 10000))

    def test_a_role_holds_for_a_swapped_material_and_a_new_child(self) -> None:
        self.assertEqual(self.page.js("window.__roles.swap()"), [64, 64])

    def test_refusals(self) -> None:
        self.assertIn("'below', 'on' or 'over'", self.make("beneath")["error"])
        self.assertIn("sets polygonOffset itself", self.make("on", offset=-4)["error"])


@requires_chrome
class ClipPlaneTests(unittest.TestCase):
    """The core fits the pane camera's near and far planes to what it draws each tick: near close
    to the content for fine depth resolution, and nothing drawn clipped, in either projection,
    from below the ground, and with the eye inside a see-through volume."""

    @classmethod
    def setUpClass(cls) -> None:
        cone = {"id": "cone", "primitive": {"type": "cylinder", "radius": 0.6, "height": 1.2}, "color": "#3080ff",
                "pose": {"position": [0, 0.6, 0]}}
        cls.page = viewer({"schemaVersion": 1, "title": "Clip planes", "style": "cad", "assets": [*FOOTED_ASSETS, cone],
                           "appearance": [{"target": "cone", "opacity": 0.15}]}, workdir("clip"))

    VIEWS = {"above": [0.5, 0.4, 0.5], "grazing": [0.6, 0.005, 0.2], "below": [0.4, -0.3, 0.4], "close": [0.12, 0.1, 0.12]}

    def place(self, position: list[float], projection: str = "perspective") -> dict:
        return self.page.js(f"""(() => {{
          const p = window.__h.rr(0);
          if (p.state.get('camera', 'projection') !== {json.dumps(projection)}) p.state.set('camera', 'projection', {json.dumps(projection)});
          p.emit('camera.set', {{reason: 'focus', camera: {{position: {json.dumps(position)}, up: [0, 1, 0]}}, target: [0.1, 0.04, 0]}});
          window.__h.tick();
          const c = p.camera; const fitted = window.__ties.scan(0, true).front;
          const near = c.near, far = c.far;
          c.near = c.isOrthographicCamera ? -100 : 1e-5; c.far = 100; c.updateProjectionMatrix();
          const wide = window.__ties.scan(0, true).front;
          c.near = near; c.far = far; c.updateProjectionMatrix();
          return {{near, far, orbit: c.position.distanceTo(p.controls.target), fitted, wide}};
        }})()""")

    def test_nothing_drawn_is_clipped(self) -> None:
        for name, position in self.VIEWS.items():
            for projection in ("perspective", "orthographic"):
                with self.subTest(view=name, projection=projection):
                    view = self.place(position, projection)
                    self.assertGreater(view["wide"], 1000, view)
                    self.assertEqual(view["fitted"], view["wide"], view)
        self.place(self.VIEWS["above"])

    def test_near_sits_at_the_content(self) -> None:
        # From outside the see-through cone, near is most of the way to it; from inside, the
        # cone's own wall is the nearest thing drawn, not the eye.
        outside = self.place([1.6, 1.2, 1.6])
        self.assertGreater(outside["near"] / outside["orbit"], 0.4, outside)
        inside = self.place(self.VIEWS["close"])
        self.assertGreater(inside["near"] / inside["orbit"], 0.05, inside)
        self.place(self.VIEWS["above"])


@requires_chrome
@unittest.skipUnless(os.environ.get("ROBO_RENDER_HANDS_ON_SPECS"), "ROBO_RENDER_HANDS_ON_SPECS names no hands-on specs")
class HandsOnDepthTieTests(unittest.TestCase):
    """Every spec ROBO_RENDER_HANDS_ON_SPECS names (paths joined by os.pathsep) holds to the
    depth-tie lint at its opening view and from above, grazing, below and orthographic."""

    def test_no_surfaces_tie(self) -> None:
        for path in map(Path, os.environ["ROBO_RENDER_HANDS_ON_SPECS"].split(os.pathsep)):
            with self.subTest(spec=path.stem):
                spec = json.loads(path.read_text(encoding="utf-8"))
                for asset in spec.get("assets", []):
                    if "path" in asset:
                        asset["path"] = str((path.parent / asset["path"]).resolve())
                if isinstance(spec.get("measurements"), dict) and "factsheet" in spec["measurements"]:
                    spec["measurements"]["factsheet"] = str((path.parent / spec["measurements"]["factsheet"]).resolve())
                page = viewer(spec, workdir(f"hands-on-{path.stem}"))
                self.assertTrue(page.ready, page.verdict)
                found = [row for row in page.tie_sweep() if row["ties"]]
                self.assertEqual(found, [], f"{path.stem}: surfaces that tie in depth, by view")


# What the page shows for notices: the status chip (pane.create's status) and its level, the
# "Viewer notes" dialog's items, any notice text shown anywhere else, and a fatal alert.
NOTICE_PAGE = """(() => {
  const H = window.__h.H;
  const chip = Object.values(H.statuses)[0] || null;
  const list = document.querySelector('[role=dialog][aria-label="Viewer notes"]');
  const fatal = document.querySelector('[role=alert]');
  const messages = RoboRender.diagnostics().map(item => item.message);
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let floating = 0;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const owner = node.parentElement;
    if (!owner || !owner.checkVisibility()) continue;   // the page's embedded data is not shown
    if ((chip && chip.contains(owner)) || (list && list.contains(owner)) || (fatal && fatal.contains(owner))) continue;
    if (messages.some(message => message && node.textContent.includes(message))) floating += 1;
  }
  const viewport = H.viewer.ui.slots.viewport || document.getElementById('viewport');
  return {
    chip: chip ? chip.textContent : null, level: chip ? chip.dataset.level || null : null, floating,
    list: list ? [...list.querySelectorAll('li')].map(item => [...item.querySelectorAll('p')].map(p => p.textContent)) : null,
    fatal: fatal ? fatal.textContent : null, fatalInViewport: Boolean(fatal && viewport && viewport.contains(fatal)),
  };
})()"""


@requires_chrome
class NoticeTests(unittest.TestCase):
    """No diagnostic floats over the model: warnings and non-fatal errors live behind the pane's
    status chip, whose list opens on a click and closes again; a fatal error takes the viewport
    as a centred message. RoboRender.diagnostics() still lists every one."""

    @classmethod
    def setUpClass(cls) -> None:
        import trimesh
        cls.root = root = workdir("notices")
        # A metal part: conversion zeroes its metalness and says so, a conversion warning.
        part = trimesh.creation.box(extents=[0.1, 0.1, 0.1])
        part.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(
            baseColorFactor=[200, 200, 200, 255], metallicFactor=1.0))
        trimesh.Scene(part).export(root / "part.glb")
        cls.spec = {"schemaVersion": 1, "title": "Notices", "assets": [{"id": "part", "path": str(root / "part.glb")}]}
        # A mod that reports an error it lives with (as a missing label target is), without failing.
        cls.reporting = ("export function register(on) {\n"
                         "  on('scene.ready', async (rr, e, next) => { await next(e); rr.diagnostic('OVERLAY_SKIPPED', 'The overlay found nothing to mark.', 'error'); });\n}\n")

    def chip(self, page: Page) -> None:
        page.js("Object.values(window.__h.H.statuses)[0].click()")

    def levels(self, page: Page, listed: list[list[str]]) -> list[str]:
        level = {item["code"]: item.get("level", "warning") for item in page.diagnostics()}
        return [level[lines[1]] for lines in listed]

    def test_warnings_stay_behind_the_status_chip(self) -> None:
        page = viewer(self.spec, self.root)
        self.assertTrue(page.verdict["ready"], page.verdict)
        self.assertEqual([item["code"] for item in page.verdict["diagnostics"]], ["MATERIAL_METALNESS_ZEROED"])
        shown = page.js(NOTICE_PAGE)
        self.assertEqual((shown["floating"], shown["list"], shown["fatal"]), (0, None, None))
        self.assertEqual((shown["chip"], shown["level"]), ("Ready · 1 conversion warning", "warning"))
        self.chip(page)
        listed = page.js(NOTICE_PAGE)["list"]
        message = page.verdict["diagnostics"][0]["message"]
        self.assertEqual(listed, [[message, "MATERIAL_METALNESS_ZEROED"]])
        self.assertEqual(self.levels(page, listed), ["warning"])
        page.js("document.querySelector('[role=dialog][aria-label=\"Viewer notes\"] [aria-label=Close]').click()")
        self.assertIsNone(page.js(NOTICE_PAGE)["list"])
        # Escape and a click outside close it too.
        self.chip(page)
        page.escape()
        self.assertIsNone(page.js(NOTICE_PAGE)["list"])

    def test_non_fatal_errors_turn_the_chip_red_and_list_first(self) -> None:
        page = viewer(self.spec, self.root, mods={"reporting": self.reporting})
        self.assertTrue(page.verdict["ready"], page.verdict)
        page.js("window.__h.H.viewer.diagnostic('PART_UNAVAILABLE', 'One part could not be shown.', 'error')")
        shown = page.js(NOTICE_PAGE)
        self.assertEqual((shown["floating"], shown["fatal"]), (0, None))
        self.assertEqual((shown["chip"], shown["level"]), ("Ready · 2 errors · 1 warning", "error"))
        self.chip(page)
        listed = page.js(NOTICE_PAGE)["list"]
        self.assertEqual(self.levels(page, listed), ["error", "error", "warning"])
        self.assertEqual({lines[1] for lines in listed[:2]}, {"OVERLAY_SKIPPED", "PART_UNAVAILABLE"})
        self.assertEqual(sorted(item["code"] for item in page.diagnostics()), ["MATERIAL_METALNESS_ZEROED", "OVERLAY_SKIPPED", "PART_UNAVAILABLE"])

    def test_a_fatal_error_takes_the_viewport(self) -> None:
        output = build_scene({**self.spec, "title": "Notices without their models"}, self.root)
        for glb in (output / "assets").glob("*.glb"):
            glb.unlink()
        page = open_page(output)
        self.assertFalse(page.verdict["ready"])
        self.assertEqual(page.verdict["error"], "BROWSER_RESOURCE_BLOCKED")
        shown = page.js(NOTICE_PAGE)
        self.assertEqual(shown["floating"], 0)
        self.assertIn("could not be shown", shown["fatal"])
        self.assertIn("BROWSER_RESOURCE_BLOCKED", shown["fatal"])
        self.assertTrue(shown["fatalInViewport"])


def nested_glb(path: Path) -> Path:
    """rig > frame:1 > (rail, post); rig > carriage:1 > plate; rig > NAUO7 drawing mesh "sensor body"."""
    import numpy as np
    import trimesh
    scene = trimesh.Scene()
    scene.graph.update(frame_to="rig", frame_from=scene.graph.base_frame)
    shift = lambda x, y, z: trimesh.transformations.translation_matrix([x, y, z])  # noqa: E731
    scene.graph.update(frame_to="frame:1", frame_from="rig", matrix=shift(0, 0, 0))
    scene.graph.update(frame_to="carriage:1", frame_from="rig", matrix=shift(0.3, 0, 0))
    parts = (("rail", "frame:1", [0.4, 0.02, 0.02], [0, 0.01, 0]), ("post", "frame:1", [0.02, 0.2, 0.02], [-0.2, 0.1, 0]),
             ("plate", "carriage:1", [0.06, 0.01, 0.06], [0, 0.03, 0]), ("NAUO7", "rig", [0.03, 0.03, 0.03], [-0.1, 0.2, 0.1]))
    for name, parent, extents, at in parts:
        geometry = trimesh.creation.box(extents=extents)
        scene.add_geometry(geometry, node_name=name, geom_name="sensor body" if name == "NAUO7" else name,
                           parent_node_name=parent, transform=shift(*at))
    assert np.isfinite(scene.bounds).all()
    scene.export(path)
    return path


def large_glb(path: Path, assemblies: int = 10, modules: int = 10, parts: int = 20) -> Path:
    """A 2,110-node assembly: assemblies > modules > parts, every part one shared box mesh."""
    import trimesh
    scene = trimesh.Scene()
    cube = trimesh.creation.box(extents=[0.008, 0.008, 0.008])
    scene.add_geometry(cube, node_name="part_0_0_0", geom_name="cube")
    scene.graph.update(frame_to="root", frame_from=scene.graph.base_frame)
    for a in range(assemblies):
        scene.graph.update(frame_to=f"assembly_{a}", frame_from="root")
        for m in range(modules):
            scene.graph.update(frame_to=f"module_{a}_{m}", frame_from=f"assembly_{a}")
            for p in range(parts):
                matrix = trimesh.transformations.translation_matrix([a * 0.2 + p * 0.01, m * 0.02, 0])
                scene.graph.update(frame_to=f"part_{a}_{m}_{p}", frame_from=f"module_{a}_{m}", matrix=matrix, geometry="cube")
    scene.export(path)
    return path


SMALL_URDF = """<?xml version="1.0"?>
<robot name="bench">
  <link name="base"><visual><geometry><box size="0.2 0.2 0.05"/></geometry></visual></link>
  <link name="arm"><visual><origin xyz="0 0 0.1"/><geometry><box size="0.04 0.04 0.2"/></geometry></visual></link>
  <link name="tool"><visual><geometry><sphere radius="0.03"/></geometry></visual></link>
  <link name="slide"><visual><geometry><box size="0.05 0.05 0.05"/></geometry></visual></link>
  <joint name="shoulder" type="revolute"><parent link="base"/><child link="arm"/><origin xyz="0 0 0.05"/>
    <axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>
  <joint name="mount" type="fixed"><parent link="arm"/><child link="tool"/><origin xyz="0 0 0.2"/></joint>
  <joint name="rail" type="prismatic"><parent link="base"/><child link="slide"/><origin xyz="0.15 0 0"/>
    <axis xyz="1 0 0"/><limit lower="0" upper="0.1" effort="1" velocity="1"/></joint>
</robot>
"""

# Whether every object a target resolves to is shown (it and all its parents visible).
SHOWN = "(t => window.__h.rr(0).resolve(t).every(o => window.__h.shown(o)))"


class FrameOverlayFocusTests(unittest.TestCase):
    """A frame's focus keeps the view's direction and stays far enough out to show the whole triad."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def spec(self) -> dict:
        return {"schemaVersion": 1, "title": "Frames", "lens": "scene", "assets": [box("block", 0.2, 0)],
                "frameOverlays": [{"id": "tf", "label": "Tool frames", "authority": {"kind": "declared_graph", "reference": "g"},
                                   "samplingClock": "static", "axisLength": 0.05, "lineWidth": 0.004,
                                   "frames": [{"id": "tool0", "samples": [{"t": 0, "position": [0.3, 0.1, 0], "quaternion": [0, 0, 0, 1]}]}]}]}

    def focus(self, page: Page) -> None:
        page.js("(r => r.actions.focus('tf', 'tool0'))(window.__h.H.ui[0]['panel:frames'])")
        page.settle()

    def test_focus_from_far_keeps_the_distance_and_direction(self) -> None:
        s = viewer(self.spec(), self.root)
        before = s.view()
        far = math.dist(before["position"], before["target"])
        self.focus(s)
        after = s.view()
        self.assertTrue(all(abs(a - b) < 1e-6 for a, b in zip(after["target"], [0.3, 0.1, 0])), after)
        self.assertAlmostEqual(math.dist(after["position"], after["target"]), far, places=5)

    def test_focus_from_close_backs_off_to_four_axis_lengths(self) -> None:
        s = viewer(self.spec(), self.root)
        s.js("(rr => { rr.emit('camera.set', { reason: 'test', camera: { position: [0.3, 0.1, 0.02] }, target: [0.3, 0.1, 0] }); })(window.__h.rr(0))")
        s.settle()
        self.focus(s)
        after = s.view()
        self.assertAlmostEqual(math.dist(after["position"], after["target"]), 0.2, places=5)
        direction = [a - b for a, b in zip(after["position"], after["target"])]
        self.assertAlmostEqual(direction[2] / 0.2, 1.0, places=5, msg="same direction as before")


@requires_chrome
class TreeTests(unittest.TestCase):
    """The tree mod: a component browser per pane with each asset's real hierarchy (glTF nodes,
    URDF links by joint), eye toggles that hide a component and its children for framing and
    picks, selection and hover in step with the 3D view, focus on a double-click, a filter, and
    a panel that stays quick on thousands of nodes."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = root = workdir("tree")
        if not (root / "nested.glb").is_file():
            nested_glb(root / "nested.glb")
        write(root / "bench.urdf", SMALL_URDF)
        cls.nested = {"id": "rig", "path": str(root / "nested.glb"), "units": "m", "upAxis": "Y"}
        cls.tree = {"schemaVersion": 1, "title": "Tree", "assets": [cls.nested], "tree": {"expand": 9},
                    "views": {"fit": {"mode": "outline", "margin": 0.08}, "presets": []}}
        cls.bench = {"schemaVersion": 1, "title": "Bench", "lens": "articulated", "tree": {"expand": 9},
                     "assets": [{"id": "bench", "path": str(root / "bench.urdf"), "units": "m", "upAxis": "Z"}]}

    def open(self, spec: dict | None = None) -> Page:
        return viewer(spec or self.tree, self.root)

    def selected(self, page: Page, pane: int = 0):
        return page.state("selection", "target", pane)

    def test_01_rows_follow_the_glb_hierarchy(self) -> None:
        s = self.open()
        self.assertTrue(s.verdict["ready"], s.verdict)
        self.assertEqual(s.verdict["diagnostics"], [])
        got = [(row["label"], row["detail"], row["level"]) for row in s.tree_rows()]
        # The asset reads as its one root component; carriage:1 merges with its only part; a node
        # named by an occurrence id shows its mesh's name.
        self.assertEqual(got, [("rig", "", 1), ("frame:1", "", 2), ("rail", "", 3), ("post", "", 3),
                               ("carriage:1", "plate", 2), ("sensor body", "NAUO7", 2)])
        self.assertNotIn("parts", s.panels())
        self.assertEqual(s.js("document.querySelector('[data-panel=\"tree\"]').dataset.order"), "10")
        # Every row is a target the viewer resolves.
        for row in s.tree_rows():
            self.assertGreater(s.js(f"window.__h.rr(0).resolve({json.dumps(row['target'])}).length"), 0, row)

    def test_02b_each_eye_keeps_its_own_say(self) -> None:
        # Each target's eye is its own hide reason: opening one never undoes another, a parent's eye
        # opening leaves a child's closed eye closed.
        s = self.open()
        s.set_state("visibility", "rig/rail", False)
        s.set_state("visibility", "rig/frame:1", False)
        s.set_state("visibility", "rig/frame:1", True)
        self.assertFalse(s.js(f"{SHOWN}('rig/rail')"), "the rail's own eye is still closed")
        self.assertTrue(s.js(f"{SHOWN}('rig/post')"))
        s.set_state("visibility", "rig", False)
        s.set_state("visibility", "rig/plate", False)
        s.set_state("visibility", "rig/plate", True)
        self.assertFalse(s.js(f"{SHOWN}('rig/plate')"), "the asset's eye is still closed")
        s.set_state("visibility", "rig", True)
        s.set_state("visibility", "rig/rail", True)
        for part in ("rig/rail", "rig/post", "rig/plate"):
            self.assertTrue(s.js(f"{SHOWN}({part!r})"), part)

    def test_02_eye_hides_the_component_and_its_children_and_framing_ignores_it(self) -> None:
        s = self.open()
        s.fit()
        whole = s.view()
        s.row_action("rig/frame:1", "eye")
        self.assertFalse(s.js(f"{SHOWN}('rig/rail')"))
        self.assertFalse(s.js(f"{SHOWN}('rig/post')"))
        self.assertTrue(s.js(f"{SHOWN}('rig/plate')"))
        self.assertIs(s.state("visibility", "rig/frame:1"), False)
        states = {row["label"]: (row["eye"], row["state"]) for row in s.tree_rows()}
        self.assertEqual(states["frame:1"], ("false", "hidden"))
        self.assertEqual(states["rail"], ("true", "hidden"))  # hidden by its parent, its own eye still open
        s.fit()
        self.assertAlmostEqual(framed_share(s.outline(shown=True)), 0.84, delta=0.004)
        after = s.view()
        moved = max(abs(a - b) for a, b in zip(after["position"] + after["target"], whole["position"] + whole["target"]))
        self.assertGreater(moved, 1e-3, "the fit without the frame frames less")
        # A pick where the hidden rail lies passes through it.
        s.click_world([0, 0.01, 0])
        self.assertNotIn(self.selected(s), ("rig/rail", "rig/frame:1"))
        s.row_action("rig/frame:1", "eye")
        self.assertTrue(s.js(f"{SHOWN}('rig/rail')"))

    def test_03_row_click_selects_and_3d_click_selects_the_row(self) -> None:
        s = self.open()
        s.row_action("rig/post")
        self.assertEqual(self.selected(s), "rig/post")
        self.assertTrue(s.js("Boolean(window.__h.accent(window.__h.rr(0).resolve('rig/post')[0]).selected)"))
        self.assertEqual([row["label"] for row in s.tree_rows() if row["active"]], ["post"])
        # A click on the plate in 3D selects its row (the carriage it merged into).
        s.click_world(s.centre("rig/plate")["centre"])
        self.assertEqual(self.selected(s), "rig/carriage:1")
        self.assertEqual([row["label"] for row in s.tree_rows() if row["active"]], ["carriage:1"])
        # Hover both ways: a 3D hover lights the row, a row hover lights the part.
        self.assertEqual([row["label"] for row in s.tree_rows() if row["hover"]], ["carriage:1"])
        s.hover(*s.row_centre("rig/rail"))
        self.assertEqual(s.state("hover", "target"), "rig/rail")
        self.assertTrue(s.js("Boolean(window.__h.accent(window.__h.rr(0).resolve('rig/rail')[0]).hover)"))
        s.hover(2, 2)
        self.assertIsNone(s.state("hover", "target"))

    def test_04_double_click_focuses(self) -> None:
        s = self.open()
        s.fit()
        s.row_action("rig/post", event="dblclick")
        focused = s.view()
        s.fit()
        s.js("window.__h.rr(0).emit('camera.set', {camera: null, target: null, reason: 'focus', sourcePaneId: 'main', subject: 'rig/post'})")
        want = s.view()
        for key in ("position", "target"):
            for a, b in zip(focused[key], want[key]):
                self.assertAlmostEqual(a, b, places=9, msg=key)

    def test_05_urdf_rows_are_links_by_joint(self) -> None:
        page = self.open(self.bench)
        self.assertTrue(page.verdict["ready"], page.verdict)
        got = [(row["label"], row["detail"], row["level"], row["target"]) for row in page.tree_rows()]
        self.assertEqual(got, [("bench", "", 1, "bench"), ("base", "", 2, "bench/base"), ("arm", "revolute", 3, "bench/arm"),
                               ("tool", "fixed", 4, "bench/tool"), ("slide", "prismatic", 3, "bench/slide")])
        # Hiding a link hides the links below it; a 3D click on the tool selects its link.
        page.row_action("bench/arm", "eye")
        self.assertEqual([row["label"] for row in page.tree_rows() if row["state"] == "hidden"], ["arm", "tool"])
        page.row_action("bench/arm", "eye")
        page.click_world(page.centre("bench/tool")["centre"])
        self.assertEqual(self.selected(page), "bench/tool")

    def test_06_see_through_and_cut_away_rows_are_dimmed(self) -> None:
        page = self.open({"schemaVersion": 1, "title": "Dim", "assets": [self.nested], "tree": {"expand": 9}, "mods": ["section"],
                          "appearance": [{"target": "rig/rail", "opacity": 0.2}],
                          "section": {"normal": [1, 0, 0], "offset": 0.2, "handle": False}})
        states = {row["label"]: row["state"] for row in page.tree_rows()}
        self.assertEqual(states["rail"], "see-through")
        self.assertEqual(states["carriage:1"], "cut")
        self.assertEqual(states["post"], "")
        page.set_state("section", "enabled", False)
        page.settle()
        self.assertEqual({row["label"]: row["state"] for row in page.tree_rows()}["carriage:1"], "")

    def test_07_filter_and_a_large_assembly_within_budget(self) -> None:
        if not (self.root / "large.glb").is_file():
            large_glb(self.root / "large.glb")
        page = self.open({"schemaVersion": 1, "title": "Large", "tree": {"expand": 9}, "mods": ["-edge-lines", "-ambient-occlusion"],
                          "assets": [{"id": "big", "path": str(self.root / "large.glb"), "units": "m", "upAxis": "Y"}]})
        self.assertTrue(page.verdict["ready"], page.verdict)
        build_ms = float(page.js("document.querySelector('[data-panel=\"tree\"]').dataset.buildMs"))
        self.assertLess(build_ms, 300, f"{build_ms:.1f} ms to build and draw the tree")
        # Every one of the 2,111 rows is open, yet only those in view are in the page.
        opened = page.js("""(() => { let n = 0; const walk = (rows, open) => rows.forEach(row => { if (open) n += 1; walk(row.children, open && row.expanded); });
          walk(window.__h.H.ui[0]['panel:tree'].model.roots, true); return n; })()""")
        self.assertEqual(opened, 2111)
        self.assertLess(len(page.tree_rows()), 80)
        search = "(v => { const f = window.__h.panel('tree', 0).querySelector('input[type=search]'); f.value = v; f.dispatchEvent(new Event('input')); })"
        page.js(f"{search}('part_3_4_1')")
        got = [row["label"] for row in page.tree_rows()]
        self.assertEqual(got, ["big", "assembly_3", "module_3_4", "part_3_4_1", "part_3_4_10", "part_3_4_11", "part_3_4_12",
                               "part_3_4_13", "part_3_4_14", "part_3_4_15", "part_3_4_16", "part_3_4_17", "part_3_4_18", "part_3_4_19"])
        # Selecting a part deep in a closed branch opens it and scrolls the list to it.
        page.js(f"{search}('')")
        page.set_state("selection", "target", "big/part_9_9_19")
        page.settle()
        self.assertEqual([row["label"] for row in page.tree_rows() if row["active"]], ["part_9_9_19"])

    def test_07b_deep_long_rows_keep_their_text_and_the_list_scrolls_sideways(self) -> None:
        # A 14-link serial chain whose last link has a long name: every row keeps its whole name,
        # the list scrolls sideways, and each row's eye stays on the list's visible right edge.
        depth = 14
        long_name = "gripper_left_moment_arm_link_with_a_long_descriptive_name"
        names = [f"link_{i}" for i in range(depth - 1)] + [long_name]
        links = "".join(f'<link name="{name}"><visual><geometry><box size="0.02 0.02 0.02"/></geometry></visual></link>' for name in names)
        joints = "".join(f'<joint name="j{i}" type="revolute"><parent link="{names[i]}"/><child link="{names[i + 1]}"/>'
                         f'<origin xyz="0 0 0.03"/><axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>'
                         for i in range(depth - 1))
        write(self.root / "chain.urdf", f'<?xml version="1.0"?><robot name="chain">{links}{joints}</robot>')
        page = self.open({"schemaVersion": 1, "title": "Chain", "lens": "articulated",
                          "assets": [{"id": "chain", "path": str(self.root / "chain.urdf"), "units": "m", "upAxis": "Z"}]})
        self.assertTrue(page.verdict["ready"], page.verdict)
        target = f"chain/{long_name}"
        rows = page.tree_rows()
        self.assertEqual(rows[-1]["target"], target)
        self.assertEqual(rows[-1]["level"], depth + 1)
        # Every level steps in the same, however deep.
        starts = [page.js(f"parseFloat(getComputedStyle(window.__h.treeRow({json.dumps(row['target'])}, 0)).paddingLeft)") for row in rows]
        self.assertEqual(len({round(b - a, 3) for a, b in zip(starts, starts[1:])}), 1, starts)
        self.assertGreaterEqual(starts[1] - starts[0], 10, "a step a reader sees")
        layout = page.tree_layout(target)
        self.assertGreater(layout["list"]["scrollWidth"], layout["list"]["clientWidth"], layout)
        self.assertEqual(layout["label"]["text"], long_name)
        self.assertFalse(layout["clipped"], layout)
        widest = layout["list"]["scrollWidth"] - layout["list"]["clientWidth"]
        for left in (0, widest / 2, widest):
            with self.subTest(scroll=left):
                page.tree_scroll(target, left)
                layout = page.tree_layout(target)
                self.assertAlmostEqual(layout["list"]["scrollLeft"], left, delta=1)
                eye, edge = layout["eye"], layout["list"]
                self.assertLessEqual(eye[2], edge["right"] + 0.5, layout)
                self.assertGreaterEqual(eye[2], edge["right"] - 1, "the eye sits on the visible right edge")
                self.assertGreaterEqual(eye[0], edge["left"], layout)
        # Scrolled to the end, the name's end shows left of the eye, not under it.
        self.assertLessEqual(layout["label"]["right"], layout["eye"][0] + 0.5, layout)
        self.assertGreater(layout["label"]["right"], layout["list"]["left"], layout)
        # A click on the eye still hides the link.
        page.row_action(target, "eye")
        self.assertIs(page.state("visibility", target), False)

    def test_07c_no_row_text_runs_past_its_eye_whatever_the_text_styling(self) -> None:
        # Row widths come from the page's own layout, so text styled in ways a 2D canvas does not
        # measure (letter spacing here; a CSS font list the canvas resolves to another face in Safari)
        # still fits: every row holds its whole text and its eye.
        names = [f"link_{i}" + "_long" * i for i in range(10)]   # names of growing length
        links = "".join(f'<link name="{name}"><visual><geometry><box size="0.02 0.02 0.02"/></geometry></visual></link>' for name in names)
        joints = "".join(f'<joint name="j{i}" type="revolute"><parent link="{names[i]}"/><child link="{names[i + 1]}"/>'
                         f'<origin xyz="0 0 0.03"/><axis xyz="0 0 1"/><limit lower="-1" upper="1" effort="1" velocity="1"/></joint>'
                         for i in range(len(names) - 1))
        write(self.root / "spaced.urdf", f'<?xml version="1.0"?><robot name="spaced">{links}{joints}</robot>')
        spaced = "export function register(on, rr) { rr.ui.css('spaced-tree', '.rr-tree-label { letter-spacing: 1.5px; }'); }"
        page = viewer({"schemaVersion": 1, "title": "Spaced", "lens": "articulated",
                       "assets": [{"id": "spaced", "path": str(self.root / "spaced.urdf"), "units": "m", "upAxis": "Z"}]},
                      self.root, mods={"spaced": spaced})
        self.assertTrue(page.verdict["ready"], page.verdict)
        overruns = page.js("""(() => {
          const list = document.querySelector('.rr-tree-scroll');
          list.scrollLeft = list.scrollWidth;
          return [...list.querySelectorAll('.rr-tree-row')].map(row => [row.dataset.target, row.scrollWidth - row.clientWidth])
            .filter(([, over]) => over > 0);
        })()""")
        # A row whose text and eye overflow its own box lets the pinned eye ride over text that
        # runs on past it: every row holds its whole content.
        self.assertEqual(overruns, [], "rows whose content overflows them")

    def test_08_compare_has_one_tree_per_pane_and_the_tree_can_be_left_out(self) -> None:
        write(self.root / "left.json", {"schemaVersion": 1, "title": "Left", "assets": [self.nested]})
        write(self.root / "right.json", {"schemaVersion": 1, "title": "Right", "assets": [box("cube", 0.1, 0)]})
        page = self.open({"schemaVersion": 1, "title": "Two", "lens": "compare",
                          "compare": [{"id": "left", "spec": "left.json"}, {"id": "right", "spec": "right.json"}]})
        self.assertEqual(page.tree_count(), 2)
        self.assertEqual(page.js("[...document.querySelectorAll('[role=tree]')].map(t => t.closest('[data-panel^=\"pane-\"]').dataset.panel)"),
                         ["pane-left", "pane-right"])
        self.assertEqual([row["label"] for row in page.tree_rows(1)], ["cube"])
        page.row_action("cube", pane=1)
        self.assertEqual(self.selected(page, 1), "cube")
        self.assertIsNone(self.selected(page, 0))
        plain = self.open({"schemaVersion": 1, "title": "Off", "mods": ["-tree"], "assets": [self.nested]})
        self.assertTrue(plain.verdict["ready"], plain.verdict)
        self.assertEqual(plain.tree_count(), 0)


@requires_chrome
class SelectionTests(unittest.TestCase):
    """Selection behaves as in a CAD application, in the faces lens (a B-rep face) and the scene
    and articulated lenses (a component, with its tree row): a click selects, a click on the
    selection again clears it, a click on empty space clears it, Escape clears it (not while typing),
    and state.set('selection', 'target', null) clears everything, so a filter or toolbar can.
    In the faces lens the face under the pointer gets a faint wash and no part tint, and the
    selected face a strong wash with a border, so hover never reads as the selection."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = root = workdir("selection")
        brep_box_glb(root / "part.glb")
        write(root / "bench.urdf", SMALL_URDF)
        cls.faces_spec = {"schemaVersion": 1, "title": "Faces", "lens": "faces",
                          "views": [{"id": "view", "position": [0.22, 0.17, 0.26], "target": [0, 0, 0], "fov": 40}],
                          "assets": [{"id": "part", "path": str(root / "part.glb"), "units": "m", "upAxis": "Y"}]}
        cls.scene_spec = {"schemaVersion": 1, "title": "Parts", "assets": [box("a", 0.1, -0.1), box("b", 0.1, 0.1)],
                          "views": [{"id": "view", "position": [0, 0.3, 0.5], "target": [0, 0.05, 0], "fov": 40}]}

    def state(self, page: Page, key: str):
        return page.state("selection", key)

    def empty(self, page: Page) -> None:
        left, top, width, height = page.canvas_rect()
        page.click(left + 12, top + height - 12)

    def active_rows(self, page: Page) -> list[str]:
        return [row["target"] for row in page.tree_rows() if row["active"]]

    # ------------------------------------------------ faces lens

    TOP, FRONT = [0.01, 0.05, 0.01], [0.01, 0.01, 0.05]

    def faces(self) -> Page:
        return viewer(self.faces_spec, self.root)

    def select_top(self, page: Page) -> dict:
        page.set_state("selection", "target", None)
        page.click_world(self.TOP)
        face = self.state(page, "face")
        self.assertIsNotNone(face, "a click on a face selects it")
        return face

    def assert_no_face(self, page: Page) -> None:
        self.assertIsNone(self.state(page, "face"))
        self.assertEqual(face_overlays(page, "face-selection"), [])
        self.assertIsNone(page.panel_model("inspect")["kind"], "the Inspect panel still shows a face")

    def test_01_faces_click_selects_and_a_second_click_on_it_clears(self) -> None:
        page = self.faces()
        self.assertTrue(page.verdict["ready"], page.verdict)
        face = self.select_top(page)
        shown = page.panel_model("inspect")
        self.assertEqual(shown["kind"], "face", "the Inspect panel shows the face")
        self.assertEqual((face["mesh"], face["index"]), (shown["mesh"], shown["faceIndex"]))
        selected = face_overlays(page, "face-selection")
        self.assertEqual(len(selected), 1)
        self.assertTrue(selected[0]["border"] and selected[0]["depthTest"], selected)
        page.click_world(self.TOP)
        self.assert_no_face(page)

    def test_02_faces_click_on_empty_space_clears(self) -> None:
        page = self.faces()
        self.select_top(page)
        self.empty(page)
        self.assert_no_face(page)

    def test_03_faces_escape_clears_but_not_while_typing(self) -> None:
        page = self.faces()
        self.select_top(page)
        page.js("(() => { const i = document.createElement('input'); i.id = 'typing'; document.body.append(i); i.focus(); })()")
        page.escape()
        self.assertIsNotNone(self.state(page, "face"), "Escape in a text field belongs to the field")
        page.js("document.getElementById('typing').remove()")
        page.escape()
        self.assert_no_face(page)

    def test_04_faces_another_face_replaces_and_clear_from_state(self) -> None:
        page = self.faces()
        top = self.select_top(page)
        page.click_world(self.FRONT)
        front = self.state(page, "face")
        self.assertNotEqual(front["index"], top["index"])
        self.assertEqual(len(face_overlays(page, "face-selection")), 1)
        page.set_state("selection", "target", None)
        self.assert_no_face(page)
        page.set_state("selection", "face", top)
        self.assertEqual(page.panel_model("inspect")["kind"], "face", "a face set through state shows")
        page.set_state("selection", "face", None)
        self.assert_no_face(page)

    def test_05_faces_hover_is_not_the_selection(self) -> None:
        page = self.faces()
        self.select_top(page)
        page.hover_world(self.FRONT)
        overlays = {o["kind"]: o for o in face_overlays(page)}
        self.assertEqual(set(overlays), {"face-selection", "face-hover"})
        self.assertFalse(overlays["face-hover"]["border"])
        self.assertLess(overlays["face-hover"]["opacity"], overlays["face-selection"]["opacity"] / 2)
        self.assertIsNone(page.state("hover", "target"), "a hover in the faces lens tints no part")
        # Hovering the selected face adds no second wash; leaving the part removes the hover wash.
        x, y = page.client(self.TOP)
        page.hover(x, y)
        self.assertEqual([o["kind"] for o in face_overlays(page)], ["face-selection"])
        page.hover(x, y + 1000)
        self.assertEqual([o["kind"] for o in face_overlays(page)], ["face-selection"])
        self.assertEqual(page.diagnostics(), [])

    # ------------------------------------------------ scene and articulated lenses

    A, B = [-0.1, 0.1, 0.0], [0.1, 0.1, 0.0]

    def assert_component(self, page: Page, target: str | None, row: str | None = None) -> None:
        self.assertEqual(self.state(page, "target"), target)
        self.assertEqual(self.active_rows(page), [row or target] if target else [])
        accented = page.js("window.__h.meshes(0).filter(m => window.__h.accent(m).selected).map(m => window.__h.assetOf(m, 0))")
        self.assertEqual(sorted(set(accented)), [target.split("/")[0]] if target else [])

    def test_06_component_click_toggles_and_another_replaces(self) -> None:
        s = viewer(self.scene_spec, self.root)
        s.click_world(self.A)
        self.assert_component(s, "a")
        s.click_world(self.B)
        self.assert_component(s, "b")
        s.click_world(self.B)
        self.assert_component(s, None)

    def test_07_component_empty_click_and_escape_clear_tree_and_view(self) -> None:
        s = viewer(self.scene_spec, self.root)
        s.click_world(self.A)
        self.assert_component(s, "a")
        self.empty(s)
        self.assert_component(s, None)
        s.row_action("b")
        self.assert_component(s, "b")
        s.escape()
        self.assert_component(s, None)
        s.escape()   # nothing selected: still nothing, no error
        self.assert_component(s, None)
        self.assertFalse(s.errors, s.errors)

    def test_08_articulated_link_click_toggles_and_escape_clears(self) -> None:
        page = viewer({"schemaVersion": 1, "title": "Bench", "lens": "articulated", "tree": {"expand": 9},
                       "assets": [{"id": "bench", "path": str(self.root / "bench.urdf"), "units": "m", "upAxis": "Z"}]}, self.root)
        tool = page.centre("bench/tool")["centre"]
        page.click_world(tool)
        self.assertEqual(self.state(page, "target"), "bench/tool")
        self.assertEqual(self.active_rows(page), ["bench/tool"])
        page.click_world(tool)
        self.assertIsNone(self.state(page, "target"))
        self.assertEqual(self.active_rows(page), [])
        page.click_world(tool)
        page.escape()
        self.assertIsNone(self.state(page, "target"))
        self.assertEqual(self.active_rows(page), [])


CHANGE_LOG = """export function register(on) {
  on('parts.change', (rr, e, next) => {
    (window.__changes = window.__changes || []).push({ reason: e.reason, objects: (e.objects || []).length });
    return next(e);
  });
}
"""


def instanced_glb(path: Path, kinds: int, copies: int) -> Path:
    """A GLB of `kinds` part geometries, each drawn by `copies` nodes in a grid: one glTF mesh per kind."""
    import numpy as np
    import trimesh

    scene = trimesh.Scene()
    for kind in range(kinds):
        mesh = trimesh.creation.cylinder(radius=0.004 + 0.001 * kind, height=0.01, sections=12 + 4 * kind)
        for copy in range(copies):
            n = kind * copies + copy
            transform = np.eye(4)
            transform[:3, 3] = [0.02 * (n % 10), 0.005, 0.02 * (n // 10)]
            scene.add_geometry(mesh, geom_name=f"kind{kind}", node_name=f"part{n}", transform=transform)
    path.write_bytes(scene.export(file_type="glb"))
    return path


@requires_chrome
class ManyPartsTests(unittest.TestCase):
    """What a pane does per change, per pointer move and per tick does not grow with how often it
    is asked: a fade across many mesh slots is one parts.change, a hover picks at most once per
    animation frame and never during a drag, the clip planes are fitted only when the view or what
    is drawn changes, and copies of one part share one feature-edge geometry."""

    KINDS, COPIES = 4, 20

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = workdir("many-parts")
        instanced_glb(cls.root / "parts.glb", cls.KINDS, cls.COPIES)
        cls.spec = {"schemaVersion": 1, "title": "Many parts", "assets": [{"id": "rig", "path": "parts.glb", "units": "m", "upAxis": "Y"}],
                    "views": [{"id": "view", "position": [0.09, 0.25, 0.3], "target": [0.09, 0, 0.07], "fov": 40}]}

    def page(self) -> Page:
        page = viewer(self.spec, self.root, mods={"change-log": CHANGE_LOG})
        self.assertTrue(page.ready, page.verdict)
        return page

    def test_a_fade_across_many_mesh_slots_is_one_parts_change(self) -> None:
        page = self.page()
        changes = page.js("""(async rr => {
          window.__changes = [];
          rr.assets.rig.meshes.forEach(mesh => rr.emit('material.apply',
            { mesh, slot: 0, material: mesh.material, reason: 'opacity', state: { opacity: 0.5 } }));
          const sync = window.__changes.length;
          await Promise.resolve();
          const after = window.__changes.slice();
          rr.assets.rig.meshes.forEach(mesh => rr.emit('material.apply',
            { mesh, slot: 0, material: mesh.material, reason: 'opacity', state: { opacity: 1 } }));
          rr.renderNow();   // a draw that comes first announces the change before it draws
          return { sync, after, drawn: window.__changes.slice(after.length) };
        })(window.__h.rr(0))""")
        parts = self.KINDS * self.COPIES
        self.assertEqual(changes["sync"], 0, "the change is announced once the task's synchronous work is done")
        self.assertEqual(changes["after"], [{"reason": "appearance", "objects": parts}])
        self.assertEqual(changes["drawn"], [{"reason": "appearance", "objects": parts}])

    def test_a_hover_picks_once_per_frame_at_the_latest_pointer_and_never_while_dragging(self) -> None:
        page = self.page()
        hovers = lambda: [pick for pick in page.picks() if pick["intent"] == "hover"]  # noqa: E731
        before = len(hovers())
        # Ten moves in one task, ending over part 0: one pick, at the last position.
        x, y = page.client([0.0, 0.005, 0.005])
        page.js(f"""(() => {{ const c = window.__h.rr(0).canvas;
          for (let k = 9; k >= 0; k -= 1) c.dispatchEvent(new PointerEvent('pointermove',
            {{ clientX: {x} + 40 * k, clientY: {y} + 300, bubbles: true }}));
          c.dispatchEvent(new PointerEvent('pointermove', {{ clientX: {x}, clientY: {y}, bubbles: true }})); }})()""")
        page.frame()
        self.assertEqual(len(hovers()) - before, 1)
        self.assertEqual(hovers()[-1]["hit"], "part0", "the pick is at the latest pointer position")
        # An orbit drag (a button held) picks nothing.
        before = len(hovers())
        left, top, width, height = page.canvas_rect()
        page.drag_from(left + width / 2, top + height / 2, 120, 30, steps=8)
        self.assertEqual(len(hovers()), before, "no hover pick while a button is held")

    def test_the_clip_planes_are_fitted_only_when_the_view_or_what_is_drawn_changes(self) -> None:
        page = self.page()
        fits = page.js("""(rr => {
          const T = rr.THREE; const measure = T.Box3.prototype.getBoundingSphere; let count = 0;
          T.Box3.prototype.getBoundingSphere = function (...args) { count += 1; return measure.apply(this, args); };
          const ticks = () => { count = 0; window.__h.tick(3); return count; };
          try {
            const idle = ticks();
            rr.camera.position.multiplyScalar(1.01);
            const orbit = ticks();
            const idleAgain = ticks();
            const part = rr.resolve('rig/part0')[0];
            part.position.y += 0.002;
            const moved = ticks();
            const nearBefore = rr.camera.near;
            // Halfway to the eye along the view: the near plane must follow it.
            const home = part.position.clone();
            part.position.copy(part.parent.worldToLocal(rr.controls.target.clone().lerp(rr.camera.position, 0.5)));
            ticks();
            const nearAfter = rr.camera.near;
            part.position.copy(home).y -= 0.002;
            ticks();
            return { idle, orbit, idleAgain, moved, nearBefore, nearAfter };
          } finally { T.Box3.prototype.getBoundingSphere = measure; }
        })(window.__h.rr(0))""")
        self.assertEqual(fits["idle"], 0, fits)
        self.assertGreater(fits["orbit"], 0, fits)
        self.assertEqual(fits["idleAgain"], 0, fits)
        self.assertGreater(fits["moved"], 0, fits)
        self.assertLess(fits["nearAfter"], fits["nearBefore"], fits)

    def test_copies_of_a_part_share_one_feature_edge_geometry(self) -> None:
        page = self.page()
        shared = page.js("""(rr => {
          const lines = []; rr.scene.traverse(o => { if (o.isLineSegments && o.parent && o.parent.isMesh && o.name.endsWith(':edges')) lines.push(o); });
          return { lines: lines.length, geometries: new Set(lines.map(o => o.geometry)).size,
                   sources: new Set(lines.map(o => o.parent.geometry)).size };
        })(window.__h.rr(0))""")
        self.assertEqual(shared["lines"], self.KINDS * self.COPIES)
        self.assertEqual(shared["geometries"], shared["sources"])
        self.assertEqual(shared["sources"], self.KINDS)


CALLBACKS = """export function register(on) {
  // Failures of this mod's own code outside any hook, set off from the page.
  window.__inFrame = () => requestAnimationFrame(() => { throw new Error('boom in a frame'); });
  window.__inPromise = () => { Promise.reject(new Error('a promise nobody awaited')); };
  on('dispose', (rr, e, next) => {
    (window.__disposed = window.__disposed || []).push(`${e.scope}:${e.reason}`);
    return next(e);
  });
}
"""


@requires_chrome
class FailSilentTests(unittest.TestCase):
    """Nothing fails silently: a mod's own callback or promise that fails outside any hook stops
    the viewer naming the mod (another page script's error does not), a lost WebGL context stops it
    naming what drew there, and a page kept in the back/forward cache is not disposed."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.root = workdir("fail-silent")
        cls.spec = {"schemaVersion": 1, "title": "Fail silent", "assets": [box("a", 0.1, 0)]}

    def page(self) -> Page:
        page = viewer(self.spec, self.root, mods={"callbacks": CALLBACKS})
        self.assertTrue(page.ready, page.verdict)
        return page

    def stopped(self, page: Page) -> dict:
        page.until("document.documentElement.dataset.roboRenderError")
        verdict = page.js("RoboRender.verdict()")
        self.assertFalse(verdict["ready"])
        return verdict

    def test_a_mods_frame_callback_that_throws_stops_the_viewer(self) -> None:
        page = self.page()
        page.js("window.__inFrame()")
        verdict = self.stopped(page)
        self.assertEqual(verdict["error"], "MOD_HOOK_FAILED")
        failure = verdict["diagnostics"][-1]
        self.assertEqual((failure["mod"], failure["event"], failure["script"]), ("callbacks", "callback", "assets/mods/callbacks/mod.js"))
        self.assertIn("boom in a frame", failure["message"])
        self.assertEqual(failure["line"], 3)

    def test_a_mods_promise_that_rejects_unhandled_stops_the_viewer(self) -> None:
        page = self.page()
        page.js("window.__inPromise()")
        verdict = self.stopped(page)
        failure = verdict["diagnostics"][-1]
        self.assertEqual((verdict["error"], failure["mod"], failure["event"]), ("MOD_HOOK_FAILED", "callbacks", "promise"))
        self.assertIn("a promise nobody awaited", failure["message"])

    def test_another_scripts_error_is_left_alone(self) -> None:
        page = self.page()
        page.js("""(() => { window.addEventListener('error', () => { document.body.dataset.foreign = 'seen'; });
          const script = document.createElement('script');
          script.textContent = "requestAnimationFrame(() => { throw new Error('not robo-render'); });";
          document.body.append(script); })()""")
        page.until("document.body.dataset.foreign === 'seen'")
        page.tick()
        self.assertTrue(page.js("RoboRender.verdict()")["ready"])

    def test_a_lost_webgl_context_stops_the_viewer_naming_what_drew_there(self) -> None:
        for what, canvas, named in (("pane", "window.__h.rr(0).renderer.domElement", "pane main"),
                                    ("view cube", "document.querySelector('canvas[data-robo-render-viewcube]')", "view cube")):
            with self.subTest(canvas=what):
                page = self.page()
                page.js(f"(c => (c.getContext('webgl2') || c.getContext('webgl')).getExtension('WEBGL_lose_context').loseContext())({canvas})")
                verdict = self.stopped(page)
                self.assertEqual(verdict["error"], "WEBGL_CONTEXT_LOST")
                self.assertIn(named, verdict["diagnostics"][-1]["message"])

    def test_a_page_kept_for_back_and_forward_is_not_disposed(self) -> None:
        page = self.page()
        page.js("window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true }))")
        self.assertIsNone(page.js("window.__disposed || null"))
        page.tick()
        self.assertTrue(page.js("RoboRender.verdict()")["ready"])
        page.js("window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: false }))")
        page.js("window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: false }))")
        self.assertEqual(page.js("window.__disposed"), ["pane:pagehide", "viewer:pagehide"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
