---
name: robo-render
description: Build a standalone, offline, shareable 3D explanation from a question and local URDF, GLB/GLTF, STL, OBJ, DAE, STEP, or USD models. Use when someone says “show me in 3D” or “show the assembly move,” or asks to view, animate, or inspect a robot, mesh, CAD part, assembly, collision geometry, links, joints, faces, poses, highlights, labels, layers, motion, or two models side by side. Also builds a measured explainer, a self-contained page of exact figures, short clips, and sourced numbers, for when the answer is a measured argument rather than a scene to explore: use it when someone says “explain this result,” “why did this fail,” or “I need to understand this before I decide,” or wants a written explanation of a disputed measurement, tolerance, clearance, or discrepancy.
---

# robo-render

Turn the user's question into deterministic scene data, compile source geometry to portable
assets, and emit an interactive browser viewer. Treat the showing as the answer: choose
highlights, labels, layers, views, and motion tracks that directly explain the requested point.

This skill works in Claude Code and Codex. Resolve symlinks on this file; the
plugin root is three parent directories above this `SKILL.md`, and the skill
directory is the one holding it. Set `SKILL_DIR` to that absolute skill directory
before running the commands below, so scripts and assets resolve regardless of the
working directory. Resolve links below from this skill directory. Use the current
host's equivalent shell, file, and user-input tools.

Run the scripts with Python 3.12 or newer. Where `numpy` and `trimesh` are not installed, prefix
each `python3` command with `uv run --python 3.12 --with numpy --with trimesh`.

## Workflow

1. Read [references/scene-spec.md](references/scene-spec.md) before authoring a spec.
2. Inspect the supplied models enough to identify stable link, node, part, or face targets.
3. Author a compact JSON scene-spec. Keep source paths only in this authoring file.
4. Validate it before building:

   ```bash
   python3 "$SKILL_DIR/scripts/validate_spec.py" scene.json
   ```

5. Build the viewer:

   ```bash
   python3 "$SKILL_DIR/scripts/build_viewer.py" scene.json --out ./showing
   ```

   `--force` replaces only an earlier robo-render output (a folder with `index.html` and
   `assets/scene-spec.json`); it refuses any other folder, and one that holds the spec.
   `--lens scene|articulated|faces|compare` requires that lens of a spec whose lens is `auto`.

6. Validate the emitted normalized spec:

   ```bash
   python3 "$SKILL_DIR/scripts/validate_spec.py" ./showing/assets/scene-spec.json --emitted
   ```

7. Serve the output directory and open the printed URL:

   ```bash
   cd ./showing && python3 -m http.server 8000 --bind 127.0.0.1
   ```

8. Return the absolute path to `index.html`, the lens used, and any warnings or typed
   refusals. Never claim a degraded or missing feature worked.

Without `--out`, the build writes to `<project>/.local/html/<slug>-<timestamp>/`. Honor an
explicit output directory. The deliverable is that folder's `index.html` plus its `assets/`; never
inline models as base64 and never depend on a network at viewing time.

## Lens routing

- Route URDF to `articulated`: use the vendored `urdf-loader` API for hierarchy, FK, limits,
  and mimic joints; add sliders, link highlights, labels, and visual/collision toggles.
- STEP/STP opens on `scene` like other geometry. Every triangle carries the B-rep face it was cut
  from (`TM_brep_faces`), so the Faces filter picks faces and the Inspect panel reads out each
  one's exact surface; name `faces` to open on that filter.
- Route GLB/GLTF/STL/OBJ/DAE/USD and procedural primitives to `scene`.
- Use scene `animations` for absolute per-asset pose tracks. Keep static
  assets untracked. Use linear position interpolation and quaternion slerp through the built-in
  player.
- Use articulated `jointAnimations` for named URDF joints: keyed `position`
  tracks, or `rate` tracks on continuous joints.
- Route a spec containing exactly two nested specs to `compare`.
- Respect an explicit compatible `lens`. Refuse incompatible lens/asset combinations.

Each compare panel may carry its own animation. Refuse `animations` in `faces` and
`articulated`, and `jointAnimations` outside `articulated`.

Styles, named by their look (`neutral`, `warm`, `dark`, `blueprint`, `cad`), are orthogonal to
lenses; `cad` is a CAD application's canvas (white, a zoom-adaptive grid, axis lines, a top-down
shadow, the model's own colours). A spec that says nothing about its look gets the default look
(`neutral` with ambient occlusion and edge lines, outline framing;
[references/scene-spec.md](references/scene-spec.md), Default look), so
name a style or disable a look mod only when the answer needs something else. Named camera
presets are first-class and exact (a position, or an orbit with a shared `frameRadius`), each
perspective or orthographic (per preset, or once for the spec); there are no camera paths, and
nothing follows or re-zooms on its own. Orthographic is the projection for CAD-style isometric
and face views, where parallel edges must stay parallel and sizes compare.

## Mods

Everything the viewer does is a mod on a small core: the styles, the look add-ons
`ambient-occlusion` and `edge-lines` (parts only; never on robot links), the stage (lights,
grounds and canvases the styles name), appearance, highlights, labels, layers, views, animation,
URDF articulation, B-rep faces, frame overlays, selection, inspection (the Inspect panel: a selected
face's surface type and parameters, exact from its analytic record, its area and position from its
triangles; a part's size and recorded volume, each labelled exact or approximate), section outlines
(where a section cuts the parts, the cut's outline and its length, traced on the mesh), the
component tree (each asset's hierarchy: assembly components or a robot's links by joint, with
show/hide, select and focus per component), the navigation toolbar at the bottom of each pane
(Fit, Zoom to selection, the Views menu, the selection filter: Components, Bodies or Faces, and
the name-tag toggle; never in captures), the viewcube (a navigation cube in each pane's corner
that turns the camera to face, edge and corner views, steps or rolls a face view to the next, with Home on its corner and a menu for
perspective or orthographic projection and a home of the viewer's choosing; never in captures
unless asked) and the page chrome are built-in mods in `mods/`. More built-ins load only when a spec lists them
in `mods`: `id-pass` (flat per-asset colours with exact pixel counts, for automated mask and
colour checks), `section` (a live cut
plane with solid caps, for seeing inside parts and assemblies) and `measurements` (packages a measured explainer's fact sheet into the
viewer, binds its measurements to the scene's parts and draws them on the model, each labelled with
how its number was obtained, and stale once its parts move;
[references/measurements.md](references/measurements.md)). The pane camera and the controller
that moves it come from mod events, so a mod may supply any camera or controls, and the camera can
be replaced while the viewer runs: a mod reads `rr.camera` when it needs it and never keeps it.
Mods share one part model (`rr.parts`: what each scene object is, whether it shows, the content's
bounds), one selection (state `selection`, which the `selection` mod decides) and camera intents
(`camera.set` naming a fit, a focus, a preset or a pose); a page script drives the viewer through
`window.__roboRender`. When the request needs the viewer
to look or behave differently than the built-ins do, write a mod rather than editing robo-render,
and list it in the spec's `mods`. Read [references/mods.md](references/mods.md) before writing one; check
it with `python3 "$SKILL_DIR/scripts/mods.py" validate <mod-dir>` and
`python3 "$SKILL_DIR/scripts/mods.py" test <mod-dir>`.

## Capture

When the answer needs a picture, a clip or a strip of moments rather than (or beside) the live
viewer, capture the built viewer: `python3 "$SKILL_DIR/scripts/capture.py" still|video|filmstrip
<viewer> --out <file>`, with `--backend gpu` or `cpu`. Read [references/capture.md](references/capture.md)
first; `capture.py check` reports which backends this machine has.

## Dependency policy

Read [references/formats.md](references/formats.md) when an input is not GLB or a primitive.
Core mesh conversion uses `trimesh` and `numpy`. URDF metadata uses the Python standard
library and articulation uses the vendored browser loader. Install a format adapter only when
its format occurs, at the release robo-render pins; without it, or with another release, the
build refuses and names the install command:

- DAE: `pycollada`
- STEP/STP: `cadquery-ocp`
- USD/USDA/USDC/USDZ: `usd-core`, plus `pillow` when a material reads textures

If a dependency, package URI, source asset, semantic target, or format is unavailable, emit
the typed refusal and remedy described in [references/typed-refusals.md](references/typed-refusals.md).
Do not silently substitute a different format, omit collision meshes, discard B-rep identity,
guess unresolved units, or leave a UI control as a stub.

## Invariants

- Normalize the rendered world to right-handed, Y-up, meters.
- Apply and record exactly one source-to-internal root conversion.
- Require `schemaVersion`, stable IDs, explicit normalized units/up-axis, and deterministic
  defaults in emitted specs.
- Make time evaluation history-independent: scrubbing to a time must always reproduce the same
  asset poses.
- Strip source filesystem paths from emitted HTML and JSON.
- Treat titles and labels as hostile text. The viewer inserts them with `textContent`; the
  builder also escapes embedded JSON closing tags.
- Keep all browser dependencies relative and vendored. A trivial local HTTP server is the
  supported launch path because browsers normally block `fetch()` for GLBs under `file://`.

## Two methods: pick by what the answer IS

This skill holds two methods. They share a purpose — showing rather than telling — and one
contract: the explainer's fact sheet is also the viewer's measurement document
([references/measurements.md](references/measurements.md)), so a number on the page and its
drawing in the viewer come from the same query. The explainer can also capture viewer stills and
clips for its figures, with callouts placed through the captured camera.

| | **Interactive viewer** (default) | **Measured explainer** |
|---|---|---|
| The answer is | a scene someone should explore | a claim that has to survive scrutiny |
| Reader does | orbits, toggles, scrubs, picks parts | reads an argument, top to bottom |
| Deliverable | `index.html` + `assets/`, a live viewer | a page of exact figures, clips, and tables with provenance |
| Built from | a JSON scene-spec | a fact sheet, then figures drawn from exact geometry |
| Ends with | the scene | the decisions the reader still has to make |
| Entry point | `scripts/build_viewer.py` | `scripts/measured_explainer/` |

Route to the **measured explainer** when a measurement is disputed, misattributed, or simply not
believed, and someone has to rule on it: "why did this fail?", "explain this result", "I need to
understand this before I decide". The tell is that the numbers, and where they came from, ARE the
deliverable — the pictures exist to carry them. Read
[references/measured-explainer.md](references/measured-explainer.md) before building one; it
carries the method, including handing the visual design to a second model on one continuing
conversation thread, and the drawing traps that make a measured figure lie.

Route to the **interactive viewer** for everything else, including every "show me in 3D" ask.

The two never mix in one deliverable. An explainer that gains an orbit control invites the reader
to go looking instead of following the argument; a viewer that grows a narrative stops being
explorable. If someone wants both, build both and link them.

## Resources

- [references/scene-spec.md](references/scene-spec.md): authoring and emitted schema.
- [references/formats.md](references/formats.md): conversion tiers, units, axes, and launch behavior.
- [references/typed-refusals.md](references/typed-refusals.md): refusal contract and codes.
- [references/mods.md](references/mods.md): the mod API (events, `rr`, UI slots, theme tokens,
  rules) and how a spec loads mods.
- [references/capture.md](references/capture.md): stills, videos and filmstrips of a built
  viewer (`scripts/capture.py`, the `capture` mod), backends, receipts and refusals.
- `mods/`: the built-in mods, each a complete example. `tests/fixtures/mods/callouts` and
  `tests/fixtures/mods/clip` are two small user-style mods.
- `examples/`: model-free procedural scene, animated scene, compare, tuned default-look and ID-pass
  specs, and an articulated joint-animation spec whose small URDF
  `tests/fixtures/articulated_example.py` writes (no model file ships).
- [references/measured-explainer.md](references/measured-explainer.md): the measured-argument
  method — fact sheet, second-model design pass, exact-geometry figures, clips, page.
- [references/measurements.md](references/measurements.md): the fact sheet as a measurement
  document: facts plus spatial measurements in the viewer's world.
- `scripts/measured_explainer/`: that method's bundle. Its five figure builders are
  `allowed_region`, `clearance_panels`, `frame_decomposition`, `item_comparison` and
  `profile_vs_budget`; `viewer` builds and captures a viewer of its parts for stills and clips.

Media of a viewer comes only from
`scripts/capture.py`, which reads a built viewer and never adds to it. Python rasterization is in
scope for the MEASURED EXPLAINER only, which is a rasterized method by construction — never add
it to a viewer build.
