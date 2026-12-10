# robo-render — domain language

The words the code, the references and reviews use for robo-render's concepts. Paths are relative
to `skills/robo-render/`.

## Building a viewer

- **Source spec** — the scene JSON an agent writes: assets, look, views, mod configs.
- **Emitted spec** — what the build writes into the viewer: converted assets, the resolved mod
  stack, packaged fields. `scene_spec.compile_spec` turns a source spec into it.
- **Spec compiler** — `scene_spec.prepare` + `compile_spec`: the one place the lens, the style,
  the default mods, conversion and packaging are decided and each form is validated once.
- **Lens** — how a scene is read: `scene` (components), `faces` (one CAD part's B-rep faces),
  `articulated` (a robot), `compare` (two specs side by side). `auto` picks `compare` for two nested
  specs, `articulated` for a URDF, else `scene`; `faces` is only named, and refuses an asset without
  face identity (`BREP_METADATA_MISSING`).
- **Format adapter** — one source format's conversion (mesh, DAE, URDF, STEP, USD, GLB, primitive)
  to an asset record, in `conversion.py`.
- **Frame policy** — where an adapter applies the source's units and up axis: `conversion` (baked
  into the geometry), `glb-root` (a root node in the GLB), `viewer-root` (the viewer applies it) or
  `source` (nothing to apply).
- **Emit tail** — the step every adapter shares that builds the asset record: URI, normalization,
  colour/opacity, diagnostics.
- **Frames** — `frames.py`: units, up axes, poses and the row-major ↔ glTF column-major order.
- **GLB codec** — `glb.py`: parse, rebuild, pack and typed accessors for binary glTF.
- **Machine path** — a string that names a place on the build machine; `privacy.py` refuses it
  anywhere in output.
- **Mod set** — the mod names, config schemas and styles a spec is checked against (`ModSet`).
- **Loaded stack** — the resolved mod stack minus the built-in styles no scene selects.
- **Source shape / emitted shape** — a mod config's schema before and after the build.
- **Packaged field / packaging kind** — a config field a mod's manifest asks the build to carry
  into the output (`"package": {field: kind}`), and the core-provided way it is carried (`file`,
  `measurement-document`). No mod code runs at build time.

## In the viewer

- **Mod** — a module of browser behaviour hooked into the core's events (`(rr, e, next)`); every
  visible behaviour is one. Mod API 1 is the versioned contract in `references/mods.md`.
- **Part model** — `rr.parts`: the one answer to what a scene object is (content, stage dressing,
  collider), whether it shows, its bounds and its base colour. `parts.change` announces changes.
- **Stage dressing** — objects that are not content (ground, grid, overlays, caps), marked with
  `rr.parts.dress` and optionally named for other mods to find.
- **Hide reason** — one keyed say in an object's visibility (`layer:<id>`, `visibility:<target>`,
  a mod's own); the object shows once no reason hides it.
- **See-through / translucent** — the part model's two kinds of faded part (`rr.parts.seeThrough`,
  `rr.parts.translucent`): framing, the name tags and the component tree look through a see-through
  part, which picks still hit; caps and ambient occlusion leave out a translucent one.
- **Target** — a string naming parts the core can resolve (`asset/path`); a **body target** names
  exactly one mesh.
- **Selection** — state `selection`/`target` or `selection`/`face`, never both, owned by the
  `selection` mod with its filter (components, bodies, faces).
- **Camera intent** — a `camera.set` that names what view is wanted (fit, focus, preset, explicit
  pose) and lets the `views` mod turn it into a pose.
- **Controller** — the camera's pointer-input mover, supplied by `controls.create`.
- **Stage token** — a style's data for its stage, built by the `stage` mod: a light rig (`fixed` or
  `view`) and the options it turns on (canvas, grid, axes, shadow, reflection).
- **Light rig** — `fixed` (hemisphere, key and fill at fixed places around the content) or `view`
  (hemisphere, split key and rim aimed from the chosen view).
- **CAD ground** — the stage's one-plane shader for the adaptive grid, axis lines, top-down shadow
  and reflection.
- **Tick** — one draw of a pane: the `tick` event, from the render loop (`loop`) or `renderNow` (`now`).
- **Page facade** — `window.__roboRender`: the one public way a page is driven from outside
  (capture, tests).
- **Settled** — a page with nothing moving and the name tags measured for the current view.

## Measurements

- **Fact sheet** — the authoring side of a measurement document (`measured_explainer/factsheet.py`).
- **Measurement document** — the fact-sheet JSON (`schemaVersion` 1) `measurements.py` validates and
  packages; the page and the viewer read the same document.
- **Subject** — what a measurement is about: an asset, an occurrence (a GLB node) or a face.
- **Resolved record** — what a subject bound to in the converted scene, with its **bound world**
  matrix.
- **Placement** — an asset's pose × up-axis rotation, in metres, as 16 row-major numbers.
- **Placement tolerance** — 1e-6 per number of the top three rows: the one staleness rule shared by
  the build and the viewer.

## Capture and the explainer

- **Capture session** — one headless Chrome kept open across shots (`capture.CaptureSession`).
- **Shot** — a typed capture request: `Still`, `Clip` or `Filmstrip`.
- **Explainer page** — `measured_explainer/page.py`: owns the folders, the look, figure references
  and one capture session for a measured explainer.
- **Figure reference** — the path a figure builder returns, which the page embeds.

## Tests

The suites, and the commands CI runs them with, are the `robo-render` and `robo-render-contract`
jobs of `.github/workflows/check.yml` at the repository root.

- **Harness** — `tests/harness.py`: one Chrome per process, each spec built once, pages driven only
  through the facade and the documented hooks.
- **Harness mod** — the test mod listed first in every built spec; records events through the API.
- **Page hooks** — the data attributes and ARIA states of built-in controls that mods.md promises.
