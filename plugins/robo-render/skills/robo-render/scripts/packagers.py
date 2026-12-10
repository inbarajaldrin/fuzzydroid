#!/usr/bin/env python3
"""Mod packaging: the config fields a mod's manifest says the build carries into the output.

A mod declares `"package": {"<field>": "<kind>"}` in mod.json. The field is a property of the
mod's config object (its schema.json); the kind is one the core provides, so no mod ships code
that runs at build time:

- `file`: the field names a file by a path relative to the spec that stays inside the spec's
  folder. The build copies it to `assets/files/<scene>/<mod>/<field>/<name>` and writes that path
  in the field.
- `measurement-document`: the field names a fact sheet. The build validates it, copies it and its
  resources, binds its subjects to the scene's converted assets, and writes `document`, `sha256`,
  `schemaVersion`, `resolved` and `placementTolerance` in the field's place (references/measurements.md). It needs a
  scene's assets, so a compare root cannot set it.

The config schema in schema.json is the source shape; `emitted_schema` derives the emitted shape
from it, so a field the build writes is refused in a source spec by the schema itself.
"""

from __future__ import annotations

import copy
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import measurements
from errors import refuse
from privacy import contained

Note = dict[str, str]
_FOLDER_RE = r"[A-Za-z0-9_.-]+"


@dataclass(frozen=True)
class Context:
    """One scene's packaging: where its spec lives, where the output goes, what it converted."""

    spec_dir: Path
    output_assets: Path
    prefix: str
    mod: str
    assets: list[dict[str, Any]]
    sources: dict[str, Path]

    @property
    def folder(self) -> str:
        return "".join(c if c.isalnum() or c in "_.-" else "-" for c in self.prefix) or "scene"


@dataclass(frozen=True)
class Kind:
    needs_assets: bool
    # field -> (the properties the build writes in the field's place; whether the field itself stays)
    emitted: Callable[[str], tuple[dict[str, Any], bool]]
    run: Callable[[Context, str, dict[str, Any]], tuple[dict[str, Any], list[Note]]]


def _source_file(ctx: Context, value: str, where: str) -> Path:
    """The file `value` names, a relative path that stays inside the spec's folder once links are followed."""
    path = contained(ctx.spec_dir, value)
    if path is None:
        refuse("SPEC_INVALID", "mod-package", f"{where} names {value!r}, which is not a relative path inside the spec's folder.",
               "Put the file beside the spec (or in a folder under it) and name it relative to the spec, without .. or ~.")
    if not path.is_file():
        refuse("SOURCE_MISSING", "mod-package", f"{where} names a file that does not exist: {value}")
    return path


def _safe_name(text: str, fallback: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", text).strip("-.") or fallback


def _file_emitted(field: str) -> tuple[dict[str, Any], bool]:
    return {field: {"type": "string", "pattern": f"^assets/files/{_FOLDER_RE}/[a-z][a-z0-9-]*/{_FOLDER_RE}/[^/]+$"}}, True


def _run_file(ctx: Context, field: str, config: dict[str, Any]) -> tuple[dict[str, Any], list[Note]]:
    source = _source_file(ctx, config[field], f"{ctx.mod}.{field}")
    # One folder per field, so two fields naming files of the same name keep both.
    relative = f"files/{ctx.folder}/{ctx.mod}/{_safe_name(field, 'field')}/{_safe_name(source.name, 'file')}"
    target = ctx.output_assets / relative
    if target.parent.exists():
        refuse("SPEC_INVALID", "mod-package", f"{ctx.mod}.{field} would be stored in {target.parent.relative_to(ctx.output_assets).as_posix()}/, where another field of {ctx.mod} already stored its file.",
               f"Rename the config field {field!r} in the mod's schema so its name differs from the other field's in more than punctuation.")
    target.parent.mkdir(parents=True)
    shutil.copy2(source, target)
    return {**config, field: f"assets/{relative}"}, []


def _document_emitted(field: str) -> tuple[dict[str, Any], bool]:
    return copy.deepcopy(measurements.EMITTED_PROPERTIES), False


def _run_document(ctx: Context, field: str, config: dict[str, Any]) -> tuple[dict[str, Any], list[Note]]:
    return measurements.package(config, spec_dir=ctx.spec_dir, output_assets=ctx.output_assets, assets=ctx.assets,
                                prefix=ctx.prefix, sources=ctx.sources, field=field)


KINDS: dict[str, Kind] = {
    "file": Kind(False, _file_emitted, _run_file),
    "measurement-document": Kind(True, _document_emitted, _run_document),
}


def check(package: Any, schema: dict[str, Any] | None, mod: str) -> dict[str, str]:
    """A manifest's `package`, refused as MOD_INVALID unless each field is a string property of the config."""
    stage = "mod-manifest"
    if not isinstance(package, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in package.items()):
        refuse("MOD_INVALID", stage, f"Mod {mod}: package must map config fields to packaging kinds.")
    for field, kind in package.items():
        if kind not in KINDS:
            refuse("MOD_INVALID", stage, f"Mod {mod}: package kind {kind!r} for {field!r} is not one the build provides.",
                   f"Kinds: {', '.join(sorted(KINDS))}.")
        properties = (schema or {}).get("properties", {})
        if field not in properties or properties[field].get("type") != "string":
            refuse("MOD_INVALID", stage, f"Mod {mod}: package names {field!r}, which its schema.json does not declare as a string property.",
                   "Declare the field in the config object's properties with type string.")
    return dict(package)


def emitted_schema(schema: dict[str, Any], package: dict[str, str]) -> dict[str, Any]:
    """The config schema of the emitted spec: each packaged field replaced by what the build writes."""
    if not package:
        return schema
    out = copy.deepcopy(schema)
    properties = out.setdefault("properties", {})
    for field, kind in package.items():
        written, keeps_field = KINDS[kind].emitted(field)
        if not keeps_field:
            properties.pop(field, None)
            if field in out.get("required", []):
                out["required"] = [name for name in out["required"] if name != field]
        properties.update(written)
    return out


def needs_assets(package: dict[str, str], config: Any) -> list[str]:
    """The fields of `config` whose packaging needs a scene's converted assets."""
    if not isinstance(config, dict):
        return []
    return [field for field, kind in package.items() if field in config and KINDS[kind].needs_assets]


def run(package: dict[str, str], config: Any, ctx: Context) -> tuple[Any, list[Note]]:
    """`config` with every packaged field it sets carried into the output; the build notes."""
    notes: list[Note] = []
    if not isinstance(config, dict):
        return config, notes
    for field, kind in package.items():
        if field in config:
            config, found = KINDS[kind].run(ctx, field, config)
            notes.extend(found)
    return config, notes
