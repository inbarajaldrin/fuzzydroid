"""Read-only diagnostics with artifact drift and per-backend evidence."""

from __future__ import annotations

import importlib.metadata
import json
import os
import platform
import sys
from pathlib import Path

from . import __version__, client
from .paths import is_appimage, read_state, state_path
from .platform import detect_os
from .setup import BindingsError, digest

# Combinations a live session has been run on, end to end; keys as in the report's platform.
QUALIFIED = [
    {"kicad": "10.0.7", "install": "app bundle", "system": "macOS", "machine": "ARM64"},
    {"kicad": "10.0.9", "install": "Program Files", "system": "Windows 11", "machine": "x64"},
    {"kicad": "10.0.9", "install": "AppImage", "system": "Ubuntu 22.04", "machine": "x64"},
]
MACHINES = {"arm64": "ARM64", "aarch64": "ARM64", "x86_64": "x64", "amd64": "x64"}


def ipc_module():
    """The IPC backend, imported only when used: a broken bindings build fails one check."""
    try:
        from . import ipc
    except ImportError as error:
        raise BindingsError(
            f"The KiCad Python bindings in the plugin venv don't import ({error}); rerun setup"
        ) from error
    return ipc


def encode(value):
    return ipc_module().encode(value)


def system() -> tuple[str, str]:
    """The name qualification is recorded under, and the full release."""
    kind = detect_os()
    if kind == "macos":
        return "macOS", "macOS " + platform.mac_ver()[0]
    if kind == "windows":
        build = platform.version()
        # Windows 11 still calls itself release 10; its builds start at 22000.
        name = (
            "Windows 11" if int(build.split(".")[-1]) >= 22000 else "Windows " + platform.release()
        )
        return name, f"{name} (build {build})"
    try:
        release = platform.freedesktop_os_release()
    except OSError:
        return "Linux", "Linux " + platform.release()
    name = f"{release.get('NAME', 'Linux')} {release.get('VERSION_ID', '')}".strip()
    return name, release.get("PRETTY_NAME", name)


def install_kind(kicad_cli: str | None) -> str | None:
    if not kicad_cli:
        return None
    path = Path(kicad_cli)
    if is_appimage(path):
        return "AppImage"
    kind = detect_os()
    if kind == "macos":
        return "app bundle" if ".app/" in path.as_posix() else "other"
    if kind == "windows":
        for name, base in [
            ("Program Files", os.environ.get("ProgramFiles")),
            ("per-user", os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")),
        ]:
            if base and path.is_relative_to(base):
                return name
        return "other"
    return "package" if path.is_relative_to("/usr") else "other"


def machine_platform(state: dict) -> dict:
    name, release = system()
    report = {
        "os": detect_os(),
        "system": name,
        "release": release,
        "machine": MACHINES.get(platform.machine().lower(), platform.machine()),
        "install": install_kind(state.get("kicad_cli")),
        # The version setup recorded; the ipc check's editor may differ if KiCad updated since.
        "kicad": state.get("kicad_version"),
    }
    report["qualified"] = any(
        all(report[key] == value for key, value in entry.items()) for entry in QUALIFIED
    )
    return report


def diagnose() -> dict:
    checks = []

    def check(name, function):
        try:
            evidence = function()
            checks.append(
                {
                    "name": name,
                    "ok": True,
                    "evidence": json.loads(json.dumps(evidence, default=encode)),
                }
            )
        except Exception as error:  # noqa: BLE001 - tool/diagnostic boundary
            checks.append({"name": name, "ok": False, "error": str(error)})

    state = {}

    def state_check():
        state.update(read_state())
        return str(state_path())

    check("state", state_check)
    if state:

        def artifacts():
            if not state.get("setup_complete"):
                raise ValueError("Setup didn't finish; rerun setup")
            root = Path(state["plugin_root"])
            if state["plugin_version"] != __version__:
                raise ValueError("Plugin version changed; rerun setup")
            if digest(root / "lib/fuzzydroid_kicad/pyproject.toml") != state["pyproject_hash"]:
                raise ValueError("Dependency drift; rerun setup")
            if not Path(state["kicad_cli"]).is_file():
                raise ValueError("KiCad executable moved; rerun setup")
            if (
                state["native_enabled"]
                and digest(Path(state["loader_path"])) != state["loader_hash"]
            ):
                raise ValueError("Native loader missing or changed; rerun setup")
            distribution = importlib.metadata.distribution("fuzzydroid-kicad")
            direct_url = distribution.read_text("direct_url.json") or ""
            import json
            from urllib.parse import urlparse
            from urllib.request import url2pathname

            installed = Path(url2pathname(urlparse(json.loads(direct_url)["url"]).path)).resolve()
            if installed != (root / "lib/fuzzydroid_kicad").resolve():
                raise ValueError("Editable install points to another plugin checkout; rerun setup")
            return {"version": __version__, "python": sys.executable}

        check("artifacts", artifacts)
    check("ipc", lambda: ipc_module().inspect_board())

    def native():
        instances = client.discover()
        if not instances:
            raise ValueError("No live embedded bridge; restart KiCad 10 PCB Editor after setup")
        if state:
            expected = str(
                (
                    Path(state["plugin_root"]) / "lib/fuzzydroid_kicad/fuzzydroid_kicad/bridge.py"
                ).resolve()
            )
            for entry in instances:
                from .bridge import runtime_digest

                if entry["source"] != expected or entry["source_hash"] != runtime_digest():
                    raise ValueError("Native process serves stale bridge code; restart PCB Editor")
        return [
            {"pid": e["pid"], "version": e["version"], "status": e["status"]} for e in instances
        ]

    check("native", native)
    return {"checks": checks, "platform": machine_platform(state), "qualified": QUALIFIED}
