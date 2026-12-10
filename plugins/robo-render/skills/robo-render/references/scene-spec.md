# Scene-spec reference

The authoring document is JSON with `"schemaVersion": 1`.
Unknown keys are rejected where they could hide a typo.
All IDs match `[A-Za-z][A-Za-z0-9_.-]*` and are stable within the spec.

## Minimal scene

```json
{
  "schemaVersion": 1,
  "title": "Clearance around the bracket",
  "assets": [{"id": "bracket", "path": "./bracket.stl", "units": "mm", "upAxis": "Z"}],
  "highlights": [{"target": "bracket", "color": "#ef4444"}],
  "labels": [{"target": "bracket", "text": "Keep this envelope clear"}],
  "views": [{"id": "overview", "position": [0.8, 0.6, 0.8], "target": [0, 0, 0]}]
}
```

`lens` defaults by format: URDF → `articulated`, two nested specs → `compare`, and everything
else, STEP/STP included, → `scene`. A STEP part keeps its face identity under the scene lens, so
the selection filter still offers Faces; `faces` opens on that filter and is only ever named.

## Top-level fields

| Field | Type | Meaning |
|---|---|---|
| `schemaVersion` | integer, required | `1`. |
| `title` | string | Viewer title; default `3D showing`. |
| `description` | string | Short explanatory subtitle. |
| `lens` | enum | `auto`, `scene`, `articulated`, `faces`, `compare`. |
| `style` | string | `neutral` (default), `warm`, `dark`, `blueprint`, `cad`, or a loaded style mod. |
| `coordinateSystem` | object | Optional; when given, `{"units": "m", "upAxis": "Y", "handedness": "right"}`, the scene world's (anything else is refused: declare a source's frame on its asset). |
| `assets` | array | File-backed or procedural assets. |
| `highlights` | array | Stable target/color bindings; config of the `highlights` mod. |
| `labels` | array or object | Name tags (stable target/text bindings), or `{show, items}`; config of the `labels` mod. |
| `layers` | array | Named viewer toggles; config of the `layers` mod. |
| `views` | array or object | Named camera presets, or `{projection, fit, presets}`; config of the `views` mod. |
| `appearance` | array | Opacity and colour per asset or part; config of the `appearance` mod. |
| `tree` | object | `{expand, showMeshes}` for the component tree; config of the `tree` mod. |
| `jointValues` | object | Initial URDF joint values in radians or meters: the start pose the Joints panel's Reset returns to (a joint not named starts at zero). |
| `animations` | array | Scene-lens per-asset keyframed pose tracks. |
| `jointAnimations` | array | Articulated-lens named URDF joint tracks. |
| `frameOverlays` | array | Typed, time-bound frame axes resolved into the scene frame. |
| `compare` | array | Exactly two `{id,title,spec}` nested-spec references. |
| `mods` | array | Mods to load above the built-ins, by path or name; `-name` leaves a built-in out. |
| *mod name* | any | That mod's own config, checked against its `schema.json`. |

## Default look

A spec that says nothing about its look renders in the `neutral` style with the
`ambient-occlusion` and `edge-lines` mods, fits frame the content's outline (Views), and section
caps are hatched. `style` names another style; the two look mods work under any style and stay
loaded until the spec leaves them out with `"mods": ["-ambient-occlusion", "-edge-lines"]`. Edge
lines never outline a robot (URDF) asset. In code these defaults are `DEFAULT_STYLE` and
`DEFAULT_LOOK` in `scripts/mods.py`, `FIT` in `mods/views/mod.js` and `capHatch` in
`mods/section/mod.js`; what each look mod does and its config are in [mods.md](mods.md).

## Assets

A file asset accepts:

```json
{
  "id": "arm",
  "path": "/authoring-only/path/arm.urdf",
  "format": "urdf",
  "units": "m",
  "upAxis": "Z",
  "packageRoots": {"description_package": "/path/to/package/root"},
  "pose": {"position": [0, 0, 0], "quaternion": [0, 0, 0, 1]},
  "layer": "visual",
  "visible": true
}
```

`format` may be omitted when the suffix is unambiguous. `units` and `upAxis` are required exactly
where the file does not state them: both for STL and OBJ, `upAxis` for STEP, and for DAE and USD
whichever the file leaves unauthored. A declaration for a file that states its own must agree
with it. GLB, glTF and URDF are in their standard's frame unless declared otherwise (see
[formats.md](formats.md)). `packageRoots` is valid only for URDF
authoring and is removed from emitted output. A mapping value is the directory replacing
`package://PACKAGE/`.

A procedural asset replaces `path` with one primitive:

```json
{"id":"keepout","primitive":{"type":"box","size":[0.4,0.2,0.1]},"color":"#f59e0b"}
```

Supported primitives are `box` (`size`), `sphere` (`radius`), and `cylinder` (`radius`,
`height`). Dimensions are positive meters; zero or negative sizes are refused. `pose.euler` is XYZ
radians; do not provide it together with `quaternion`. `pose.scale` is one number or three non-zero
factors (default 1). An asset's `color` (CSS hex) and `opacity` (0 to 1) override its own appearance.

## Targets, highlights, labels, and layers

Use `assetId` for an entire asset and `assetId/node-or-link-name` for a GLB node or URDF link.
A URDF link target is that link's own visual and collision geometry, not the links below it.
A GLB node answers to its source name and to the name three.js gives it (spaces become `_`;
`:`, `.`, `/`, `[` and `]` are dropped), so a STEP part such as `leg:1` can be named either way.
It also answers to either form of the name of the mesh it draws, which is where a STEP file whose
occurrences carry only ids (`NAUO3`) keeps each body's name; every node drawing that mesh answers.

```json
"highlights": [
  {"target":"arm/wrist_link","color":"#ef4444","opacity":1,"note":"Pinch zone"}
],
"labels": [
  {"target":"arm/wrist_link","text":"Protect this wrist"},
  {"target":"arm/tool0","text":"Tool frame","priority":2,"occluded":"show","side":"right"}
],
"layers": [
  {"id":"visual","label":"Visual geometry","visible":true},
  {"id":"collision","label":"Collision geometry","visible":false}
]
```

A highlight's `color` defaults to `#ef4444`; `opacity` (0 to 1) also fades the target; a `note`
lists the highlight in the Highlights panel, whose rows focus their target. A label's `offset`
moves its anchor from the target's bounds centre (meters, default `[0,0,0]`); `color` tints its
border and leader. A layer's `label` defaults to its `id` and `visible` to `true`; an asset joins
the layer its `layer` field names (default `visual`), and a URDF asset's visual and collision
geometry also join `visual` and `collision`. A robot offers "Visual geometry" (shown) and
"Collision geometry" (hidden) beside the declared layers, unless they name those ids. Collision
geometry draws as a wireframe that wins depth ties with the visual surface it lies on and casts
and receives no shadow. The Layers
panel appears only when there are two layers or more; a part's own eye in the component tree
shows and hides it.

`appearance` sets the appearance of any target once every asset exists, where an asset's own
`color` and `opacity` would cover the whole file:

```json
"appearance": [
  {"target": "scanner/scanning_volume", "opacity": 0.15},
  {"target": "arm/wrist_link", "color": "#e2e8f0"}
]
```

`opacity` (0 to 1) below 1 makes the part transparent, and lower opacities make it stop writing
depth (so what lies behind or inside it stays visible, it casts no shadow, gets no section cap
and stays out of ambient occlusion) and then let framing and the name tags look through it; the
levels are in `mods/appearance/schema.json`. It is still picked and labelled. `color` (CSS hex) is its
base colour; hover, selection and highlight tints apply over it. Entries apply in order, so a later
part entry refines an earlier whole-asset one; a highlight's `opacity` wins over both. A URDF link's
collision geometry keeps its own look. The shape is `mods/appearance/schema.json`.

The builder validates syntax; a label, highlight or material entry whose target the loaded model
lacks stops the viewer with `TARGET_NOT_FOUND`, naming the spec field and the targets the asset
has. Labels are always inserted as text, never HTML.

A label points at a visible surface point of its target's own geometry (a URDF link's own
meshes, never the links below it; a frame with no geometry at its origin) and its tag sits in
a column beside the model. `priority` (number, default 0) decides which tags give way when a
column is full; `occluded` (`dim` default, `hide`, `show`) says what a tag does while its
target is hidden behind other parts; `side` (`auto`, `left`, `right`) pins the column. A
non-zero `offset` (metres) replaces the surface point with a fixed point that far from the
centre of the target's own geometry. Tags open hidden; the toolbar's Labels button shows and
hides them. While they show, a fit, the opening fit and a focus keep a tag column clear on each
side of the model. To open with them shown, give `labels` as an object:

```json
"labels": {"show": true, "items": [{"target":"arm/wrist_link","text":"Protect this wrist"}]}
```

The full shape is `mods/labels/schema.json`.

## Views

A preset is exact: applied once, from numbers alone, and never followed or re-zoomed. The first
preset is the opening view; the toolbar's Views menu offers each by its `label` (default its
`id`). Two forms:

```json
{"id":"risk","position":[0.7,0.45,0.7],"target":[0,0.2,0],"fov":35}
{"id":"front","orbit":{"azimuth":30,"elevation":20,"fit":0.8,"frameRadius":0.42},"fov":30,"aspect":1.5}
```

`position` and `target` are internal meters/Y-up; `target` defaults to the origin for a
position preset and to the centre of the visible content's bounding sphere for an orbit.
`fov` is the vertical field of view in degrees (default 42). `up` (default `[0,1,0]`) rolls the
camera, and orbiting then turns about it.

`orbit` places the camera around the target: `azimuth` degrees about world up (0 looks from
+X, positive turns toward -Z, counterclockwise seen from above), `elevation` degrees above the
horizon (-90 to 90), at distance `distance`, else framed so the content fills `fit` (default 0.8)
of the view, by the spec's fit mode (below). With `frameRadius` `r` (or in `sphere` mode, with `r`
the content's bounding radius) the distance is `r / (fit * tan(fovMin / 2))`: a sphere of radius
`r` fills `fit` of the narrower field of view; give a batch of shots the same `frameRadius` and
`target` to share one framing. `fovMin` uses `aspect` (width/height) when given, else the pane's,
so a preset with `aspect` frames identically in any window of that shape; a pane of another shape
shows more or less at the sides. The clip planes are fitted to what the pane draws whenever the
view or the content moves, so every part draws at any distance.
Camera paths are not part of the spec.

`projection` is `perspective` or `orthographic`. Give it per preset, or once for the spec with the
object form, which also sets the projection of the opening view and of a fit:

```json
"views": {"projection": "orthographic", "presets": [
  {"id": "iso", "orbit": {"azimuth": 45, "elevation": 35.264, "fit": 0.8}},
  {"id": "plan", "position": [0, 2, 0.000002], "target": [0, 0, 0], "height": 1.2},
  {"id": "eye", "projection": "perspective", "orbit": {"azimuth": 30, "elevation": 20}, "fov": 30}
]}
```

An orthographic preset sits where its perspective twin would and draws parallel lines parallel.
`height` (metres) is how much it shows vertically; without it an orbit with `fit` shows the
radius at `fit` of the narrower half-view, and otherwise (an explicit position, or an orbit with
`distance`) it shows what a perspective camera of the preset's `fov` shows at the target.
Zooming an orthographic view changes its zoom, never the distance, and nothing clips at any
zoom.

`fit` in the object form chooses how a fit frames the content:

```json
"views": {"fit": {"mode": "sphere"}, "presets": [
  {"id": "hero", "orbit": {"azimuth": 40, "elevation": 22, "fit": 0.85}, "fov": 30}
]}
```

`mode` `outline` (the default) frames what the content covers on screen from the view's
direction: the camera moves along and across the line of sight until the projected outline of the
content's hull fills the tighter side of the view and sits centred on both axes, so a long robot
arm or a flat fixture fills the frame instead of floating in the middle of its sphere. `sphere`
frames the bounding sphere of the visible content, as described above. In outline mode an orbit
preset's `fit` is the share of the tighter side the outline fills; with a `target` the target stays
put and the outline's furthest side reaches that share. `margin` (default 0.08) is the share of
the view left empty on each side for a Fit, the opening fit and a focus on one part (a
double-click on its component-tree row, a Highlights row, or the toolbar's Zoom to selection),
which frames that part in the same mode. Parts hidden from the component tree are left out of
every fit and focus. An orbit with `distance` or
`frameRadius` frames exactly as given in either mode. Framing looks at the solid parts: a
see-through part (mods.md, Part model; a scanning volume or keep-out zone faded through
`appearance`, an asset's `opacity` or a highlight) does not stretch it, unless every part framed
is see-through. With a `section` cut on, framing leaves out the half the cut removes, so
what is kept sits centred; if the cut removes everything, framing takes the uncut content.
Both modes work in both projections, apply only when a preset, a fit or a
focus is applied, and never re-frame while orbiting. The viewcube's menu, `state.set('camera', 'projection', ...)` from a mod, or
`window.__roboRender.state.set('camera', 'projection', ...)` from a page switch a pane's
projection and keep the view direction, the orbit target and the size of the view at the target.

## Asset animations

Scene-lens animation uses absolute asset poses in internal meters/Y-up coordinates:

```json
"animations": [{
  "target": "movingPart",
  "delay": 0.25,
  "easing": "easeInOut",
  "keys": [
    {"t": 0, "position": [-0.12, 0.04, 0]},
    {"t": 1.2, "position": [0, 0.04, 0], "quaternion": [0, 0, 0, 1]},
    {"t": 2.0, "position": [0, 0.02, 0]}
  ]
}]
```

`target` must be an asset ID; node/link tracks are not accepted. Times are seconds,
non-negative, and strictly increasing within a track. There may be only one track per asset.
`delay` defaults to zero. `easing` is `linear` by default or `easeInOut` (smoothstep) and is
applied independently to each key interval.

Position uses linear interpolation and quaternion uses shortest-path spherical interpolation.
Omitting either component holds its most recently specified value, beginning from the asset's
authored pose. Before `delay`, the authored pose is held. If the first key is later than `t=0`,
the viewer interpolates from the authored pose at local time zero. After the last key, its pose
is held. These rules also define scrubbing, so evaluating the same time always produces the same
pose regardless of playback history. Assets without a track remain static.

## Frame overlays

Frames are an overlay, not a render mode. The spec carries each frame's poses as samples
already in the scene frame, and `authority` names where they came from; robo-render draws them
without treating one source as equivalent to another:

```json
"frameOverlays": [{
  "id": "measuredFrames",
  "label": "Recorded tool frames",
  "authority": {"kind": "recorded_tf", "reference": "episode17Tf"},
  "samplingClock": "simulation_time",
  "axisLength": 0.08,
  "lineWidth": 0.004,
  "frames": [{
    "id": "tool0",
    "parent": "base_link",
    "samples": [
      {"t": 0, "position": [0.2,0.3,0.1], "quaternion": [0,0,0,1]},
      {"t": 1, "position": [0.3,0.3,0.1], "quaternion": [0,0,0,1]}
    ]
  }]
}]
```

`authority.kind` is one of `live_tf`, `recorded_tf`, `recorded_pose`, `usd_prim`, or
`declared_graph`. `reference` is an opaque stable name, never a local source path. The clock is
`static`, `simulation_time`, `recorded_time`, or `wall_time`. Static frames have exactly one
sample at `t=0`; every other displayed pose carries its applicable timestamp. Positions and
quaternions are absolute in the emitted scene coordinate system (meters, Y-up, right-handed).
Axes are thick line segments without arrowheads: X red, Y green, Z blue. The sidebar exposes
the authority, clock, visibility, and individual frame names; dynamic frames share the normal
timeline and scrub deterministically.

`faces` and `articulated` refuse the presence of `animations` with `LENS_FEATURE_UNSUPPORTED`; a robot
moves through `jointAnimations`. Compare panels may each reference a scene or articulated spec
with its own independent animation controls; do not put `animations` on the compare root.

## Joint animations

The articulated lens animates named URDF joints on the shared timeline. A constant-rate track:

```json
"jointAnimations": [{
  "joint": "spindle", "mode": "rate", "rate": 12.566370614359172, "duration": 2.0,
  "delay": 0.0, "start": 0.0
}]
```

`rate` is radians per second, over `duration` seconds after `delay`. `start`
defaults to the joint's value at load (`jointValues`, else zero). Before `delay` the start
holds; after `duration` the end value holds. Rate tracks drive continuous joints only.

A keyed position track:

```json
"jointAnimations": [{
  "joint": "slide", "mode": "position", "easing": "linear", "delay": 0.0,
  "keys": [{"t": 0.0, "value": 0.0}, {"t": 1.0, "value": 0.04}]
}]
```

At least two keys; the first at `t=0`, times strictly increasing. Values are radians for
continuous and revolute joints and meters for prismatic ones; `easing` is `linear` or
`easeInOut`, per key interval. Before `delay` the first value holds; after the last key its
value holds. One track per joint. Sampling depends only on time, so scrubbing reproduces the
same pose. A `mimic` joint follows its driver.

The build refuses a joint the URDF lacks (`JOINT_TARGET_NOT_FOUND`), a fixed, mimic or
non-scalar joint or a rate track on a finite joint (`JOINT_ANIMATION_UNSUPPORTED`), and a
revolute or prismatic position key outside the URDF limits, or such a joint without limits
(`JOINT_LIMIT_EXCEEDED`, `JOINT_ANIMATION_UNSUPPORTED`). `jointAnimations` outside the
articulated lens is `JOINT_ANIMATION_UNSUPPORTED`.

## Mods

```json
"mods": ["./mods/callouts", "section", "-labels"],
"section": {"normal": [0, -1, 0], "offset": 0.02}
```

`section` is a built-in that loads only when listed: a live cut plane `normal·x = offset`
(metres; the normal points at the half that is cut away) with solid caps, a drag handle and a
Section panel. Each cap keeps its part's hue at a CIELAB lightness `capContrast` (default 30) away
from the part's own, darker on a light part and lighter on a dark one, with 45° hatch lines at a
fixed on-screen pitch (`capHatch`, default true), so cut faces read on an assembly of one colour;
`capColor` gives every cap one colour instead. A face lying exactly in the plane goes with the
half that is cut away, so a cut that lands on one (two parts that touch there, a wall's inner
face) is clean, never a speckle; caps hide the plane's tinted sheet. While the cut is on, the
opening fit, the Fit button, an orbit preset framed by `fit` and a focus frame only the kept half;
dragging the plane never re-frames. Its config is in `mods/section/schema.json`.

A top-level key outside this table is accepted only when it names a loaded mod; it is that
mod's config. List mods on a compare root, not in its panels; a panel's spec may carry its own
config for them. Resolution, ordering and the mod API are in [mods.md](mods.md).

## Compare

```json
{
  "schemaVersion":1,
  "title":"Before and after",
  "style":"dark",
  "compare":[
    {"id":"before","title":"Before","spec":"./before.json"},
    {"id":"after","title":"After","spec":"./after.json"}
  ]
}
```

A compare root draws no scene of its own: `assets`, `frameOverlays`, `jointValues` and
`animations` belong in a panel's spec, and the root refuses them (`SPEC_INVALID`).
Nested specs must be non-compare specs. The compiler embeds their normalized data and prefixes
their output asset names. Each panel owns its animation timeline. With "Synchronize views"
on (the default), both panels open on one view, the first panel's first preset or else a fit to
both panels' content, and orbit together. No nested source path survives in the emitted spec.

## Emitted form

The compiler replaces `path`, `packageRoots`, and compare `spec` paths with relative `uri` data
and normalized nested panels. It adds:

```json
"coordinateSystem":{"units":"m","upAxis":"Y","handedness":"right"},
"normalization":{"sourceUnits":"mm","sourceUpAxis":"Z","appliedAt":"conversion","rootMatrix":[...]},
"diagnostics":[]
```

Before writing, a privacy check refuses the build if any emitted key or string carries a
machine path: the home directory, a Windows drive or share path, a `file:` or `~/` path, or a
POSIX path of two or more segments that starts at a common OS root (`/Users`, `/home`, `/tmp`,
`/private/var`, `/opt`, ...) or whose first two segments exist on this machine. Names with a
leading slash, such as ROS frames and topics (`/tf frame tool0`, `/robot1/base_link`), are text,
not paths, and pass.

The emitted `mods` lists the resolved stack, bottom first, as
`{name, api, builtin, style, script}`, plus `files` for a mod that declares runtime files and
`tokens` for a style; each mod's shipped files sit in `assets/mods/<name>/`.

Every output includes both an embedded copy in `index.html` and the independently validatable
`assets/scene-spec.json`.
