#!/usr/bin/env python3
"""Drive headless Chrome over the DevTools pipe and open built viewers in it.

`Chrome` is one headless page: a context manager, or `start()` and `close()` for a browser that
outlives one block (a test class's fixture). Pages are served one way: `Chrome.serve(folder)`
answers a virtual origin's requests from the folder inside the DevTools connection (Fetch
domain), so a page loads without any local server or network stack; `open_viewer(chrome, folder)`
serves a viewer folder that way and waits for its verdict. `Chrome.capture` is the one
screenshot: the composited page or a clip of it, as image bytes.

Every wait is on an event: a navigation on the page's load event, the viewer on the promise
`RoboRender.verdict()` (awaited through Runtime.evaluate), a page condition on the DOM changes
and transitions that can make it true. A timeout is only a deadline, failing with what it waited for;
sending a command has the same deadline, so a Chrome that stops reading its pipe fails the call
instead of blocking it.

Chrome is driven over file descriptors 3 and 4 handed to the child process, which only macOS and
Linux provide; on any other platform `Chrome` refuses with PLATFORM_UNSUPPORTED before launching.

Reference: https://chromedevtools.github.io/devtools-protocol/
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import queue
import select
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlsplit

from errors import refuse
from privacy import contained

CHROME_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
)
CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome")

# The origin Chrome.serve answers. `.localhost` keeps it a secure context, and the request never
# reaches the network: DevTools fulfils it before any lookup.
VIRTUAL_ORIGIN = "http://robo-render.localhost"
BACKENDS = ("cpu", "gpu")
SOFTWARE_RENDERERS = ("swiftshader", "llvmpipe", "softpipe", "software rasterizer", "microsoft basic render")
CONTENT_TYPES = {".js": "text/javascript", ".mjs": "text/javascript", ".json": "application/json",
                 ".glb": "model/gltf-binary", ".gltf": "model/gltf+json", ".html": "text/html",
                 ".css": "text/css", ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml",
                 ".urdf": "application/xml", ".wasm": "application/wasm"}


def find_chrome() -> str | None:
    """Return a Chrome/Chromium executable, or None. ROBO_RENDER_CHROME overrides the search."""
    override = os.environ.get("ROBO_RENDER_CHROME")
    if override and Path(override).is_file():
        return override
    for name in CHROME_NAMES:
        found = shutil.which(name)
        if found:
            return found
    for candidate in CHROME_CANDIDATES:
        if Path(candidate).is_file():
            return candidate
    return None


def require_supported_platform() -> None:
    """Refuse PLATFORM_UNSUPPORTED unless this is macOS or Linux, the platforms Chrome is driven on."""
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        refuse("PLATFORM_UNSUPPORTED", "headless-chrome",
               f"Headless Chrome (capture, mods.py test) runs on macOS and Linux, not {sys.platform}.",
               "Run it on a macOS or Linux machine, or in WSL on Windows. Building a viewer works anywhere.")


def backend_flags(backend: str) -> list[str]:
    """Chrome flags for a WebGL backend: `cpu` is SwiftShader; `gpu` is the platform's ANGLE GPU
    path (Metal on macOS, EGL on Linux)."""
    if backend == "cpu":
        return ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"]
    if backend != "gpu":
        raise ValueError(f"backend must be one of {BACKENDS}")
    require_supported_platform()
    if sys.platform == "darwin":
        return ["--use-angle=metal"]
    return ["--use-gl=angle", "--use-angle=gl-egl", "--ignore-gpu-blocklist"]


def renderer_matches(backend: str, renderer: str | None) -> bool:
    """Whether a WebGL renderer string is the backend asked for (Chrome falls back without saying)."""
    text = (renderer or "").lower()
    if not text:
        return False
    if backend == "cpu":
        return "swiftshader" in text
    return not any(name in text for name in SOFTWARE_RENDERERS)


class ChromeError(RuntimeError):
    pass


class Chrome:
    """One headless page. Console errors, exceptions and failed loads collect in .errors."""

    def __init__(self, executable: str | None = None, width: int = 1280, height: int = 800,
                 scale: float = 1, timeout: float = 30, *, backend: str = "cpu",
                 log: Path | None = None, flags: tuple[str, ...] = ()) -> None:
        require_supported_platform()
        self.executable = executable or find_chrome()
        if not self.executable:
            raise ChromeError("No Chrome or Chromium found. Set ROBO_RENDER_CHROME to its executable.")
        self.width, self.height, self.scale, self.timeout = width, height, scale, timeout
        self.backend = backend
        self.flags = [*backend_flags(backend), *flags]
        self.log = log
        self.errors: list[str] = []
        self.console: list[str] = []
        self._next_id = 0
        self._pending: dict[int, dict[str, Any]] = {}
        self._cond = threading.Condition()
        self._write_lock = threading.Lock()
        self._listeners: dict[str, Callable[[dict[str, Any]], None]] = {}
        self._expected: dict[str, list[threading.Event]] = {}
        self._gone = False
        self._served: Path | None = None
        self._requests: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._profile = tempfile.mkdtemp(prefix="robo-render-chrome-")

    def __enter__(self) -> "Chrome":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.close()

    def start(self) -> "Chrome":
        """Launch Chrome and attach to its page; `close()` ends it. A with-block does both."""
        if getattr(self, "process", None) is not None:
            return self
        to_chrome_r, self._to_chrome = os.pipe()
        self._from_chrome, from_chrome_w = os.pipe()

        def wire() -> None:
            high_r, high_w = os.dup(to_chrome_r) + 100, os.dup(from_chrome_w) + 100
            os.dup2(to_chrome_r, high_r)
            os.dup2(from_chrome_w, high_w)
            os.dup2(high_r, 3)
            os.dup2(high_w, 4)
            os.set_inheritable(3, True)
            os.set_inheritable(4, True)
            os.closerange(5, os.sysconf("SC_OPEN_MAX"))

        # --password-store=basic: on Linux, Chrome's network service otherwise waits on the desktop
        # keyring over D-Bus before its first request, and over ssh that wait can last forever
        # (every http:// navigation hangs while file:// and data: load).
        args = [
            self.executable, "--headless=new", "--remote-debugging-pipe", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions", "--hide-scrollbars", "--mute-audio",
            "--password-store=basic", *self.flags, f"--user-data-dir={self._profile}", f"--window-size={self.width},{self.height}",
            "about:blank",
        ]
        # Chrome's stderr goes to a file (or nowhere), never to an undrained pipe that can stall it.
        self._log_file = open(self.log, "wb") if self.log else None
        stderr: Any = self._log_file or (None if os.environ.get("ROBO_RENDER_CHROME_LOG") else subprocess.DEVNULL)
        self.process = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
            # The pipe ends become fds 3 and 4 inside the child, which then closes everything above.
            # Not pass_fds=(3, 4): that marks the PARENT's fds 3 and 4 inheritable before wire runs,
            # and fails with EBADF whenever the parent happens to have either closed.
            close_fds=False, preexec_fn=wire,
        )
        os.close(to_chrome_r)
        os.close(from_chrome_w)
        os.set_blocking(self._to_chrome, False)    # `_send` waits for room with a deadline instead
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()
        target = self.call("Target.createTarget", {"url": "about:blank"}, session=False)["targetId"]
        self.session = self.call("Target.attachToTarget", {"targetId": target, "flatten": True}, session=False)["sessionId"]
        for domain in ("Page", "Runtime", "Log"):
            self.call(f"{domain}.enable")
        self.viewport(self.width, self.height, self.scale)
        return self

    def close(self) -> None:
        """End Chrome and remove its profile. Safe to call twice, or on a Chrome never started."""
        if getattr(self, "process", None) is None:
            shutil.rmtree(self._profile, ignore_errors=True)
            return
        self._requests.put(None)
        try:
            self.call("Browser.close", session=False, wait=False, timeout=5)
        except Exception:
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        for fd in (self._to_chrome, self._from_chrome):
            try:
                os.close(fd)
            except OSError:
                pass
        if self._log_file:
            self._log_file.close()
        shutil.rmtree(self._profile, ignore_errors=True)
        self.process = None

    def _read(self) -> None:
        try:
            self._receive()
        finally:
            # The pipe is gone: every wait on Chrome ends now, naming that, instead of at its deadline.
            with self._cond:
                self._gone = True
                self._cond.notify_all()

    def _receive(self) -> None:
        parts: list[bytes] = []  # pieces of the message being received (screenshots run to megabytes)
        while True:
            try:
                chunk = os.read(self._from_chrome, 1 << 20)
            except OSError:
                return
            if not chunk:
                return
            *complete, rest = chunk.split(b"\0")
            for piece in complete:
                raw = b"".join([*parts, piece])
                parts = []
                message = json.loads(raw)
                if "id" in message:
                    with self._cond:
                        self._pending[message["id"]] = message
                        self._cond.notify_all()
                else:
                    self._event(message)
            if rest:
                parts.append(rest)

    def _event(self, message: dict[str, Any]) -> None:
        method, params = message.get("method"), message.get("params", {})
        listener = self._listeners.get(method or "")
        if listener:
            listener(params)
        with self._cond:
            waiting = self._expected.pop(method or "", [])
            for event in waiting:
                event.set()
            if waiting:
                self._cond.notify_all()
        if method == "Runtime.consoleAPICalled":
            text = " ".join(str(arg.get("value", arg.get("description", ""))) for arg in params.get("args", []))
            self.console.append(f"{params.get('type')}: {text}")
            if params.get("type") in {"error", "assert"}:
                self.errors.append(f"console.{params.get('type')}: {text}")
        elif method == "Runtime.exceptionThrown":
            details = params.get("exceptionDetails", {})
            text = details.get("exception", {}).get("description") or details.get("text")
            self.errors.append(f"exception: {text}")
        elif method == "Log.entryAdded":
            entry = params.get("entry", {})
            if entry.get("level") == "error":
                self.errors.append(f"log.{entry.get('source')}: {entry.get('text')} {entry.get('url', '')}".strip())

    def call(self, method: str, params: dict[str, Any] | None = None, *, session: bool = True,
             wait: bool = True, timeout: float | None = None) -> dict[str, Any]:
        with self._cond:
            self._next_id += 1
            ident = self._next_id
        message: dict[str, Any] = {"id": ident, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = self.session
        deadline = time.monotonic() + (timeout or self.timeout)
        self._send(json.dumps(message).encode() + b"\0", method, deadline, timeout or self.timeout)
        if not wait:
            return {}
        with self._cond:
            while ident not in self._pending:
                if self._gone:
                    raise ChromeError(f"Chrome closed the DevTools pipe before answering {method}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ChromeError(f"{method} timed out after {timeout or self.timeout:g} s")
                self._cond.wait(remaining)
            reply = self._pending.pop(ident)
        if "error" in reply:
            raise ChromeError(f"{method}: {reply['error'].get('message')}")
        return reply.get("result", {})

    def _send(self, data: bytes, method: str, deadline: float, seconds: float) -> None:
        """Write one message to Chrome's pipe by `deadline`, failing naming `method` when Chrome has
        not taken it by then. A served file's reply and a page call may be sent from two threads."""
        view = memoryview(data)
        if not self._write_lock.acquire(timeout=max(0.0, deadline - time.monotonic())):
            raise ChromeError(f"{method} timed out after {seconds:g} s waiting to be sent: another message holds the pipe")
        try:
            while view:
                remaining = deadline - time.monotonic()
                if self._gone:
                    raise ChromeError(f"Chrome closed the DevTools pipe before {method} was sent")
                if remaining <= 0 or not select.select([], [self._to_chrome], [], remaining)[1]:
                    raise ChromeError(f"{method} timed out after {seconds:g} s: Chrome stopped reading its DevTools pipe")
                try:
                    view = view[os.write(self._to_chrome, view):]
                except BlockingIOError:
                    continue
                except OSError as exc:
                    raise ChromeError(f"Chrome's DevTools pipe failed while sending {method}: {exc}") from exc
        finally:
            self._write_lock.release()

    def expect(self, method: str) -> threading.Event:
        """An event set when Chrome next sends `method`: ask before the action that causes it."""
        event = threading.Event()
        with self._cond:
            self._expected.setdefault(method, []).append(event)
        return event

    def _await(self, event: threading.Event, what: str, timeout: float | None = None) -> None:
        """Wait for an expected event; at the deadline, or when Chrome goes, fail naming `what`."""
        deadline = time.monotonic() + (timeout or self.timeout)
        with self._cond:
            while not event.is_set():
                if self._gone:
                    raise ChromeError(f"Chrome closed the DevTools pipe while waiting for {what}")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ChromeError(f"timed out after {timeout or self.timeout:g} s waiting for {what}")
                self._cond.wait(remaining)

    def navigate(self, url: str, timeout: float | None = None) -> None:
        """Load `url` in the page and return once its load event has fired."""
        loaded = self.expect("Page.loadEventFired")
        result = self.call("Page.navigate", {"url": url})
        if result.get("errorText"):
            raise ChromeError(f"navigating to {url} failed: {result['errorText']}")
        self._await(loaded, f"{url} to load", timeout)

    def viewport(self, width: int, height: int, scale: float = 1) -> None:
        """Lay the page out at `width` x `height` CSS pixels drawn at `scale` device pixels each."""
        self.width, self.height, self.scale = width, height, scale
        self.call("Emulation.setDeviceMetricsOverride", {
            "width": width, "height": height, "deviceScaleFactor": scale, "mobile": False,
        })

    def version(self) -> str:
        return self.call("Browser.getVersion", session=False).get("product", "")

    def serve(self, folder: Path) -> str:
        """Answer requests for VIRTUAL_ORIGIN from `folder` inside DevTools; return the origin's root URL.

        Chrome's own network stack never sees these requests, so a page loads the same on a host
        where Chrome cannot finish loading from a loopback HTTP server.
        """
        if self._served is None:
            threading.Thread(target=self._fulfil, daemon=True).start()
            self._listeners["Fetch.requestPaused"] = self._requests.put
            self.call("Fetch.enable", {"patterns": [{"urlPattern": f"{VIRTUAL_ORIGIN}/*", "requestStage": "Request"}]})
        self._served = Path(folder).resolve()
        return f"{VIRTUAL_ORIGIN}/"

    def _fulfil(self) -> None:
        while (request := self._requests.get()) is not None:
            served = self._served
            path = unquote(urlsplit(request["request"]["url"]).path).lstrip("/") or "index.html"
            target = contained(served, path)
            try:
                found = target is not None and target.is_file()
                body = target.read_bytes() if found else b""
            except OSError:
                found, body = False, b""
            name = Path(path).name
            kind = CONTENT_TYPES.get(Path(name).suffix.lower()) or mimetypes.guess_type(name)[0]
            try:
                self.call("Fetch.fulfillRequest", {
                    "requestId": request["requestId"], "responseCode": 200 if found else 404,
                    "responseHeaders": [{"name": "Content-Type", "value": kind or "application/octet-stream"},
                                        {"name": "Cache-Control", "value": "no-store"}],
                    "body": base64.b64encode(body).decode("ascii"),
                })
            except ChromeError:
                pass  # the page navigated away; the request no longer exists

    def evaluate(self, expression: str, timeout: float | None = None, what: str | None = None) -> Any:
        """The value of a page expression; a promise is awaited, up to `timeout` (a deadline that
        fails naming `what` it waited for)."""
        try:
            result = self.call("Runtime.evaluate", {
                "expression": expression, "returnByValue": True, "awaitPromise": True,
            }, timeout=timeout)
        except ChromeError as exc:
            if what and "timed out" in str(exc):
                raise ChromeError(f"timed out after {timeout or self.timeout:g} s waiting for {what}") from exc
            raise
        if "exceptionDetails" in result:
            details = result["exceptionDetails"]
            raise ChromeError(details.get("exception", {}).get("description") or details.get("text"))
        return result.get("result", {}).get("value")

    def until(self, expression: str, timeout: float | None = None) -> Any:
        """The value of a page expression once it is truthy. It is checked now and again on each
        change the page shows: a DOM mutation, or a CSS transition or animation ending."""
        return self.evaluate(UNTIL_JS.replace("__EXPRESSION__", expression), timeout, what=f"{expression} to hold")

    def capture(self, clip: dict[str, float] | None = None, fmt: str = "png", quality: int | None = None) -> bytes:
        """The page as composited, HTML overlays included, as image bytes: all of it, or `clip`
        (CSS pixels; device pixels out)."""
        params: dict[str, Any] = {"format": fmt, "captureBeyondViewport": False}
        if clip is not None:
            params["clip"] = {**clip, "scale": 1}
        if quality is not None:
            params["quality"] = quality
        return base64.b64decode(self.call("Page.captureScreenshot", params)["data"])


# Chrome.until's page side: resolves with the expression's value once it is truthy, re-checked on
# every DOM mutation and every CSS transition or animation that ends; an expression that throws rejects.
UNTIL_JS = """new Promise((resolve, reject) => {
  const ends = ['transitionend', 'transitioncancel', 'animationend'];
  const observer = new MutationObserver(() => check());
  const stop = () => { observer.disconnect(); ends.forEach(name => document.removeEventListener(name, check, true)); };
  function check() {
    let value;
    try { value = (__EXPRESSION__); } catch (error) { stop(); reject(error); return; }
    if (value) { stop(); resolve(value); }
  }
  observer.observe(document, { attributes: true, childList: true, subtree: true, characterData: true });
  ends.forEach(name => document.addEventListener(name, check, true));
  check();
})"""

# The viewer's verdict once it is ready or has stopped (RoboRender.verdict), or why the core never loaded.
VERDICT_JS = ("window.RoboRender ? window.RoboRender.verdict() : ({ready: false, diagnostics: [],"
              " error: document.documentElement.dataset.roboRenderError || 'CORE_MISSING'})")


def verdict(chrome: Chrome, timeout: float | None = None) -> dict[str, Any]:
    """The loaded viewer's verdict, {ready, error, diagnostics}, awaited until it is ready or stopped."""
    return chrome.evaluate(VERDICT_JS, timeout, what="the viewer to be ready or to stop with a fatal error")


def open_viewer(chrome: Chrome, folder: str | os.PathLike[str], query: str = "", timeout: float | None = None) -> dict[str, Any]:
    """Serve a viewer folder (Chrome.serve), load its index.html, and return the page's verdict
    once the viewer is ready or has stopped with a typed runtime error."""
    chrome.navigate(f"{chrome.serve(Path(folder))}index.html{query}", timeout)
    return verdict(chrome, timeout)


if __name__ == "__main__":
    print(find_chrome() or "no chrome", file=sys.stdout)
