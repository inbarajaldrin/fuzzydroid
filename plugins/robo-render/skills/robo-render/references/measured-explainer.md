# The measured explainer

A method for the case where the answer is **a measured argument**, not an explorable scene: a
finding someone has to understand well enough to rule on. The deliverable is a self-contained
page — static figures drawn from exact geometry, short clips, numbers in tables with provenance —
that ends on the decisions the reader still has to make.

Use it when a measurement has been disputed, misattributed, or simply not believed. Do not use it
to show someone a model; that is the interactive viewer's job (see SKILL.md routing).

---

## The shape of the thing

1. **Build the fact sheet first.** Every number, its units, its origin, its source. Before any
   picture. `scripts/measured_explainer/factsheet.py` refuses to construct a `Fact` without a
   source, because the failure mode of an explainer is never an ugly figure — it is a confident
   wrong number. The same objects feed the figures and the tables, so the two cannot drift.

2. **Re-measure rather than inherit.** If a prior report supplies the numbers, derive them again
   from the records and compare.

3. **Hand the design to a second model.** See below. This is the step most likely to be skipped
   and most likely to catch a real error.

4. **Draw from exact geometry.** Query the B-rep for numbers; tessellate only for pictures.
   Never dimension a drawing off a mesh.

5. **Assemble, ship both variants, and report what could not be established.**

---

## Handing the design to a second model

Do this **before drawing anything**. A reviewer who sees finished figures optimises them; a
director who sees the facts chooses different figures.

Use **one continuing conversation thread** with the second model (another Claude or Codex
session, or any other capable model) for the whole job, so it keeps its own earlier reasoning. What to put in the brief:

- **An explicit role change.** "Direct, do not review. Where you want prose on the page, write
  the actual text I will paste — not a description of it." Without this you get a critique of
  your plan instead of a design.
- **The complete fact sheet**, exact, with provenance on every line. Say plainly: use only these
  numbers; if you want one I have not given, ask and I will measure it.
- **The house style as binding** — the reader's, not yours.
- **Read access to the rendered images and extracted clip frames**, so it can judge the drawings
  as drawings rather than from your description of them.
- **An honest capability envelope** for your renderer: what it can and cannot do. This is what
  makes the returned spec executable without a round trip.
- **Ask for**: the spine (ordered sections, one claim each), the prose, per-asset
  KEEP/CHANGE/DROP plus any new figure specified precisely, the table cuts, and one framing you
  have not thought of.

Then execute, send the new renders back, and iterate on the same thread.

---

## The figures that keep earning their place

`scripts/measured_explainer/panels.py`. Each carries one claim.

| Builder | The claim it carries |
|---|---|
| `allowed_region` | the SET of states the geometry permits, against the test that judges it |
| `clearance_panels` | N fits at ONE scale, so the reader compares by eye |
| `frame_decomposition` | one vector read in two frames, when the finding IS a frame confusion |
| `item_comparison` | every sibling on the same axes: "this one is anomalous" shown, not asserted |
| `profile_vs_budget` | a measured profile against the budgets meant to bound it, with the events on the same axis |

`profile_vs_budget` is the one to reach for when the finding is "it failed where the margin ran
out": a clearance along a travel, a timing margin along a schedule, a signal against a noise
floor. Draw the measured profile, band the budgets that were supposed to contain it, and mark
what actually happened on the same axis. Its second use is quieter and more valuable — it shows
honestly when the budget and the event only NEARLY coincide, which is a different claim, and one
a bar chart of two numbers would let you overstate.

**The money image is usually `allowed_region`, and it belongs at the TOP.** When a measurement
has been disputed, the reader's question is "so what actually happened?" — answer it first, then
support it. Saving it for the end makes the reader hold an argument they have no frame for.

Six traps:

- **Same scale or no comparison.** Panels that autoscale destroy the very thing they exist to
  show. `clearance_panels` forces shared limits.
- **A per-axis test is a box, not a circle.** Draw the acceptance region as the shape the
  checker actually computes. Drawing a per-component bound as a radius misrepresents it.
- **Axis direction is not movement direction.** "The axis points toward world −z" and "the part
  moved toward world +z" are both true when the component is negative. Put them on separate
  lines. `frame_decomposition` takes `rows` for the mapping and `sign_notes` for the movement.
- **Do not draw a gap you cannot honestly draw.** If a residual is 2.7e−08 m, showing it as a
  visible sliver is a lie at any magnification. Draw the two faces coincident and dimension the
  *movement* that closed the gap instead. The same rule catches a subtler case: at a
  magnification where the axial miss is legible, a 0.70 mm lateral offset may be four pixels.
  Label it and say why it is not drawn to length, rather than lengthening the arrow.

- **A quantity on the profile's own axis belongs ON that axis.** A shortfall, an overshoot, a
  lead time — draw it as a span along the x-axis (`profile_vs_budget(spans=…)`), never as a mark
  on the curve. Putting it on the curve silently claims the profile's y value for it, and that
  value is usually wrong: a part that stopped short is not sitting at the clearance its axial
  position implies, because whatever stopped it moved it off-axis too.

- **When one scale makes the important lengths invisible, detach the ruler and state the
  magnification.** Two detached rulers — one at true scale, one showing a stretch of the same
  ruler at a stated magnification — are honest. Quietly enlarging a length inside a drawing that
  claims to be to scale is not. This does not weaken
  "same scale or no comparison": the rule is that the comparison happens at ONE scale and the
  scale is declared, not that a page may only ever have one.

---

## Overlaying a measurement on a photograph

Only through the photograph's own camera. If the image came from a renderer that recorded its
camera — eye, look-at, focal length, aperture, resolution — reconstruct the pinhole and project
world points to exact pixels. A bracket placed that way is a measurement; a bracket placed by eye
is a decoration that looks like one, and nothing on the page tells the reader which it is.

The viewer is such a renderer. `measured_explainer/viewer.py` builds a robo-render viewer from
the placed parts (with the fact sheet, so the live viewer carries the same measurements), captures
it, and returns the media with its projector:

```python
from measured_explainer import viewer
frame = geometry.Frame(units="mm", up_axis="Z")          # how the parts' coordinates sit in the viewer
shot = page.viewer_still(parts, name="context.png", frame=frame, factsheet=sheet,
                         camera={"position": eye, "target": look_at, "fov": 30})
shot.project([feature])                                  # pixel of a point in the parts' frame
shot.project(sheet.measurements[0].drawing["witnesses"], frame="world")
marked = viewer.annotate(shot, [viewer.Callout(feature, "seat face")], out=page.figure("context-callouts.png"))
section.figure(marked, caption)                          # or section.figure(shot, caption) for the bare still
```

`viewer_clip` does the same for pose tracks and refuses when the clip's camera moves. Every
shot of one `ExplainerPage` goes through its one capture session, so N shots start Chrome once;
outside a page, `viewer.viewer_still(..., session=capture.CaptureSession("cpu"))` does the same.
The viewer folder stays beside the media, for the page to link. The matplotlib views in
`render3d` are the other way to draw context (no browser or GPU, painter-sorted); pick per
figure.

Then make the registration checkable rather than asserted: project a feature of the FIXED part
whose world coordinate you know independently — a face plane, a bore axis — and draw it. If it
lands on that feature in the image, the reader can see the overlay is registered. If it does not,
you have found a convention error before it reached the page rather than after.

## Clips

`scripts/measured_explainer/animate.py`. Two shapes:

- **Stages** — a set-theoretic argument built in held steps. Each stage draws, then freezes long
  enough to read. Continuous morphing through an argument is unreadable.
- **Playback** — a recorded motion, replayed **at the timing the record says**. Never ease it for
  looks: easing hides exactly the behaviour a replay exists to show. Where the motion differs
  from what was commanded, a commanded-vs-actual readout makes the difference visible instead of
  merely stated.

Hold the last frame. A loop that snaps back the instant it resolves never lets anyone read the
conclusion. Keep clips 8–12 s.

---

## Two variants, always

`ExplainerPage.write()` writes both (`assemble.write_folder` and `assemble.write_single_file`
underneath).

The folder variant is the one to open: real files, so `<video>` plays everywhere. The single file
is portable but **Safari will not reliably play video from a `data:` URI** — it cannot
range-request one. Ship both and say which is which. Shipping only the single file looks tidier
and silently loses the clips for a Safari reader.

`assemble.ship` copies to a host and can open the page there. Opening a file on someone's screen
is outward-facing: do it when the work was asked for and the destination named. The remote
command is quoted; the opener comes from the host's `uname -s` (`open` on macOS, `xdg-open` on
Linux) unless `opener=` names one, and any other host is refused rather than guessed at.

Prose, headings and captions are authored HTML; table heads and cells are data and are escaped.

---

## Honesty rules

These are what separate an explainer from a persuasive deck.

- **Read-only on every source and record.** You render *from* published data; you never edit it.
- **Never present a tessellated measurement as exact.**
- **Surface the probe's own failures.** Quoting a first-contact distance implicitly claims that
  once the parts touch they stay touching. Real assemblies break that — a part clears one
  feature, fouls a second, clears again. `geometry.free_play` therefore samples the ray, brackets
  the FIRST colliding sample, bisects inside that bracket, and then looks past it; anything clear
  beyond first contact sets `monotonic=False`. Gate on `trustworthy()` and report those
  directions as unresolved rather than quoting them.

  Note the shape of the trap: the obvious "is it clear at the far end? then there is no contact"
  early-out is ITSELF a monotonicity assumption, and it fails in the worst direction — a
  mid-travel contact band gets reported as no contact at all. `tests/test_measured_explainer.py`
  pins that case. A `None` distance means no contact was found *at the sampling resolution*, not
  that none exists.
- **Quote to the precision the probe supports.** If the tolerance is 1e−7 m, six decimal places
  of millimetre is false confidence.
- **If your money image is a coincidence, the next section is the experiment that tests it.** A
  measured number that lines up strikingly with the failure invites the inference that it caused
  it; a controlled experiment that varies the quantity it implicates is what settles that. A page
  that stops at the coincidence can be persuasive and wrong. State the coincidence, then spend a
  section testing the natural inference from it, and say plainly in the limits section what was
  never observed.

- **Let the facts carry their own qualifications into the tables.** `FactSheet.table(notes=True)`
  (automatic when any selected fact has one) adds the note column. A note is usually where a fact
  says what it is NOT — that a "clearance" is really a remaining travel, that a bound is a bound.
  Leaving it in the prose only is how a careful figure ends up supporting a careless reading.

- **Say what you could not establish**, in its own section. A page with no such section is
  usually hiding one.
- **End on the open questions.** An explainer's job finishes at the decision, not through it.
  Put provenance *before* the questions so the page's last words are what the reader must decide.

---

## Running it

```python
import os, sys; sys.path.insert(0, os.path.join(os.environ["SKILL_DIR"], "scripts"))
from measured_explainer import geometry, panels, animate
from measured_explainer.factsheet import FactSheet
from measured_explainer.page import ExplainerPage

with ExplainerPage(out, title=..., headline=..., standfirst=..., backend="cpu") as page:
    result = panels.allowed_region(..., out=page.figure("result.png"))   # a builder returns what it wrote
    s = page.section("1 · The finding", "...")
    s.figure(result, "caption", alt="...")                                 # the page embeds that reference
    index, single = page.write()
```

`ExplainerPage` owns the build: the page folder and its `out/` media folder, the figure look
(`style.apply`), where each figure goes (`page.figure(name)`), one capture session for every
viewer shot (`page.viewer_still`, `page.viewer_clip`), and both variants. A figure is embedded by
the reference its builder returned (a panel's PNG, a clip, a viewer shot), made relative to the
page when it is written. Every refusal is a `RenderRefusal` (`scripts/errors.py`) with a typed
code: `MEASUREMENTS_INVALID` from the fact sheet, `GEOMETRY_REFUSED` from a query that cannot
stand behind its answer, `PAGE_INVALID` from a page that cannot be written honestly, the
`CAPTURE_*` codes from viewer shots, `DEPENDENCY_MISSING` for a missing kernel, trimesh or
ffmpeg ([typed-refusals.md](typed-refusals.md)).

Run the bundle with Python 3.12 or newer. Without a project venv:
`uv run --python 3.12 --with numpy --with matplotlib --with trimesh`, adding an Open CASCADE
binding for exact queries (measurements.md, Producers) and with `ffmpeg` on PATH for clips. A
project venv is usually the right interpreter anyway,
since it is the one that can read the project's own geometry. Pass your project's own loader into
`geometry.OCPBackend(reader=...)` so you measure exactly what the records were built from.

Measure through the producers (`exact_distance`, `exact_overlap`, `exact_section`;
`mesh_section` when only a mesh exists, labelled as such) and add each result with
`FactSheet.record`: the fact and its spatial measurement then come from one query, and the sheet
written by `to_json` is the measurement document the viewer reads
([measurements.md](measurements.md)).

`geometry.section` cuts the drawing mesh (basis: mesh) along any plane normal, tilted ones
included, and returns loops in the in-plane axes `geometry.section_basis(normal)` gives; for an
axis-aligned normal those are the two remaining world axes in x, y, z order. `ClearancePanel.narrowest()` gives the point and width of a
panel's thinnest gap, for aiming a callout. `profile_vs_budget` reads an event's height off a
profile sampled with x ascending or descending; a profile whose x turns back needs the event's `y`.

`tests/test_measured_explainer.py` guards the two places this method can silently produce a
wrong number: a fact that lost its provenance or drifted from its inputs, and a free-play probe
whose monotonicity assumption failed; it also covers the figures, clips, page variants and
viewer shots. Run it after touching the bundle (`python -m unittest tests.test_measured_explainer`
from the skill folder works too).
