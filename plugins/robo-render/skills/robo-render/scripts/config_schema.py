#!/usr/bin/env python3
"""The JSON Schema subset a mod's schema.json uses to check (and default) its spec key.

Reference: https://json-schema.org/draft/2020-12/json-schema-validation
"""

from __future__ import annotations

import copy
import json
import math
import re
from typing import Any

from errors import refuse
from privacy import is_safe_relative

ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]*$")
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?(?:[0-9a-fA-F]{2})?$")

KEYWORDS = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minItems", "maxItems",
    "minLength", "maxLength", "pattern", "oneOf", "format", "uniqueBy",
    "description", "title", "default", "$schema",
}
TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
# robo-render formats: `id` a stable spec ID, `color` a CSS hex colour, `target` an asset ID or
# `assetId/node-or-link` naming an asset of the same spec.
FORMATS = {"id", "color", "target"}


def check_schema(schema: Any, where: str) -> None:
    """Refuse a schema that uses anything outside the supported subset."""
    if not isinstance(schema, dict):
        refuse("MOD_INVALID", "mod-schema", f"{where} must be an object.")
    extra = sorted(set(schema) - KEYWORDS)
    if extra:
        refuse("MOD_INVALID", "mod-schema", f"{where} uses unsupported keyword(s): {', '.join(extra)}.",
               f"Supported: {', '.join(sorted(KEYWORDS))}.")
    kinds = schema.get("type")
    for kind in kinds if isinstance(kinds, list) else ([kinds] if kinds else []):
        if kind not in TYPES:
            refuse("MOD_INVALID", "mod-schema", f"{where}.type {kind!r} is not a JSON type.")
    if "format" in schema and schema["format"] not in FORMATS:
        refuse("MOD_INVALID", "mod-schema", f"{where}.format must be one of {sorted(FORMATS)}.")
    if "uniqueBy" in schema and not isinstance(schema["uniqueBy"], str):
        refuse("MOD_INVALID", "mod-schema", f"{where}.uniqueBy must name an item field.")
    for key, value in schema.get("properties", {}).items():
        check_schema(value, f"{where}.properties.{key}")
    if isinstance(schema.get("additionalProperties"), dict):
        check_schema(schema["additionalProperties"], f"{where}.additionalProperties")
    if "items" in schema:
        check_schema(schema["items"], f"{where}.items")
    if "oneOf" in schema:
        if not isinstance(schema["oneOf"], list) or not schema["oneOf"]:
            refuse("MOD_INVALID", "mod-schema", f"{where}.oneOf must be a non-empty array of schemas.")
        for index, option in enumerate(schema["oneOf"]):
            check_schema(option, f"{where}.oneOf[{index}]")


def _type_ok(value: Any, kind: str) -> bool:
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "null":
        return value is None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return False
    return kind == "number" or isinstance(value, int)


def _format_error(value: Any, fmt: str, where: str, asset_ids: set[str] | None) -> str | None:
    if not isinstance(value, str):
        return None
    if fmt == "id" and not ID_RE.fullmatch(value):
        return f"{where} must match {ID_RE.pattern}"
    if fmt == "color" and not COLOR_RE.fullmatch(value):
        return f"{where} must be a CSS hex color"
    if fmt == "target":
        if not is_safe_relative(value):
            return f"{where} must be a safe asset or asset/node target"
        if asset_ids is not None and value.split("/", 1)[0] not in asset_ids:
            return f"{where} refers to unknown asset {value.split('/', 1)[0]!r}"
    return None


def errors(value: Any, schema: dict[str, Any], where: str, asset_ids: set[str] | None = None) -> list[str]:
    """Every way `value` breaks `schema` (empty when it conforms)."""
    found: list[str] = []
    kinds = schema.get("type")
    if kinds:
        options = kinds if isinstance(kinds, list) else [kinds]
        if not any(_type_ok(value, kind) for kind in options):
            return [f"{where} must be {' or '.join(options)}"]
    if "const" in schema and value != schema["const"]:
        found.append(f"{where} must be {json.dumps(schema['const'])}")
    if "enum" in schema and value not in schema["enum"]:
        found.append(f"{where} must be one of {json.dumps(schema['enum'])}")
    if "format" in schema:
        problem = _format_error(value, schema["format"], where, asset_ids)
        if problem:
            found.append(problem)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            found.append(f"{where} must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            found.append(f"{where} must be <= {schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            found.append(f"{where} must be > {schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            found.append(f"{where} must be < {schema['exclusiveMaximum']}")
    if isinstance(value, str):
        if "minLength" in schema and len(value) < schema["minLength"]:
            found.append(f"{where} must be at least {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            found.append(f"{where} must be at most {schema['maxLength']} characters")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            found.append(f"{where} must match {schema['pattern']}")
    if isinstance(value, list):
        if "minItems" in schema and len(value) < schema["minItems"]:
            found.append(f"{where} needs at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            found.append(f"{where} allows at most {schema['maxItems']} items")
        if "items" in schema:
            for index, item in enumerate(value):
                found.extend(errors(item, schema["items"], f"{where}[{index}]", asset_ids))
        if "uniqueBy" in schema:
            key, seen = schema["uniqueBy"], set()
            for index, item in enumerate(value):
                marker = json.dumps(item.get(key), sort_keys=True) if isinstance(item, dict) and key in item else None
                if marker is not None and marker in seen:
                    found.append(f"{where}[{index}].{key} repeats {item[key]!r}")
                if marker is not None:
                    seen.add(marker)
    if isinstance(value, dict):
        properties = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in value:
                found.append(f"{where}.{key} is required")
        extra_schema = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in properties:
                found.extend(errors(item, properties[key], f"{where}.{key}", asset_ids))
            elif extra_schema is False:
                found.append(f"{where}.{key} is not a known field")
            elif isinstance(extra_schema, dict):
                found.extend(errors(item, extra_schema, f"{where}.{key}", asset_ids))
    if "oneOf" in schema:
        matching = [option for option in schema["oneOf"] if not errors(value, option, where, asset_ids)]
        if len(matching) != 1:
            shapes = " | ".join(
                "{" + ", ".join(option.get("required", [])) + "}" if option.get("required") else "an alternative"
                for option in schema["oneOf"]
            )
            found.append(f"{where} must match exactly one of: {shapes}")
    return found


def with_defaults(value: Any, schema: dict[str, Any]) -> Any:
    """A copy of `value` with every absent object property that declares a `default` filled in."""
    value = copy.deepcopy(value)
    if isinstance(value, dict):
        for key, child in schema.get("properties", {}).items():
            if key in value:
                value[key] = with_defaults(value[key], child)
            elif "default" in child:
                value[key] = copy.deepcopy(child["default"])
    elif isinstance(value, list) and isinstance(schema.get("items"), dict):
        value = [with_defaults(item, schema["items"]) for item in value]
    return value


def apply(spec: dict[str, Any], key: str, schema: dict[str, Any], *, where: str = "spec",
          asset_ids: set[str] | None = None, owner: str | None = None) -> Any:
    """Check spec[key] against `schema` and return it with defaults; a missing key takes the top-level default."""
    if key not in spec:
        return copy.deepcopy(schema["default"]) if "default" in schema else None
    found = errors(spec[key], schema, f"{where}.{key}", asset_ids)
    if found:
        owner = owner or key
        refuse("SPEC_INVALID", "mod-config", f"Config for mod {owner} is invalid: {'; '.join(found[:5])}.",
               f"See {owner}/schema.json.")
    return with_defaults(spec[key], schema)
