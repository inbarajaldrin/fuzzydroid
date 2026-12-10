#!/usr/bin/env python3
"""Guards for the measured-explainer bundle.

The first two groups cover the places the method can silently produce a WRONG NUMBER, which is
its only serious failure mode: a fact that lost its provenance or drifted from its inputs, and a
free-play probe whose monotonicity assumption quietly failed. The rest cover the figures, clips,
page variants and viewer shots a page is built from.

    uv run --python 3.12 --with numpy --with matplotlib --with trimesh python tests/test_measured_explainer.py
    python -m unittest tests.test_measured_explainer       (from the skill folder)

Clip cases need ffmpeg; viewer cases also need Chrome. Each skips without them.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import numpy as np  # noqa: E402

from errors import RenderRefusal  # noqa: E402
from measured_explainer.factsheet import Fact, FactSheet  # noqa: E402
from measured_explainer.geometry import free_play, free_play_sweep  # noqa: E402

HAVE_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def chrome_available() -> bool:
    from headless import find_chrome
    return bool(find_chrome())


class Refusals:
    def refused(self, code: str, fn, *args, **kwargs) -> RenderRefusal:
        with self.assertRaises(RenderRefusal) as caught:
            fn(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, caught.exception.reason)
        return caught.exception


def png_size(path: Path) -> tuple[int, int]:
    data = Path(path).read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n", path
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


# --------------------------------------------------------------------------- fact sheet
class FactSheetTests(Refusals, unittest.TestCase):
    def test_fact_needs_a_source(self) -> None:
        self.refused("MEASUREMENTS_INVALID", Fact, key="x", label="x", value=1.0, units="mm", origin="measured", source="   ")

    def test_origin_must_be_known(self) -> None:
        self.refused("MEASUREMENTS_INVALID", Fact, key="x", label="x", value=1.0, units="mm", origin="vibes", source="somewhere")

    def test_derived_fact_drift_is_caught(self) -> None:
        fs = FactSheet("t").add(
            Fact(key="a", label="a", value=8.435, units="mm", origin="record", source="r"),
            Fact(key="b", label="b", value=7.199, units="mm", origin="record", source="r"))
        fs.derive("d", "difference", 1.236, "mm", "a - b")
        fs.check_derived("d", 8.435 - 7.199, 1e-9)          # consistent: passes
        self.refused("MEASUREMENTS_INVALID", fs.check_derived, "d", 1.5, 1e-9)

    def test_duplicate_keys_refused(self) -> None:
        fs = FactSheet("t").add(Fact(key="a", label="a", value=1, units="mm", origin="record", source="r"))
        self.refused("MEASUREMENTS_INVALID", fs.add, Fact(key="a", label="dup", value=2, units="mm", origin="record", source="r"))

    def test_table_omits_an_empty_exact_column(self) -> None:
        fs = FactSheet("t").add(Fact(key="a", label="a", value=1, units="mm", origin="record", source="r"))
        self.assertNotIn("Exact record", fs.table(["a"])["head"])
        fs.add(Fact(key="b", label="b", value=2, units="mm", origin="measured", source="probe", exact="2.0000001e-3 m"))
        self.assertIn("Exact record", fs.table(["a", "b"])["head"])


# --------------------------------------------------------------------------- free play
class _Band:
    """Collides only inside [lo, hi] and clears again beyond -- a non-monotonic ray."""

    def __init__(self, lo: float, hi: float) -> None:
        self.lo, self.hi = lo, hi

    def translated(self, shape, delta):
        return float(np.linalg.norm(delta))

    def min_distance(self, a, t):
        return (0.0 if self.lo <= t <= self.hi else 1.0, (), ())


class _Wall:
    """Collides for every t >= at. Well behaved."""

    def __init__(self, at: float) -> None:
        self.at = at

    def translated(self, shape, delta):
        return float(np.linalg.norm(delta))

    def min_distance(self, a, t):
        return (0.0 if t >= self.at else 1.0, (), ())


class _Bore:
    """A pin in a bore that is wider along x than along z: contact at `rx` along x, `rz` along z."""

    def __init__(self, rx: float, rz: float) -> None:
        self.rx, self.rz = rx, rz

    def translated(self, shape, delta):
        return np.asarray(delta, float)

    def min_distance(self, a, delta):
        x, _, z = delta
        return (0.0 if (x / self.rx) ** 2 + (z / self.rz) ** 2 >= 1 else 1.0, (), ())


class FreePlayTests(Refusals, unittest.TestCase):
    def test_wall_is_measured_and_trusted(self) -> None:
        fp = free_play(_Wall(1.5), None, None, (1, 0, 0), limit=3.0, tolerance=1e-6)
        self.assertTrue(fp.monotonic and fp.trustworthy())
        self.assertLess(abs(fp.distance - 1.5), 1e-5)

    def test_non_monotonic_ray_is_flagged_not_quoted(self) -> None:
        """A mid-travel contact band is flagged non-monotonic, not quoted as a clean distance.

        A far-end-only check would call this "no contact" and a plain bisection would quote a
        distance with no caveat. Both are wrong in the direction that misleads a reader.
        """
        fp = free_play(_Band(1.0, 2.0), None, None, (1, 0, 0), limit=3.0, tolerance=1e-6)
        self.assertTrue(fp.distance is not None and abs(fp.distance - 1.0) < 1e-3)
        self.assertIs(fp.monotonic, False)
        self.assertFalse(fp.trustworthy())

    def test_no_contact_within_limit(self) -> None:
        fp = free_play(_Wall(99.0), None, None, (1, 0, 0), limit=3.0, tolerance=1e-6)
        self.assertTrue(fp.distance is None and not fp.trustworthy())

    def test_already_touching_at_rest(self) -> None:
        class Touching(_Wall):
            def min_distance(self, a, t):
                return (0.0, (), ())
        self.assertEqual(free_play(Touching(0.0), None, None, (1, 0, 0), limit=3.0, tolerance=1e-6).distance, 0.0)

    def test_zero_direction_refused(self) -> None:
        self.refused("GEOMETRY_REFUSED", free_play, _Wall(1.0), None, None, (0, 0, 0), limit=1.0)

    def test_sweep_walks_the_plane_and_finds_each_direction_s_contact(self) -> None:
        sweep = free_play_sweep(_Bore(2.0, 1.0), None, None, plane="xz", step_deg=90, limit=3.0, tolerance=1e-7)
        self.assertEqual(len(sweep), 4)
        for fp, (direction, distance) in zip(sweep, [((1, 0, 0), 2.0), ((0, 0, 1), 1.0), ((-1, 0, 0), 2.0), ((0, 0, -1), 1.0)]):
            np.testing.assert_allclose(fp.direction, direction, atol=1e-12)
            self.assertAlmostEqual(fp.distance, distance, delta=1e-6)
            self.assertTrue(fp.trustworthy())
        diagonal = free_play_sweep(_Bore(2.0, 1.0), None, None, plane="xz", step_deg=45, limit=3.0)[1]
        np.testing.assert_allclose(diagonal.direction, [np.sqrt(0.5), 0, np.sqrt(0.5)], atol=1e-12)
        self.assertAlmostEqual(diagonal.distance, 1 / np.sqrt(0.5 / 4 + 0.5), delta=1e-6)
        self.refused("GEOMETRY_REFUSED", free_play_sweep, _Wall(1.0), None, None, plane="xw", limit=1.0)


# --------------------------------------------------------------------------- sections
def _box(size: float = 2.0, offset=(0, 0, 0)):
    import trimesh
    from measured_explainer.geometry import Placed

    m = trimesh.creation.box(extents=[size] * 3)
    return Placed("box", np.asarray(m.vertices) + np.asarray(offset, float), np.asarray(m.faces))


class SectionTests(Refusals, unittest.TestCase):
    def test_section_handles_tilted_normals_in_plane(self) -> None:
        """Tilted normals such as (1,1,0) and (1,1,1) cut a section in their own plane."""
        from measured_explainer.geometry import section, section_basis

        placed = _box()
        for normal in ((0, 1, 0), (1, 1, 0), (1, 1, 1), (0.2, -1, 0.7)):
            n = np.asarray(normal, float) / np.linalg.norm(normal)
            u, v = section_basis(normal)
            self.assertTrue(abs(u @ n) < 1e-12 and abs(v @ n) < 1e-12 and abs(u @ v) < 1e-12)
            loops = section(placed, origin=(0, 0, 0), normal=normal)
            self.assertEqual(len(loops), 1, normal)
            loop = loops[0]
            self.assertTrue(np.allclose(loop[0], loop[-1]), normal)
            # Lift the 2-D loop back into 3-D: every point must lie on the box's surface.
            world = loop[:, :1] * u + loop[:, 1:] * v
            self.assertTrue(np.allclose(np.abs(world).max(axis=1), 1.0, atol=1e-9), normal)
        # The cut through the body diagonal is a regular hexagon with circumradius sqrt(2).
        hexagon = section(placed, origin=(0, 0, 0), normal=(1, 1, 1))[0]
        radii = np.linalg.norm(hexagon, axis=1)
        self.assertTrue(np.isclose(radii.max(), np.sqrt(2)) and radii.min() > 1.2)
        # Axis-aligned normals keep reading as the two remaining world axes.
        y_cut = section(placed, origin=(0, 0.5, 0), normal=(0, 1, 0))[0]
        self.assertTrue(np.allclose(np.abs(y_cut).max(axis=0), [1, 1]))
        self.refused("GEOMETRY_REFUSED", section_basis, (0, 0, 0))
        self.refused("GEOMETRY_REFUSED", section, placed, origin=(0, 0, 0), normal=(0, 0, float("nan")))

    def test_separate_bodies_cut_into_separate_closed_loops(self) -> None:
        from measured_explainer.geometry import Placed, section

        a, b = _box(), _box(offset=(5, 0, 0))
        both = Placed("pair", np.vstack([a.verts, b.verts]), np.vstack([a.tris, b.tris + len(a.verts)]))
        loops = section(both, origin=(0, 0, 0), normal=(0, 0, 1))
        self.assertEqual(len(loops), 2)
        for loop in loops:
            self.assertEqual(loop[0].tolist(), loop[-1].tolist())          # closed exactly
            centre = loop[:, 0].mean().round()
            np.testing.assert_allclose(np.abs(loop - [centre, 0]).max(axis=1), 1.0, atol=1e-9)   # on the square
        self.assertEqual(sorted(round(float(loop[:, 0].mean())) for loop in loops), [0, 5])

    def test_section_needs_no_scipy(self) -> None:
        import builtins

        real_import = builtins.__import__

        def no_scipy(name, *args, **kwargs):
            if name == "scipy" or name.startswith("scipy."):
                raise ImportError("scipy is blocked for this test")
            return real_import(name, *args, **kwargs)

        from measured_explainer.geometry import section

        builtins.__import__ = no_scipy
        try:
            self.assertEqual(len(section(_box(), origin=(0, 0, 0), normal=(0, 0, 1))), 1)
        finally:
            builtins.__import__ = real_import

    def test_mesh_section_records_the_plane_it_was_given(self) -> None:
        from measured_explainer.geometry import Frame, Subject, mesh_section

        for normal in ((0, 1, 0), (0, 0, 1), (1, 1, 0)):
            measured = mesh_section(_box(), origin=(0, 0, 0), normal=normal, frame=Frame(), subject=Subject("box"),
                                    deflection=0.01)
            np.testing.assert_allclose(measured.measurement.drawing["plane"]["normal"],
                                       np.asarray(normal) / np.linalg.norm(normal), atol=1e-12)
            self.assertEqual(measured.measurement.quality["basis"], "mesh")
        self.assertAlmostEqual(mesh_section(_box(), origin=(0, 0, 0), normal=(0, 0, 1), frame=Frame(),
                                            subject=Subject("box"), deflection=0.01).value_si, 8.0)
        self.refused("GEOMETRY_REFUSED", mesh_section, _box(), origin=(0, 0, 9), normal=(0, 0, 1), frame=Frame(),
                     subject=Subject("box"), deflection=0.01)


# --------------------------------------------------------------------------- figures
class PanelTests(unittest.TestCase):
    def setUp(self) -> None:
        from measured_explainer import style
        style.apply()
        self.temporary = tempfile.TemporaryDirectory(prefix="explainer-panels-")
        self.out = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_profile_events_land_on_descending_profiles(self) -> None:
        import matplotlib.pyplot as plt
        from measured_explainer import panels

        made = []
        real = plt.subplots

        def recording(*args, **kwargs):
            fig, ax = real(*args, **kwargs)
            made.append(ax)
            return fig, ax

        profile = [(3.0, 30.0), (2.0, 20.0), (1.0, 10.0)]     # x descending: insertion toward 0
        panels.plt.subplots = recording
        try:
            panels.profile_vs_budget(profile=profile, events=[panels.Event(2.5, "contact")], out=self.out / "p.png")
        finally:
            panels.plt.subplots = real
        stars = [line for line in made[0].lines if line.get_marker() == "*"]
        self.assertTrue(np.isclose(stars[0].get_ydata()[0], 25.0), stars[0].get_ydata())
        with self.assertRaises(ValueError):
            panels.profile_at(np.asarray([(1, 1), (2, 2), (1.5, 3)], float), 1.2)

    def test_clearance_callout_points_at_the_narrowest_gap(self) -> None:
        """An off-centre panel's narrowest() lies in the thinnest part of the gap, not the wide side."""
        from measured_explainer import panels

        panel = panels.ClearancePanel("B.  Shifted", 5.0, 4.0, offset=(0.3, -0.4))
        tip, width = panel.narrowest()
        self.assertAlmostEqual(width, 0.5)
        ox, oy = panel.offset
        angle = np.arctan2(tip[1], tip[0])
        # Gap width along the ray through the tip: bore wall distance minus pin radius.
        d = np.array([np.cos(angle), np.sin(angle)])
        c = np.array([ox, oy])
        wall = d @ c + np.sqrt((d @ c) ** 2 - c @ c + panel.outer_r ** 2)
        self.assertAlmostEqual(wall - panel.inner_r, width)
        self.assertTrue(panel.inner_r < np.hypot(*tip) < wall)
        panel.callouts.append((tip, f"{width:.3f} mm open", "#8a6d3b", (-6.0, -6.0)))
        centred = panels.ClearancePanel("A.  Centred", 5.0, 4.0, callouts=[((0, 4.5), "1.000 mm", "#3f3f46", (3.0, 6.0))],
                                        outer_colour="#4d7c2f", footnote="one scale for both")
        made = panels.clearance_panels([centred, panel], title="Two fits", out=self.out / "clearance.png")
        self.assertTrue(Path(made).is_file())
        self.assertGreater(png_size(made)[0], 400)

    def test_allowed_region_returns_the_figure_it_wrote(self) -> None:
        from measured_explainer import panels

        out = self.out / "region.png"
        made = panels.allowed_region(constraints=[panels.Disc(1.2, "bore"), panels.Strip(0.1, "x", "upright")],
                                     test_box=panels.Box(1.0, 1.0, "test"), recorded=(0.02, 1.1),
                                     dims=[("width", "0.2 mm", 0.2), ("height", "2.4 mm", 2.4)], out=out)
        self.assertEqual(Path(made), out)
        width, height = png_size(out)
        self.assertGreater(width, 600)
        self.assertGreater(height, 500)
        # The permitted set is the intersection: a point inside both constraints is in it.
        x, z, inside = panels._intersection_polygon([panels.Disc(1.2, "bore"), panels.Strip(0.1, "x", "upright")], 1.5, n=301)
        self.assertEqual(inside[150, 150], 1.0)                 # the centre
        self.assertEqual(inside[150, 0], 0.0)                   # far along x: outside the strip

    def test_frame_decomposition_and_item_comparison_draw(self) -> None:
        from measured_explainer import panels

        frames = panels.frame_decomposition(rows=[("local-x", "world x", "sideways", "radial"),
                                                  ("local-z", "world +y", "insertion", "axial")],
                                            sign_notes={"local-z": "negative: drive direction"},
                                            along=-0.1, across=1.2, out=self.out / "frames.png")
        compared = panels.item_comparison(items=["a", "b", "c"],
                                          left={"title": "into", "values": [0.1, 0.1, 0.2], "xlim": (0, 0.3), "units": "mm"},
                                          right={"title": "across", "values": [0.03, 1.2, 0.02], "xlim": (0, 2), "units": "mm",
                                                 "refs": [(1.0, "allowance", "#5457c9")]},
                                          highlight="b", out=self.out / "compare.png")
        for made in (frames, compared):
            self.assertTrue(Path(made).is_file())
            self.assertGreater(png_size(made)[0], 400)


class Render3DTests(unittest.TestCase):
    def test_parts_share_one_sorted_collection_with_role_colours(self) -> None:
        import matplotlib.pyplot as plt
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
        from measured_explainer import render3d, style
        from measured_explainer.geometry import Placed

        fixed = _box()
        mover = Placed("pin", fixed.verts * 0.5 + [0, 0, 2], fixed.tris, colour_role="mover")
        fig = plt.figure(figsize=(4, 4), dpi=80)
        ax = fig.add_subplot(projection="3d")
        tri = render3d.draw(ax, [fixed, mover])
        collections = [c for c in ax.collections if isinstance(c, Poly3DCollection)]
        self.assertEqual(len(collections), 1, "every part in ONE collection, so triangles sort against each other")
        self.assertEqual(len(tri), len(fixed.tris) + len(mover.tris))
        hue = lambda rgb: np.asarray(rgb)[..., :3] / np.asarray(rgb)[..., :3].max(axis=-1, keepdims=True)  # noqa: E731
        colours = hue(collections[0].get_facecolor())
        for role, part in (("mover", mover), ("fixed", fixed)):
            wanted = hue(__import__("matplotlib").colors.to_rgb(style.role_colour(role)))
            shaded = np.isclose(colours, wanted, atol=1e-6).all(axis=1).sum()
            self.assertEqual(shaded, len(part.tris), f"{role} faces are shades of the {role} colour")
        render3d.frame_axes(ax, tri)
        spans = [np.ptp(limits) for limits in (ax.get_xlim(), ax.get_ylim(), ax.get_zlim())]
        self.assertTrue(np.allclose(spans, spans[0]), "the view is a cube, so no axis is stretched")
        fig.canvas.draw()
        x, y = render3d.to_figure_xy(ax, fig, (0, 0, 2))
        self.assertTrue(0 < x < 1 and 0 < y < 1)
        render3d.callout(fig, (0.1, 0.9), "pin", "#c81f52", (x, y))
        self.assertIn("pin", [text.get_text() for text in fig.texts])
        plt.close(fig)

    def test_shading_is_two_sided(self) -> None:
        from measured_explainer import render3d

        normals = np.array([[0, 0, 1.0], [0, 0, -1.0]])
        a, b = render3d.shade("#808080", normals)
        np.testing.assert_allclose(a, b)


# --------------------------------------------------------------------------- clips
@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg and ffprobe are needed")
class AnimateTests(Refusals, unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="explainer-clips-")
        self.out = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def frames(self, path: Path) -> int:
        result = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v:0", "-show_entries",
                                 "stream=nb_read_frames", "-of", "json", str(path)], capture_output=True, text=True, check=True)
        return int(json.loads(result.stdout)["streams"][0]["nb_read_frames"])

    def test_stages_hold_and_playback_holds_its_last_frame(self) -> None:
        from measured_explainer import animate

        seen: list[tuple[str, float]] = []

        def drawer(name):
            def build(fig, t):
                seen.append((name, t))
                fig.text(0.5, 0.5, f"{name} {t:.2f}")
            return build

        clip = animate.Clip(out=self.out / "stages.mp4", fps=10).add(
            animate.Stage("one", frames=3, hold=2, build=drawer("one")),
            animate.Stage("two", frames=2, hold=1, build=drawer("two")))
        made = animate.render_stages(clip, figsize=(2, 1.5), dpi=50, verbose=False)
        self.assertEqual(self.frames(made), clip.total_frames())
        self.assertEqual([t for name, t in seen if name == "one"], [0.0, 0.5, 1.0, 1.0, 1.0])
        probe = animate.probe(made)
        self.assertAlmostEqual(float(probe["duration"]), clip.total_frames() / 10, places=1)
        self.assertEqual(int(probe["width"]) % 2, 0)

        playback = animate.render_playback(out=self.out / "playback.mp4", frames=4, hold=3, fps=10, figsize=(2, 1.5), dpi=50,
                                           build=lambda fig, i, n: fig.text(0.5, 0.5, f"{i}/{n}"), verbose=False)
        self.assertEqual(self.frames(playback), 4 + 3)

    def test_a_missing_ffmpeg_is_a_typed_refusal(self) -> None:
        from measured_explainer import animate

        real = animate.shutil.which
        animate.shutil.which = lambda name: None
        try:
            self.refused("DEPENDENCY_MISSING", animate.encode, self.out, self.out / "x.mp4")
        finally:
            animate.shutil.which = real


# --------------------------------------------------------------------------- the page
class PageTests(Refusals, unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="explainer-page-")
        self.out = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def test_table_cells_are_escaped(self) -> None:
        from measured_explainer.assemble import Page, render

        page = Page(title="t", headline="h", standfirst="s")
        page.section("1", "x").table({"head": ["<b>Measurement</b>", "Value"],
                                      "rows": [["gap < 0.1 & <script>alert(1)</script>", 0.036]],
                                      "numeric_columns": [1]})
        doc = render(page)
        self.assertTrue("<script>" not in doc and "gap &lt; 0.1 &amp; &lt;script&gt;" in doc)
        self.assertIn("&lt;b&gt;Measurement", doc)

    def test_figures_are_references_placed_relative_to_the_page(self) -> None:
        from measured_explainer import panels
        from measured_explainer.page import ExplainerPage

        with ExplainerPage(self.out / "page", title="t", headline="h", standfirst="s") as page:
            figure = panels.item_comparison(items=["a"], left={"title": "l", "values": [1], "xlim": (0, 2)},
                                            right={"title": "r", "values": [1], "xlim": (0, 2)}, out=page.figure("one/compare.png"))
            clip = page.figure("motion.mp4")
            clip.write_bytes(b"\0\0\0\x18ftypmp42")
            section = page.section("1", "Heading")
            section.figure(figure, "A figure", alt="compare")
            section.figure(clip, "A clip", loop=False)
            index, single = page.write()
        html = index.read_text()
        self.assertIn('<img src="out/one/compare.png" alt="compare">', html)
        self.assertIn('<video src="out/motion.mp4" controls muted playsinline', html)
        inlined = single.read_text()
        self.assertIn('src="data:image/png;base64,', inlined)
        self.assertIn('src="data:video/mp4;base64,', inlined)
        self.assertNotIn('src="out/', inlined)
        self.refused("PAGE_INVALID", page.figure, "../escape.png")

    def test_write_single_file_refuses_what_it_cannot_inline(self) -> None:
        from measured_explainer.assemble import Page, write_single_file

        page = Page(title="t", headline="h", standfirst="s")
        page.section("1", "x").figure("out/missing.png", "gone")
        self.refused("PAGE_INVALID", write_single_file, page, out=self.out / "a.html", base=self.out)
        (self.out / "note.txt").write_text("text")
        page = Page(title="t", headline="h", standfirst="s")
        page.section("1", "x").figure("note.txt", "not media")
        self.refused("PAGE_INVALID", write_single_file, page, out=self.out / "b.html", base=self.out)
        outside = Path(tempfile.mkdtemp(prefix="explainer-outside-"))
        try:
            (outside / "x.png").write_bytes(b"\x89PNG")
            page = Page(title="t", headline="h", standfirst="s")
            page.section("1", "x").figure(outside / "x.png", "elsewhere")
            self.refused("PAGE_INVALID", write_single_file, page, out=self.out / "c.html", base=self.out)
        finally:
            shutil.rmtree(outside)

    def test_a_page_of_every_figure_writes_where_it_is_told(self) -> None:
        """A page holding each figure kind, a fact table, a callout, a question and a note writes both
        variants into its own folder (a name with a space) and nowhere else."""
        from measured_explainer import panels
        from measured_explainer.page import ExplainerPage

        fs = FactSheet("a pin in a bore").add(
            Fact(key="bore", label="bore radius", value=5.0, units="mm", origin="record", source="drawing"),
            Fact(key="pin", label="pin radius", value=4.0, units="mm", origin="record", source="drawing"))
        fs.derive("ring", "radial slack", 1.0, "mm", "bore - pin")
        target = self.out.resolve() / "worked page"
        before = sorted(p.name for p in self.out.iterdir())
        with ExplainerPage(target, title="t", headline="h", standfirst="s", analogy="a", meta="m") as page:
            result = panels.allowed_region(
                constraints=[panels.Disc(fs.value("ring"), "bore"), panels.Strip(0.1, "x", "upright")],
                test_box=panels.Box(0.5, 0.5, "test"), nominated=(0.0, 0.0), recorded=(0.02, 0.8),
                dims=[("width", "0.2 mm", 0.2), ("height", "2.0 mm", 2.0)], out=page.figure("00-result.png"))
            clearance = panels.clearance_panels([panels.ClearancePanel("A", fs.value("bore"), fs.value("pin"))],
                                                out=page.figure("02-clearance.png"))
            frames = panels.frame_decomposition(rows=[("local-x", "world x", "sideways", "radial"),
                                                      ("local-z", "world +y", "insertion", "axial")],
                                                sign_notes={}, along=-0.1, across=0.8, out=page.figure("04-frames.png"))
            compared = panels.item_comparison(items=["a", "b"],
                                              left={"title": "into", "values": [0.1, 0.1], "xlim": (0, 0.3), "units": "mm"},
                                              right={"title": "across", "values": [0.03, 0.8], "xlim": (0, 2), "units": "mm"},
                                              highlight="b", out=page.figure("05-comparison.png"))
            s = page.section("1", "The finding")
            s.p("A paragraph.")
            for figure in (result, clearance, frames, compared):
                s.figure(figure, "caption", alt="figure")
            s.table(fs.table(["bore", "pin", "ring"]), "The fit")
            s.callout("A callout", "Its body.")
            s.question("A question?", "Its context.")
            s.note("A note.")
            index, single = page.write()
        self.assertEqual((index, single), (target / "index.html", target / "explainer-single-file.html"))
        html = index.read_text()
        for name in ("00-result.png", "02-clearance.png", "04-frames.png", "05-comparison.png"):
            self.assertIn(f'src="out/{name}"', html)
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), sorted([*before, "worked page"]))

    def test_ship_quotes_the_remote_open_and_picks_the_host_opener(self) -> None:
        import shlex
        from measured_explainer import assemble

        calls = []
        system = ""

        def fake_run(command, **kwargs):
            calls.append(command)
            out = system if command[-1] == "uname -s" else ""
            return subprocess.CompletedProcess(command, 0, stdout=out, stderr="")

        real = assemble.subprocess.run
        assemble.subprocess.run = fake_run
        try:
            for system, opener in (("Darwin\n", "open"), ("Linux\n", "xdg-open")):
                calls.clear()
                assemble.ship([], host="viewer", open_path="~/Downloads/my page; rm -rf x/index.html")
                remote = calls[-1][-1]
                words = shlex.split(remote)
                self.assertEqual(words[0], opener, remote)
                self.assertTrue(len(words) == 2 and words[1].endswith("/Downloads/my page; rm -rf x/index.html"), remote)
                self.assertTrue(remote.split(" ", 1)[1].startswith('"$HOME"/'), remote)
            system = "MINGW64_NT\n"
            self.refused("PAGE_INVALID", assemble.ship, [], host="viewer", open_path="a.html")
            calls.clear()
            assemble.ship([], host="viewer", open_path="/srv/page.html", opener="firefox")
            self.assertEqual(calls, [["ssh", "viewer", "firefox /srv/page.html"]])
        finally:
            assemble.subprocess.run = real


# --------------------------------------------------------------------------- viewer shots
@unittest.skipUnless(HAVE_FFMPEG and chrome_available(), "Chrome and ffmpeg are needed")
class ViewerShotTests(Refusals, unittest.TestCase):
    def test_a_page_takes_stills_and_clips_in_one_chrome(self) -> None:
        from measured_explainer.geometry import Frame, Placed
        from measured_explainer.page import ExplainerPage

        base = _box(40)
        pin = Placed("pin", _box(10).verts + [0, 0, 30], base.tris, colour_role="mover")
        frame = Frame(units="mm", up_axis="Z")
        camera = {"position": (150, -200, 140), "target": (0, 0, 10), "fov": 30}
        track = [{"target": "pin", "keys": [{"t": 0, "position": [0, 0.03, 0]}, {"t": 0.4, "position": [0.02, 0.03, 0]}]}]
        with tempfile.TemporaryDirectory(prefix="explainer-shots-") as temporary, \
                ExplainerPage(Path(temporary) / "page", title="t", headline="h", standfirst="s", backend="cpu") as page:
            still = page.viewer_still([base, pin], name="context.png", frame=frame, camera=camera, size=(320, 240))
            chrome = page.session.chrome
            clip = page.viewer_clip([base, pin], name="motion.mp4", animations=track, frame=frame, camera=camera,
                                    size=(320, 240), fps=10)
            self.assertIs(page.session.chrome, chrome, "one Chrome for every shot of the page")
            self.assertEqual(png_size(still.media), (320, 240))
            self.assertEqual(clip.receipt["timeline"]["frames"], 5)
            self.assertFalse(clip.receipt["view"]["cameraMoved"])
            self.assertTrue(clip.viewer.joinpath("index.html").is_file())
            # Both shots project through the same captured camera.
            np.testing.assert_allclose(still.project([(0, 0, 10)]), clip.project([(0, 0, 10)]), atol=1e-6)
            self.refused("CAPTURE_INVALID", page.viewer_still, [base], name="gpu.png", frame=frame, backend="gpu")
            s = page.section("1", "Shots")
            s.figure(still, "still")
            s.figure(clip, "clip", loop=False)
            index, _ = page.write()
            html = index.read_text()
        self.assertIn('<img src="out/context.png"', html)
        self.assertIn('<video src="out/motion.mp4"', html)


def main() -> int:
    result = unittest.main(exit=False, verbosity=1).result
    if result.wasSuccessful():
        print(f"\n{result.testsRun - len(result.skipped)} passed")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
