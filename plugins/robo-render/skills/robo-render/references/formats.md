# Formats, dependencies, and coordinate handling

## Tiers

| Format | Tier | Conversion/viewing path |
|---|---|---|
| GLB/GLTF | core | A GLB keeps its binary chunk byte for byte; its JSON chunk is rewritten (exporter extras and machine paths stripped, materials normalized, a declared frame added as a root node). GLTF consolidates to GLB with `trimesh`. |
| STL/OBJ | core | `trimesh` + `numpy` → GLB. Declare units and up-axis when source conventions differ. |
| URDF | standard | `xml.etree` resolves metadata/resources; meshes become GLB; vendored `urdf-loader` parses and articulates in the browser. |
| DAE | adapter | Requires `pycollada`; `trimesh` → GLB. DAE unit/up-axis metadata can be incomplete. |
| STEP/STP | adapter | Requires `cadquery-ocp` (OCP); `scripts/step_glb.py` reads, meshes and writes GLB with `TM_brep_faces` on every triangle. |
| USD/USDA/USDC/USDZ | adapter | Requires `usd-core`; walk mesh prims, translate UsdPreviewSurface materials, and export through `trimesh`. Textured materials also need `pillow`. A mesh bound to a material with no surface shader takes its `primvars:displayColor`, and is refused (`USD_MATERIAL_UNDEFINED`) when it authors none. |

Install a format adapter only when its input occurs, at the release robo-render pins (another
release can read or mesh the same file differently, so the adapter refuses it with
`DEPENDENCY_VERSION`):

```bash
python3 -m pip install 'cadquery-ocp==8.0.1.1.0'
python3 -m pip install 'pycollada==0.9.3'
python3 -m pip install 'usd-core==26.8' pillow
```

The scripts import these packages lazily. Missing or incompatible packages produce a JSON typed
refusal instead of a traceback or incomplete viewer.

## Coordinate invariant

The rendered world is right-handed, Y-up, meters. Conversion records `sourceUnits` (a unit name:
`m`, `cm`, `mm`, `um` or `µm`, `in`, `ft`), `sourceUpAxis`, `appliedAt`, and the 4×4 row-major
`rootMatrix`.

Each format has one adapter (`scripts/conversion.py`), and each adapter applies the frame
exactly once, in one place, which `appliedAt` names: `conversion` (baked while re-exporting
through trimesh: STL, OBJ, GLTF, DAE, USD), `glb-root` (one added root node: GLB, STEP),
`viewer-root` (the viewer's asset root: URDF), or `source` (nothing to apply:
primitives, a meters/Y-up GLB). Every adapter carries an asset's `color` and `opacity` into its
emitted record.

- GLB: canonical meters/Y-up. Its binary chunk is kept byte for byte, so `TM_brep_faces` and every
  mesh survive; declared `units` or `upAxis` add a root node with that frame. A GLB that declares
  `TM_brep_faces` must carry it on every triangle primitive, one to one, or it is refused
  `BREP_FACES_INVALID`.
- GLTF: canonical meters/Y-up; converted through trimesh with any declared frame.
- STL/OBJ: the files state neither units nor up-axis, so the spec declares both (validation
  refuses the asset with `FRAME_UNDECLARED` otherwise); conversion scales the declared units to
  meters and rotates the declared up-axis exactly once.
- DAE: the file's own `<unit meter>` and `<up_axis>` are its frame. A declared `units` or
  `upAxis` must agree with what the file states (`FRAME_CONFLICT` otherwise) and supplies what the
  file leaves out (`FRAME_UNDECLARED` when neither states it). A malformed `<unit meter>` or
  `<up_axis>` is refused, and a file unit that is not one of the unit names is
  `FRAME_UNSUPPORTED`. Inside a URDF a DAE mesh is loaded as ROS's RViz loads it: its
  `<unit meter>` scales it (1 when absent, as COLLADA defines) and its `<up_axis>` is not applied,
  because URDF mesh geometry is already in link coordinates.
- URDF: geometry stays in link-local coordinates; the viewer applies one root matrix to the
  completed robot. URDF is meters/Z-up by specification. Declared `units` or `upAxis` state that
  the whole robot was authored otherwise, and are applied at that root: link origins and meshes
  scale and turn together, joint angles are unchanged, and prismatic values stay in the file's
  own units. Per-mesh units belong in the URDF's own `<mesh scale>`. A revolute or prismatic
  joint needs a `<limit>` (its `lower` and `upper`, 0 when absent as the URDF specification
  defines, set the joint's range) and is refused without one, or with `lower` above `upper`; equal
  bounds lock the joint (its slider shows the value, disabled). `effort` and `velocity` are
  recorded only when the file states them.
- STEP: the file states its length unit (its geometry context's `GLOBAL_UNIT_ASSIGNED_CONTEXT`)
  and no up-axis, so the spec declares `upAxis`. A file whose length unit cannot be read (none,
  several, or one without a unit name) is refused, and a declared `units` must agree with it.
  OCP converts the file to meters in the STEP axes (see STEP conversion below). The adapter wraps
  the GLB scene in one root node that rotates the declared up-axis to Y, and records
  `appliedAt: glb-root` with that matrix.
- USD: the DAE rule, with the stage's authored `metersPerUnit` and `upAxis` as the file's
  statement. What the stage leaves unauthored the spec declares; OpenUSD's own fallbacks
  (centimetres, Y up) are never used.

## STEP conversion

`scripts/step_glb.py` reads the STEP with OCP's XCAF reader (names, colours, assembly), meshes
each part once, at a chord height of 0.1% of the part's own bounding-box diagonal and at most
20° (0.35 rad) of turn per segment, so a part's triangle count does not grow with its size, and
writes the GLB itself:

- the assembly is the node tree: an occurrence is a node named by its instance, else its
  product, carrying its placement in the parent as a matrix;
- a part is one mesh named by its product, shared by every occurrence drawn in the same style,
  with one TRIANGLES primitive per surface colour;
- every primitive carries `TM_brep_faces`: `faceIndices`, one face number per triangle, and
  `faces`, the analytic record of each face it draws (plane, cylinder, cone, sphere or torus, in
  the record layout of the `TM_brep_faces` extension), in meters in the part's frame. A face
  number is a place in `faces`, so the list runs to the primitive's highest face number, null for
  other surfaces and for faces another primitive draws;
- indices and `faceIndices` are 16-bit where their values fit, else 32-bit.

A face number is the face's place in `TopExp_Explorer(part, TopAbs_FACE)` order across all the
part's solids, the order the measurement layer numbers a part's faces in (`OCPBackend.parts`). Each face is meshed and written as one run of
triangles tagged with its number, so identity is exact by construction, and `glb_utils`
checks the result one to one before the asset is emitted.

The emitted asset's `metadata` carries what the viewer states about the conversion:
`tessellation` (`linearDeflectionM`, the largest chord height of any part in metres, a bound
every triangle keeps; `relativeDeflection`, the share of a part's diagonal it was meshed at; and
`angularDeflectionRad`), so a value read off the triangles says how far it may be from the surface, and `volumes`, the exact
volume in cubic metres (OCP `BRepGProp`) of each part that is a closed solid, by the GLB node
index of each occurrence that draws it.

## Materials

The viewer lights scenes with lamps only, no environment map. Every emitted GLB (including a
copied GLB, a STEP conversion, and each URDF mesh) passes through one material step so parts read
as lit surface colour:

- Emission: a constant emissive colour (times `KHR_materials_emissive_strength`) is folded into
  the base colour as the per-channel maximum of the two, then removed. trimesh copies DAE
  `<emission>` into `emissiveFactor`, which otherwise washes a part out regardless of lighting.
  A `MATERIAL_EMISSIVE_FOLDED` diagnostic records it. A material with an emissive texture keeps
  its emission and gets `MATERIAL_EMISSIVE_TEXTURE_KEPT`.
- Metalness: always 0, since a metal with nothing to reflect renders dark. A source that
  declared non-zero metalness gets `MATERIAL_METALNESS_ZEROED`.
- Roughness: 0.55 when the source declared none (no factor and no metallic-roughness texture).
  OBJ without `Ns` and DAE without `<shininess>` count as declaring none; so does DAE shininess
  0, which trimesh cannot tell apart from a missing value. Declared values stay.
- A triangle primitive with no material gets a white, non-metallic, 0.55-roughness default
  instead of glTF's fully metallic one.

Base-colour and other textures, vertex and face colours, and the binary chunk are not changed,
and neither is any primitive extension such as `TM_brep_faces`. An explicit URDF `<material>`
replaces the mesh material in the viewer; this step only affects embedded materials.

USD materials must be UsdPreviewSurface. Supported inputs: `diffuseColor`, `emissiveColor`,
`normal`, `roughness`, `metallic`, `opacity` and `opacityThreshold`, each a constant or a
`UsdUVTexture` read through a `UsdPrimvarReader_float2`. Roughness and metallic textures (any
single channel) are packed into the glTF metallic-roughness texture. Opacity below 1 becomes
`BLEND`, or `MASK` when `opacityThreshold` is set; an opacity texture must be the diffuse texture's
alpha or stand alone. Unauthored inputs take the UsdPreviewSurface defaults (diffuse 0.18,
roughness 0.5, metallic 0). Per-face `GeomSubset` bindings become separate glTF primitives.
A mesh without a material uses `primvars:displayColor`/`displayOpacity` when authored. Typed
`USD_FEATURE_UNSUPPORTED` refusals cover other shaders, the specular workflow, texture
scale/bias other than identity (or the standard normal-map decode), several UV sets in one
material, and non-repeat wrap with UVs outside 0..1. `occlusion`, `clearcoat`,
`clearcoatRoughness`, `displacement`, `ior` and `specularColor` are not converted and are listed
in a `USD_INPUT_IGNORED` diagnostic. Invisible and guide-purpose prims are skipped
(`USD_PRIMS_SKIPPED`); instanced prims are expanded.

## Normals

three.js renders a mesh without normals faceted. Any mesh that trimesh loads (STL, OBJ, GLTF, DAE,
every URDF mesh) and any USD mesh that arrives with no vertex normals, or with
only per-face ones, gets crease-angle normals. Each face corner takes the angle-weighted mean
normal of the faces meeting at its position whose normals are within 35° of its own face, so
curved tessellation shades smoothly and sharper edges stay sharp. Positions, face order, UVs,
vertex colours and materials are kept; face colours become per-corner vertex colours, so no
colour bleeds across a shared vertex. Authored smooth normals are kept as they are. A GLB
(copied, or under a frame root node) keeps its own normals or lack of them.

## Conversion caveats

- STL has no standard materials or units.
- OBJ material libraries and texture paths are fragile; the consolidated GLB is authoritative.
- DAE hierarchy, units, and materials depend on exporter quality; declare `units`/`upAxis` when the
  file's own metadata is wrong.
- Every emitted GLB drops glTF `extras` and reduces any string holding a machine path (the rule the
  emitted spec's privacy check uses, scene-spec.md) to its last component, so exporter metadata
  cannot carry source paths into a shared viewer. A USD mesh's node is named after its prim.
- URDF containing xacro substitutions is refused; expand xacro first.
- URDF mesh and texture references may be `package://` (through `packageRoots`), relative to the
  URDF, absolute, or `file://` URIs (percent-decoded). A `file://` URI resolves only when the file
  exists on this machine; a missing one, or one naming another host, is refused with
  `URDF_PACKAGE_UNRESOLVED`. Other URI schemes are refused.
- STEP succeeds only with face identity on every triangle; there is no faceless STEP path.
- USD point instancers, curves, points, skeletons, animated points, and materials outside the
  UsdPreviewSurface subset above are refused when encountered rather than silently discarded.

## Opening output

The HTML, CSS, and JavaScript files themselves load under `file://`, but browsers normally block
GLB/URDF resource fetches from local files. The supported portable launch is:

```bash
cd /path/to/showing
python3 -m http.server 8000 --bind 127.0.0.1
```

Then open `http://127.0.0.1:8000/`. Opened through `file://`, the viewer notes it on the pane's
status chip, and a model it then cannot fetch fills the viewport with what failed; it never
silently leaves an empty canvas.
