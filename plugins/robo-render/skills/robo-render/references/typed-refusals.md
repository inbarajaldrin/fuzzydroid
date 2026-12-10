# Typed refusals

All expected inability is machine-readable JSON. CLI refusals use exit code `2` and this shape:

```json
{
  "status":"refused",
  "refusal":{
    "code":"FRAME_UNDECLARED",
    "stage":"validation",
    "reason":"assets[0] of scene.json ('bracket', part.stl) is STL, which does not state its up axis. Its geometry spans 10 x 20 x 0 file units along the file's X, Y and Z axes.",
    "remedy":"Set assets[0].upAxis (X, Y or Z) in the spec of scene.json."
  }
}
```

## Build and script refusals

| Code | Meaning |
|---|---|
| `SPEC_INVALID` | Required field, type, ID, target syntax, or lens contract is invalid. |
| `SOURCE_MISSING` | A declared source file does not exist. |
| `FORMAT_UNSUPPORTED` | No adapter is intentionally provided for this format. |
| `DEPENDENCY_MISSING` | A required core or format-adapter Python package is absent; or a tool is: Chrome or Chromium for capture and `mods.py test`, ffmpeg with libx264 for video, an Open CASCADE binding, trimesh or ffmpeg for the measured explainer. The remedy names the install. |
| `DEPENDENCY_VERSION` | An adapter's package is not its pinned release (the reason names both, the remedy the install command), or an Open CASCADE binding lacks a method the explainer's exact queries need. |
| `CONVERSION_FAILED` | The selected converter rejected or produced invalid output, or a file's own frame metadata (a DAE `<unit meter>` or `<up_axis>`) is malformed. |
| `FRAME_UNDECLARED` | Neither the file nor the spec states an asset's units or up axis (STL and OBJ always need both declared, STEP its up axis), or a STEP file's length unit cannot be read. The reason names the asset (`assets[i]` of its spec file), the field, and the geometry's extents in file units as evidence (a STEP file: the unit entities it found); the remedy names the spec field to set. |
| `FRAME_CONFLICT` | The spec declares units or an up axis that differ from what the file itself states. The reason names both values and the spec field. |
| `FRAME_UNSUPPORTED` | A file states units the viewer has no name for (formats.md, Coordinate invariant, lists the names). |
| `URDF_INVALID` | XML or robot/link/joint structure is invalid. |
| `URDF_PACKAGE_UNRESOLVED` | A `package://`, `file://` or path mesh or texture does not resolve to a file on this machine. |
| `XACRO_UNEXPANDED` | URDF still contains xacro tags or substitutions. |
| `BREP_METADATA_MISSING` | Face identity is needed (the faces lens) but the asset declares no `TM_brep_faces`. |
| `BREP_FACES_INVALID` | A GLB declares `TM_brep_faces` but it does not describe every triangle one to one: a triangle primitive without it, a `faceIndices` count that is not the triangle count, a face number past `faces`, or a `faces` entry out of place. The reason names the primitive; the remedy is to convert the STEP source with robo-render, or to remove the extension and render without faces. |
| `USD_FEATURE_UNSUPPORTED` | A USD feature would be lost by the mesh adapter. |
| `USD_MATERIAL_UNDEFINED` | A USD mesh is bound to a material with no surface shader and authors no `primvars:displayColor`, so the stage says nothing about its look. |
| `LENS_FEATURE_UNSUPPORTED` | A lens does not support a requested feature: pose-track `animations` under `faces` or `articulated`. |
| `JOINT_TARGET_NOT_FOUND` | A joint-animation track names a joint the URDF lacks. |
| `JOINT_ANIMATION_UNSUPPORTED` | A joint track targets a fixed, mimic or non-scalar joint, puts a rate track on a finite joint, names a finite joint without limits, or sits outside the articulated lens. |
| `JOINT_LIMIT_EXCEEDED` | A position-track key lies outside the URDF joint's lower/upper limits. |
| `MOD_NOT_FOUND` | A listed mod is not at its path, beside the spec, in the user mods folder, or built in. |
| `MOD_INVALID` | A mod's manifest, API version, module shape, hooked or emitted events, or schema is invalid. |
| `STYLE_TOKEN_UNKNOWN` | A style's manifest names a token group or token outside the known set (a misspelling); the reason names it and the remedy lists the valid ones. |
| `STYLE_INCOMPLETE` | A style leaves a required token or stage field unset and does not `extends` a style that sets it; the reason names what is missing. |
| `STYLE_INVALID` | A style's token value is of the wrong kind or not one the stage takes, or its `extends` names no style or forms a cycle. |
| `MEASUREMENTS_INVALID` | A fact sheet breaks the measurement contract (references/measurements.md), or an explainer's `FactSheet` would: a fact without a source or with an unknown origin, a repeated key, a derived fact that drifted from its inputs, units a value cannot be shown in. The reason names the fact or measurement and the rule. |
| `MEASUREMENTS_VERSION` | A fact sheet's `schemaVersion` is missing or is not the integer 1. |
| `MEASUREMENT_SUBJECT_UNRESOLVED` | A measurement subject names an asset, occurrence, primitive or face the converted scene does not have, ambiguously, or a face on an asset without face identity. |
| `MEASUREMENT_SUBJECT_MISMATCH` | A measured face's analytic signature is not the converted face it names (different surface, normal, axis, position or radius). |
| `MEASUREMENT_STALE` | A measured asset no longer sits where it was measured (its pose or up axis differs), or the scene reads it in other units than it was measured in. |
| `MEASUREMENT_FRAME_UNSUPPORTED` | A measurement frame or a measured asset's pose scales unevenly, or names unknown units. |
| `GEOMETRY_REFUSED` | A measured-explainer query cannot stand behind its answer: solids that do not overlap, a plane that misses, a failed Boolean, a zero direction, a backend that is not an exact `SolidBackend`. |
| `PAGE_INVALID` | A measured-explainer page cannot be written honestly: a figure that is missing, outside the page folder or of an unknown type, a callout behind the camera, or a host the page cannot be opened on. |
| `CAPTURE_INVALID` | A capture request the viewer cannot honour: time outside the timeline, nothing to animate, unknown camera, odd video size, wrong suffix. |
| `CAPTURE_UNAVAILABLE` | The viewer was built without the `capture` mod, or a mod kept it out of capture mode. |
| `CAPTURE_BACKEND_MISMATCH` | Chrome's WebGL renderer is not the requested `gpu`/`cpu` backend (a silent fallback). |
| `CAPTURE_DPR_UNSUPPORTED` | A pane's canvas is not CSS size × DPR, so the media would be upscaled. |
| `CAPTURE_BLANK` | A captured canvas holds a single colour: nothing was drawn. |
| `CAPTURE_FAILED` | Chrome, the viewer (an error-level diagnostic), ffmpeg or the receipt privacy check failed. |
| `PLATFORM_UNSUPPORTED` | Headless Chrome (capture, `mods.py test`) was asked for on a platform other than macOS or Linux. Building a viewer works anywhere. |
| `CAPTURE_RECEIPT_MISMATCH` | `capture.py check`: a media file differs from its receipt. |

Do not catch these and continue with a partial scene. Display runtime refusals in the viewer and
return build-time refusals to the invoking agent verbatim.

## Viewer errors

The viewer stops, showing the error in the viewport and reporting it as the verdict's `error`,
with:

| Code | Meaning |
|---|---|
| `CORE_MISSING` | `assets/robo-render-core.js` did not load. |
| `VENDOR_BUNDLE_MISSING` | The vendored three.js and urdf-loader bundle did not load. |
| `MOD_MISSING` | A listed mod's script did not load. |
| `MOD_HOOK_FAILED` | A mod's hook threw or broke the hook contract, its `register` threw, or its own callback or promise failed outside any hook; the message names the mod, the event and what went wrong. |
| `TARGET_NOT_FOUND` | A highlight, label, appearance entry or animation names a target the loaded model lacks; the message names the spec field and the targets the asset has. |
| `JOINT_TARGET_NOT_FOUND`, `JOINT_ANIMATION_UNSUPPORTED` | As at build time, for a joint track the loaded robot cannot drive. |
| `URDF_INVALID` | The browser's URDF loader could not parse the robot. |
| `BROWSER_RESOURCE_BLOCKED` | The browser could not fetch a robot's meshes, normally because the page was opened from `file://`. |
| `SPEC_INVALID` | The emitted spec lacks a style's tokens; rebuild the viewer. |
| `UI_VIEWPORT_MISSING` | A root layout returned no viewport mount. |
| `CAMERA_INVALID`, `CONTROLS_INVALID` | A `camera.create` or `controls.create` chain returned no camera or controller. |
| `WEBGL_CONTEXT_LOST` | The browser took a pane's or the view cube's WebGL context away; reload the page. |
| `MEASUREMENTS_UNAVAILABLE` | The packaged measurement document, a binding or an overlap region did not load. |
| `VIEWER_RUNTIME_ERROR` | Anything else that failed, a tick included. |

## Viewer warnings and non-fatal errors

These do not stop the viewer. Each is a notice on the pane's status chip and in
`RoboRender.diagnostics()`; a capture records them in its receipt and fails on an error-level one
(`CAPTURE_FAILED`). The build's own conversion notes (`MATERIAL_*`, `USD_*`; formats.md) arrive
the same way.

| Code | Level | Meaning |
|---|---|---|
| `BROWSER_RESOURCE_BLOCKED` | warning | The page was opened from `file://` and has models to fetch; serve the folder over HTTP. |
| `FORMAT_UNSUPPORTED` | error | A robot's mesh is in a format the browser's URDF loader cannot read. |
| `BREP_FACES_INVALID` | error | A drawn mesh's B-rep faces do not match their records one to one. |
| `FACE_NOT_ANALYTIC` | warning | A click under the Faces filter landed on a triangle with no supported analytic face; no face is selected. |
| `JOINT_UI_UNSUPPORTED` | warning | A moving joint that is not continuous, revolute or prismatic gets no slider in the Joints panel; the message names it. |
| `EDGE_LINES_ROBOT` | warning | `edge-lines` `targets` names a robot, which never gets lines. |
| `AO_CAMERA_UNSUPPORTED` | warning | The pane's camera is neither perspective nor orthographic, so it draws without ambient occlusion. |
| `SECTION_NORMAL_INVALID` | warning | `section.normal` has zero length; the cut runs along +Z. |
| `SECTION_CAPS_UNAVAILABLE` | warning | The renderer has no stencil buffer, so the cut shows without caps. |
| `VIEWCUBE_HOME_UNKNOWN` | warning | `viewcube.home` names no camera preset; home is the first preset. |
