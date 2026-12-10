#!/usr/bin/env python3
"""Viewer mods: resolve a spec's mod list, validate manifests and modules, package them offline.

    python3 mods.py validate <mod-dir>     check the manifest, module, hooked events and schema
    python3 mods.py test <mod-dir>         load the mod in headless Chrome against a fixture scene
    python3 mods.py list                   show the built-in mods and the user mods folder
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config_schema
import packagers
import style_tokens
from errors import refuse, run_guarded
from privacy import is_safe_relative, machine_path_in

SKILL_ROOT = Path(__file__).resolve().parent.parent
BUILTIN_DIR = SKILL_ROOT / "mods"
API = 1

# Must match EVENTS in assets/robo-render-core.js (tests/test_mod_contract.py checks this).
CORE_EVENTS = (
    "pane.create", "renderer.create", "scene.build", "asset.load", "scene.ready", "material.apply",
    "label.create", "labels.layout", "timeline.sample", "camera.set", "tick", "render", "pick",
    "state.set", "ui.render", "ready", "dispose", "camera.create", "camera.replaced", "parts.change",
    "controls.create",
)
CORE_PREFIXES = {name.split(".")[0] for name in CORE_EVENTS}

# The default look, the one place it lives: a spec that names no `style` gets DEFAULT_STYLE, and
# the DEFAULT_LOOK add-ons load under every style unless the spec disables one ("-edge-lines").
DEFAULT_STYLE = "neutral"
DEFAULT_LOOK = ("ambient-occlusion", "edge-lines")
BUILTIN_STYLES = ("warm", "dark", "blueprint", "cad", "neutral")
# Built-ins loaded under every viewer, bottom of the stack first. `after` in a manifest refines this.
# The styles and look add-ons sit on top, so they see every other default built-in's result.
DEFAULT_BUILTINS = (
    "stage", "warm", "dark", "blueprint", "cad", "appearance", "urdf", "faces", "layers", "selection", "inspect",
    "section-outlines", "frame-overlays", "animation", "highlights", "labels", "views", "tree", "toolbar", "viewcube", "ui", "capture",
    "neutral", *DEFAULT_LOOK,
)
# Built-ins that load only when a spec lists them in "mods".
OPT_IN_BUILTINS = ("id-pass", "section", "measurements")

NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
MANIFEST_KEYS = {"name", "api", "description", "main", "after", "before", "style", "extends", "tokens", "package", "files"}
REGISTER_RE = re.compile(r"^export\s+function\s+register\s*\(", re.MULTILINE)
MODULE_SYNTAX_RE = re.compile(r"^[ \t]*(?:import\b(?!\s*\()|export\b)", re.MULTILINE)
HOOK_RE = re.compile(r"""\bon\(\s*(['"`])([^'"`]+)\1""")
EMIT_RE = re.compile(r"""\.emit\(\s*(['"`])([^'"`]+)\1""")
MOD_EVENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*\.[A-Za-z][A-Za-z0-9_.-]*$")
SKIP_PARTS = {"__pycache__", "node_modules"}

# The spec's top-level namespace. These keys are the core's; every other top-level key is the
# config of the loaded mod it names (`highlights`, `labels`, `layers`, `views`, `appearance` and
# `capture` belong to those built-ins). The emitted form adds the build's own keys. A mod named
# like a core key cannot ship a schema.json.
CORE_SOURCE_KEYS = frozenset({
    "schemaVersion", "title", "description", "lens", "style", "coordinateSystem", "assets",
    "jointValues", "animations", "jointAnimations", "frameOverlays", "compare", "mods",
})
CORE_SPEC_KEYS = CORE_SOURCE_KEYS | {"compiled", "panels", "diagnostics", "normalization"}


def user_mods_dir() -> Path:
    return Path(os.environ.get("ROBO_RENDER_MODS_DIR", "~/.fuzzydroid/robo-render/mods")).expanduser()


@dataclass
class Mod:
    name: str
    directory: Path
    manifest: dict[str, Any]
    builtin: bool
    main: Path | None                   # None: a style that is tokens alone
    schema: dict[str, Any] | None = None
    hooks: list[str] = field(default_factory=list)
    emits: list[str] = field(default_factory=list)
    tokens: dict[str, dict[str, Any]] | None = None   # a style's, with `extends` applied (`resolve`)

    @property
    def style(self) -> bool:
        return bool(self.manifest.get("style"))

    @property
    def package(self) -> dict[str, str]:
        """Config fields the build packages, by packaging kind (scripts/packagers.py)."""
        return self.manifest.get("package", {})

    @property
    def files(self) -> list[str]:
        """The files and folders, relative to the mod folder, the viewer reads through rr.mods.url."""
        return self.manifest.get("files", [])

    def config_schema(self, *, emitted: bool) -> dict[str, Any] | None:
        """The schema of this mod's config in a source spec, or in an emitted one."""
        if self.schema is None or not emitted:
            return self.schema
        return packagers.emitted_schema(self.schema, self.package)


@dataclass(frozen=True)
class ModSet:
    """The mods a spec is checked against: their names, config schemas (for one form) and styles."""

    names: frozenset[str]
    schemas: dict[str, dict[str, Any]]
    styles: frozenset[str]

    @classmethod
    def of(cls, stack: list[Mod], *, emitted: bool = False) -> ModSet:
        schemas = {mod.name: mod.config_schema(emitted=emitted) for mod in stack if mod.schema is not None}
        return cls(frozenset(mod.name for mod in stack), schemas, frozenset(mod.name for mod in stack if mod.style))


# ---------------------------------------------------------------------------- manifest + module


def load_mod(directory: Path, *, builtin: bool = False) -> Mod:
    directory = directory.expanduser().resolve()
    stage = "mod-manifest"
    manifest_path = directory / "mod.json"
    if not manifest_path.is_file():
        refuse("MOD_NOT_FOUND", stage, f"No mod.json in {directory}.", "A mod is a folder holding mod.json and its module.")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        refuse("MOD_INVALID", stage, f"{manifest_path.name} in {directory.name} is not JSON: {exc.msg} at line {exc.lineno}.")
    if not isinstance(manifest, dict):
        refuse("MOD_INVALID", stage, f"mod.json in {directory.name} must be an object.")
    extra = sorted(set(manifest) - MANIFEST_KEYS)
    if extra:
        refuse("MOD_INVALID", stage, f"mod.json in {directory.name} has unknown field(s): {', '.join(extra)}.",
               f"Known fields: {', '.join(sorted(MANIFEST_KEYS))}.")
    name = manifest.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        refuse("MOD_INVALID", stage, f"mod.json name must match {NAME_RE.pattern}.")
    if name != directory.name:
        refuse("MOD_INVALID", stage, f"Mod {name!r} lives in a folder named {directory.name!r}.", "Name the folder after the mod.")
    if manifest.get("api") != API:
        refuse("MOD_INVALID", stage, f"Mod {name} declares api {manifest.get('api')!r}; this robo-render speaks api {API}.",
               'Set "api": 1 and use only the API 1 events and rr surface.')
    if not isinstance(manifest.get("description"), str) or not manifest["description"].strip():
        refuse("MOD_INVALID", stage, f"Mod {name} needs a one-line description.")
    for key in ("after", "before"):
        value = manifest.get(key, [])
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            refuse("MOD_INVALID", stage, f"Mod {name}: {key} must be a list of mod names.")
    if "style" in manifest and not isinstance(manifest["style"], bool):
        refuse("MOD_INVALID", stage, f"Mod {name}: style must be true or false.")
    if ("tokens" in manifest or "extends" in manifest) and not manifest.get("style"):
        refuse("MOD_INVALID", stage, f"Mod {name} sets tokens or extends without \"style\": true.",
               "Only a style declares tokens; set \"style\": true or move the tokens out.")
    if "tokens" in manifest:
        style_tokens.check_names(manifest["tokens"], name)
    main_name = manifest.get("main", "mod.js")
    if not isinstance(main_name, str) or "/" in main_name or "\\" in main_name or not main_name.endswith(".js"):
        refuse("MOD_INVALID", stage, f"Mod {name}: main must be a .js file name inside the mod folder.")
    main: Path | None = directory / main_name
    if not main.is_file():
        if manifest.get("style") and "main" not in manifest:
            main = None   # a style that is tokens alone
        else:
            refuse("MOD_INVALID", stage, f"Mod {name}: module {main_name} does not exist.")
    schema = None
    schema_path = directory / "schema.json"
    if schema_path.is_file():
        if name in CORE_SPEC_KEYS:
            refuse("MOD_INVALID", stage, f"Mod {name} shares its name with the core spec key {name!r}, so it cannot own a config schema.")
        try:
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            refuse("MOD_INVALID", stage, f"schema.json of {name} is not JSON: {exc.msg} at line {exc.lineno}.")
        config_schema.check_schema(schema, f"{name}/schema.json")
    if "package" in manifest:
        packagers.check(manifest["package"], schema, name)
    files = manifest.get("files", [])
    if not isinstance(files, list) or not all(is_safe_relative(item) for item in files) or len(set(files)) != len(files):
        refuse("MOD_INVALID", stage, f"Mod {name}: files must be a list of distinct paths relative to the mod folder.",
               'Name each file or folder the viewer reads through rr.mods.url, e.g. "files": ["data/table.csv"].')
    mod = Mod(name=name, directory=directory, manifest=manifest, builtin=builtin, main=main, schema=schema)
    _check_module(mod)
    shipped(mod)
    return mod


def _check_module(mod: Mod) -> None:
    stage = "mod-module"
    if mod.main is None:
        return
    source = mod.main.read_text(encoding="utf-8")
    registers = REGISTER_RE.findall(source)
    if len(registers) != 1:
        refuse("MOD_INVALID", stage, f"{mod.name}/{mod.main.name} must contain exactly one top-level `export function register(on, rr)`.")
    others = [match.group(0).strip() for match in MODULE_SYNTAX_RE.finditer(source) if not REGISTER_RE.match(source, match.start())]
    if others:
        refuse("MOD_INVALID", stage, f"{mod.name}/{mod.main.name} uses `{others[0]}`; a mod is one self-contained module.",
               "Keep helpers inside the module and reach the viewer through rr (rr.THREE, rr.vendor, rr.track).")
    mod.hooks = sorted({match.group(2) for match in HOOK_RE.finditer(source)})
    mod.emits = sorted({match.group(2) for match in EMIT_RE.finditer(source)})
    for event in mod.hooks:
        if event in CORE_EVENTS:
            continue
        prefix = event.split(".")[0]
        builtin_names = {path.name for path in BUILTIN_DIR.iterdir()} if BUILTIN_DIR.is_dir() else set()
        if not MOD_EVENT_RE.fullmatch(event) or (prefix in CORE_PREFIXES and prefix not in builtin_names | {mod.name}):
            refuse("MOD_INVALID", stage, f"{mod.name} hooks unknown event {event!r}.",
                   f"Core events: {', '.join(CORE_EVENTS)}; mod events are <modname>.<event>.")
    for event in mod.emits:
        if event in CORE_EVENTS:
            continue
        if not MOD_EVENT_RE.fullmatch(event) or event.split(".")[0] != mod.name:
            refuse("MOD_INVALID", stage, f"{mod.name} emits {event!r}; a mod emits core events or its own {mod.name}.<event> events.")


def wrapped_source(mod: Mod) -> str:
    """Turn the ES-module form into a classic script, so the viewer also opens from file://.

    The module starts on the script's first line, so a line number in an error's stack is the
    module's own.
    """
    source = mod.main.read_text(encoding="utf-8")
    body = REGISTER_RE.sub("function register(", source, count=1)
    return (
        f"RoboRender.define({json.dumps(mod.name)}, function () {{ 'use strict'; "
        f"{body}\n"
        "return register; });\n"
    )


# ---------------------------------------------------------------------------- mod sets


def implied(spec: dict[str, Any], *, emitted: bool) -> ModSet:
    """The mods a spec's own `mods` field implies, without resolving paths.

    Names are every mod the spec loads. Schemas are those of the built-ins it keeps: a built-in it
    disables or replaces contributes nothing, and a user mod's schema needs the resolved stack
    (`ModSet.of(resolve(...))`), which the build supplies. A source spec's listed mods may be
    styles; an emitted spec says which are.
    """
    if emitted:
        entries = spec.get("mods", [])
        entries = [item for item in entries if isinstance(item, dict) and isinstance(item.get("name"), str)] \
            if isinstance(entries, list) else []
        names = {item["name"] for item in entries}
        builtins = [item["name"] for item in entries if item.get("builtin")]
        styles = {item["name"] for item in entries if item.get("style")}
    else:
        listed, disabled = entry_names(spec.get("mods"))
        builtins = [name for name in DEFAULT_BUILTINS if name not in disabled and name not in listed]
        names = set(builtins) | set(listed)
        styles = ({name for name in builtins if name in BUILTIN_STYLES}
                  | {name for name in listed if name not in DEFAULT_BUILTINS + OPT_IN_BUILTINS or name in BUILTIN_STYLES})
    schemas = {}
    for name in builtins:
        if NAME_RE.fullmatch(name) and (BUILTIN_DIR / name / "mod.json").is_file():
            schema = load_mod(BUILTIN_DIR / name, builtin=True).config_schema(emitted=emitted)
            if schema is not None:
                schemas[name] = schema
    return ModSet(frozenset(names), schemas, frozenset(styles))


# ---------------------------------------------------------------------------- resolution


def entry_names(entries: Any) -> tuple[list[str], set[str]]:
    """Names a source `mods` list will load and disable, without touching the filesystem."""
    if entries is None:
        return [], set()
    if not isinstance(entries, list) or not all(isinstance(item, str) and item for item in entries):
        refuse("SPEC_INVALID", "validation", 'mods must be an array of mod names or paths, e.g. ["./my-mod", "-labels"].')
    listed, disabled = [], set()
    for entry in entries:
        if entry.startswith("-"):
            disabled.add(entry[1:])
        else:
            listed.append(Path(entry.rstrip("/")).name if _is_path(entry) else entry)
    return listed, disabled


def _is_path(entry: str) -> bool:
    return "/" in entry or "\\" in entry or entry.startswith((".", "~"))


def _find(entry: str, spec_dir: Path) -> tuple[Path, bool]:
    if _is_path(entry):
        candidate = Path(entry).expanduser()
        if not candidate.is_absolute():
            candidate = spec_dir / candidate
        if (candidate / "mod.json").is_file():
            return candidate, False
        refuse("MOD_NOT_FOUND", "mod-resolve", f"No mod at {entry} (relative to the spec).",
               "Point at a folder holding mod.json.")
    searched = []
    for base, builtin in ((spec_dir, False), (user_mods_dir(), False), (BUILTIN_DIR, True)):
        candidate = base / entry
        searched.append(str(base))
        if (candidate / "mod.json").is_file():
            return candidate, builtin
    refuse("MOD_NOT_FOUND", "mod-resolve", f"Mod {entry!r} is not beside the spec, in the user mods folder, or built in.",
           f"Put it in {user_mods_dir()}/{entry}/ or list it by path.")


def _ordered_builtins(mods: list[Mod]) -> list[Mod]:
    present = {mod.name: mod for mod in mods}
    rank = {name: index for index, name in enumerate(DEFAULT_BUILTINS)}
    edges: dict[str, set[str]] = {mod.name: set() for mod in mods}  # name -> names that must sit below it
    for mod in mods:
        for below in mod.manifest.get("after", []):
            if below in present:
                edges[mod.name].add(below)
        for above in mod.manifest.get("before", []):
            if above in present:
                edges[above].add(mod.name)
    ordered: list[Mod] = []
    placed: set[str] = set()
    while len(ordered) < len(mods):
        ready = [name for name in present if name not in placed and edges[name] <= placed]
        if not ready:
            refuse("MOD_INVALID", "mod-order", f"after/before form a cycle among: {', '.join(sorted(set(present) - placed))}.")
        name = min(ready, key=lambda item: (rank.get(item, len(rank)), item))
        ordered.append(present[name])
        placed.add(name)
    return ordered


def resolve(spec: dict[str, Any], spec_dir: Path) -> list[Mod]:
    """The mod stack for a source spec, bottom first: default built-ins, then the listed mods in order."""
    entries = spec.get("mods")
    entry_names(entries)  # shape check
    listed: list[Mod] = []
    disabled: set[str] = set()
    for entry in entries or []:
        if entry.startswith("-"):
            name = entry[1:]
            if name not in DEFAULT_BUILTINS:
                refuse("SPEC_INVALID", "mod-resolve", f"{entry!r} disables {name!r}, which is not a default built-in mod.",
                       f"Default built-ins: {', '.join(DEFAULT_BUILTINS)}.")
            disabled.add(name)
            continue
        directory, builtin = _find(entry, spec_dir)
        mod = load_mod(directory, builtin=builtin)
        if any(item.name == mod.name for item in listed):
            refuse("SPEC_INVALID", "mod-resolve", f"Mod {mod.name} is listed twice.")
        listed.append(mod)
    replaced = {mod.name for mod in listed}
    defaults = [load_mod(BUILTIN_DIR / name, builtin=True) for name in DEFAULT_BUILTINS
                if name not in disabled and name not in replaced]
    stack = _ordered_builtins(defaults) + listed
    resolve_styles(stack)
    return stack


def resolve_styles(stack: list[Mod]) -> None:
    """Give every style in the stack its tokens with `extends` applied, refusing one that leaves a
    token unset. `extends` names a style in the stack, else a built-in style."""
    by_name = {mod.name: mod for mod in stack}

    def find(name: str) -> Mod | None:
        mod = by_name.get(name)
        if mod is None and NAME_RE.fullmatch(name) and (BUILTIN_DIR / name / "mod.json").is_file():
            mod = by_name[name] = load_mod(BUILTIN_DIR / name, builtin=True)
        return mod if mod is not None and mod.style else None

    for mod in stack:
        if mod.style:
            mod.tokens = style_tokens.resolve(mod.name, find)


def _inside(mod: Mod, relative: str) -> Path:
    """`relative` under the mod folder, refused when it or any folder on its way is a link."""
    path = mod.directory
    for part in Path(relative).parts:
        path = path / part
        if path.is_symlink():
            refuse("MOD_INVALID", "mod-package", f"Mod {mod.name}: {relative} is a symbolic link, which could ship a file from outside the mod.",
                   "Put the file itself inside the mod folder.")
    return path


def shipped(mod: Mod) -> list[str]:
    """The files the viewer needs from `mod`, relative to its folder: mod.json, schema.json, the
    module, and the files and folders its manifest's `files` declares. Each one is checked here:
    none may be a link, and each declared path must exist."""
    names = ["mod.json"] + (["schema.json"] if (mod.directory / "schema.json").is_file() else [])
    names += [mod.main.name] if mod.main is not None else []
    for declared in mod.files:
        path = _inside(mod, declared)
        if path.is_file():
            names.append(declared)
        elif path.is_dir():
            for item in sorted(path.rglob("*")):
                relative = item.relative_to(mod.directory)
                if any(part.startswith(".") or part in SKIP_PARTS for part in relative.parts):
                    continue
                if item.is_symlink() or item.is_file():
                    names.append(relative.as_posix())
        else:
            refuse("MOD_INVALID", "mod-package", f"Mod {mod.name} declares {declared!r} in files, which is not in its folder.",
                   "Declare only files and folders inside the mod folder.")
    for name in names:
        _inside(mod, name)
    return list(dict.fromkeys(names))


def _private(mod: Mod, relative: str, data: bytes) -> None:
    """Refuse a shipped text file that names a path of this machine (privacy.machine_path_in)."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return   # not text: an image or other binary resource
    if machine_path_in(text):
        refuse("MOD_INVALID", "privacy-check", f"Mod {mod.name}: {relative} names a path of this machine, which a shared viewer must not carry.",
               "Remove the path from the file, or refer to files relative to the mod folder through rr.mods.url.")


def package(stack: list[Mod], assets_dir: Path) -> list[dict[str, Any]]:
    """Copy what the viewer needs of each mod (`shipped`) into assets/mods/<name>/, its module
    wrapped, refusing a text file that names a path of this machine; return the emitted stack."""
    emitted = []
    root = assets_dir / "mods"
    for mod in stack:
        target = root / mod.name
        for relative in shipped(mod):
            path = mod.directory / relative
            data = wrapped_source(mod).encode("utf-8") if path == mod.main else path.read_bytes()
            _private(mod, relative, data)
            destination = target / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
        entry: dict[str, Any] = {"name": mod.name, "api": API, "builtin": mod.builtin, "style": mod.style}
        if mod.main is not None:
            entry["script"] = f"assets/mods/{mod.name}/{mod.main.name}"
        if mod.files:
            entry["files"] = list(mod.files)
        if mod.style:
            entry["tokens"] = mod.tokens
        emitted.append(entry)
    return emitted


def script_tags(emitted: list[dict[str, Any]]) -> str:
    return "\n  ".join(f'<script src="{item["script"]}"></script>' for item in emitted if "script" in item)


# ---------------------------------------------------------------------------- CLI

FIXTURE = {
    "schemaVersion": 1,
    "title": "Mod test fixture",
    "description": "Primitives, a highlight, labels, layers, a camera preset and a pose track.",
    "assets": [
        {"id": "base", "primitive": {"type": "box", "size": [0.5, 0.08, 0.35]}, "color": "#94a3b8", "pose": {"position": [0, 0.04, 0]}},
        {"id": "keepout", "primitive": {"type": "cylinder", "radius": 0.1, "height": 0.4}, "color": "#f59e0b", "opacity": 0.32, "pose": {"position": [0, 0.24, 0]}},
        {"id": "tool", "primitive": {"type": "box", "size": [0.07, 0.25, 0.07]}, "pose": {"position": [0.18, 0.17, 0]}},
    ],
    "highlights": [{"target": "tool", "color": "#2563eb"}],
    "labels": [{"target": "keepout", "text": "Keep clear"}, {"target": "tool", "text": "Moving tool"}],
    "layers": [{"id": "visual", "label": "Scene geometry", "visible": True}],
    "views": [{"id": "overview", "position": [0.85, 0.65, 0.85], "target": [0, 0.18, 0], "fov": 38}],
    "animations": [{"target": "tool", "keys": [{"t": 0, "position": [0.18, 0.17, 0]}, {"t": 1, "position": [0.18, 0.3, 0]}]}],
}

EXERCISE = """(async () => {
  const api = window.__roboRender;
  api.time.set(api.time.duration() / 2);
  api.state.set('selection', 'target', api.assets()[0] || null);
  api.state.set('selection', 'target', null);
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const verdict = await RoboRender.verdict();
  return { mods: api.mods, ...verdict };
})()"""


def cmd_validate(args: argparse.Namespace) -> int:
    mod = load_mod(Path(args.mod))
    if mod.style:
        resolve_styles([mod])
    print(json.dumps({
        "status": "valid", "name": mod.name, "api": API, "module": mod.main.name if mod.main else None,
        "hooks": mod.hooks, "emits": mod.emits, "schema": mod.schema is not None, "style": mod.style,
    }, indent=2))
    return 0


def is_builtin(directory: Path) -> bool:
    return directory.expanduser().resolve().parent == BUILTIN_DIR.resolve()


def fixture_entries(entries: list[str], mod: Mod) -> list[str]:
    """A fixture's `mods` list with `mod` at its normal stack position.

    A default built-in stays where the default stack puts it; any other built-in is listed by
    name and a user mod by path, so each sits on top as it does when a spec lists it.
    """
    others = [entry for entry in entries if Path(entry.lstrip("-").rstrip("/")).name != mod.name]
    if mod.builtin:
        return others if mod.name in DEFAULT_BUILTINS else others + [mod.name]
    return others + [str(mod.directory)]


def cmd_test(args: argparse.Namespace) -> int:
    from build_viewer import build
    from capture import CaptureSession
    from headless import ChromeError

    mod = load_mod(Path(args.mod), builtin=is_builtin(Path(args.mod)))
    fixture_path = mod.directory / "fixture.json"
    with tempfile.TemporaryDirectory(prefix="robo-render-modtest-") as temporary:
        work = Path(temporary)
        if fixture_path.is_file():
            spec = json.loads(fixture_path.read_text(encoding="utf-8"))
            base = fixture_path.parent
        else:
            spec = copy.deepcopy(FIXTURE)
            base = work
        spec["mods"] = fixture_entries(spec.get("mods", []), mod)
        if mod.style and not fixture_path.is_file():
            spec["style"] = mod.name
        source = base / f".robo-render-modtest-{os.getpid()}.json" if fixture_path.is_file() else work / "fixture.json"
        source.write_text(json.dumps(spec), encoding="utf-8")
        try:
            output = work / "viewer"
            build(source, output)
        finally:
            if fixture_path.is_file():
                source.unlink(missing_ok=True)
        with CaptureSession("cpu", timeout=60) as session:
            verdict: dict[str, Any] = {}
            try:
                verdict = session.open(output, size=(1280, 800))
                result = session.chrome.evaluate(EXERCISE) if verdict["ready"] else verdict
            except ChromeError as exc:
                result = {"diagnostics": [], "error": str(exc)}
            if args.screenshot:
                Path(args.screenshot).expanduser().resolve().write_bytes(session.chrome.capture())
            errors = list(session.chrome.errors)
    diagnostics = result.get("diagnostics", [])
    # The verdict after the exercise: a mod that fails while it runs has stopped the viewer since.
    ready = result.get("ready", verdict.get("ready"))
    failed = bool(errors or diagnostics or result.get("error") or not ready)
    report = {
        "status": "fail" if failed else "pass", "mod": mod.name,
        "fixture": "mod fixture.json" if fixture_path.is_file() else "built-in fixture",
        "ready": ready, "runtimeError": result.get("error"),
        "stack": result.get("mods"), "diagnostics": diagnostics, "consoleErrors": errors,
    }
    print(json.dumps(report, indent=2))
    return 1 if failed else 0


def cmd_list(args: argparse.Namespace) -> int:
    rows = []
    for directory in sorted(BUILTIN_DIR.iterdir()):
        if (directory / "mod.json").is_file():
            manifest = json.loads((directory / "mod.json").read_text(encoding="utf-8"))
            rows.append({"name": manifest["name"], "default": manifest["name"] in DEFAULT_BUILTINS, "description": manifest["description"]})
    user = user_mods_dir()
    user_mods = sorted(path.name for path in user.iterdir() if (path / "mod.json").is_file()) if user.is_dir() else []
    print(json.dumps({"builtin": rows, "userModsDir": str(user), "userMods": user_mods}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    validate = sub.add_parser("validate", help="Check a mod folder")
    validate.add_argument("mod")
    validate.set_defaults(handler=cmd_validate)
    test = sub.add_parser("test", help="Load a mod in headless Chrome against a fixture scene")
    test.add_argument("mod")
    test.add_argument("--screenshot", help="Also save a PNG of the fixture page")
    test.set_defaults(handler=cmd_test)
    listing = sub.add_parser("list", help="Show built-in and user mods")
    listing.set_defaults(handler=cmd_list)
    args = parser.parse_args(argv)
    return run_guarded(lambda: args.handler(args))


if __name__ == "__main__":
    raise SystemExit(main())
