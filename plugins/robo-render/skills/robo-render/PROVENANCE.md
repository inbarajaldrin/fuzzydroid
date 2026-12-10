# Provenance

## Vendored browser bundle

`assets/robo-render-vendor.iife.js` bundles the modules `scripts/vendor/entry.js` imports from:

- **three.js 0.185.1**: https://github.com/mrdoob/three.js, MIT (`assets/licenses/three-MIT.txt`).
- **urdf-loader 0.13.1**: https://github.com/gkjohnson/urdf-loaders, tag `v0.13.1`, Apache-2.0
  (`assets/licenses/urdf-loaders-Apache-2.0.txt`). The tag holds no `NOTICE` file.

esbuild 0.25.12 (MIT) rolls them into the committed bundle. `scripts/vendor/package.json` pins
three, urdf-loader and esbuild, and `scripts/vendor/package-lock.json` records each package's
integrity hash, which `npm ci` checks on install. `scripts/rebuild_vendor_bundle.sh` rebuilds the
bundle and writes its SHA-256 to `assets/robo-render-vendor.iife.js.sha256`; with `--check` it
fails unless a rebuild matches the committed bundle byte for byte. The test suite checks the
committed bundle against that file.

## Bundled typeface

- **Inter 4.1**: https://github.com/rsms/inter, release `v4.1`, SIL Open Font License 1.1
  (`assets/licenses/Inter-OFL.txt`). `assets/robo-render-font.js` carries a subset of
  `InterVariable.ttf` (Latin, punctuation, arrows; weight axis 100-900, optical size fixed at 14)
  as base64 woff2 and adds it to `document.fonts`. `scripts/rebuild_font_bundle.py` rebuilds it
  from the release's `Inter-4.1.zip`, refusing any other archive by its SHA-256, with the
  fonttools and brotli releases it pins; its docstring has the command, and `--check` fails unless
  a rebuild matches the committed file byte for byte. The test suite checks the woff2 hash in the
  file's header against the bytes it carries.

## Python dependencies (not vendored)

- **trimesh**: https://github.com/mikedh/trimesh, MIT. Mesh reading and conversion.
- **numpy**: https://github.com/numpy/numpy, BSD-3-Clause. Geometry arrays.
- **pycollada 0.9.3**: https://github.com/pycollada/pycollada, BSD-3-Clause. The DAE adapter.
- **cadquery-ocp 8.0.1.1.0**: https://github.com/CadQuery/OCP, Apache-2.0, binding Open CASCADE
  Technology (LGPL-2.1 with the OCCT exception). The STEP adapter (`scripts/step_glb.py`) and the
  measured explainer's exact queries.
- **pythonocc-core**: https://github.com/tpaviot/pythonocc-core, LGPL-3.0, binding Open CASCADE
  Technology. The measured explainer's exact queries, in place of cadquery-ocp.
- **usd-core 26.8**: https://pypi.org/project/usd-core/, TOST-1.0. The USD adapter.
- **Pillow**: https://github.com/python-pillow/Pillow, MIT-CMU. Decodes and packs USD material
  textures.
- **matplotlib**: https://github.com/matplotlib/matplotlib, the Matplotlib License (PSF-based).
  The measured explainer's figures.

trimesh and numpy are always needed; each of the others is installed only when its input or
method comes up. No Open CASCADE binary ships here.

## Ported code

- **cascadio 0.1.1**: https://github.com/trimesh/cascadio, MIT (`scripts/licenses/cascadio-MIT.txt`).
  `scripts/step_glb.py` contains a Python port of its `extractFacePrimitive` (`src/primitives.hpp`)
  and writes its `TM_brep_faces` glTF extension.

The crease-angle normals in `scripts/conversion.py` follow the per-corner method of three.js
`BufferGeometryUtils.toCreasedNormals` (MIT), written in numpy.

No model file ships with this skill.
