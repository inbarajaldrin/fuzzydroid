#!/usr/bin/env python3
"""Style tokens: the data a style mod declares in its manifest, checked and resolved at build.

A style mod's `mod.json` carries `tokens`, in three groups: `ui` (the page chrome's CSS tokens),
`scene` (each pane's background, part palette, finish and accent) and `stage` (what the built-in
`stage` mod builds around the content). A style sets every required token, or names another style
in `extends` and lists only what it overrides: `ui` and `scene` override token by token, `stage`
field by field. Every name is checked against the known set, so a misspelt token is refused rather
than left unset, and the resolved tokens are what the page applies (references/mods.md, Styles).
"""

from __future__ import annotations

import copy
from typing import Any, Callable

from config_schema import COLOR_RE
from errors import refuse

UI_REQUIRED = (
    "colorScheme", "--bg", "--panel", "--panel-raised", "--ink", "--muted", "--line", "--line-strong",
    "--accent", "--accent-soft", "--warning", "--danger", "--shadow",
)
# Name-tag tokens: each falls back to the interface tokens above.
UI_OPTIONAL = (
    "--label-bg", "--label-ink", "--label-border", "--label-accent", "--label-leader", "--label-halo",
    "--label-font", "--label-font-size", "--label-max-width", "--label-occluded-opacity",
)
SCENE_REQUIRED = ("--stage", "palette", "roughness", "metalness", "sceneAccent")

# The stage token: a light rig, and the options it turns on. Must match mods/stage/mod.js.
RIG_FIELDS = {
    "fixed": ("hemiSky", "hemiGround", "hemi", "keyColor", "key", "fillColor", "fill"),
    "view": ("hemiSky", "hemiGround", "hemi", "key", "keyShadowShare", "rim", "shadowMapSize"),
}
STAGE_CHOICES = {
    "lights": tuple(RIG_FIELDS),
    "toneMapping": ("aces", "none"),
    "canvas": ("light", "dark", "none"),
    "grid": ("lines", "adaptive", "none"),
    "shadow": ("contact", "top-down", "none"),
    "groundAt": ("lowest", "origin"),
}
STAGE_NEEDS = {("grid", "lines"): ("gridColor", "gridColor2", "gridOpacity"),
               ("shadow", "contact"): ("shadowColor", "shadowOpacity")}
STAGE_FLAGS = ("axes", "reflection")
STAGE_NUMBERS = ("hemi", "key", "fill", "keyShadowShare", "rim", "shadowMapSize", "gridOpacity", "shadowOpacity", "exposure")
STAGE_COLOURS = ("hemiSky", "hemiGround", "keyColor", "fillColor", "gridColor", "gridColor2", "shadowColor")
STAGE_FIELDS = tuple(sorted({*STAGE_CHOICES, *STAGE_FLAGS, *STAGE_NUMBERS, *STAGE_COLOURS, "floor"}))

KNOWN = {"ui": (*UI_REQUIRED, *UI_OPTIONAL), "scene": SCENE_REQUIRED, "stage": STAGE_FIELDS}
GROUPS = ("ui", "scene", "stage")


def _listing(names: tuple[str, ...]) -> str:
    return ", ".join(names)


def check_names(tokens: Any, mod: str) -> None:
    """Refuse a manifest `tokens` value of the wrong shape or with a name outside the known set."""
    stage = "style-tokens"
    if not isinstance(tokens, dict):
        refuse("STYLE_INVALID", stage, f"Style {mod}: tokens must be an object of groups {', '.join(GROUPS)}.")
    for group, values in tokens.items():
        if group not in GROUPS:
            refuse("STYLE_TOKEN_UNKNOWN", stage, f"Style {mod} has an unknown token group {group!r}.",
                   f"Token groups: {_listing(GROUPS)}.")
        if not isinstance(values, dict):
            refuse("STYLE_INVALID", stage, f"Style {mod}: tokens.{group} must be an object of token names.")
        known = KNOWN[group]
        for name in values:
            if name not in known:
                refuse("STYLE_TOKEN_UNKNOWN", stage, f"Style {mod} sets an unknown {group} token {name!r}.",
                       f"Valid {group} tokens: {_listing(known)}.")


def resolve(name: str, find: Callable[[str], Any], seen: tuple[str, ...] = ()) -> dict[str, dict[str, Any]]:
    """A style's tokens with its `extends` chain applied, checked complete. `find(name)` returns the
    style mod of that name (its `manifest` and `name`), or None."""
    stage = "style-tokens"
    mod = find(name)
    if mod is None:
        refuse("STYLE_INVALID", stage, f"Style {seen[-1]} extends {name!r}, which is no style mod the build can find.",
               "Name a built-in style (neutral, warm, dark, blueprint, cad) or a style mod the spec lists.")
    if name in seen:
        refuse("STYLE_INVALID", stage, f"Styles extend each other in a cycle: {' -> '.join((*seen, name))}.")
    manifest = mod.manifest
    own = manifest.get("tokens") or {}
    base = manifest.get("extends")
    if base is not None and not isinstance(base, str):
        refuse("STYLE_INVALID", stage, f"Style {name}: extends must name one style.")
    tokens = resolve(base, find, (*seen, name)) if base else {group: {} for group in GROUPS}
    tokens = copy.deepcopy(tokens)
    for group in GROUPS:
        tokens[group].update(copy.deepcopy(own.get(group, {})))
    if not seen:
        _check_complete(name, tokens, bool(base))
    return tokens


def _check_complete(name: str, tokens: dict[str, dict[str, Any]], extended: bool) -> None:
    stage = "style-tokens"
    how = "with what it extends" if extended else 'or say "extends": "<style>" and list only what it overrides'
    for group, required in (("ui", UI_REQUIRED), ("scene", SCENE_REQUIRED)):
        missing = [token for token in required if token not in tokens[group]]
        if missing:
            refuse("STYLE_INCOMPLETE", stage, f"Style {name} leaves {group} tokens unset: {_listing(tuple(missing))}.",
                   f"A style sets every token ({how}). Required {group} tokens: {_listing(required)}.")
    palette = tokens["scene"]["palette"]
    if palette != "model" and not (isinstance(palette, list) and palette and all(isinstance(c, str) and COLOR_RE.fullmatch(c) for c in palette)):
        refuse("STYLE_INVALID", stage, f"Style {name}: scene token palette must be 'model' or a list of #rrggbb colours.")
    for token in ("sceneAccent",):
        if not (isinstance(tokens["scene"][token], str) and COLOR_RE.fullmatch(tokens["scene"][token])):
            refuse("STYLE_INVALID", stage, f"Style {name}: scene token {token} must be a #rrggbb colour.")
    _check_stage(name, tokens["stage"], how)


def _check_stage(name: str, values: dict[str, Any], how: str) -> None:
    stage = "style-tokens"
    for field, choices in STAGE_CHOICES.items():
        if field in values and values[field] not in choices:
            refuse("STYLE_INVALID", stage, f"Style {name}: stage {field} is {values[field]!r}.",
                   f"stage {field} takes {', '.join(repr(choice) for choice in choices)}.")
    for field in STAGE_FLAGS:
        if field in values and not isinstance(values[field], bool):
            refuse("STYLE_INVALID", stage, f"Style {name}: stage {field} must be true or false.")
    for field in STAGE_NUMBERS:
        if field in values and (isinstance(values[field], bool) or not isinstance(values[field], (int, float))):
            refuse("STYLE_INVALID", stage, f"Style {name}: stage {field} must be a number.")
    for field in STAGE_COLOURS:
        if field in values and not (isinstance(values[field], str) and COLOR_RE.fullmatch(values[field])):
            refuse("STYLE_INVALID", stage, f"Style {name}: stage {field} must be a #rrggbb colour.")
    if "lights" not in values:
        refuse("STYLE_INCOMPLETE", stage, f"Style {name} leaves stage lights unset.",
               f"A style sets every token ({how}); stage lights takes 'fixed' or 'view'.")
    needed = list(RIG_FIELDS[values["lights"]])
    for (field, choice), fields in STAGE_NEEDS.items():
        if values.get(field) == choice:
            needed += fields
    missing = [field for field in needed if field not in values]
    if missing:
        refuse("STYLE_INCOMPLETE", stage, f"Style {name} leaves stage fields unset: {_listing(tuple(missing))}.",
               f"{values['lights']!r} lights and the options the token turns on need them ({how}).")
    floor = values.get("floor", "none")
    if floor != "none" and not (isinstance(floor, str) and COLOR_RE.fullmatch(floor)):
        refuse("STYLE_INVALID", stage, f"Style {name}: stage floor is {floor!r}.", "stage floor takes a #rrggbb colour or 'none'.")
    if values.get("grid") == "adaptive" and values.get("canvas", "none") == "none" and floor == "none":
        refuse("STYLE_INVALID", stage, f"Style {name}: stage grid 'adaptive' draws in the ink of a canvas or floor, and the token sets neither.",
               "Set stage canvas 'light' or 'dark', or a floor colour.")
