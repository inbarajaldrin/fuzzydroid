#!/usr/bin/env python3
"""measured_explainer -- build a measured ARGUMENT as a self-contained page.

A sibling method to robo-render's interactive viewer. Reach for the viewer when the answer is a
scene someone should explore; reach for this when the answer is a claim that has to survive
scrutiny, where the numbers and their provenance are the deliverable and the pictures exist to
carry them. The two share one contract: the fact sheet is also the viewer's measurement document
(scripts/measurements.py), and `viewer` builds and captures a viewer for the page's pictures.

  page        ExplainerPage: the page build -- its folder, look, figure references, one capture
              session for every viewer shot, and both variants
  factsheet   every number with where it came from; feeds figures, tables and the viewer
  geometry    exact B-rep queries (the numbers) and tessellation (drawing only), kept apart;
              measurement producers placing each query in the viewer's world
  viewer      viewer stills and clips of the placed parts, with a projector for callouts
  style       one colour grammar (line roles and part roles); headless matplotlib
  panels      allowed_region, clearance_panels, frame_decomposition, item_comparison,
              profile_vs_budget
  render3d    offscreen flat-shaded context views, with matplotlib's no-z-buffer traps handled
  animate     staged and playback clips via ffmpeg
  assemble    the page document, in folder and single-file variants, plus shipping

Every refusal is a `RenderRefusal` (scripts/errors.py) with a typed code. See
references/measured-explainer.md for the method.
"""

from __future__ import annotations

__all__ = ["page", "factsheet", "geometry", "style", "panels", "render3d", "animate", "assemble", "viewer"]
