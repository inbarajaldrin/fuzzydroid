# Viewer mods (API 1)

The viewer is a small core plus mods. Every visible behaviour, the styles included, is a
built-in mod in `mods/`; a user or agent mod uses exactly the same API, so anything the viewer
does can be replaced, reshaped or extended without editing robo-render.

## The folder

```
my-mod/
  mod.json       {"name": "my-mod", "api": 1, "description": "One line on what it does."}
  mod.js         export function register(on, rr) { ... }
  schema.json    optional: JSON Schema for the mod's own spec key
  fixture.json   optional: the spec `mods.py test` loads the mod into
  ...            files the mod reads at runtime, via rr.mods.url(path), declared in `files`
```

`mod.json` fields: `name` (the folder's name, `[a-z][a-z0-9-]*`), `api` (`1`), `description`,
`main` (module file, default `mod.js`; a style that is tokens alone has none), `after` / `before` (names of built-ins this mod must sit
above or below; refines built-in order only), `style` (`true` lets a spec's `style` name it;
a style also carries `tokens` and may name `extends`: Styles, below),
`package` (config fields the build carries into the output, below), `files` (the files and
folders, relative to the mod folder, the viewer reads through `rr.mods.url`; a folder ships
whole).

## Packaged config fields

A config field that names a file beside the spec cannot reach a shared viewer as a path. The
manifest says which fields the build packages, and how, with a kind the core provides (a mod
ships no build-time code):

```json
"package": {"table": "file"}
```

- `file`: the field names a file by a path relative to the spec that stays inside the spec's
  folder (an absolute path, `~`, `..` or a link that leads out is refused with `SPEC_INVALID`).
  The build copies it to `assets/files/<scene>/<mod>/<field>/<name>` and writes that path,
  relative to the page, in the field. The mod reads it with `fetch(value)`.
- `measurement-document`: the field names a fact sheet. The build validates, copies and binds it
  and writes `document`, `sha256`, `schemaVersion`, `resolved` and `placementTolerance` in the field's place
  (measurements.md). It binds against a scene's assets, so a compare root cannot set it.

Each packaged field must be a `string` property of the mod's `schema.json`. That schema is the
config's source shape; the build derives the emitted shape from it, so a source spec that sets a
field only the build writes is refused by the schema (`additionalProperties: false`).

## A mod in one paragraph

`register(on, rr)` runs once per page with the viewer-scope `rr`. `on(event, matcher?, hook)` adds
a hook; a matcher is an object whose fields must equal the input's (`{ slot: 'panel:layers' }`,
`{ reason: 'initial' }`) or a predicate `e => boolean`. Every hook is `(rr, e, next) => result`:
`rr` is the interface scoped to the pane the event belongs to (viewer scope for viewer events),
`e` is the frozen input, and `next(e)` runs the mods beneath this one and then the core's default,
returning that result. Return without calling `next` to replace; `next({ ...e, x })` to rewrite
what the rest sees; `const r = next(e); ...; return r` to adjust the result. The module is one
file with no `import`: three.js, the vendored loaders and the pose-track sampler come through `rr`.

```js
export function register(on) {
  on('renderer.create', async (rr, e, next) => {           // adjust the result
    const renderer = await next(e);
    renderer.toneMapping = rr.THREE.NoToneMapping;
    return renderer;
  });
  on('camera.set', { reason: 'preset' }, (rr, e, next) => (                 // rewrite the input
    e.camera ? next({ ...e, camera: { ...e.camera, fov: 30 } }) : next(e)));
  on('label.create', () => null);                          // replace: no name tags at all
}
```

## Built-in mods

`mods/` holds them, each a complete example. "Default" loads beneath the spec's mods unless the
spec leaves it out with `-name`; of the default styles, the page loads only the one a spec or a
compare panel names in `style`. "Listed" loads only when the spec lists it.

| Mod | Loads | What it is |
|---|---|---|
| `stage` | default | What a style's `stage` token names: lights, grid, ground, axes, shadow, reflection, canvas (Styles) |
| `neutral`, `warm`, `dark`, `blueprint`, `cad` | default (styles) | The built-in styles (Styles; `neutral` is the default look's) |
| `appearance` | default | Part materials, and opacity and colour per target |
| `urdf` | default | URDF robots: articulation, the Joints panel, materials, collision wireframes |
| `faces` | default | B-rep face hover and selection under the Faces filter |
| `layers` | default | Named visibility layers and the Layers panel |
| `selection` | default | Picks become hover and selection state |
| `inspect` | default | The Inspect panel (Reading the model) |
| `section-outlines` | default | The section cut's outline and its length (Reading the model) |
| `frame-overlays` | default | The spec's `frameOverlays` as axes on the timeline, and the Frame sources panel |
| `animation` | default | Pose and joint tracks, and the transport |
| `highlights` | default | The spec's highlights and the Highlights panel |
| `labels` | default | Name tags with leader lines |
| `views` | default | Presets, fit, focus, compare sync and projection (Camera intents) |
| `tree` | default | The component tree (Component tree) |
| `toolbar` | default | The navigation toolbar (UI slots) |
| `viewcube` | default | The navigation cube (Navigation) |
| `ui` | default | The page chrome and each pane's status chip |
| `capture` | default | Capture mode under `?capture` (capture.md) |
| `ambient-occlusion`, `edge-lines` | default | The default look's add-ons (Look mods) |
| `id-pass` | listed | Flat per-asset colours with exact pixel counts (Look mods) |
| `section` | listed | A live cut plane with solid caps (scene-spec.md, Mods) |
| `measurements` | listed | A fact sheet drawn on the model (Opt-in data) |

## Loading mods from a spec

```json
"mods": ["./mods/callouts", "section", "-labels"],
"section": {"normal": [0, -1, 0], "offset": 0.02}
```

- An entry with a `/` or starting with `.` or `~` is a path relative to the spec. A bare name is
  looked up beside the spec, then in `~/.fuzzydroid/robo-render/mods/<name>/`
  (`ROBO_RENDER_MODS_DIR` overrides), then among the built-ins.
- The default built-ins always load beneath the listed mods; among them are the default look's
  `neutral` style and its `ambient-occlusion` and `edge-lines` add-ons (scene-spec.md, Default
  look). `-name` leaves one out; listing a mod whose name is a built-in's replaces that built-in.
  The opt-in built-ins (`id-pass`, `section`, `measurements`) load only when listed.
  Of the built-in styles, the page loads only the one the spec (or a compare panel) names in
  `style`; `rr.mods.list()` names what loaded.
- Later in the list sits higher in the stack and runs first.
- A mod's config is the top-level spec key named after it, read with `rr.mods.config()`. The
  validator accepts a top-level key only if it is a core key or a loaded mod's name, and checks
  it against the mod's `schema.json`. Each built-in with a `schema.json` owns the key of its name, so a mod that
  replaces one owns that key and its schema; a spec that disables one cannot use its key. A mod named like a core key
  (`assets`, `animations`, ...) cannot ship a schema.
- `schema.json` is a JSON Schema subset: type, properties, required, additionalProperties,
  items, enum, const, oneOf, minimum/maximum, exclusiveMinimum/exclusiveMaximum,
  minItems/maxItems, minLength/maxLength, pattern, and `default`, which the build fills in for
  an absent property (or an absent key, at the top level). Two additions: `format` `id` (a
  stable spec ID), `color` (CSS hex) or `target` (an asset ID or `assetId/node`, naming an asset
  of the same spec), and `uniqueBy` on an array (no two items share that field's value). Read
  `mods/views/schema.json`.
- In a compare spec, list mods once on the root. Each panel's spec may carry its own config for
  them; `rr.mods.config()` in that pane prefers the panel's value.
- The build copies what the viewer needs of each mod into `assets/mods/<name>/`: `mod.json`,
  `schema.json`, the module (turned into a classic script, so the output stays offline and still
  opens from `file://`) and the declared `files`; nothing else in the folder ships. Build-time
  refusals: `MOD_NOT_FOUND`, `MOD_INVALID` (manifest, api, module shape, unknown hooked event,
  foreign emit, a packaged field its schema does not declare, a shipped file that is a symbolic
  link or a declared one that is missing, a shipped text file that names a path of the build
  machine), `STYLE_TOKEN_UNKNOWN`, `STYLE_INCOMPLETE`,
  `STYLE_INVALID` (a style's tokens: Styles), `SPEC_INVALID` (config, unknown key, style).

## Run order

Viewer: every `register`, then `ui.render` for `root`, `header`, `controls`, `viewport`,
`footer`. Then, per pane: `pane.create` → `renderer.create` → `camera.create` (`reason`
`initial`) → `controls.create` → `scene.build` → the render loop
starts → `asset.load` for each asset in spec order, each followed by `material.apply` on every
mesh slot (`reason` `initial`, or `collision` on a collider) → `scene.ready` →
`label.create` for each spec label → `camera.set` (`{reason: 'preset', subject}` naming the first
preset, else `{reason: 'fit'}`, with `initial: true`). Then `ready` once every pane has loaded.
Each draw is one `tick`, whose default updates the controller, holds the depth roles (Depth
roles, below), fits the pane camera's clip planes to what it draws (Clip planes, below), runs
`labels.layout` and then `render`. The render loop emits `tick` with `reason` `loop`; `rr.renderNow()` emits one at once
with `reason` `now` and `delta` 0, so a caller that sets a time or a camera can draw that state
without waiting on the loop (called from inside a `tick`, it does nothing).

## Events

Async events may return a promise; sync events must not.

| Event | Mode | `e` | Result | Core default |
|---|---|---|---|---|
| `pane.create` | async | `{id, spec, title, mounts: {viewport, controls}}` | `{host, overlay, status, controls}` | a `.pane` element with its title; `status` null (the `ui` mod adds the status chip) |
| `renderer.create` | async | `{canvas, options}` | WebGLRenderer | sRGB, ACES, exposure 1, PCF soft shadows |
| `camera.create` | sync | `{projection, aspect, reason, previous}`; projection `perspective`/`orthographic`; reason `initial`/`replace`; `previous` the camera being replaced, else null | a three.js camera | `perspective`: PerspectiveCamera(42, aspect, 0.001, 10000) at (1.1, 0.8, 1.1); `orthographic`: an OrthographicCamera 1 m high; a replacement takes `previous`'s pose, up, clip planes and layers |
| `camera.replaced` | sync | `{camera, previous, projection}` | none | nothing |
| `scene.build` | async | `{scene}` | Scene | returns it empty (the `stage` mod adds a style's lights, grid, ground) |
| `asset.load` | async | `{asset}` (emitted spec asset) | `{root, targets, meshes, metadata, capabilities, dispose}` | primitives and GLB; anything else refuses |
| `scene.ready` | async | `{assets}` | none | nothing |
| `material.apply` | sync | `{mesh, slot, material, reason, state, asset}`; reason `initial`/`collision`/`hover`/`select`/`highlight`/`opacity` | Material | returns `material` |
| `label.create` | sync | `{id, definition, targets, mounts: {overlay, pane}}` | `{size(), place(placement), dispose()}` or null | null |
| `labels.layout` | sync | `{labels: [{id, definition, targets, handle}], camera, viewport, time}` | `[{id, visible, anchor, position, side, box?, leader?, occluded?}]` | `[]` |
| `timeline.sample` | sync | `{time, reason}`; reason `seek`/`playback` | `{time, poses, joints, frames}` | empty maps |
| `camera.set` | sync | `{camera, target, reason, sourcePaneId, subject, initial?}`; reason `preset`/`fit`/`focus`/`sync`/`viewcube`; an emitter names an intent and may leave out `camera`, `target`, `subject` (null) and `sourcePaneId` (the pane's), which the core fills in | `{camera, target}` | returns them |
| `controls.create` | sync | `{camera, canvas}` | a controller (below) | OrbitControls with damping 0.08 and screen-space panning |
| `tick` | sync | `{delta, time, viewport, reason}`; reason `loop`/`now` | none | controls, labels, `render` |
| `render` | sync | `{renderer, scene, camera, viewport}` | none | one draw call |
| `pick` | sync | `{intent, pointer, ray, candidates}`; intent `hover`/`click` | `{hits, target, face}` or null | raycast over visible candidates |
| `state.set` | sync | `{domain, key, value, source, previous}` | `{value}` | stores the value |
| `ui.render` | sync | `{scope, slot, key, model, actions, mount}` | `{update?(model), dispose?(), mounts?}` or null | a bare viewport for `root`, else null |
| `ready` | async | `{panes: [{id, index, title}]}` | none | nothing |
| `dispose` | sync | `{scope, reason}` | none | releases renderer, controls, observers |
| `parts.change` | sync | `{reason, objects?}`; reason `visibility`/`pose`/`appearance`/`cut` (a mod may add its own) | none | nothing |

After a chain the core commits the result, wherever the event was emitted from: `camera.create`
installs the camera as the pane's (the controller, pick rays, the `render` and `labels.layout`
inputs and `rr.camera` all use it from then on, its aspect follows the pane), stores state
`camera`/`projection`, and, when it replaced one, emits `camera.replaced`; `controls.create`
installs the controller as `rr.controls` (one it replaces hands over its target and is disposed);
`material.apply`
assigns the material to the mesh slot; `camera.set` first switches the projection when its camera
names another `projection` (through state `camera`/`projection`), then moves the camera
(`position`, `quaternion`, `up`, `fov`, `zoom`, `near`, `far`, and on an orthographic camera
`top`/`bottom`, its horizontal extent following the pane's aspect; arrays or three.js vectors) and
the controller's target, then calls the controller's `update()` (the default orbit controls drop
any inertia left from a drag) and fits the clip planes to the new view (Clip planes, below); `timeline.sample` poses
each `poses[target]` and sends each `joints[name]` through `state.set('joints', name)`;
`label.create` keeps the handle for layout; `labels.layout` calls each handle's `place`.
`frames` in a sample is informational: the mod that owns those objects poses them.

A controller is what moves the camera from pointer input: `object` (the camera; the core sets
it when the camera is replaced), `target` (a `THREE.Vector3`, the point it turns about),
`enabled`, `update(delta)` (each tick; true while it moved the camera), `dispose()`, and
`addEventListener`/`removeEventListener` for `change`. A mod that answers `controls.create`
(trackball, fly or turntable controls, or none) replaces the orbit controls. Controller drags
move the camera directly and are not `camera.set` events; a mod that follows them listens to
`rr.controls`' `change` event. On the default orbit controls a wheel or pinch on an orthographic
camera changes its `zoom`, not its distance.

A `material.apply` `state` the built-in appearance mod reads holds any of `hover`, `selected`,
`highlight` (accent colours, null to clear), `opacity` and `color` (a new base colour). An
`opacity` below 1 makes a material `transparent`, and a lower one also stops it writing depth (the
levels are in `mods/appearance/schema.json`), which makes the part translucent in the part model
(below): section caps and ambient occlusion leave it out. Faded further it is see-through, and
framing, the name tags' visibility pass (unless a tag points at it) and the component tree look
through it; picks do not. A mod that fades a part the same way gets the same treatment. The core emits `parts.change` (reason `appearance`) for the `material.apply` events
whose `state` sets `opacity`: one per task, naming each of their meshes once in `objects`, when
the task's synchronous work is done or at the next draw if that comes first (so fading a target
of many mesh slots is one change); (reason `pose`) after a `timeline.sample` that posed something, and
(reason `visibility`) whenever `rr.parts.hide` shows or hides an object; a mod that changes parts
some other way (a joint, a cut) emits it itself.

The built-in `animation` mod owns the timeline: `state.set('transport', 'time')` clamps to the
duration and runs `timeline.sample`, and `rr.time` reads and sets that state.

### Camera intents

A mod that wants a view names it with `camera.set` and lets the built-in `views` mod (or a mod
that replaces it) turn it into a pose: `{reason: 'fit'}` frames all the content, `{reason: 'focus',
subject}` frames one target as a fit frames the scene, `{reason: 'focus', target}` looks at a
point from the same direction and distance, `{reason: 'preset', subject}` applies a preset by id
(state `camera`/`presets` lists them, `[{id, label, projection}]`), and a `camera` with a `target`
is an explicit pose taken as given. The views mod also owns projection: `state.set('camera',
'projection', 'orthographic' | 'perspective')` replaces the camera (below).

### Selection

The built-in `selection` mod is the one place picks become state. It turns pointer input on the
canvas into `pick` events (`hover` and `click`; a hover at most once per animation frame, at the
pointer's latest position, and none while a button is held) and each result into state `hover`/`target`,
`hover`/`face`, `selection`/`target` and `selection`/`face`, by these rules: a click selects what
it lands on; a click on the selection again, on empty space, or Escape (outside a text field)
clears it; `state.set('selection', 'target', null)` is the one clear and clears a face too; a face
and a part are never selected together (setting either clears the other); a hover or selection
whose parts stop showing is cleared. A `pick` result whose `target` is `undefined` leaves the
selection alone. A mod that picks for itself (an inspector) hooks `pick` and reads the same state.

State `selection`/`filter` says what a pick lands on: `components` (the component-tree row that
holds the hit part, the asset without a tree; the default), `bodies` (the hit mesh's body target,
`rr.parts.body`) or `faces` (an analytic B-rep face). `selection`/`filters` lists the filters on
offer: `faces` only when an asset's record carries `capabilities.brep`; a filter not on offer falls
back to `components`. The faces lens opens on `faces`. Under `faces` a pick result's `face`
names the face with `name` (the B-rep record's mesh name), `index` (its B-rep face) and `mesh`
(the drawn mesh it lies on), as the built-in `faces` mod answers; the hover is `hover`/`face` and a
click `selection`/`face`, each `{mesh: name, index, body}` (`body`, the drawn mesh's body target,
says which occurrence of a part drawn more than once; a value set without it means the first),
and no part is hovered. Picks for hover and click follow the filter alike;
a mod that answers `pick` reads it with `rr.state.get('selection', 'filter')`. The tree, faces,
inspect, appearance and toolbar mods draw this state; none of them decides it.

The pane's camera may be replaced while the viewer runs: `state.set('camera', 'projection',
'orthographic' | 'perspective')` makes the views mod emit `camera.create` with `reason` `replace`
when the projection differs (a mod that emits `camera.create` itself replaces it the same way). `rr.camera` and each
event's `camera` are always the current one. A mod that keeps anything built from the camera (a
pass, a mirror camera, a cached matrix) reads the camera each time it uses it or rebuilds on
`camera.replaced`; never keep the object across frames. The core default
alone gives every pane the fixed perspective camera in the table; the views mod asks for an
orthographic one only where the spec names that projection.

A URDF asset's record (`rr.assets[id]`) carries `capabilities.articulation`: `robot` (the
urdf-loader robot), `joints()`, `joint(name)` → `{name, type, value, mimic}` or null, and
`setJointValue(name, value)`; and `capabilities.layers` `{visual, collision}`. A GLB asset's
(a converted STEP included) carries `capabilities.gltf`: `node(index)`, the object that draws the
GLB node of that index (null for none), `index(object)`, the GLB node index an object draws
(null for an object that draws none), and `accessor(index)`, a promise of that GLB accessor's
values as a typed array of its component type. A B-rep asset's carries `capabilities.brep`: `meshes` (the
drawn meshes with B-rep faces) and `record(mesh)`, that mesh's record (`meshName`, `faceIndices`
with one B-rep face per triangle, read from the GLB's `TM_brep_faces` accessor, `faces` with the
analytic record of each face, null for a free-form one). The emitted asset's `brep.records` carry
the analytic faces and the accessor (`accessor`), never a per-triangle array. A converted STEP
asset's `metadata` holds `tessellation` and `volumes` (formats.md, STEP conversion).

Built-in mods add their own events, which any mod may hook: `views.bounds` `{bounds, add}`
(grow the Box3 to cover what a fit must frame; `add(object)` adds only the geometry under it that
is shown and solid (`rr.parts.content`), in its current pose, by the same rule as the assets, and an
outline fit frames that geometry's own outline, while a box grown directly is framed by its
corners), `views.clip` `{reason, subject}` (reason `fit`/`preset`/`focus`, as in `camera.set`;
the result is an array of `THREE.Plane`s, or nothing; whatever lies on the side a plane's normal
points away from, the side three.js clipping planes discard, is left out of that framing, so a
hook returns `[...(next(e) || []), plane]`; when the planes would leave nothing, the framing is
uncut), `views.margins` `{reason, subject, viewport: {width, height}}` (the result asks for CSS
pixels at the view's edges, `{left, right, top, bottom}`, that a fit, a focus or an outline orbit
preset keeps clear; the larger of left and right applies to both sides, and of top and bottom, so
the framing stays centred, and at least a third of each side is left; a hook returns
`{...(next(e) || {}), left: Math.max(...)}`; the labels mod asks for a tag column on each side
while tags show), `views.stage` `{bounds, center, radius}` (fit stage dressing to all the content, cut or
not) and, when `section` is loaded, `section.change` `{normal, offset, enabled, caps, source}`
after every change to the cut, its plane at full precision (the cut is `normal · x = offset`). While its cut is on, `section` answers `views.clip` with its
plane, so the opening fit, the Fit button, an orbit preset and a focus frame only the kept half
and it sits centred; moving the plane never re-frames. Compare panes open on their own views; at `ready`, with sync on, the views
mod gives them one shared view (`sync` from the first pane's preset, else a `fit` to all panes'
content), and from then on a pane's orbit syncs the others (projection, position, orientation,
up, fov or orthographic height, zoom), and so does a pane that changes projection.

The views mod owns projection. At `camera.create` `initial` it asks for the opening view's
projection (the first preset's, else the spec's `views.projection`); at `replace` it keeps the
view: same direction and orbit target, and the view's height at the target (a perspective camera's
`2 d tan(fov / 2)`, an orthographic one's `(top - bottom) / zoom`), turning back into the last
perspective field of view. Presets, fits and focus answer in the pane's projection: an
orthographic `camera.set` result carries `projection`, `top`, `bottom` and `zoom`; the clip
planes are the core's in either projection (Clip planes, below).
`views.fit.mode` decides whether a fit, a focus and an orbit preset framed by `fit` frame the
content's projected outline (the default) or its bounding sphere (scene-spec.md, Views).

### Clip planes

Each tick the core sets the pane camera's `near` and `far` from where what it draws lies: per
drawn mesh, line or point object (visible, with a visible material, the stage dressing and
see-through parts included), the view depths its world box reaches inside the frustum's sides,
its bounding sphere where that lies clear of the eye and the sides, and, for a mesh or line
segments whose box holds the eye, the primitives around the eye. A perspective camera's `near`
sits 2 % in front of the nearest such point (never nearer than 1/1000 of the orbit distance) and
its `far` 2 % beyond the farthest; an orthographic camera's slab is that depth range widened by
2 % (`near` may be negative). So depth resolution where the content is is as fine as the view
allows, and nothing drawn is clipped. The `camera.set` commit fits them too, once it has moved the
camera, so a `near` or `far` in its result does not last; a mod that draws the scene with a camera
of its own (a mirror) sets that camera's planes.

A placement's `anchor`, `position` (where the leader meets the tag), `box` `[x, y, width,
height]` and `leader` (a polyline) are CSS pixels in the pane; `occluded` marks a tag whose
target is hidden behind other parts.

## `rr`

| Member | What it is |
|---|---|
| `api`, `THREE`, `vendor` | `1`; three.js; `{THREE, OrbitControls, GLTFLoader, URDFLoader, EffectComposer, RenderPass, SSAOPass, OutputPass}` |
| `track` | `prepare(definition, object)`, `sample(track, t)`, `prepareJoint(definition, value)`, `sampleJoint(track, t)`, `easedFraction(fraction, easing)` (the fraction clamped to 0..1, smoothstepped for `easeInOut`), `frameDistance(radius, fov, aspect, padding)` |
| `renderer`, `scene`, `camera`, `controls`, `canvas` | the pane's (null at viewer scope or before they exist); `camera` is whichever camera the pane has now, `controls` its controller |
| `spec` | the pane's emitted spec, deep-frozen (the document spec at viewer scope) |
| `assets` | asset id → `{id, asset, root, meshes, metadata, capabilities, dispose}` |
| `resolve(target)` | Object3Ds registered for an asset or `asset/node` target |
| `parts` | the pane's part model (below); null at viewer scope |
| `time` | `get()`, `set(t)`, `duration` |
| `state` | `get(domain, key)`, `set(domain, key, value)` (runs `state.set`) |
| `ui` | `slots` (mount elements), `theme` (`set`, `get`, `all`), `mount(key, {title, order, model, actions})`, `css(id, text)` (a stylesheet added to the page once under that id), `capture` (true when the page was opened with `?capture`: leave interactive chrome out), `motion` (`ease(t)`, the cubic ease-in-out eased moves follow; `instant`, true under `prefers-reduced-motion` and in capture mode, when a move happens in one step) |
| `emit(event, e)` | runs a core event (then its commit) or one of this mod's own `<name>.<event>` events |
| `mods` | `config(name?)`, `list()`, `has(name)`, `url(path)` (a file in this mod's folder that its `files` declares; any other path throws) |
| `diagnostic(code, message, level?)` | a notice of the pane (every pane's at viewer scope), in state `status`/`notices`; `level` `'error'` or warning; `message` is its plain-language line |
| `refuse(code, message)` | stops the viewer with a typed runtime refusal |
| `pane`, `panes`, `mod` | `{id, index, title}` or null; every pane's `rr` for this mod; this mod's name |
| `renderNow()` | draws the pane now (every pane at viewer scope): one `tick` with `reason` `now` |

Nothing is drawn over the model for a notice. Each pane keeps state `status`: `text` (its own
status: loading, ready) and `notices` (its warnings and non-fatal errors, the viewer's included:
`{code, message, level, conversion, mod?, event?}`). The built-in `ui` mod draws them as the status
chip it adds to the `pane.create` result: the count after the status (`Ready · 1 error · 2
warnings`; red while any error stands), and a dismissible list on a click, errors first, each its
message over its code. The build's conversion notes arrive the same way (`conversion` true). A refusal (`rr.refuse`, a failed
load, a mod that breaks, a tick that fails) is fatal: the viewport shows what failed in its
place and nothing draws after it. `RoboRender.diagnostics()` lists every notice either way, and
`RoboRender.verdict()` resolves, once the viewer is ready or has stopped, to `{ready, error,
diagnostics}` as they stand then (`ready` false and `error` the fatal code once one has stopped it).

## Part model

`rr.parts` says what each object of the pane's scene is and whether it shows, so every mod
classifies, hides and frames parts by one rule. Parts are the asset meshes; an asset record's
`capabilities.layers.collision` groups are its colliders (a URDF robot's collision geometry);
stage dressing is whatever a mod marks with `dress` (the stage's grid and ground, edge lines, frame
axes, the section plane and handle, face overlays). Visibility combines every reason that hides an
object: a layer, a component's eye, an asset the spec starts hidden. An object shows once no
reason hides it, so no writer undoes another's.

| Member | What it is |
|---|---|
| `kind(object)` | `part`, `collider`, `dressing` or null (not in any asset), by the object or its nearest classified ancestor |
| `asset(object)` | the id of the asset it belongs to, else null |
| `meshes(target?)` | the part meshes (no colliders, no dressing) under a target (an id or an object), every asset's without one |
| `shown(object)` | drawn now: it and every ancestor visible |
| `hide(object, key, hidden)` | one reason's say in `object.visible`; `key` names the reason (`layer:<id>`, `visibility:<target>`, or a mod's own); emits `parts.change` `visibility` when the object shows or hides |
| `seeThrough(mesh)` | every material transparent below opacity 0.5 |
| `translucent(mesh)` | every material transparent and writing no depth |
| `cut(object)` | every part mesh under it lies wholly where its material's clipping planes cut away |
| `content(roots?, {solid?})` | the shown objects carrying geometry under the roots (every asset's root without them), children first, dressing and what hangs under it left out; with `solid`, see-through parts too |
| `bounds(roots?, {solid?})` | the world box of that content; with `solid`, of the solid content unless all of it is see-through |
| `color(item, base?)` | a material's (or a mesh's first material's) colour before any accent, a `THREE.Color`; with `base`, records it (the appearance mod records every base colour it sets) |
| `dress(object, name?)` | marks stage dressing, optionally under a name; returns the object |
| `name(object, name)` | names a helper object without making it dressing (section caps); returns the object |
| `named(name)` | the objects in the scene under that name |
| `dressing()` | every stage-dressing object in the scene |
| `body(mesh)` | the mesh's body target: a target of the asset that resolves to that mesh alone, else `<asset>/<mesh name>#<n>`, which `rr.resolve` reaches |
| `axes()` | `{up, X, Y, Z}`: the source's up axis and its X, Y and Z axes in the viewer's Y-up frame, by the first asset that records them |
| `depth(object, role)` | declares how the object and everything under it is drawn against the surface it sits on: `below`, `on` or `over` (Depth roles, below); returns the object; another role throws |
| `depthOf(object)` | the depth role it is drawn with, its own or its nearest declared ancestor's, else null |

Names the built-ins give: `grid` and `ground` (the stage's), `edge-lines`, `frame-overlay`,
`section-plane`, `section-handle`, `section-cap` and `section-outline`,
`face-selection` and `face-hover`, and `measurement`.

### Depth roles

Two surfaces at the same depth tie: which one shows at a pixel depends on draw order, the depth
test's tie rule and the GPU's rounding, so they flicker in checkerboards and starbursts as the view
moves (z-fighting). A surface that sits on another one declares how it is drawn against it, and
the core draws it so the two never tie, at every distance, zoom and projection:

| Role | Drawn | Built-ins that declare it |
|---|---|---|
| `below` | always loses a depth tie: a polygon with a polygonOffset of +1 depth slope and +64 depth-buffer steps; a line or point, or a mesh drawn with a wireframe material (WebGL draws it as lines; polygonOffset does not reach any of them), 1 pixel's worth of view depth and 64 steps farther | the stage's grids and grounds, the section plane's sheet and border |
| `on` | always wins a depth tie over what it lies on: the same offsets toward the camera | section caps, section outlines, face washes and borders, edge lines, a URDF robot's collision wireframes, the viewcube's hover regions |
| `over` | without depth (no depth test, no depth write), transparent, after every other surface (renderOrder 10000) | the section handle, frame overlays, measurement drawings |

`rr.parts.depth(object, role)` gives every material under the object that state when it is
declared and again on each tick, so a material swapped in or a child added later takes it too; an
object taken out of every scene is forgotten. A material under a role does not set
polygonOffset itself: the core refuses one that does (the hook that declared it fails, or the
tick, `MOD_HOOK_FAILED` or `VIEWER_RUNTIME_ERROR`, naming the object). Give a dressing object
materials of its own, since the role changes them. A role biases depth, not position, so a floor
sits exactly at the content's foot and a cap exactly in its plane. Surfaces that only meet along a
line (a part standing on the ground, a plane cutting a part) need no role.

State domains the built-ins use: `hover`/`selection` (key `target` and `face`, a B-rep face
`{mesh, index}` or null; `selection` also `filter` and `filters`; Selection above), `layers` (layer id → bool),
`joints` (joint name → value; the Joints panel's Reset eases every slider joint back to the
start pose through it, along a cubic ease-in-out over 450 ms, at once under
`prefers-reduced-motion` and in capture mode), `transport` (the `animation` mod's: `time`, `duration`,
`playing`, `loop`, `speed`, `enabled`), `frames` (overlay id → bool), `labels` (`shown`: the name tags show while true; false
at opening unless the spec's `labels` is `{show: true, items}`; `settled`: false from a change the
tags follow, a camera move or resize, a `parts.change` or a web font that loads, until a visibility
pass has measured it, then true; a tick with `reason` `now` measures a change at once, the loop on
its first tick after the change stops), `render` (`flat`: while true, a
mod that post-processes
the `render` step draws plain instead), `id-pass` (`enabled`, `result`), `section` (`enabled`,
`caps`, `handle`, `normal`, `offset`; any mod may set these to drive the cut), `section-outlines`
(`outline`: `{enabled, length, segments, assets}`, the cut's outline length in metres, null while the
cut is off, and each asset's share), `measurements` (`document`, `resolved`, `stale`: the ids of
the measurements whose parts moved, `shown`: id → bool), `viewcube` (`hover`:
the cube region under the pointer, such as `top`, `front-right` or `top-front-right`, else null),
`camera` (`projection`: `perspective` or `orthographic`; setting it replaces the camera;
`presets`: the presets a `camera.set` preset may name), `status` (`text`, `notices`; above),
`visibility` (target → shown: the core hides the objects the target resolves to through
`rr.parts.hide`, key `visibility:<target>`, so a layer and an eye, or two eyes, never undo each other; a component-tree
row's target hides that component and everything under it; fits, focus and picks skip hidden parts),
and at viewer scope `compare` (`sync`). Under the faces filter the `faces` mod washes the hovered
face faintly and the selected face strongly with a border, and in capture mode `capture`
(`active`: true; the capture mod's).

## Page facade

A page script, a test or the capture driver drives the viewer through `window.__roboRender`, set
once the viewer is ready. It is built on the mod API alone (the viewer-scope `rr`), so it promises
no more than this page does. `pane` is a pane index, the first pane's without one.

| Member | What it is |
|---|---|
| `api`, `lens`, `mods`, `panes` | `1`; the lens; the loaded mods' names; `[{id, index, title}]` |
| `assets(pane?)` | the pane's asset ids |
| `state.get(domain, key, pane?)`, `state.set(domain, key, value, pane?)` | pane state, through the same `state.set` chain |
| `time.get(pane?)`, `time.set(t, pane?)`, `time.duration(pane?)` | the timeline of every animated pane (state `transport`/`enabled`), or of one; `set` returns the times set (null for a pane that does not move) |
| `view(id)` | a `camera.set` preset in every pane that has that preset; returns their ids, throws when none has it |
| `renderNow(pane?)` | draws now (every pane without one) |
| `diagnostics()` | every notice so far |
| `verdict()` | a promise of `{ready, error, diagnostics}` as they stand (`RoboRender.verdict()`) |
| `info()` | `{dpr, viewport, webgl: {vendor, renderer, version}, duration, config, panes: [{id, animated, canvas, css, views, projection}]}`: the viewport rect in CSS pixels, the spec's `capture` config, per pane its canvas size, CSS size and preset ids (`views`) |
| `frame(t)` | one captured frame: sets every animated pane to `t`, draws once (one `tick`), waits two painted frames and returns `{times, stats, cameras}`: per pane the time set, `{colours, lumaStd}` of its canvas, and `{type, view, projection, rect}` (row-major matrices and the canvas rect in the viewport); rejects with the fatal error when the viewer has stopped |

## UI slots and theme tokens

Slots are promised, DOM structure and CSS classes are not (the page hooks below are). `root` may be replaced whole; its
handle must return `mounts` with at least `viewport` (and `header`, `controls`, `footer` if it
wants those slots). `rr.ui.mount(key, ...)` adds a panel to the pane's controls (or the viewer's
at viewer scope), ordered by `order`, and renders it through `ui.render` with slot `panel:<key>`;
it returns `{update(model), remove(), element}`. A `ui.render` hook that returns null hides that
panel. Built-in panels: `tree` 10, `highlights` 15, `animation` 20, `layers` 30 (with two layers or
more), `measurements` 32 (when listed, with measurements to show), `section` 35 (when listed),
`inspect` 50, `frames` 60, `joints` 70, and `comparison` 1000 at viewer scope.

The default built-in `toolbar` renders slot `toolbar` (pane scope) once the pane's assets are
loaded, into an element it places at the bottom centre of the pane (`rr.ui.slots.pane`); a page
opened with `?capture` never shows it. Its model:

| Field | Value | Action |
|---|---|---|
| `focus` | `{enabled}`: whether there is a selection | `focus()`: a `camera.set` focus on it; `fit()`: a fit |
| `views` | `[{id, label}]`, state `camera`/`presets` | `view(id)`: a `camera.set` preset |
| `filter` | `{value, options: [{value, label, enabled, title}]}`; enabled are the ones state `selection`/`filters` offers | `filter(value)`: state `selection`/`filter` |
| `labels` | `{shown}`, or null when the spec has no tags | `labels(shown)`: state `labels`/`shown` |

`update(change)` receives the fields that changed. A layout mod that hooks the slot draws the same
controls its own way, moves `e.mount` elsewhere, or returns null to drop the bar.

`rr.ui.theme.set({...})` at viewer scope styles the page; at pane scope it styles that pane.
CSS tokens: `--bg`, `--panel`, `--panel-raised`, `--ink`, `--muted`, `--line`, `--line-strong`,
`--accent`, `--accent-soft`, `--warning`, `--danger`, `--shadow`, `--stage` (pane background),
and `colorScheme`. Name tags read `--label-bg`, `--label-ink`, `--label-border`,
`--label-accent`, `--label-leader`, `--label-halo`, `--label-font`, `--label-font-size`,
`--label-max-width` and `--label-occluded-opacity`, each falling back to the tokens above. Scene
tokens: `--stage` (the pane background), `palette` (a list of `#rrggbb`, which a part without a
colour of its own takes one of by its asset id; or `model`, which keeps every part's colour from
its model, a part without one in `#cccccc`), `roughness`, `metalness`, `sceneAccent` (hover and
selection tint), and `stage`: what the built-in `stage` mod builds around the content, placed
whenever the views mod fits the stage.

### Styles

A style is a mod with `"style": true` whose manifest declares its tokens, in three groups: `ui`
(the CSS tokens above and `colorScheme`, set on the page for the document's style), `scene`
(`--stage`, `palette`, `roughness`, `metalness`, `sceneAccent`, set on each pane in that style) and
`stage` (below). A style sets every token, or names another style in `extends` and lists only what
it overrides (`ui` and `scene` token by token, `stage` field by field):

```json
{"name": "teal", "api": 1, "description": "The warm style with a teal accent.", "style": true,
 "extends": "warm", "tokens": {"scene": {"sceneAccent": "#0f8f83"}}}
```

The build resolves `extends` (a style the spec loads, else a built-in one; `extends` passes on
tokens only, not the base style's module) and checks every name against the known set: an unknown
group or token is `STYLE_TOKEN_UNKNOWN`, naming it and listing the valid ones; a token left unset
is `STYLE_INCOMPLETE`, naming it; a value the stage does not take is `STYLE_INVALID`. Nothing falls
back to a default palette or accent. The page sets the style's resolved tokens before any hook
runs: the `ui` group at boot, the `scene` and `stage` groups before each pane's `pane.create`, so a
style's module (when it has one; a style that is tokens alone needs none) may adjust them from its
config there (`mods/neutral/mod.js`). The built-in styles are manifests to read: `mods/warm/mod.json`,
and `mods/cad/mod.json`, which extends `neutral` and turns on the CAD options.

The `stage` token names a light rig and turns on the options it wants; every option is off unless
the token sets it (`none` or `false` turns one off that an extended style turned on):

| Field | Values | What the stage builds |
|---|---|---|
| `lights` | `fixed`: `hemiSky`, `hemiGround`, `hemi`, `keyColor`, `key`, `fillColor`, `fill` | a hemisphere, a shadow-casting key and a fill light at fixed places around the content |
| | `view`: `hemiSky`, `hemiGround`, `hemi`, `key`, `keyShadowShare`, `rim`, `shadowMapSize` | a hemisphere, a white key split into a shadow-casting share and an unshadowed copy, from just behind the camera at 50.8° elevation, and a rim from the opposite side at 19° casting shadows too (PCF radius 4); aimed at each preset or fit, still while orbiting |
| `toneMapping` | `aces` (the core's), `none` | `none`: no tone mapping, exposure 1 |
| `exposure` | number | the renderer's tone-mapping exposure |
| `canvas` | `light` (`#ffffff`), `dark` (`#2e3440`), `none` | a flat CAD canvas as the pane background (CSS `--stage`; `scene.background` cleared at `scene.ready`) |
| `grid` | `lines`: `gridColor`, `gridColor2`, `gridOpacity` | a fixed grid of 40 lines a side under the content |
| | `adaptive` (needs `canvas` or `floor`); `none` | CAD layout lines in the canvas's ink (with a floor and no canvas, the light or dark canvas's ink by the floor's brightness): minor and major levels 0.01 m × 5^k spaced by the zoom, cross-faded so nothing pops, major every fifth line, fading toward the horizon |
| `axes` | `true` | the two horizontal source axes as lines through the origin (X red, Y green, Z blue, by each asset's recorded source up axis, so a Z-up model shows red X and green Y) |
| `shadow` | `contact`: `shadowColor`, `shadowOpacity` | an invisible ground under the content that catches the key light's shadow only |
| | `top-down`; `none` | a soft shadow cast straight down (a top-down silhouette of the assets, blurred; the ground under it keeps 80 %) |
| `reflection` | `true` | a faint mirror image of the content in the ground, fading with height |
| `floor` | `#rrggbb`, `none` | a floor of that colour under the content, solid out to the horizon fade the grid uses (it follows the camera's distance, so the floor shows no edge at any zoom), beneath the grid, axes, shadow and reflection |
| `groundAt` | `lowest` (default), `origin` | the CAD ground's height: the content's lowest point, or the origin |

Every shadow fits the content: each shadow camera spans the content's bounding sphere, and its
normal and depth biases are a fixed share of one shadow-map texel at that span (the normal bias
grows with a soft shadow's filter radius), so parts of any size get the same shadows and no
self-shadow banding. Every grid and ground lies at the content's foot with the depth role `below`,
so the content standing on it wins every depth tie. The floor, the top-down shadow and the
reflection show only while the camera is above the ground, fading in as it rises to 0.05 orbit
distances above it (an orthographic view: as its line of sight tilts down by as much), so orbiting
under the ground shows the content at full contrast without a pop; the grid and the axes stay from
below. The floor, the adaptive grid, the axes, the top-down shadow and the reflection are one
shader on one transparent plane, so they composite the same way straight to the canvas and through
a post effect; their passes draw only asset roots. With an orthographic camera the grid level
follows the view's height over its zoom, and the horizon fade the distance a 42° perspective view
of the same height would need; the mirror camera is of the pane camera's kind. Grid and axis
lines are one CSS pixel wide at every zoom, in both projections. Their ink and the top-down
shadow level come out as set without a tone mapper (`toneMapping` `none`); under a tone-mapped
style plus `ambient-occlusion` the final pass tone-maps the plane too. The fixed grid and the contact ground are stage dressing named `grid` and `ground`, the CAD
plane is stage dressing named `ground`. A token set at run time that the stage cannot build (a
missing field, a value it does not take) stops the viewer with `MOD_HOOK_FAILED` naming the field.

## Page hooks

A page script or test drives the built-in controls through these attributes and ARIA states, which
the built-ins keep within API 1 (a mod that draws a slot its own way need not carry them):

| Where | Hooks |
|---|---|
| any `rr.ui.mount` panel | its element carries `data-panel` (the key) and `data-order`; a compare pane's group `data-panel="pane-<id>"` |
| `toolbar` | the mount `data-robo-render-toolbar` (the pane id); buttons `data-action` `fit`, `focus` (disabled with nothing selected), `views`, `filter` (its text the current filter), `labels` (`aria-pressed`); menus `role=menu` with `data-menu` `views` or `filter`; their items `data-preset` (the preset id) or `data-filter` (`role=menuitemradio`, `aria-checked`, disabled where unavailable, a title saying why) |
| `viewcube` | its canvas, buttons and menu `data-robo-render-viewcube` (the pane id); buttons `data-action` `home`, `menu`, `turn-left`, `turn-right` (the roll arrows), `step-up`, `step-down`, `step-left`, `step-right` (the step triangles; these six `display:none` outside a face view and during a move); in its `role=menu`, items `data-action` `menu-home`, `projection-perspective` and `projection-orthographic` (`aria-checked`), `set-home`, `reset-home` (hidden until a home is set), `menu-fit` |
| `tree` | `role=tree`; each drawn row `role=treeitem` with `data-target`, `aria-level`, `aria-selected`, `aria-expanded`, `data-state` (any of `see-through`, `cut`, `hidden`) and `data-hover` while lit by a hover; its eye the row's button with `aria-pressed` (shown); the filter an `input type=search`; the panel's `data-build-ms` (time to build and draw the list) |
| `layers` | a checkbox per layer with `data-layer`, labelled by the layer's label |
| `measurements` | in its panel a checkbox per measurement with `data-measurement` (the id), labelled by the fact's label and value; on the model each label `data-measurement`, with `data-stale` while stale |
| `section-outlines` | the cut outline's readout in the Section panel, `data-section-outline` |
| `urdf` (Joints) | Reset `data-action="reset-joints"`; per joint a range input and an output beside the joint's name |
| `ui` (notices) | the status chip is `pane.create`'s `status`, with `data-level` `error` or `warning` while notices stand; its list `role=dialog` named "Viewer notes", one item per notice (message, then code), closed by its "Close" button; a fatal error `role=alert` in the viewport |

## Component tree

The default built-in `tree` (config `expand`: levels open at first, else a tree of up to 60 rows
opens whole and a larger one its top level; `showMeshes`: also list the meshes inside each
component) mounts `panel:tree` in each pane: per asset its real hierarchy. A glTF or converted
STEP asset lists its named nodes, skipping unnamed wrappers, merging a row that has one child and
no geometry of its own with that child, naming a node that carries only an occurrence id by its
mesh, and showing a name that repeats its enclosing component's by the part that differs. A URDF
asset lists its links nested by parent joint, each with the joint's type. Each row's target is its
node or link name where that name is unique to it, else `<asset>/<name>#<n>`, which the mod adds
to the `asset.load` result's `targets`. A row's eye is `state.set('visibility', target, shown)`;
a click sets `selection`, a hover `hover` (a 3D hover lights the row and scrolls the list to it), a
double-click is a `camera.set` focus. Its `pick` hook turns a 3D pick on an asset into the deepest
row holding the hit mesh, so hover and selection land on components; under the `bodies` filter
it lands on the mesh's body target (`rr.parts.body`), and the row holding it lights. Rows whose
part meshes the part model calls see-through or cut are dimmed, and rows follow `parts.change`.
The list draws only the rows in view and gains a filter past 30 rows. Every row keeps its whole text: each level steps in the same, the rows are as wide as the widest shown row and the list scrolls sideways, with each row's eye held on the list's visible right edge. The panel's model is
`{roots: [{key, kind, label, detail, title, color (an asset row's: its base colour), expanded, children}], selection, hover,
status(key), rowFor(target)}` (`status` → `{visible, shown, seeThrough, cut}`: `visible` its own
eye, `shown` whether it is drawn) and its actions `hover`, `select`, `focus`, `setVisible(key,
shown)`, so a layout mod can draw the same tree its own way.

## Look mods

`neutral`, `ambient-occlusion` and `edge-lines` are the default look (scene-spec.md, Default look);
`id-pass` loads when listed. Every built-in style is the `stage` mod built from its `stage` token
(above): `warm`, `dark` and `blueprint` use the fixed lights, a grid of lines and a contact
shadow; `neutral` and `cad` the view lights.

| Mod | Config (its `schema.json`) | What it does |
|---|---|---|
| `neutral` (style) | `backdrop`, `matte`, `keyShadowShare`, `shadowMapSize`, `ground` | The view lights, no tone mapping, sRGB out; the key's shadow-casting share and the rim cast PCF shadows onto every part; a light floor reaching the horizon with the `adaptive` grid and the `top-down` shadow on it (all off with `ground` false); the backdrop as the scene background; every part matte (`matte` assets more so), metalness 0. Its token values are `mods/neutral/mod.json`. |
| `cad` (style) | none | Data only (`mods/cad/mod.json`): the neutral style's view lights untone-mapped, the `light` canvas, the `adaptive` grid, `axes` and the `top-down` shadow; palette `model` (each part keeps its model's colour). |
| `ambient-occlusion` | `radius`, `minDistance`, `maxDistance`, `samples`, `ground` (defaults: `DEFAULTS` in its `mod.js`) | Works with perspective and orthographic cameras (the occlusion shaders' depth reconstruction follows the pane's camera each tick, so a replaced camera needs no rebuild); another kind of camera draws plain with one `AO_CAMERA_UNSUPPORTED` warning. Sends the `render` draw (the rest of the `render` chain still runs) into a multisampled target with depth and stencil, then SSAOPass → OutputPass to the screen, so the style's tone mapping and sRGB encode still happen once. The occlusion's normal/depth pass keeps each material's clipping planes, stencil test and write masks, so a section cut-away half casts no occlusion and caps occlude only where they are drawn. Distances are scene metres whatever the camera's near/far. Lines, wireframe meshes (drawn as lines), translucent parts and stage dressing (the part model's) stay out of the occlusion. The sample kernel and noise come from a fixed seed, so a frame repeats exactly from run to run. Draws plain while `render`/`flat` is true. |
| `edge-lines` | `targets`, `exclude` (asset ids), `angle`, `color`, `opacity` (defaults: `DEFAULTS` in its `mod.js`) | An `EdgesGeometry` line child under every part mesh, so lines follow poses, layers, visibility and the mesh material's clipping planes (a section cut clips them). A URDF asset (or any asset with an articulation capability) never gets lines; naming one in `targets` raises a warning. A robot imported as a plain mesh needs `exclude`. |
| `id-pass` | `background` (`#000000`), `exclude`, `enabled` (start on) | `state.set('id-pass', 'enabled', true)` draws each asset in its own flat unlit colour and hides everything else; each time it turns on it also renders one frame without multisampling and counts pixels exactly, storing `{width, height, background, legend, pixels, backgroundPixels, otherPixels}` as state `id-pass`/`result` and emitting `id-pass.render` with it. `false` restores materials, visibility and background. Accents keep applying to the real materials underneath. |

Hard rules for looks: never outline robot links; no tone mapping in the neutral look (ACES lifts
and flattens it); a post effect leaves tone mapping and the sRGB encode to one final OutputPass
and honours `render`/`flat`; it calls `next` with the renderer pointed at its own target rather than
drawing the scene itself, so the `render` hooks of the mods below it still run (section, for one,
updates its caps there). A `render` hook that draws, draws into the current render target; one that
draws an extra pass into its own target first (a shadow or mirror pass) puts back the renderer's
target and clear colour before `next`, updates the camera's matrices itself (the draw that would
has not happened yet), and reuses the lights' shadow maps only once they exist (a material drawn
before its light's map is made draws nothing, as in a capture's first frame). Every look works in
both projections: metres per pixel at the target are `2 d tan(fov / 2) / height` for a perspective
camera and `(top - bottom) / zoom / height` for an orthographic one, whose distance changes nothing
on screen; a pass with a camera of its own (a mirror) uses the pane camera's kind.

## Navigation

| Mod | Config (its `schema.json`) | What it does |
|---|---|---|
| `viewcube` | `corner` (`top-right`), `size` (130 px), `labels` (on), `home` (a preset id), `capture` (off) | A labelled cube on its own small canvas in a corner of each pane, turning with the pane camera, drawn in perspective, with the source axes as a red/green/blue triad from its (-X, -Y, -Z) source corner (in a face view the rods behind the face hide, and only their ends show past it) and a soft shadow on the ground under it. Faces are named in the source convention: in the Y-up internal frame TOP is +Y, FRONT +Z and RIGHT +X, which is FRONT looking from -Y for a Z-up source and from +Z for a Y-up one. The face, edge or corner the camera looks from is tinted, hover lights the one under the pointer blue with its outline; a click turns the camera to look from there (face: orthogonal; edge: 45° between two faces; corner: isometric), keeping the orbit target and distance, world up, and a top or bottom view a hair off the pole so orbiting from it stays upright; a drag orbits. Hovering the cube shows a home glyph off its top-left corner, far enough out that no axis letter touches it in any orientation, and a menu glyph off its bottom-right corner. Its face names and axis letters are drawn in the Inter typeface the viewer bundles, so they measure the same on every machine. Home goes to the view set as home, else `home`, else the first preset, else the pane's opening view (its direction and up, upright whatever the view was rolled to since) fitted to the content (through the views mod's own `preset`/`fit` handling, then eased there). The menu holds Go home, Perspective and Orthographic (state `camera`/`projection`, so the view keeps its direction and size), Set current view as home, Reset home (once one is set) and Fit. In an orthogonal view, with the pointer over the cube and no move under way, two curved arrows round the top-right corner turn the view 90° about the line of sight, and four triangles off the cube's edges, pointing at it, step to the face beside the one in view on that side of the screen (from FRONT: TOP, BOTTOM, LEFT, RIGHT): the view rolls a quarter turn over that edge, so the face it left lies on the opposite side and the opposite triangle steps back, and after a quarter turn each triangle still names its screen side. The cube is unlit: flat light grey faces with bold dark names and thin grey edges; glyphs white with a grey outline on a light page (by its `colorScheme`) and light with a near-black outline on a dark one, light blue under the pointer; the cube fades to half away from the pointer. Each control is a focusable button that shows only its glyph. A face click in an orthographic pane gives a true orthographic view (a top or bottom view sits a micro-radian off the pole). Every move is `camera.set` with reason `viewcube`, eased along a cubic ease-in-out over 350 ms (one event under `prefers-reduced-motion` and in capture mode), so compare-view sync and every `camera.set` hook follow it. A page opened with `?capture` hides the cube unless `capture` is true; the pane's canvas never holds it. |

## Opt-in data

| Mod | Config (its `schema.json`) | What it does |
|---|---|---|
| `measurements` | `factsheet` (a fact sheet, relative to the spec) | The build validates the sheet (references/measurements.md), packages it byte for byte with its resources into `assets/measurements/`, binds every measurement's subjects to the converted assets, and emits `document`, `sha256`, `schemaVersion`, `resolved` and `placementTolerance` in the config's place. At `scene.ready` the mod loads the document into state `measurements`/`document` and the binding into `measurements`/`resolved`, loads every overlap region, and draws each measurement on the model with a label giving its value and its basis in words (measurements.md, Drawn on the model); a measurement whose parts moved is grey, dashed and labelled stale until they are back (state `measurements`/`stale`). The Measurements panel shows and hides each (state `measurements`/`shown`). A document, resource or binding that does not load stops the viewer with `MEASUREMENTS_UNAVAILABLE`. |

## Reading the model

Default built-ins that read out what is selected or cut; each states no more than an exact record
or the drawn triangles give, and labels which.

| Mod | Config | What it does |
|---|---|---|
| `inspect` | none | The Inspect panel, from the selection mod's state alone. Under the Faces filter, a selected B-rep face: its surface type and parameters (normal, a point on it and its offset for a plane; axis, a point on it, radius and diameter for a cylinder; apex, axis, half and apex angle for a cone; centre and radius for a sphere; centre, axis and both radii for a torus), exact from its analytic record carried into the world; its area (the sum of its triangles') and position (their area-weighted centroid), approximate. Under Components or Bodies, a selected part: its bounding size along its own axes, approximate from its vertices, and its volume, exact, where the build recorded it (a STEP part that is a closed solid). Points and directions read in the model's axes (`rr.parts.axes()`), lengths in millimetres; a placement that scales unevenly gives no exact value and says why. Exact edge measurements stay with the fact sheet. The panel model is `{filter, kind, title, axes, rows: [{name, value, basis, how}], note}`: `kind` `face`, `part` or null, `basis` `exact` or `approximate`. |
| `section-outlines` | none | With `section` listed: the cut's outline, cut from the triangles of every part the caps fill at the plane `section.change` carries, drawn as a crisp line over the caps (dressing `section-outline`, depth role `on`, held a hair off the plane on the side the caps are seen from), and its length at the foot of the Section panel, labelled approximate: traced on the mesh, with the tessellation's deflection where the asset records it. A `section.change` or `parts.change` marks it stale; the next draw traces it once in `render`, before anything is drawn. State `section-outlines`/`outline`, as of the last draw. |

## Rules

- `next` may be called once; a second call throws, naming the mod.
- A mod that breaks stops the viewer with `MOD_HOOK_FAILED`, shown in the viewport like any fatal
  error, its message naming the mod, the event, the error and where it was thrown (the packaged
  script, `assets/mods/<name>/<module>`, with the line and column of the mod's own module): a hook
  (or its matcher) that throws, a sync hook that returns a promise, a second `next` call, a result
  event's hook that returns nothing without calling `next`, a `register` that throws (event
  `register`), and an error the mod's own code throws outside any hook (a frame callback, an event
  listener, an observer, a timer: event `callback`) or a promise of its that rejects unhandled
  (event `promise`), told by the mod's script in the error's stack. The failure carries `mod`, `event`, `script`, `line` and `column` in
  `RoboRender.diagnostics()`, the verdict turns not ready, and the page facade's `frame` rejects
  with it. A listed mod whose script did not load stops it with `MOD_MISSING`, naming the script.
- A pane's WebGL context that the browser takes away (a GPU reset, too many contexts) stops the
  viewer with `WEBGL_CONTEXT_LOST`, naming the pane: the canvas would stay blank. A mod that draws
  with a renderer of its own does the same for its canvas with `rr.refuse('WEBGL_CONTEXT_LOST', ...)`
  (the viewcube does).
- `dispose` runs when the page is really unloading: a `pagehide` that puts the page in the
  back/forward cache leaves the viewer as it is, so Back and Forward bring it back live.
- Returning nothing after `next` keeps `next`'s result. Returning nothing without `next` means null
  for `label.create`, `pick` and `ui.render`.
- A mod emits core events and its own `<name>.<event>` events, and may hook any mod's events.
- `rr` is frozen and is one stable object per pane per mod: keep per-pane data in a `WeakMap`
  keyed by it.
- Only what this page lists is promised within API 1; names and shapes only grow. Anything else
  (core internals, DOM structure, CSS classes, built-in mods' private state) may change.
- No network at viewing time: whatever the mod needs ships in its folder.
- Spec text goes into the page with `textContent`, never as HTML.
- `rr.refuse` is for a spec or launch the viewer cannot honour, not for a mod's own bug; it is never
  isolated like a failure: the viewer stops with that code.
- Camera layer 31 is reserved for the labels mod's part-ID pass. Section caps need the stencil
  buffer: a mod that renders the scene into its own target (as `ambient-occlusion` does) gives that
  target a stencil buffer, and a pass that redraws the scene through an override material keeps
  each material's clipping planes and stencil state.
- Draw order (`renderOrder`) decides blending and stencil sequences, never which surface wins in
  depth (a depth role does that). The built-ins use: -1 the stage's grounds (blended first, under
  everything), 0 parts and the rest, 900 to 999 section caps and their stencil counters (three per
  cap colour, after opaque parts and before transparent ones), 10000 the `over` role (the core's).
  A mod that draws in this order picks a value outside these bands, or the band of the kind of
  thing it draws.

## Checking a mod

```bash
python3 "$SKILL_DIR/scripts/mods.py" validate <mod-dir>   # manifest, module, hooked events, schema
python3 "$SKILL_DIR/scripts/mods.py" test <mod-dir>       # headless Chrome; fails on any diagnostic
python3 "$SKILL_DIR/scripts/mods.py" list                 # built-ins and the user mods folder
```

`test` builds the mod's `fixture.json` (or a built-in fixture of primitives, a highlight, labels,
layers, a preset and a pose track) with the mod at its normal stack position (a default built-in
where the default stack puts it, any other mod on top), loads it in headless Chrome, scrubs the
timeline, selects a part, and fails on any diagnostic or console error. Chrome is found on PATH or in its usual
install location; `ROBO_RENDER_CHROME` names another. `tests/test_mod_contract.py` holds the
core to this page, reading the page only through what it promises (`tests/harness.py`).
