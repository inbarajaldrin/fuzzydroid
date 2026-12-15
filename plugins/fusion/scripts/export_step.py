"""Export the currently open Fusion 360 document as a STEP file.

Usage: set OUTPUT_PATH to the absolute path of the file to write before
executing; the script refuses to run without one. `fzd-fusion export step`
does the same with defaults, and records the export for `fzd-fusion quit`.

Execute in Fusion's TEXT COMMANDS (Python mode):
  exec(open('/path/to/export_step.py').read())
"""
import os

import adsk.core, adsk.fusion

OUTPUT_PATH = ""  # <-- Set this: an absolute path ending in .step

if not os.path.isabs(OUTPUT_PATH):
    raise ValueError("Set OUTPUT_PATH to the absolute path of the .step file to write.")

app = adsk.core.Application.get()
doc = app.activeDocument
design = adsk.fusion.Design.cast(app.activeProduct)
root = design.rootComponent

exportMgr = design.exportManager
opts = exportMgr.createSTEPExportOptions(OUTPUT_PATH, root)
exportMgr.execute(opts)
if not os.path.isfile(OUTPUT_PATH):
    raise RuntimeError(f"Fusion wrote no STEP file at {OUTPUT_PATH}")

print(f"STEP export written: {OUTPUT_PATH} ({doc.name})")
