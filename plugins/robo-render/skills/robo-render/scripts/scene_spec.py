#!/usr/bin/env python3
"""The spec compiler: a source spec and its mod stack become the emitted spec.

`prepare` loads a source spec, applies a fixed lens, resolves its mod stack and validates the
spec (and each compare panel's) once. `compile_spec` converts the assets, refuses a faces lens
whose asset has no face identity, packages what each mod's manifest declares,
lists the mod stack, and validates and privacy-checks the emitted spec once. `validate_spec`
checks either form on its own against a mod set: the resolved stack's, or the one the spec's
`mods` field implies.
"""

from __future__ import annotations

import copy
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import config_schema
import conversion
import mods as viewer_mods
import packagers
from config_schema import COLOR_RE, ID_RE
from errors import refuse
from frames import UNIT_SCALE, UP_AXES
from mods import BUILTIN_STYLES, CORE_SOURCE_KEYS, CORE_SPEC_KEYS, DEFAULT_STYLE, ModSet
from privacy import assert_no_source_paths, is_safe_relative


SCHEMA_VERSION = 1
LENSES = {"auto", "scene", "articulated", "faces", "compare"}
FORMATS = conversion.FORMATS
UNITS = set(UNIT_SCALE)
COORDINATE_SYSTEM = {"units": "m", "upAxis": "Y", "handedness": "right"}
# Frames by what a format's file says about them. A format whose standard fixes the frame states
# it; STL and OBJ state neither field and STEP no up axis, so the spec must; DAE and USD state
# theirs in the file's own metadata, read at conversion (conversion.py).
STANDARD_FRAME = {"glb": ("m", "Y"), "gltf": ("m", "Y"), "urdf": ("m", "Z")}
UNSTATED_FRAME = {"stl": ("units", "upAxis"), "obj": ("units", "upAxis"), "step": ("upAxis",), "stp": ("upAxis",)}
FRAME_FIELDS = {"units": "units", "upAxis": "up axis"}
FRAME_CHOICES = {"units": ", ".join(UNIT_SCALE), "upAxis": "X, Y or Z"}
EMITTED_MOD_KEYS = {"name", "api", "builtin", "style", "script", "tokens", "files"}
MOD_SCRIPT_RE = re.compile(r"^assets/mods/[a-z][a-z0-9-]*/[A-Za-z0-9_.-]+\.js$")
ASSET_SOURCE_KEYS = {
    "id", "path", "format", "units", "upAxis", "packageRoots", "pose", "layer",
    "visible", "primitive", "color", "opacity",
}
ASSET_EMITTED_KEYS = {
    "id", "kind", "uri", "format", "pose", "layer", "visible", "primitive", "color",
    "opacity", "urdf", "metadata", "normalization", "brep",
}


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        refuse("SOURCE_MISSING", "spec-load", f"Scene-spec does not exist: {path}")
    except json.JSONDecodeError as exc:
        refuse("SPEC_INVALID", "spec-load", f"Invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}")
    except UnicodeDecodeError:
        refuse("SPEC_INVALID", "spec-load", f"Scene-spec is not UTF-8 text: {path.name}")
    except OSError as exc:
        refuse("SOURCE_MISSING", "spec-load", f"Scene-spec cannot be read ({exc.strerror or type(exc).__name__}): {path.name}")
    if not isinstance(value, dict):
        refuse("SPEC_INVALID", "spec-load", "The scene-spec root must be an object.")
    return value


def _unknown(value: dict[str, Any], allowed: set[str], where: str) -> None:
    extra = sorted(set(value) - allowed)
    if extra:
        refuse("SPEC_INVALID", "validation", f"Unknown field(s) at {where}: {', '.join(extra)}")


def _identifier(value: Any, where: str) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        refuse("SPEC_INVALID", "validation", f"{where} must match {ID_RE.pattern}.")
    return value


def _finite(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        refuse("SPEC_INVALID", "validation", f"{where} must be a finite number.")
    return float(value)


def _boolean(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        refuse("SPEC_INVALID", "validation", f"{where} must be true or false, not {json.dumps(value)}.")
    return value


def _vec(value: Any, length: int, where: str) -> list[float]:
    if not isinstance(value, list) or len(value) != length:
        refuse("SPEC_INVALID", "validation", f"{where} must be an array of {length} numbers.")
    return [_finite(item, f"{where}[{index}]") for index, item in enumerate(value)]


def _pose(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {"position": [0.0, 0.0, 0.0], "quaternion": [0.0, 0.0, 0.0, 1.0], "scale": [1.0, 1.0, 1.0]}
    if not isinstance(value, dict):
        refuse("SPEC_INVALID", "validation", f"{where} must be an object.")
    _unknown(value, {"position", "quaternion", "euler", "scale"}, where)
    if "quaternion" in value and "euler" in value:
        refuse("SPEC_INVALID", "validation", f"{where} cannot contain both quaternion and euler.")
    out: dict[str, Any] = {"position": _vec(value.get("position", [0, 0, 0]), 3, f"{where}.position")}
    if "euler" in value:
        out["euler"] = _vec(value["euler"], 3, f"{where}.euler")
    else:
        quat = _vec(value.get("quaternion", [0, 0, 0, 1]), 4, f"{where}.quaternion")
        if sum(component * component for component in quat) < 1e-16:
            refuse("SPEC_INVALID", "validation", f"{where}.quaternion cannot be zero.")
        out["quaternion"] = quat
    scale = value.get("scale", [1, 1, 1])
    if isinstance(scale, (int, float)) and not isinstance(scale, bool):
        scale = [scale, scale, scale]
    out["scale"] = _vec(scale, 3, f"{where}.scale")
    if any(item == 0 for item in out["scale"]):
        refuse("SPEC_INVALID", "validation", f"{where}.scale components cannot be zero.")
    return out


def infer_format(asset: dict[str, Any]) -> str | None:
    explicit = asset.get("format")
    if isinstance(explicit, str):
        return explicit.lower().lstrip(".")
    path = asset.get("path") or asset.get("uri")
    if isinstance(path, str):
        return Path(path.split("?", 1)[0]).suffix.lower().lstrip(".")
    return None


def default_lens(spec: dict[str, Any]) -> str:
    if spec.get("compare") or spec.get("panels"):
        return "compare"
    formats = {infer_format(asset) for asset in spec.get("assets", [])}
    if "urdf" in formats:
        return "articulated"
    return "scene"


def _positive(value: Any, where: str) -> float:
    number = _finite(value, where)
    if number <= 0:
        refuse("SPEC_INVALID", "validation", f"{where} must be greater than zero.")
    return number


def _validate_primitive(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        refuse("SPEC_INVALID", "validation", f"{where} must be an object.")
    kind = value.get("type")
    if kind == "box":
        _unknown(value, {"type", "size"}, where)
        size = _vec(value.get("size"), 3, f"{where}.size")
        for axis, extent in zip("xyz", size):
            _positive(extent, f"{where}.size.{axis}")
        return {"type": kind, "size": size}
    if kind == "sphere":
        _unknown(value, {"type", "radius"}, where)
        return {"type": kind, "radius": _positive(value.get("radius"), f"{where}.radius")}
    if kind == "cylinder":
        _unknown(value, {"type", "radius", "height"}, where)
        return {
            "type": kind,
            "radius": _positive(value.get("radius"), f"{where}.radius"),
            "height": _positive(value.get("height"), f"{where}.height"),
        }
    refuse("SPEC_INVALID", "validation", f"{where}.type must be box, sphere, or cylinder.")


def _validate_asset(asset: Any, index: int, emitted: bool, source: Path | None = None) -> dict[str, Any]:
    where = f"assets[{index}]"
    if not isinstance(asset, dict):
        refuse("SPEC_INVALID", "validation", f"{where} must be an object.")
    _unknown(asset, ASSET_EMITTED_KEYS if emitted else ASSET_SOURCE_KEYS, where)
    out = copy.deepcopy(asset)
    out["id"] = _identifier(asset.get("id"), f"{where}.id")
    out["pose"] = _pose(asset.get("pose"), f"{where}.pose")
    out["visible"] = _boolean(asset.get("visible", True), f"{where}.visible")
    out["layer"] = _identifier(asset.get("layer", "visual"), f"{where}.layer")
    if "color" in asset:
        if not isinstance(asset["color"], str) or not COLOR_RE.fullmatch(asset["color"]):
            refuse("SPEC_INVALID", "validation", f"{where}.color must be a CSS hex color.")
    if "opacity" in asset:
        opacity = _finite(asset["opacity"], f"{where}.opacity")
        if not 0 <= opacity <= 1:
            refuse("SPEC_INVALID", "validation", f"{where}.opacity must be from 0 to 1.")
        out["opacity"] = opacity
    has_primitive = "primitive" in asset
    if has_primitive:
        out["primitive"] = _validate_primitive(asset["primitive"], f"{where}.primitive")
    if emitted:
        kind = asset.get("kind")
        if kind not in {"primitive", "glb", "urdf"}:
            refuse("SPEC_INVALID", "validation", f"{where}.kind must be primitive, glb, or urdf.")
        if kind == "primitive" and not has_primitive:
            refuse("SPEC_INVALID", "validation", f"{where} is missing primitive data.")
        if kind == "glb":
            if not is_safe_relative(asset.get("uri")):
                refuse("SPEC_INVALID", "validation", f"{where}.uri must be a safe relative path.")
        if kind == "urdf" and not isinstance(asset.get("urdf"), str):
            refuse("SPEC_INVALID", "validation", f"{where}.urdf must contain rewritten XML text.")
        return out
    has_path = isinstance(asset.get("path"), str) and bool(asset.get("path"))
    if has_primitive == has_path:
        refuse("SPEC_INVALID", "validation", f"{where} must contain exactly one of path or primitive.")
    if has_path:
        fmt = infer_format(asset)
        if fmt not in FORMATS:
            refuse("FORMAT_UNSUPPORTED", "validation", f"Unsupported or ambiguous format for {where}: {fmt!r}.")
        out["format"] = fmt
        if "units" in asset and asset["units"] not in UNITS:
            refuse("SPEC_INVALID", "validation", f"{where}.units must be one of {sorted(UNITS)}.")
        if "upAxis" in asset and asset["upAxis"] not in UP_AXES:
            refuse("SPEC_INVALID", "validation", f"{where}.upAxis must be X, Y, or Z.")
        missing = [key for key in UNSTATED_FRAME.get(fmt, ()) if key not in asset]
        if missing:
            # The evidence to choose from: the geometry's extents as the file stores them.
            evidence = ""
            if source is not None and fmt in {"stl", "obj"}:
                path = Path(asset["path"]).expanduser()
                path = path if path.is_absolute() else source.parent / path
                evidence = " " + (conversion.raw_extents(path, fmt) if path.is_file() else f"{asset['path']} does not exist.")
            spec_name = f" of {source.name}" if source is not None else ""
            refuse("FRAME_UNDECLARED", "validation",
                   f"{where}{spec_name} ({out['id']!r}, {Path(asset['path']).name}) is {fmt.upper()}, which does not state "
                   f"its {' or '.join(FRAME_FIELDS[key] for key in missing)}.{evidence}",
                   f"Set {' and '.join(f'{where}.{key} ({FRAME_CHOICES[key]})' for key in missing)} in the spec{spec_name}.")
        # A format whose standard fixes its frame (glTF, URDF) is in that frame unless the author
        # declares that this file was written in another; DAE, USD and STEP state theirs in the file.
        for key, value in zip(("units", "upAxis"), STANDARD_FRAME.get(fmt, ())):
            out.setdefault(key, value)
        if fmt != "urdf" and "packageRoots" in asset:
            refuse("SPEC_INVALID", "validation", f"{where}.packageRoots is valid only for URDF.")
        if "packageRoots" in asset:
            roots = asset["packageRoots"]
            if not isinstance(roots, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in roots.items()):
                refuse("SPEC_INVALID", "validation", f"{where}.packageRoots must map package names to paths.")
    return out


def _validate_animations(value: Any, asset_ids: set[str]) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        refuse("SPEC_INVALID", "validation", "animations must be an array of asset pose tracks.")
    tracks = []
    targets: set[str] = set()
    for track_index, track in enumerate(value):
        where = f"animations[{track_index}]"
        if not isinstance(track, dict):
            refuse("SPEC_INVALID", "validation", f"{where} must be an object.")
        _unknown(track, {"target", "keys", "delay", "easing"}, where)
        target = track.get("target")
        if not isinstance(target, str) or target not in asset_ids:
            refuse("SPEC_INVALID", "validation", f"{where}.target must be the ID of an asset in this scene.")
        if target in targets:
            refuse("SPEC_INVALID", "validation", f"Only one animation track may target asset {target!r}.")
        targets.add(target)
        delay = _finite(track.get("delay", 0), f"{where}.delay")
        if delay < 0:
            refuse("SPEC_INVALID", "validation", f"{where}.delay cannot be negative.")
        easing = track.get("easing", "linear")
        if easing not in {"linear", "easeInOut"}:
            refuse("SPEC_INVALID", "validation", f"{where}.easing must be linear or easeInOut.")
        source_keys = track.get("keys")
        if not isinstance(source_keys, list) or not source_keys:
            refuse("SPEC_INVALID", "validation", f"{where}.keys must be a non-empty array.")
        keys = []
        previous_t = -1.0
        for key_index, key in enumerate(source_keys):
            key_where = f"{where}.keys[{key_index}]"
            if not isinstance(key, dict):
                refuse("SPEC_INVALID", "validation", f"{key_where} must be an object.")
            _unknown(key, {"t", "position", "quaternion"}, key_where)
            t = _finite(key.get("t"), f"{key_where}.t")
            if t < 0 or t <= previous_t:
                refuse("SPEC_INVALID", "validation", f"{key_where}.t must be non-negative and strictly increasing.")
            if "position" not in key and "quaternion" not in key:
                refuse("SPEC_INVALID", "validation", f"{key_where} must set position, quaternion, or both.")
            normalized: dict[str, Any] = {"t": t}
            if "position" in key:
                normalized["position"] = _vec(key["position"], 3, f"{key_where}.position")
            if "quaternion" in key:
                quaternion = _vec(key["quaternion"], 4, f"{key_where}.quaternion")
                length = math.sqrt(sum(component * component for component in quaternion))
                if length < 1e-8:
                    refuse("SPEC_INVALID", "validation", f"{key_where}.quaternion cannot be zero.")
                normalized["quaternion"] = [component / length for component in quaternion]
            keys.append(normalized)
            previous_t = t
        tracks.append({"target": target, "delay": delay, "easing": easing, "keys": keys})
    return tracks


def _validate_joint_animations(value: Any) -> list[dict[str, Any]]:
    """Named URDF joint tracks: keyed positions, or a constant rate over a duration."""
    if not isinstance(value, list) or not value:
        refuse("SPEC_INVALID", "validation", "jointAnimations must be a non-empty array.")
    tracks: list[dict[str, Any]] = []
    joints: set[str] = set()
    for track_index, track in enumerate(value):
        where = f"jointAnimations[{track_index}]"
        if not isinstance(track, dict):
            refuse("SPEC_INVALID", "validation", f"{where} must be an object.")
        mode = track.get("mode")
        if mode not in {"position", "rate"}:
            refuse("SPEC_INVALID", "validation", f"{where}.mode must be position or rate.")
        allowed = {"joint", "mode", "delay", "rate", "duration", "start"} if mode == "rate" else {"joint", "mode", "delay", "easing", "keys"}
        _unknown(track, allowed, where)
        joint = track.get("joint")
        if not isinstance(joint, str) or not joint:
            refuse("SPEC_INVALID", "validation", f"{where}.joint must be a non-empty URDF joint name.")
        if joint in joints:
            refuse("SPEC_INVALID", "validation", f"Only one joint-animation track may target {joint!r}.")
        joints.add(joint)
        delay = _finite(track.get("delay", 0), f"{where}.delay")
        if delay < 0:
            refuse("SPEC_INVALID", "validation", f"{where}.delay cannot be negative.")
        if mode == "rate":
            rate = _finite(track.get("rate"), f"{where}.rate")
            duration = _finite(track.get("duration"), f"{where}.duration")
            if rate == 0:
                refuse("SPEC_INVALID", "validation", f"{where}.rate cannot be zero.")
            if duration <= 0:
                refuse("SPEC_INVALID", "validation", f"{where}.duration must be positive.")
            normalized: dict[str, Any] = {"joint": joint, "mode": mode, "delay": delay, "rate": rate, "duration": duration}
            if "start" in track:
                normalized["start"] = _finite(track["start"], f"{where}.start")
            tracks.append(normalized)
            continue
        easing = track.get("easing", "linear")
        if easing not in {"linear", "easeInOut"}:
            refuse("SPEC_INVALID", "validation", f"{where}.easing must be linear or easeInOut.")
        source_keys = track.get("keys")
        if not isinstance(source_keys, list) or len(source_keys) < 2:
            refuse("SPEC_INVALID", "validation", f"{where}.keys must contain at least two position keys.")
        keys: list[dict[str, float]] = []
        previous_t = -1.0
        for key_index, key in enumerate(source_keys):
            key_where = f"{where}.keys[{key_index}]"
            if not isinstance(key, dict):
                refuse("SPEC_INVALID", "validation", f"{key_where} must be an object.")
            _unknown(key, {"t", "value"}, key_where)
            t = _finite(key.get("t"), f"{key_where}.t")
            if t < 0 or t <= previous_t:
                refuse("SPEC_INVALID", "validation", f"{key_where}.t must be non-negative and strictly increasing.")
            keys.append({"t": t, "value": _finite(key.get("value"), f"{key_where}.value")})
            previous_t = t
        if keys[0]["t"] != 0:
            refuse("SPEC_INVALID", "validation", f"{where}.keys[0].t must be zero, so every time has a defined value.")
        tracks.append({"joint": joint, "mode": mode, "delay": delay, "easing": easing, "keys": keys})
    return tracks


def _validate_frame_overlays(value: Any) -> list[dict[str, Any]]:
    """Validate source-labelled scene-frame transforms for browser realization."""
    if not isinstance(value, list):
        refuse("SPEC_INVALID", "validation", "frameOverlays must be an array.")
    overlays: list[dict[str, Any]] = []
    overlay_ids: set[str] = set()
    authority_kinds = {"live_tf", "recorded_tf", "recorded_pose", "usd_prim", "declared_graph"}
    clocks = {"static", "simulation_time", "recorded_time", "wall_time"}
    for overlay_index, overlay in enumerate(value):
        where = f"frameOverlays[{overlay_index}]"
        if not isinstance(overlay, dict):
            refuse("SPEC_INVALID", "validation", f"{where} must be an object.")
        _unknown(overlay, {"id", "label", "authority", "samplingClock", "axisLength", "lineWidth", "visible", "frames"}, where)
        overlay_id = _identifier(overlay.get("id"), f"{where}.id")
        if overlay_id in overlay_ids:
            refuse("SPEC_INVALID", "validation", f"Duplicate frame overlay ID: {overlay_id}")
        overlay_ids.add(overlay_id)
        authority = overlay.get("authority")
        if not isinstance(authority, dict):
            refuse("SPEC_INVALID", "validation", f"{where}.authority must be an object.")
        _unknown(authority, {"kind", "reference"}, f"{where}.authority")
        kind = authority.get("kind")
        if kind not in authority_kinds:
            refuse("SPEC_INVALID", "validation", f"{where}.authority.kind must be one of {sorted(authority_kinds)}.")
        reference = _identifier(authority.get("reference"), f"{where}.authority.reference")
        clock = overlay.get("samplingClock")
        if clock not in clocks:
            refuse("SPEC_INVALID", "validation", f"{where}.samplingClock must be one of {sorted(clocks)}.")
        axis_length = _finite(overlay.get("axisLength", 0.08), f"{where}.axisLength")
        line_width = _finite(overlay.get("lineWidth", 0.004), f"{where}.lineWidth")
        if axis_length <= 0 or line_width <= 0 or line_width >= axis_length:
            refuse("SPEC_INVALID", "validation", f"{where} requires 0 < lineWidth < axisLength.")
        frames = overlay.get("frames")
        if not isinstance(frames, list) or not frames:
            refuse("SPEC_INVALID", "validation", f"{where}.frames must be a non-empty array.")
        normalized_frames: list[dict[str, Any]] = []
        frame_ids: set[str] = set()
        for frame_index, frame in enumerate(frames):
            frame_where = f"{where}.frames[{frame_index}]"
            if not isinstance(frame, dict):
                refuse("SPEC_INVALID", "validation", f"{frame_where} must be an object.")
            _unknown(frame, {"id", "label", "parent", "samples"}, frame_where)
            frame_id = _identifier(frame.get("id"), f"{frame_where}.id")
            if frame_id in frame_ids:
                refuse("SPEC_INVALID", "validation", f"Duplicate frame ID in {overlay_id}: {frame_id}")
            frame_ids.add(frame_id)
            parent = frame.get("parent")
            if parent is not None:
                parent = _identifier(parent, f"{frame_where}.parent")
                if parent == frame_id:
                    refuse("SPEC_INVALID", "validation", f"{frame_where}.parent cannot name itself.")
            samples = frame.get("samples")
            if not isinstance(samples, list) or not samples:
                refuse("SPEC_INVALID", "validation", f"{frame_where}.samples must be a non-empty array.")
            normalized_samples: list[dict[str, Any]] = []
            previous_t = -1.0
            for sample_index, sample in enumerate(samples):
                sample_where = f"{frame_where}.samples[{sample_index}]"
                if not isinstance(sample, dict):
                    refuse("SPEC_INVALID", "validation", f"{sample_where} must be an object.")
                _unknown(sample, {"t", "position", "quaternion"}, sample_where)
                t = _finite(sample.get("t"), f"{sample_where}.t")
                if t < 0 or t <= previous_t:
                    refuse("SPEC_INVALID", "validation", f"{sample_where}.t must be non-negative and strictly increasing.")
                pose = _pose({"position": sample.get("position", [0, 0, 0]), "quaternion": sample.get("quaternion", [0, 0, 0, 1])}, sample_where)
                normalized_samples.append({"t": t, "position": pose["position"], "quaternion": pose["quaternion"]})
                previous_t = t
            if clock == "static" and (len(normalized_samples) != 1 or normalized_samples[0]["t"] != 0):
                refuse("SPEC_INVALID", "validation", f"{frame_where} on the static clock requires exactly one t=0 sample.")
            normalized_frame = {"id": frame_id, "label": str(frame.get("label", frame_id)), "samples": normalized_samples}
            if parent is not None:
                normalized_frame["parent"] = parent
            normalized_frames.append(normalized_frame)
        overlays.append({
            "id": overlay_id, "label": str(overlay.get("label", overlay_id)),
            "authority": {"kind": kind, "reference": reference}, "samplingClock": clock,
            "axisLength": axis_length, "lineWidth": line_width,
            "visible": _boolean(overlay.get("visible", True), f"{where}.visible"), "frames": normalized_frames,
        })
    return overlays


def _validate_emitted_mods(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        refuse("SPEC_INVALID", "validation", "Emitted mods must be an array.")
    names: set[str] = set()
    for index, item in enumerate(value):
        where = f"mods[{index}]"
        if not isinstance(item, dict):
            refuse("SPEC_INVALID", "validation", f"{where} must be an object.")
        _unknown(item, EMITTED_MOD_KEYS, where)
        name = item.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[a-z][a-z0-9-]*", name) or name in names:
            refuse("SPEC_INVALID", "validation", f"{where}.name must be a unique mod name.")
        names.add(name)
        if item.get("api") != 1:
            refuse("SPEC_INVALID", "validation", f"{where}.api must be 1.")
        if "tokens" in item and (not item.get("style") or not isinstance(item["tokens"], dict)):
            refuse("SPEC_INVALID", "validation", f"{where}.tokens belongs to a style: an object of token groups.")
        if item.get("style") and "tokens" not in item:
            refuse("SPEC_INVALID", "validation", f"{where} is a style without its tokens.")
        files = item.get("files", [])
        if not isinstance(files, list) or not all(is_safe_relative(path) for path in files):
            refuse("SPEC_INVALID", "validation", f"{where}.files must be paths relative to the mod's folder.")
        script = item.get("script")
        if script is None and item.get("style"):
            continue   # a style that is tokens alone
        if not isinstance(script, str) or not MOD_SCRIPT_RE.fullmatch(script) or f"/{name}/" not in script:
            refuse("SPEC_INVALID", "validation", f"{where}.script must be assets/mods/{name}/<module>.js.")
    return value


def validate_spec(spec: dict[str, Any], *, emitted: bool = False, mods: ModSet | None = None,
                  source: Path | None = None) -> dict[str, Any]:
    """Validate a spec in its source or emitted form against a mod set and return it normalized.

    A top-level key outside the core spec must name a loaded mod; each loaded mod's key is checked
    against that mod's config schema for the form and gains the schema's defaults. `style` must
    name a loaded style mod. `mods` defaults to the set the spec's own `mods` field implies.
    `source`, the spec's file, locates its relative asset paths for the evidence a refusal carries.
    """
    if not isinstance(spec, dict):
        refuse("SPEC_INVALID", "validation", "The scene-spec root must be an object.")
    mods = viewer_mods.implied(spec, emitted=emitted) if mods is None else mods
    extra = sorted(set(spec) - (CORE_SPEC_KEYS if emitted else CORE_SOURCE_KEYS) - mods.names)
    if extra:
        refuse("SPEC_INVALID", "validation", f"Unknown field(s) at root: {', '.join(extra)}",
               "A top-level key outside the core spec must be the name of a loaded mod (its config).")
    if emitted and "mods" in spec:
        _validate_emitted_mods(spec["mods"])
    schema_version = spec.get("schemaVersion")
    if type(schema_version) is not int or schema_version != SCHEMA_VERSION:
        refuse("SPEC_INVALID", "validation", f"schemaVersion is {schema_version!r}; it must be the integer {SCHEMA_VERSION}.",
               f'Set "schemaVersion": {SCHEMA_VERSION}.')
    out = copy.deepcopy(spec)
    out["schemaVersion"] = SCHEMA_VERSION
    out["title"] = str(spec.get("title", "3D showing"))
    out["description"] = str(spec.get("description", ""))
    style = spec.get("style", DEFAULT_STYLE)
    if style not in mods.styles:
        remedy = (f'The spec disables the built-in style {style}: drop "-{style}" from mods, or name another style.'
                  if style in BUILTIN_STYLES and style not in mods.names
                  else f"Loaded styles: {', '.join(sorted(mods.styles)) or 'none'}.")
        refuse("SPEC_INVALID", "validation", f"style {style!r} names no loaded style mod.", remedy)
    out["style"] = style
    lens = spec.get("lens", "auto")
    if lens not in LENSES:
        refuse("SPEC_INVALID", "validation", f"lens must be one of {sorted(LENSES)}.")
    assets = [_validate_asset(asset, index, emitted, source) for index, asset in enumerate(spec.get("assets", []))]
    asset_ids = [asset["id"] for asset in assets]
    if len(asset_ids) != len(set(asset_ids)):
        refuse("SPEC_INVALID", "validation", "Asset IDs must be unique.")
    out["assets"] = assets
    has_compare = "panels" in spec if emitted else "compare" in spec
    routed = default_lens(spec) if lens == "auto" else lens
    if has_compare and routed != "compare":
        refuse("SPEC_INVALID", "validation", "A compare spec must use the compare lens.")
    if routed == "compare" and not has_compare:
        refuse("SPEC_INVALID", "validation", "The compare lens requires exactly two nested specs.")
    formats = [infer_format(asset) for asset in assets]
    if routed == "articulated" and (len(assets) != 1 or formats != ["urdf"]):
        if emitted and len(assets) == 1 and assets[0].get("kind") == "urdf":
            pass
        else:
            refuse("SPEC_INVALID", "validation", "The articulated lens requires exactly one URDF asset.")
    if routed == "faces" and len(assets) != 1:
        refuse("SPEC_INVALID", "validation", "The faces lens requires exactly one STEP or B-rep GLB asset.")
    if routed == "scene" and "urdf" in formats:
        refuse("SPEC_INVALID", "validation", "URDF must use the articulated lens.")
    out["lens"] = routed
    if "animations" in spec and routed in {"faces", "articulated"}:
        remedy = "Animate named URDF joints with jointAnimations; a robot takes no whole-asset pose track." if routed == "articulated" else "Use the scene lens for animated assets; the faces lens is an inspection lens."
        refuse("LENS_FEATURE_UNSUPPORTED", "validation", f"The {routed} lens does not support animations.", remedy)
    if routed == "compare" and not emitted:
        # The compare root draws nothing itself: each panel's spec holds its scene.
        for key in ("assets", "frameOverlays", "jointValues", "animations"):
            if key in spec:
                refuse("SPEC_INVALID", "validation", f"A compare root cannot set {key}; the root draws no scene of its own.",
                       f"Put {key} in each compare panel's nested scene-spec.")
    if routed == "scene":
        out["animations"] = _validate_animations(spec.get("animations", []), set(asset_ids))
    if "jointAnimations" in spec:
        if routed != "articulated":
            refuse("JOINT_ANIMATION_UNSUPPORTED", "validation", "jointAnimations needs the articulated lens.",
                   "Use one URDF asset with lens articulated; animate other assets with animations.")
        out["jointAnimations"] = _validate_joint_animations(spec["jointAnimations"])
    out["frameOverlays"] = _validate_frame_overlays(spec.get("frameOverlays", []))
    if emitted:
        cs = spec.get("coordinateSystem")
        if cs != COORDINATE_SYSTEM:
            refuse("SPEC_INVALID", "validation", "Emitted coordinateSystem must be right-handed, Y-up, meters.")
        if spec.get("compiled") is not True:
            refuse("SPEC_INVALID", "validation", "Emitted specs must set compiled=true.")
    else:
        cs = spec.get("coordinateSystem", COORDINATE_SYSTEM)
        if not isinstance(cs, dict) or set(cs) - {"units", "upAxis", "handedness"}:
            refuse("SPEC_INVALID", "validation", "coordinateSystem has unknown fields.")
        if cs.get("units", "m") != "m" or cs.get("upAxis", "Y") != "Y" or cs.get("handedness", "right") != "right":
            refuse("SPEC_INVALID", "validation", "The scene world must be right-handed, Y-up, meters; declare source conventions per asset.")
    out["coordinateSystem"] = dict(COORDINATE_SYSTEM)
    for name in sorted(mods.names & set(mods.schemas)):
        value = config_schema.apply(spec, name, mods.schemas[name], asset_ids=set(asset_ids), owner=name)
        if value is None:
            out.pop(name, None)
        else:
            out[name] = value
    joints = spec.get("jointValues", {})
    if not isinstance(joints, dict):
        refuse("SPEC_INVALID", "validation", "jointValues must be an object.")
    for name, value in joints.items():
        if not isinstance(name, str) or not name:
            refuse("SPEC_INVALID", "validation", "jointValues keys must be non-empty strings.")
        values = value if isinstance(value, list) else [value]
        for index, component in enumerate(values):
            _finite(component, f"jointValues.{name}[{index}]")
    out["jointValues"] = copy.deepcopy(joints)
    if emitted and has_compare:
        panels = spec.get("panels")
        if not isinstance(panels, list) or len(panels) != 2:
            refuse("SPEC_INVALID", "validation", "Emitted compare specs require exactly two panels.")
        normalized_panels = []
        for index, panel in enumerate(panels):
            if not isinstance(panel, dict) or set(panel) != {"id", "title", "scene"}:
                refuse("SPEC_INVALID", "validation", f"panels[{index}] must contain only id, title, and scene.")
            normalized_panels.append({
                "id": _identifier(panel["id"], f"panels[{index}].id"),
                "title": str(panel["title"]),
                "scene": validate_spec(panel["scene"], emitted=True, mods=mods),
            })
        if len({panel["id"] for panel in normalized_panels}) != 2:
            refuse("SPEC_INVALID", "validation", "Compare panel IDs must be unique.")
        out["panels"] = normalized_panels
    elif not emitted and has_compare:
        compare = spec.get("compare")
        if not isinstance(compare, list) or len(compare) != 2:
            refuse("SPEC_INVALID", "validation", "compare must contain exactly two nested specs.")
        panel_ids = set()
        for index, panel in enumerate(compare):
            if not isinstance(panel, dict):
                refuse("SPEC_INVALID", "validation", f"compare[{index}] must be an object.")
            _unknown(panel, {"id", "title", "spec"}, f"compare[{index}]")
            panel_id = _identifier(panel.get("id"), f"compare[{index}].id")
            if panel_id in panel_ids:
                refuse("SPEC_INVALID", "validation", "Compare panel IDs must be unique.")
            panel_ids.add(panel_id)
            if not isinstance(panel.get("spec"), str) or not panel["spec"]:
                refuse("SPEC_INVALID", "validation", f"compare[{index}].spec must be a path string.")
    return out


# ---------------------------------------------------------------------------- compiling


@dataclass
class Scene:
    """A validated source scene: the spec, the file it came from, and whether its lens was automatic."""

    spec: dict[str, Any]
    path: Path


@dataclass
class Prepared:
    """A source spec ready to compile: validated once (each compare panel too), with its mod stack."""

    root: Scene
    stack: list[viewer_mods.Mod]
    panels: list[tuple[str, str, Scene]] = field(default_factory=list)   # (id, title, scene)

    @property
    def title(self) -> str:
        return self.root.spec["title"]


def prepare(path: Path, lens: str | None = None) -> Prepared:
    """Load a source spec, fix its lens to `lens` when given, resolve its mod stack and validate it once."""
    path = Path(path).expanduser().resolve()
    source = load_json(path)
    if lens:
        existing = source.get("lens", "auto")
        if existing not in {"auto", lens}:
            refuse("SPEC_INVALID", "lens-builder", f"Spec requests lens {existing!r}, not {lens!r}.")
        source = {**source, "lens": lens}
    stack = viewer_mods.resolve(source, path.parent)
    mods = ModSet.of(stack)
    prepared = Prepared(Scene(validate_spec(source, mods=mods, source=path), path), stack)
    if prepared.root.spec["lens"] != "compare":
        return prepared
    for entry in prepared.root.spec["compare"]:
        nested_path = Path(entry["spec"]).expanduser()
        if not nested_path.is_absolute():
            nested_path = path.parent / nested_path
        nested_path = nested_path.resolve()
        nested = load_json(nested_path)
        if "mods" in nested:
            refuse("SPEC_INVALID", "compare-builder", f"Compare panel {entry['id']} lists mods.",
                   "List mods once, on the compare root; panels may carry config for those mods.")
        scene = Scene(validate_spec(nested, mods=mods, source=nested_path), nested_path)
        if scene.spec["lens"] == "compare":
            refuse("SPEC_INVALID", "compare-builder", "Nested compare specs are not supported.")
        prepared.panels.append((entry["id"], str(entry.get("title", entry["id"])), scene))
    return prepared


def compile_spec(prepared: Prepared, output_assets: Path) -> dict[str, Any]:
    """The emitted spec, with every asset, packaged file and mod written under `output_assets`."""
    spec, stack = prepared.root.spec, prepared.stack
    if spec["lens"] == "compare":
        for mod in stack:
            for name in packagers.needs_assets(mod.package, spec.get(mod.name)):
                refuse("SPEC_INVALID", "compare-builder",
                       f"A compare root sets {mod.name}.{name}, which the build packages against a scene's assets.",
                       f"Set {mod.name}.{name} in each panel's spec.")
        panels = [{"id": panel_id, "title": title, "scene": _compile_scene(scene, output_assets, f"scene-{panel_id}", stack)}
                  for panel_id, title, scene in prepared.panels]
        emitted = {
            "schemaVersion": spec["schemaVersion"], "compiled": True, "title": spec["title"],
            "description": spec["description"], "lens": "compare", "style": spec["style"],
            "coordinateSystem": dict(COORDINATE_SYSTEM), "assets": [], "jointValues": {}, "frameOverlays": [],
            "panels": panels, "normalization": {"assets": {}},
            "diagnostics": [note for panel in panels for note in panel["scene"]["diagnostics"]],
            **_mod_configs(spec, stack),
        }
    else:
        emitted = _compile_scene(prepared.root, output_assets, "scene", stack)
    loaded = _loaded_stack(prepared)
    emitted["mods"] = viewer_mods.package(loaded, output_assets)
    emitted = validate_spec(emitted, emitted=True, mods=ModSet.of(loaded, emitted=True))
    assert_no_source_paths(emitted)
    return emitted


def _loaded_stack(prepared: Prepared) -> list[viewer_mods.Mod]:
    """The stack the page loads: the resolved one without the built-in styles no scene selects."""
    selected = {prepared.root.spec.get("style", DEFAULT_STYLE),
                *(scene.spec.get("style", DEFAULT_STYLE) for _, _, scene in prepared.panels)}
    return [mod for mod in prepared.stack if not (mod.builtin and mod.style and mod.name not in selected)]


def _compile_scene(scene: Scene, output_assets: Path, prefix: str, stack: list[viewer_mods.Mod]) -> dict[str, Any]:
    """One validated source scene in its emitted form (validated, with the rest, by `compile_spec`)."""
    spec, base = scene.spec, scene.path.parent
    assets: list[dict[str, Any]] = []
    diagnostics: list[dict[str, str]] = []
    for index, asset in enumerate(spec["assets"]):
        converted, notes = conversion.convert_asset(asset, base, output_assets, prefix=prefix,
                                                    location=(f"assets[{index}]", scene.path.name))
        assets.append(converted)
        diagnostics.extend(notes)
    lens = spec["lens"]
    if lens == "faces" and not (len(assets) == 1 and assets[0].get("brep", {}).get("records")):
        refuse("BREP_METADATA_MISSING", "faces-builder",
               "The faces lens needs one asset with B-rep face identity (TM_brep_faces on every triangle).",
               "Use a STEP source (robo-render converts it with face identity) or a GLB that carries TM_brep_faces.")
    emitted = {
        "schemaVersion": spec["schemaVersion"], "compiled": True, "title": spec["title"],
        "description": spec["description"], "lens": lens, "style": spec["style"],
        "coordinateSystem": dict(COORDINATE_SYSTEM), "assets": assets,
        "jointValues": copy.deepcopy(spec["jointValues"]), "frameOverlays": copy.deepcopy(spec["frameOverlays"]),
        "normalization": {"assets": {asset["id"]: asset["normalization"] for asset in assets}},
        "diagnostics": diagnostics,
    }
    if "animations" in spec:
        emitted["animations"] = copy.deepcopy(spec["animations"])
    if "jointAnimations" in spec:
        _check_joint_tracks(spec["jointAnimations"], assets[0].get("metadata", {}).get("joints", []))
        emitted["jointAnimations"] = copy.deepcopy(spec["jointAnimations"])
    configs = _mod_configs(spec, stack)
    sources = {asset["id"]: (base / Path(asset["path"]).expanduser()).resolve()
               for asset in spec["assets"] if isinstance(asset.get("path"), str)}
    for mod in stack:
        if mod.package and mod.name in configs:
            ctx = packagers.Context(base, output_assets, prefix, mod.name, assets, sources)
            configs[mod.name], notes = packagers.run(mod.package, configs[mod.name], ctx)
            diagnostics.extend(notes)
    emitted.update(configs)
    if lens == "scene":
        emitted.setdefault("animations", [])    # a scene's emitted spec always carries its tracks, empty when it has none
    return emitted


def _mod_configs(spec: dict[str, Any], stack: list[viewer_mods.Mod]) -> dict[str, Any]:
    """Each loaded mod's own config block, carried into the emitted spec under the mod's name."""
    names = {mod.name for mod in stack}
    return {name: copy.deepcopy(spec[name]) for name in sorted(names) if name in spec and name not in CORE_SOURCE_KEYS}


def _check_joint_tracks(tracks: list[dict[str, Any]], joints: list[dict[str, Any]]) -> None:
    """Every joint track names a scalar, independently driven joint of the URDF and stays in its limits."""
    by_name = {joint["name"]: joint for joint in joints}
    stage = "articulated-builder"
    for track in tracks:
        name = track["joint"]
        joint = by_name.get(name)
        if joint is None:
            refuse("JOINT_TARGET_NOT_FOUND", stage, f"Joint animation target {name!r} does not exist in the URDF.",
                   f"Joints: {', '.join(sorted(by_name)) or 'none'}.")
        if joint["type"] == "fixed" or "mimic" in joint:
            refuse("JOINT_ANIMATION_UNSUPPORTED", stage, f"Joint {name!r} is fixed or follows another joint and cannot own a track.",
                   "Animate the independent joint that drives it.")
        if joint["type"] not in {"continuous", "revolute", "prismatic"}:
            refuse("JOINT_ANIMATION_UNSUPPORTED", stage, f"Joint {name!r} has non-scalar type {joint['type']!r}.",
                   "Animate a continuous, revolute or prismatic joint.")
        if track["mode"] == "rate" and joint["type"] != "continuous":
            refuse("JOINT_ANIMATION_UNSUPPORTED", stage, f"A rate track needs a continuous joint; {name!r} is {joint['type']!r}.",
                   "Use a position track within the joint's limits.")
        if track["mode"] == "position" and joint["type"] in {"revolute", "prismatic"}:
            limit = joint.get("limit")
            if not limit:
                refuse("JOINT_ANIMATION_UNSUPPORTED", stage, f"Joint {name!r} has no URDF limit to check its track against.",
                       "Author the joint's lower and upper limits.")
            if any(key["value"] < limit["lower"] or key["value"] > limit["upper"] for key in track["keys"]):
                refuse("JOINT_LIMIT_EXCEEDED", stage, f"The track for {name!r} leaves [{limit['lower']}, {limit['upper']}].",
                       "Keep every key value within the URDF joint limits.")
