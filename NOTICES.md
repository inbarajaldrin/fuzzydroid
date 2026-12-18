# Upstream Notices

fuzzydroid incorporates code from the following open-source projects. Each is listed with its source, license, and scope of use in this repository.

## Autodesk Fusion 360 Add-In Sample

**Source:** Autodesk Fusion 360 SDK sample add-ins (distributed with Fusion)
**Copyright:** Copyright 2022 Autodesk, Inc.
**License:** Autodesk Sample License (permissive; requires copyright preservation)
**Used in:**
- `plugins/fusion/addin/fusion_bridge/lib/fusionAddInUtils/` — error handling, event cleanup, logging utilities (unmodified)
- `plugins/fusion/addin/fusion_bridge/commands/` scaffolding pattern (`commands = [...]`, `start()` / `stop()`)
- `plugins/fusion/addin/fusion_bridge/fusion_bridge.py` add-in entry structure

All copyright headers from Autodesk are preserved in the derived files.

## fusion2urdf (conceptual prior art)

**Source:** https://github.com/syuntoku14/fusion2urdf
**License:** MIT
**Scope:** No code is directly copied or forked from fusion2urdf. The URDF export
scripts in `plugins/fusion/scripts/export_urdf*.py` are original implementations
that cover the same problem space (walking Fusion component trees, emitting ROS2
URDF XML, computing joint/visual origins from Fusion joint geometry). fusion2urdf
is listed here as acknowledged prior art for the domain because anyone working in
this space will have read it; the listing is conservative and does not imply a
derivative-work relationship.

## urdf-loaders

**Source:** https://github.com/gkjohnson/urdf-loaders
**License:** Apache-2.0
**Used in:**
- `plugins/fusion/viewer/urdf/viewer/assets/URDFLoader-*.js` — Three.js URDF loader (bundled, minified)
- `plugins/fusion/viewer/urdf/viewer/assets/URDFDragControls-*.js` — drag controls for URDF joints (bundled, minified)
- `plugins/robo-render/skills/robo-render/assets/robo-render-vendor.iife.js` — urdf-loader 0.13.1, bundled and
  minified with three.js. License: `plugins/robo-render/skills/robo-render/assets/licenses/urdf-loaders-Apache-2.0.txt`.

## Three.js

**Source:** https://github.com/mrdoob/three.js
**Copyright:** Copyright 2010-2024 Three.js Authors
**License:** MIT (SPDX-License-Identifier: MIT)
**Used in:**
- Bundled into `plugins/fusion/viewer/urdf/viewer/assets/URDFLoader-*.js` and
  `OrbitControls-*.js` — urdf-loaders is a Three.js plugin and ships Three.js
  classes in the minified output. The `@license`/copyright block is preserved
  in the bundled file.
- `plugins/fusion/viewer/usd/serve_usd.py` loads three.js from unpkg when the page
  opens; no copy of it is in this repository.
- `plugins/fusion/viewer/urdf/viewer/assets/vendor/three.module.js` — r169,
  redistributed for the viewer overlay with `THREE-LICENSE.txt` beside it.
- `plugins/robo-render/skills/robo-render/assets/robo-render-vendor.iife.js` — three.js 0.185.1, bundled and
  minified with urdf-loader. License: `plugins/robo-render/skills/robo-render/assets/licenses/three-MIT.txt`.

## three-mesh-bvh

**Source:** https://github.com/gkjohnson/three-mesh-bvh
**Copyright:** Copyright (c) 2018 Garrett Johnson
**License:** MIT
**Used in:** `plugins/fusion/viewer/urdf/viewer/assets/vendor/three-mesh-bvh.module.js`
for viewer collision/pruning queries. The upstream license is included beside
the module as `THREE-MESH-BVH-LICENSE.txt`.

## Cascadio

**Source:** https://github.com/trimesh/cascadio
**Copyright:** Copyright (c) 2024 Michael Dawson-Haggerty
**License:** MIT
**Used in:** `plugins/robo-render/skills/robo-render/scripts/step_glb.py` contains a Python port of Cascadio's
`extractFacePrimitive` and writes its `TM_brep_faces` glTF extension. License:
`plugins/robo-render/skills/robo-render/scripts/licenses/cascadio-MIT.txt`.

## Inter

**Source:** https://github.com/rsms/inter (release v4.1)
**Copyright:** Copyright (c) 2016 The Inter Project Authors
**License:** SIL Open Font License 1.1 (SPDX-License-Identifier: OFL-1.1)
**Used in:** `plugins/robo-render/skills/robo-render/assets/robo-render-font.js`, a subset of `InterVariable.ttf`.
License: `plugins/robo-render/skills/robo-render/assets/licenses/Inter-OFL.txt`.

## devdroid

**Source:** https://github.com/inbarajaldrin/devdroid
**Copyright:** Copyright Aldrin Inbaraj
**License:** Apache-2.0
**Used in:** `plugins/fuzzydroid/scripts/` (`common.mjs`, `check.mjs`, `session-start.mjs`,
`update.mjs`), `plugins/fuzzydroid/hooks/hooks.json`, `plugins/fuzzydroid/tests/` and
`tools/release.mjs` are copied from devdroid's core plugin and release tool and adapted for
fuzzydroid. Each copied file says so in its header.

## cross-spawn

**Source:** https://github.com/moxystudio/node-cross-spawn
**Copyright:** Copyright (c) 2018 Made With MOXY Lda <hello@moxy.studio>
**License:** MIT
**Used in:** `plugins/fuzzydroid/scripts/programs.mjs` follows cross-spawn's `lib/util/escape.js` to
quote and escape arguments for `cmd.exe` when the updater starts a Windows `.cmd` launcher.

## Autodesk Fusion 360 Python API Stubs

**Source:** Autodesk Fusion 360 Python API documentation
**License:** Autodesk (internal development use)
**Used in:**
- Not shipped to end users. Used as IDE autocomplete aid during development only. Will NOT be included in the installable plugin.

## KiCad Python IPC bindings

**Source:** https://gitlab.com/kicad/code/kicad-python
**License:** MIT
**Used in:** `plugins/kicad/` installs and imports the official `kicad-python`
package. Setup can build the revision-pinned stable source for KiCad 10.0.7.
The upstream archives and generated dependency remain outside this repository;
upstream headers are retained. The plugin's bridge and tool registry are original
implementations, not copies of another MCP server.

## MCP Python SDK

**Source:** https://github.com/modelcontextprotocol/python-sdk
**License:** MIT
**Used in:** `plugins/kicad/` installs the SDK as a dependency for its stdio MCP
adapter. SDK code is not vendored in the plugin.

## Copyleft dependencies: KiCad runtime

**Source:** https://gitlab.com/kicad/code/kicad
**License:** See KiCad's upstream GPL licensing and file headers.
**Scope:** The plugin talks to an installed KiCad application through IPC and,
on KiCad 10, its installed SWIG bindings. No KiCad binary or SWIG implementation
is bundled. Setup retrieves a checksum-verified API-proto subtree as an input to
the official IPC bindings build; those upstream files retain their headers and
are not committed or shipped inside the plugin package.

---

## How to add a new upstream

When a plugin imports, copies, or adapts code from an upstream project:

1. Preserve the upstream copyright header in the derived file.
2. Add an entry to this file with source, license, and scope.
3. Verify the upstream's license is compatible with Apache-2.0. MIT, BSD, Apache-2.0, and the Autodesk Sample License are compatible. GPL/AGPL are NOT compatible and must be either refused or flagged in a separate "Copyleft dependencies" section.
