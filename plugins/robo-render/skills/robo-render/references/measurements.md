# Measurements: one fact sheet for the page and the viewer

A measured explainer's fact sheet is also the viewer's measurement document. Facts carry their
provenance; `measurements` adds, for some facts, how the number was obtained,
what it was measured on, when it stays true, and how to draw it in the viewer's world. Page
tables and viewer labels resolve the same fact key and `display`, so they cannot disagree.

Schema: `scripts/measurements.schema.json`. Owner: `scripts/measurements.py`, which holds the
model (`Fact`, `Measurement`), the checker (also
`python3 scripts/measurements.py validate SHEET.json`), the origin rule, the display units and
the staleness rule. Writer: `FactSheet.to_json` in `scripts/measured_explainer/factsheet.py`,
the authoring layer on top.

## Document

```json
{
  "schemaVersion": 1,
  "subject": "…",
  "facts": [{"key": "gap", "label": "…", "value": 5.0, "units": "mm", "origin": "measured",
             "source": "…", "display": "5.000 mm", "exact": null, "note": ""}],
  "measurements": [{
    "id": "clearance",
    "fact": "gap",
    "operation": "minimum-distance",
    "quality": {"basis": "brep", "method": "OCP BRepExtrema_DistShapeShape",
                "toleranceM": 1e-10, "assertion": "measured"},
    "subjects": [{"asset": "pair", "node": "1", "face": 1,
                  "signature": {"type": "plane", "origin": [0.01, 0, 0], "normal": [1, 0, 0]},
                  "geometryDigest": "…"},
                 {"asset": "pair", "node": "2"}],
    "validity": {"geometryDigest": "…",
                 "placements": [[1, 0, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1],
                                [1, 0, 0, 0, 0, 0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1]],
                 "unitScales": [0.001, 0.001]},
    "drawing": {"kind": "dimension", "frame": "normalized-world",
                "witnesses": [[0.01, 0, 0], [0.015, 0, 0]]}
  }]
}
```

`schemaVersion` is the integer 1; a sheet without it, or with any other value, is
`MEASUREMENTS_VERSION`.

| Field | Meaning |
|---|---|
| `id` | stable id of the measurement (`[A-Za-z][A-Za-z0-9_.-]*`), unique in the sheet |
| `fact` | the key of the fact it explains; the fact must be in the same sheet |
| `operation` | `minimum-distance`, `common-volume` or `section` |
| `quality.basis` | `brep` (an exact query on the solid), `analytic` (on a face's analytic support surface, not its trimmed extent) or `mesh` (on a tessellation) |
| `quality.method` | the routine that produced it |
| `quality.toleranceM` | how far a reported point may be from the true geometry, in physical metres; `null` when unknown. Required for `brep` |
| `quality.assertion` | `measured`, `assumed` or `bound`, the claim the fact makes |
| `subjects` | what was measured: `asset` (an asset id of the scene spec), optionally `node` (a GLB node name: one occurrence), `mesh` and `primitive` (GLB indices), `face` (a B-rep face index within that primitive), `signature` (the face's analytic surface in the normalized world, which identity resolution checks), `geometryDigest` (of the measured source) |
| `validity.geometryDigest` | digest of the measured geometry (all subjects) |
| `validity.placements` | where each subject's asset sat when measured, in subject order: its pose times its up-axis rotation (metres, independent of source units), a 4 × 4 matrix as 16 numbers row by row |
| `validity.unitScales` | the metres per unit of the coordinates each subject was measured in, in subject order (`Frame.unit_m`) |
| `drawing.kind` | `dimension` or `arrow` (two `witnesses`), `section-polyline` (`polylines` and the cut `plane`), `overlap-region` (`resource`, a GLB beside the sheet); the schema gives each kind exactly its own fields |
| `drawing.frame` | always `normalized-world`: metres, Y up, right-handed, the frame the viewer renders in |
| `drawing.deflectionM` | the tessellation deflection of a drawn curve or region; a drawing choice, never the measurement's tolerance |

Rules the checker adds to the schema:

- an operation has its drawings: `minimum-distance` → `dimension`/`arrow`, `common-volume` →
  `overlap-region`, `section` → `section-polyline`;
- the assertion limits its fact's origin (`measurements.FACT_ORIGINS`): `measured` needs a
  `measured` fact; `assumed` needs any origin but `measured`; `bound` takes any. A fact recorded
  from a measurement (`FactSheet.record`) takes the first: `measured` for measured and bound
  values, `declared` for assumed ones;
- a `mesh` basis never states a tolerance tighter than its own deflection;
- `validity.placements` holds one placement per subject, each finite with bottom row 0, 0, 0, 1,
  and `validity.unitScales` one scale per subject;
- a signature names a face and carries exactly its type's fields (`plane`: origin, normal;
  `cylinder`: origin, axis, radius; `cone`: apex, axis, semiAngle; `sphere`: center, radius;
  `torus`: center, axis, majorRadius, minorRadius);
- a resource is a relative path inside the sheet's folder and is a GLB.

Violations are `MEASUREMENTS_INVALID`, naming the measurement and the rule.

## Frames

Points are in the viewer's normalized world, through the viewer's own transforms: the asset's
source units and up axis (`frames.normalization_matrix`), then its pose as the viewer
composes it (translation, rotation, scale; Euler angles in XYZ order). `measurements.frame_matrix`
builds that matrix. A non-uniform scale is `MEASUREMENT_FRAME_UNSUPPORTED`: under it a closest
pair is no longer closest and a cylinder is no longer round, so exact values and witnesses do not
carry into the world. Values stay physical: a fact is the source geometry's number, and pose
scale changes only the drawing. A fact's units are one of the lengths in
`conversion.UNIT_SCALE` (`m`, `cm`, `mm`, `um` or `µm`, `in`, `ft`) or, for a volume, one of them
cubed (`mm3`, `mm^3`, `mm³`); `measurements.unit_factor` converts.

## Staleness

A measurement is true where its subjects sat when it was measured. Two placements (or world
matrices) agree when each of the 12 numbers of their top three rows, compared row by row,
differs by at most `PLACEMENT_TOLERANCE = 1e-6` (dimensionless for rotation and scale, metres for
translation). The rule is plain double arithmetic on stored numbers, so the viewer reproduces it
exactly: at build time each subject's `validity.placements` entry must agree with its scene
asset's pose times up-axis rotation, and its `validity.unitScales` entry with the metres per unit
the scene reads the asset in (its source units; millimetres for a STEP asset, Open CASCADE's
reader unit, whatever the file states), else `MEASUREMENT_STALE`: a units change would draw the
measurement 1000 or 25.4 times off. The units are fixed when the viewer is built, so in the viewer a measurement
whose bound object's world matrix (`object.matrixWorld`, read row by row) no longer agrees with
its `resolved` `world` has moved since it was measured. The build emits the tolerance as
`placementTolerance`.

## Producers

`scripts/measured_explainer/geometry.py` runs one query per producer and returns a `Measured`
(the value in SI units and its measurement); `FactSheet.record(measured, key=…, label=…,
units=…, source=…)` adds the fact, converted to the fact's units, and the measurement together.
Each takes the solids' `Frame(units, up_axis, pose)`, the asset's declared frame in the scene
spec (for a STEP asset, `units="mm"`: Open CASCADE reads STEP in millimetres), and one `Subject(asset, node=…, mesh=…, primitive=…, source=…, faces=…)` per measured shape (`faces=False`
measures the part as a whole: no face is recorded for it). For a STEP asset, measure each part's
whole shape from `OCPBackend.parts(step)`: one `Part(node, shape)` per part occurrence, in the
converted asset's order and with its node names, every solid of the part in one shape, so a face
index found on it is the part-wide number the viewer binds.

| Producer | Basis, method | Drawing |
|---|---|---|
| `exact_distance` | `brep`, BRepExtrema_DistShapeShape; tolerance = the kernel's confusion tolerance | `dimension` (or `arrow`) between the two witness points; a witness inside a face adds that face's index and analytic signature to its subject |
| `exact_overlap` | `brep`, BRepAlgoAPI_Common and its volume | `overlap-region`: the intersection solid, tessellated at the given deflection into a GLB written beside the sheet |
| `exact_section` | `brep`, BRepAlgoAPI_Section; the value is the outline's exact length | `section-polyline`: straight edges exact, curved edges sampled at the deflection (the samples lie on the curve) |
| `mesh_section` | `mesh`, a cut of the drawing tessellation; tolerance = its deflection | `section-polyline` of the mesh cut |

`geometry.section` (2-D loops for matplotlib panels) is the same mesh cut and carries the same
mesh basis. A producer refuses with `GEOMETRY_REFUSED` rather than return a value it cannot
stand behind: solids that do not overlap, a plane that misses, a failed Boolean. The exact
producers take any `geometry.SolidBackend`: the kernel's closest pair with the faces its
witnesses lie in, Boolean common and volume, plane section edges with their exact lengths, a
face's analytic surface and a solid's fingerprint, all in the solids' own coordinates; the
producers place them in the world. `OCPBackend` implements it on Open CASCADE:
`cadquery-ocp` 7.7 or newer or `pythonocc-core` for the queries alone; a viewer built from STEP
in the same interpreter needs the STEP adapter's pinned release (formats.md).

## In the viewer

List the opt-in `measurements` mod and name the sheet:

```json
{"mods": ["measurements"], "measurements": {"factsheet": "facts/sheet.json"}}
```

The build checks the sheet against the contract, refuses any string in it (or in a resource GLB)
that is a machine path, packages it byte for byte at
`assets/measurements/<scene>/factsheet.json` and each resource at the same
relative place beside it, binds every subject (below), and emits
`{"document", "sha256", "schemaVersion": 1, "resolved", "placementTolerance"}`
in place of `factsheet` (`sha256` is of the packaged bytes; the mod's manifest packages that field
as a `measurement-document`, mods.md). A compare view names a sheet in each panel's spec. The
`measurements` mod keeps the loaded document as state `measurements`/`document` and the binding as
`measurements`/`resolved` (measurement id → one record per subject).

### Drawn on the model

At `scene.ready` the mod loads the document and every overlap-region GLB beside it (the viewer is
ready only once they have loaded, so a capture never shows a measurement half drawn) and draws each
measurement where its `drawing` places it:

| `drawing.kind` | Drawn |
|---|---|
| `dimension` | a witness line through each witness point, a dimension line between them and an arrowhead at each; when the gap is too small on screen for arrows inside, they point in from outside on a line that runs on |
| `arrow` | a line from the first witness to the second, with an arrowhead there |
| `section-polyline` | the polylines |
| `overlap-region` | the resource GLB as a translucent solid in its own colour |

Each carries a label: the fact's label and its `display` (else its value and units, as the page
shows it), and its basis in words with its tolerance: "exact · from the CAD geometry" (`brep`),
"exact · from a face's exact surface" (`analytic`) or "approximate · from the mesh" (`mesh`), the
last followed by "to ±…" (`toleranceM`, in the fact's length unit; "tolerance unknown" when null;
an exact basis keeps its tolerance in the document, off the label), prefixed by the
assertion when it is `assumed` or `bound`. Labels are laid out in the `labels.layout` seam after the
name tags, beside what they describe and clear of every tag box and of each other. Witness lines,
arrowheads and dashes keep their size on screen. Every drawing is stage dressing named
`measurement` with the depth role `over`: an annotation reads over the parts, as a CAD
application draws its dimensions (and an overlap region lies inside both parts it measures).

The viewer applies the staleness rule (Staleness, above) on every `parts.change` and once at
`scene.ready`, never on a timer: each bound object's world matrix (the asset's root for an `asset`
binding, the occurrence's GLB node, through the GLB asset's `capabilities.gltf`, otherwise) against
its resolved `world`. A measurement whose subjects moved is drawn grey and dashed and labelled
"stale: parts moved since measured", and is live again once they agree (a joint reset, a pose
track back at its start). State `measurements`/`stale` lists the stale ids; the Measurements panel
lists every measurement with its value, basis and a show/hide box (state `measurements`/`shown`,
id → bool).

## Binding subjects

Every subject must resolve against the converted assets, or the build refuses; nothing is
guessed.

- The asset must be in the scene: else `MEASUREMENT_SUBJECT_UNRESOLVED`.
- Each subject's asset must sit where it was measured: its pose times up-axis rotation agrees
  with the subject's `validity.placements` entry, and the scene reads it at the subject's
  `validity.unitScales` entry (see Staleness), else `MEASUREMENT_STALE` (the drawing would sit
  where the part no longer is, or at another size). A pose that scales unevenly is
  `MEASUREMENT_FRAME_UNSUPPORTED`.
- `node`, `mesh`, `primitive` and `face` resolve inside the converted GLB (GLB and STEP assets
  only). `node` is a GLB node name, one occurrence; for a STEP asset the names are the
  `nodeNames` of the emitted asset's `brep.records` (build once without the sheet to read them),
  which are also the `node` of each `OCPBackend.parts` entry.
  No match, or more than one, is `MEASUREMENT_SUBJECT_UNRESOLVED`: name the occurrence. A mesh
  with several primitives needs `primitive` when a face is named.
- `face` is the B-rep face index within that primitive's `TM_brep_faces`, which for a STEP
  part is the part's face order across all its solids, whichever colour's primitive draws the
  face (`OCPBackend.parts` gives each part's shape in that order). The face must own triangles. With a `signature`, the face's analytic record,
  carried through the occurrence's node matrices and the asset pose into the world, must be the
  same surface (same type; parallel normal or axis; positions and radii within 1 µm): else
  `MEASUREMENT_SUBJECT_MISMATCH`. This is what makes face identity verifiable rather than
  trusted to a shared face order.
- A face on an asset without face identity (a primitive or URDF asset, a mesh, or a GLB without
  `TM_brep_faces`) is always `MEASUREMENT_SUBJECT_UNRESOLVED`, naming the measurement, the
  subject, the asset and why it has no faces. There are two ways on, both explicit: measure the
  part as a whole, by writing the subject without `face` and `signature` (the producers do so for
  a `Subject(..., faces=False)`), so it binds to its occurrence; or give the asset a source that
  carries face identity, such as the part's STEP file.

`resolved` maps each measurement id to one record per subject, in subject order; its schema is
the `resolved` property of the emitted `measurements` config (`EMITTED_PROPERTIES` in scripts/measurements.py), which the build checks:

```json
{"clearance": [
  {"asset": "pair", "binding": "face", "world": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
   "node": "1", "nodeIndex": 1, "mesh": 0, "primitive": 0, "face": 1, "faceType": "plane",
   "triangles": 2, "signature": "verified", "geometry": "verified"},
  {"asset": "pair", "binding": "occurrence", "world": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
   "node": "2", "nodeIndex": 2, "mesh": 1, "primitive": 0}]}
```

| Field | Meaning |
|---|---|
| `asset` | the scene asset id (always) |
| `binding` | `asset`, `occurrence` or `face` (always) |
| `world` | the bound object's world matrix at build time, 16 numbers row by row (always): the asset's root (its pose) for an `asset` binding, the occurrence's GLB node (pose times the node's GLB world matrix) otherwise. The viewer's staleness check compares against it |
| `node`, `nodeIndex`, `mesh`, `primitive` | the occurrence: GLB node name and index, mesh index, primitive index |
| `face`, `faceType`, `triangles` | the B-rep face index, its analytic type (`null` for a free-form face) and its triangle count |
| `signature` | `verified` when a signature was checked, `unchecked` when the subject carried none |
| `geometry` | `verified` when the subject's `geometryDigest` is the digest of the asset's source file, else `unverified` |

Producers record a source file's digest when the `Subject` names it (`source=`), else a digest
of the solid's vertices and face kinds.
