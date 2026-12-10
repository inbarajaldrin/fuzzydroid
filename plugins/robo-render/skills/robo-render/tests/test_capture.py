#!/usr/bin/env python3
"""Capture: stills, videos and filmstrips of a built viewer, receipts, and the refusals."""

from __future__ import annotations

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))

import capture  # noqa: E402
import harness  # noqa: E402,F401  (every test's deadline: harness.TEST_DEADLINE_S)
from build_viewer import build  # noqa: E402
from errors import RenderRefusal  # noqa: E402
from headless import Chrome, ChromeError, find_chrome, open_viewer, renderer_matches  # noqa: E402

SMALL = ["--size", "320x240"]


def _png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    rows = b"".join(b"\0" + b"\x80" * (width * 3) for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


class CaptureUnitTests(unittest.TestCase):
    def test_image_size_reads_png_and_jpeg_headers(self) -> None:
        self.assertEqual(capture.image_size(_png(7, 3)), (7, 3))
        jpeg = b"\xff\xd8" + b"\xff\xe0\x00\x04\x00\x00" + b"\xff\xc0\x00\x11\x08" + struct.pack(">HH", 9, 13) + b"\x03" + b"\0" * 9
        self.assertEqual(capture.image_size(jpeg), (13, 9))
        self.assertIsNone(capture.image_size(b"not an image"))

    def test_frame_times_step_by_speed_and_end_on_the_end(self) -> None:
        self.assertEqual(capture.frame_times(0, 1, 4, 1), [0, 0.25, 0.5, 0.75, 1])
        times = capture.frame_times(0, 1, 3, 1)
        self.assertEqual(len(times), 4)
        self.assertAlmostEqual(times[-1], 1)
        times = capture.frame_times(0, 2.25, 4, 2)
        self.assertEqual(times[:3], [0, 0.5, 1.0])
        self.assertEqual(times[-1], 2.25)

    def test_renderer_strings_name_their_backend(self) -> None:
        swiftshader = "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero) (0x0000C0DE)), SwiftShader driver)"
        self.assertTrue(renderer_matches("cpu", swiftshader))
        self.assertFalse(renderer_matches("gpu", swiftshader))
        self.assertTrue(renderer_matches("gpu", "ANGLE (NVIDIA Corporation, NVIDIA GeForce RTX 3060/PCIe/SSE2, OpenGL ES 3.2)"))
        self.assertFalse(renderer_matches("gpu", "llvmpipe (LLVM 15.0.7, 256 bits)"))
        self.assertFalse(renderer_matches("gpu", None))

    def test_ffmpeg_command_converts_and_tags_bt709(self) -> None:
        command = capture.ffmpeg_command(30, "png", "clip.mp4")
        joined = " ".join(command)
        self.assertIn("out_color_matrix=bt709", joined)
        self.assertIn("color_trc=bt709", joined)
        self.assertIn("-crf 18", joined)
        self.assertIn("+faststart", joined)
        self.assertEqual(command[-1], "clip.mp4")

    def test_receipt_with_a_machine_path_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            media = Path(temporary) / "shot.png"
            with self.assertRaises(RenderRefusal) as caught:
                capture.write_receipt(media, {"media": {"file": str(Path.home() / "shot.png")}})
            self.assertEqual(caught.exception.code, "CAPTURE_FAILED")
            self.assertFalse(capture.receipt_path(media).exists())

    def test_check_refuses_media_that_differs_from_its_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            media = Path(temporary) / "shot.png"
            media.write_bytes(_png(4, 4))
            receipt = {"media": {"file": "shot.png", "format": "png", "bytes": len(media.read_bytes()),
                                 "sha256": capture._sha256(media.read_bytes()), "size": [4, 4]}}
            capture.write_receipt(media, receipt)
            self.assertEqual(capture.check_media(media)["status"], "ok")
            media.write_bytes(_png(5, 4))
            with self.assertRaises(RenderRefusal) as caught:
                capture.check_media(media)
            self.assertEqual(caught.exception.code, "CAPTURE_RECEIPT_MISMATCH")

    def test_a_viewer_without_the_capture_mod_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            viewer = Path(temporary)
            (viewer / "assets").mkdir()
            (viewer / "index.html").write_text("<!doctype html>", encoding="utf-8")
            (viewer / "assets" / "scene-spec.json").write_text(json.dumps({"mods": [{"name": "ui"}]}), encoding="utf-8")
            with self.assertRaises(RenderRefusal) as caught:
                capture.Viewer.load(viewer)
            self.assertEqual(caught.exception.code, "CAPTURE_UNAVAILABLE")


class PlatformTests(unittest.TestCase):
    """Chrome is driven over inherited file descriptors, which only macOS and Linux hand a child:
    elsewhere capture refuses with a typed error before anything launches."""

    def test_a_platform_other_than_macos_or_linux_is_refused_before_chrome_starts(self) -> None:
        import contextlib
        import io
        import subprocess
        from unittest import mock

        import headless

        with tempfile.TemporaryDirectory() as temporary:
            viewer = Path(temporary) / "viewer"
            build(ROOT / "examples" / "scene-primitives.json", viewer)
            # Found before the platform is patched: the executable search itself is platform-specific.
            executable = find_chrome() or "chrome"
            attempts = {"Chrome": lambda: Chrome(executable), "gpu flags": lambda: headless.backend_flags("gpu"),
                        "check": capture.probe_backends, "session": lambda: capture.CaptureSession("cpu").chrome}
            with mock.patch.object(headless.sys, "platform", "win32"), \
                    mock.patch.object(subprocess, "Popen", side_effect=AssertionError("Chrome must not launch")):
                for name, attempt in attempts.items():
                    with self.subTest(attempt=name), self.assertRaises(RenderRefusal) as caught:
                        attempt()
                    self.assertEqual(caught.exception.code, "PLATFORM_UNSUPPORTED")
                    self.assertIn("macOS and Linux, not win32", caught.exception.reason)
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(capture.main(["still", str(viewer), "--out", str(viewer.parent / "x.png")]), 2)
                self.assertEqual(json.loads(stderr.getvalue())["refusal"]["code"], "PLATFORM_UNSUPPORTED")


@unittest.skipUnless(find_chrome(), "Chrome or Chromium is unavailable")
class CaptureBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temporary = tempfile.TemporaryDirectory(prefix="robo-render-capture-test-")
        cls.work = Path(cls.temporary.name)
        cls.viewer = cls.work / "viewer"
        build(ROOT / "examples" / "scene-animation.json", cls.viewer)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.temporary.cleanup()

    def run_cli(self, *argv: str) -> dict:
        return capture.run(capture.build_parser().parse_args([*argv]))

    def refusal(self, *argv: str, flags: tuple[str, ...] = ()) -> str:
        args = capture.build_parser().parse_args([*argv])
        with self.assertRaises(RenderRefusal) as caught:
            capture.run(args, flags)
        return caught.exception.code

    def test_still_at_a_time_is_the_pose_at_that_time(self) -> None:
        early = self.work / "early.png"
        late = self.work / "late.png"
        first = self.run_cli("still", str(self.viewer), "--out", str(early), "--time", "0", "--backend", "cpu", *SMALL)
        second = self.run_cli("still", str(self.viewer), "--out", str(late), "--time", "2.25", "--backend", "cpu", *SMALL)
        self.assertEqual(first["timeline"]["paneTimes"], [0])
        self.assertEqual(second["timeline"]["paneTimes"], [2.25])
        self.assertEqual(capture.image_size(late.read_bytes()), (320, 240))
        self.assertNotEqual(early.read_bytes(), late.read_bytes())
        self.assertEqual(capture.check_media(late)["status"], "ok")

    def test_cpu_path_is_swiftshader_and_byte_stable(self) -> None:
        shots = []
        for name in ("a.png", "b.png"):
            out = self.work / name
            receipt = self.run_cli("still", str(self.viewer), "--out", str(out), "--time", "1", "--backend", "cpu", *SMALL)
            self.assertIn("SwiftShader", receipt["render"]["webgl"]["renderer"])
            shots.append(out.read_bytes())
        self.assertEqual(shots[0], shots[1])

    def test_receipt_carries_no_machine_paths(self) -> None:
        out = self.work / "private.png"
        receipt = self.run_cli("still", str(self.viewer), "--out", str(out), "--backend", "cpu", *SMALL)
        text = capture.receipt_path(out).read_text(encoding="utf-8")
        for secret in (str(self.work), str(self.work.resolve()), str(Path.home()), tempfile.gettempdir()):
            self.assertNotIn(secret, text)
        for key in ("chrome", "webgl", "backend"):
            self.assertIn(key, receipt["render"])
        self.assertEqual(receipt["view"]["pixels"], [320, 240])
        self.assertIn("load_s", receipt["timings"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "ffmpeg/ffprobe are unavailable")
    def test_short_video_has_its_frames_duration_and_size(self) -> None:
        out = self.work / "clip.mp4"
        receipt = self.run_cli("video", str(self.viewer), "--out", str(out), "--end", "0.5", "--fps", "10",
                               "--backend", "cpu", "--frames", "jpeg", *SMALL)
        probe = capture.probe_video(shutil.which("ffprobe"), out)
        self.assertEqual(receipt["timeline"]["frames"], 6)
        self.assertEqual(probe["frames"], 6)
        self.assertEqual(probe["size"], [320, 240])
        self.assertAlmostEqual(probe["duration"], 0.6, places=2)
        self.assertEqual(probe["pixelFormat"], "yuv420p")
        self.assertEqual(probe["colour"], ["bt709", "bt709", "bt709"])
        self.assertEqual(capture.check_media(out)["status"], "ok")

    def test_filmstrip_lays_out_captioned_panels(self) -> None:
        out = self.work / "strip.png"
        receipt = self.run_cli("filmstrip", str(self.viewer), "--out", str(out), "--at", "0=Start", "--at", "2.25=<b>Seated</b>",
                               "--columns", "2", "--panel-width", "200", "--backend", "cpu", *SMALL)
        width, height = capture.image_size(out.read_bytes())
        self.assertEqual(width, 16 + 202 + 16 + 202 + 16)
        self.assertGreater(height, 150 + 32)
        self.assertEqual([panel["caption"] for panel in receipt["timeline"]["panels"]], ["Start", "<b>Seated</b>"])

    def test_dpr_the_renderer_does_not_draw_at_is_refused(self) -> None:
        """A mod's renderer that draws at a lower pixel ratio than asked would upscale the media."""
        mod = self.work / "low-ratio"
        mod.mkdir(exist_ok=True)
        (mod / "mod.json").write_text(json.dumps({"name": "low-ratio", "api": 1, "description": "Draws at pixel ratio 1."}),
                                      encoding="utf-8")
        (mod / "mod.js").write_text(
            "export function register(on) {\n"
            "  on('renderer.create', async (rr, e, next) => {\n"
            "    const renderer = await next(e);\n"
            "    renderer.setPixelRatio(1);\n"
            "    return renderer;\n"
            "  });\n"
            "}\n", encoding="utf-8")
        spec = json.loads((ROOT / "examples" / "scene-primitives.json").read_text(encoding="utf-8"))
        (self.work / "low-ratio.json").write_text(json.dumps({**spec, "mods": ["./low-ratio"]}), encoding="utf-8")
        viewer = self.work / "low-ratio-viewer"
        build(self.work / "low-ratio.json", viewer)
        with self.assertRaises(RenderRefusal) as caught, capture.CaptureSession("cpu") as session:
            session.still(viewer, self.work / "dpr.png", capture.Still(size=(320, 240), dpr=2))
        self.assertEqual(caught.exception.code, "CAPTURE_DPR_UNSUPPORTED")
        self.assertIn("--dpr 1", caught.exception.remedy)
        self.assertFalse((self.work / "dpr.png").exists())

    def test_silent_fallback_to_software_is_refused(self) -> None:
        code = self.refusal("still", str(self.viewer), "--out", str(self.work / "fallback.png"), "--backend", "gpu", *SMALL,
                            flags=("--use-angle=swiftshader", "--enable-unsafe-swiftshader"))
        self.assertEqual(code, "CAPTURE_BACKEND_MISMATCH")

    def test_times_outside_the_timeline_are_refused(self) -> None:
        code = self.refusal("still", str(self.viewer), "--out", str(self.work / "late.png"), "--time", "99", "--backend", "cpu", *SMALL)
        self.assertEqual(code, "CAPTURE_INVALID")

    def test_orthographic_presets_capture_and_are_recorded(self) -> None:
        spec = self.work / "ortho.json"
        spec.write_text(json.dumps({
            "schemaVersion": 1, "title": "Orthographic",
            "assets": [{"id": "bar", "primitive": {"type": "box", "size": [0.6, 0.05, 0.05]}, "color": "#303030"}],
            "views": {"projection": "orthographic", "presets": [
                {"id": "iso", "orbit": {"azimuth": 30, "elevation": 30}},
                {"id": "wide", "orbit": {"azimuth": 30, "elevation": 30}, "height": 2},
                {"id": "eye", "projection": "perspective", "orbit": {"azimuth": 30, "elevation": 30}}]},
        }), encoding="utf-8")
        viewer = self.work / "ortho-viewer"
        build(spec, viewer)
        shots = {}
        for camera in ("iso", "wide", "eye"):
            out = self.work / f"ortho-{camera}.png"
            receipt = self.run_cli("still", str(viewer), "--out", str(out), "--camera", camera, "--backend", "cpu", *SMALL)
            shots[camera] = out.read_bytes()
            want = "perspective" if camera == "eye" else "orthographic"
            self.assertEqual([pane["projection"] for pane in receipt["view"]["panes"]], [want])
            self.assertEqual(capture.check_media(out)["status"], "ok")
        self.assertEqual(len(set(shots.values())), 3, "height and projection change the picture")

    def test_one_session_takes_many_shots_of_many_viewers_with_one_chrome(self) -> None:
        other = self.work / "other-viewer"
        build(ROOT / "examples" / "scene-primitives.json", other)
        alone = self.work / "alone.png"
        self.run_cli("still", str(self.viewer), "--out", str(alone), "--time", "1", "--backend", "cpu", *SMALL)
        with capture.CaptureSession("cpu") as session:
            first = session.still(self.viewer, self.work / "s1.png", capture.Still(size=(320, 240), time=1))
            chrome = session.chrome
            second = session.still(other, self.work / "s2.png", capture.Still(size=(480, 360)))
            strip = session.filmstrip(self.viewer, self.work / "s3.png", capture.Filmstrip(
                size=(320, 240), at=(capture.Panel(0, "Start"), capture.Panel(1)), columns=2))
            third = session.still(self.viewer, self.work / "s4.png", capture.Still(size=(320, 240), time=1))
            self.assertIs(session.chrome, chrome)
        self.assertIn("launch_s", first["timings"])
        self.assertNotIn("launch_s", second["timings"])
        self.assertEqual(second["view"]["pixels"], [480, 360])
        self.assertEqual([panel["caption"] for panel in strip["timeline"]["panels"]], ["Start", ""])
        # A shot in a reused Chrome is the shot a fresh Chrome takes, even after a filmstrip.
        self.assertEqual((self.work / "s1.png").read_bytes(), alone.read_bytes())
        self.assertEqual((self.work / "s4.png").read_bytes(), alone.read_bytes())
        self.assertEqual(third["timeline"]["paneTimes"], [1])

    def test_framing_is_checked_against_the_capture_schema_before_chrome_starts(self) -> None:
        for shot in (capture.Still(size=(8, 240)), capture.Still(dpr=3), capture.Still(dpr=0), capture.Still(camera="not an id")):
            with self.subTest(shot), capture.CaptureSession("cpu") as session:
                with self.assertRaises(RenderRefusal) as caught:
                    session.still(self.viewer, self.work / "never.png", shot)
                self.assertEqual(caught.exception.code, "CAPTURE_INVALID")
                self.assertIsNone(session._chrome, "no Chrome was started for a refused request")
        code = self.refusal("still", str(self.viewer), "--out", str(self.work / "tiny.png"), "--size", "8x8", "--backend", "cpu")
        self.assertEqual(code, "CAPTURE_INVALID")

    def test_capture_mode_is_off_without_the_query(self) -> None:
        with Chrome(width=640, height=480) as chrome:
            verdict = open_viewer(chrome, self.viewer)
            self.assertTrue(verdict["ready"])
            state = chrome.evaluate("({capture: window.__roboRender.state.get('capture', 'active') === true,"
                                    " header: Boolean(document.querySelector('header')), renderNow: typeof window.__roboRender.renderNow})")
        self.assertEqual(state, {"capture": False, "header": True, "renderNow": "function"})


@unittest.skipUnless(find_chrome(), "Chrome or Chromium is unavailable")
class EventWaitTests(unittest.TestCase):
    """The headless driver waits on events, never on a polled expression: a page's load event, the
    viewer's verdict promise, a DOM change. A timeout is a deadline that names what it waited for."""

    def page(self, root: Path, body: str) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        (root / "index.html").write_text(f"<!doctype html><html><body>{body}</body></html>", encoding="utf-8")
        return root

    def test_the_verdict_is_awaited_and_its_deadline_names_it(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-waits-") as temporary, Chrome(width=320, height=240) as chrome:
            root = Path(temporary)
            stuck = self.page(root / "stuck", "<script>window.RoboRender = {verdict: () => new Promise(() => {})};</script>")
            with self.assertRaises(ChromeError) as caught:
                open_viewer(chrome, stuck, timeout=1)
            self.assertIn("waiting for the viewer to be ready or to stop with a fatal error", str(caught.exception))
            late = self.page(root / "late", "<script>window.RoboRender = {verdict: () => new Promise(resolve =>"
                             " setTimeout(() => resolve({ready: true, error: null, diagnostics: []}), 300))};</script>")
            self.assertEqual(open_viewer(chrome, late, timeout=5), {"ready": True, "error": None, "diagnostics": []})
            bare = self.page(root / "bare", "<p>no viewer</p>")
            self.assertEqual(open_viewer(chrome, bare, timeout=5), {"ready": False, "error": "CORE_MISSING", "diagnostics": []})

    def test_sending_to_a_chrome_that_stops_reading_fails_at_its_deadline(self) -> None:
        """A command Chrome does not take off its pipe fails at the call's deadline, naming it; it
        never blocks the caller (or every later call, waiting on the pipe) for good."""
        import signal
        import threading

        with Chrome(width=320, height=240) as chrome:
            outcome: dict[str, BaseException | None] = {}

            def send() -> None:
                try:
                    chrome.evaluate(f"'{'x' * 4_000_000}'.length", timeout=2)
                    outcome["error"] = None
                except BaseException as exc:  # noqa: BLE001 - the outcome is the assertion
                    outcome["error"] = exc

            os.kill(chrome.process.pid, signal.SIGSTOP)
            try:
                sender = threading.Thread(target=send, daemon=True)
                sender.start()
                sender.join(20)
                self.assertFalse(sender.is_alive(), "the call blocked past its deadline")
            finally:
                os.kill(chrome.process.pid, signal.SIGCONT)
            self.assertIsInstance(outcome["error"], ChromeError)
            self.assertIn("Runtime.evaluate timed out after 2 s", str(outcome["error"]))

    def test_a_test_past_its_deadline_ends_the_run_naming_where_it_waited(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-deadline-") as temporary:
            probe = Path(temporary) / "probe_test.py"
            probe.write_text(
                "import sys, threading, unittest\n"
                f"sys.path[:0] = [{str(ROOT / 'scripts')!r}, {str(ROOT / 'tests')!r}]\n"
                "import harness\n"
                "harness.TEST_DEADLINE_S = 1\n"
                "class Stuck(unittest.TestCase):\n"
                "    def test_waits_on_an_event_that_never_comes(self):\n"
                "        threading.Event().wait()\n"
                "unittest.main()\n", encoding="utf-8")
            result = subprocess.run([sys.executable, str(probe)], capture_output=True, text=True, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Timeout", result.stderr)
            self.assertIn("test_waits_on_an_event_that_never_comes", result.stderr)

    def test_until_resolves_on_the_change_and_its_deadline_names_the_expression(self) -> None:
        with tempfile.TemporaryDirectory(prefix="robo-render-waits-") as temporary, Chrome(width=320, height=240) as chrome:
            folder = self.page(Path(temporary), "<div id=box></div><script>setTimeout(() => box.dataset.state = 'done', 300);</script>")
            chrome.navigate(f"{chrome.serve(folder)}index.html")
            self.assertEqual(chrome.until("document.getElementById('box').dataset.state", timeout=5), "done")
            with self.assertRaises(ChromeError) as caught:
                chrome.until("document.getElementById('box').dataset.never", timeout=1)
            self.assertIn("waiting for document.getElementById('box').dataset.never to hold", str(caught.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
