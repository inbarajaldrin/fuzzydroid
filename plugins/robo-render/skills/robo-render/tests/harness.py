"""The browser test harness: one pooled headless Chrome, each scene built once, and every page read
through one place.

A test asks for a viewer with `viewer(spec)`: the spec is built once per process (the same spec
and mods reuse the output), the pooled Chrome serves that folder and navigates to it, and the
returned `Page` is the only way a test reads or drives the page. Every built spec carries the
harness's own mod, `test-harness`, listed first (above the built-ins, below every mod the spec
lists). Through the documented mod API it keeps each pane's `rr`, records `camera.set`,
`camera.create`/`camera.replaced`, picks, label placements, `section.change`, state changes,
material accents and panel models, and draws ticks on request: loop ticks draw nothing (as in
capture mode), so a page is idle between steps and `Page.settle()` runs ticks until the view is
still and the name tags are measured, instead of sleeping.

Page reads go through the page facade, `window.__roboRender`, only in `Page.state`/`Page.set_state`
and `Page.capture_frame`;
everything else goes through the harness mod's `rr` (the part model `rr.parts` among it) or the
page hooks references/mods.md lists, so a change to the page facade is an edit here.

No wait is open-ended: every Chrome call has a deadline (scripts/headless.py), and every test,
with the class set-up before it, has TEST_DEADLINE_S: past it the process prints every thread's
stack, so the run names what it was waiting on, and ends failed instead of stalling.

The depth-tie lint (TIE_LIB: `Page.ties`, `Page.tie_sweep`, `assert_no_ties`) finds surfaces that
tie in depth; every scene `viewer()` opens settled is held to it at its opening view, once per scene and size.

Shared fixtures for every suite: `write`, `box`, `make_mod`, `brep_box_glb`,
`glb_with_color`, `encode_png`, `decode_png`.
"""

from __future__ import annotations

import atexit
import faulthandler
import hashlib
import json
import shutil
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import glb  # noqa: E402
from build_viewer import build  # noqa: E402
from headless import Chrome, find_chrome, verdict  # noqa: E402

HARNESS_MOD = "test-harness"
DEFAULT_SIZE = (1100, 700)


TEST_DEADLINE_S = 600


def _watched(run):
    def guarded(self: unittest.TestCase, result: Any = None) -> Any:
        faulthandler.dump_traceback_later(TEST_DEADLINE_S, exit=True)
        try:
            return run(self, result)
        finally:
            faulthandler.dump_traceback_later(TEST_DEADLINE_S, exit=True)   # the next class's set-up too
    return guarded


unittest.TestCase.run = _watched(unittest.TestCase.run)
atexit.register(faulthandler.cancel_dump_traceback_later)


def requires_chrome(cls):
    """Skip a browser test class where no Chrome or Chromium is installed."""
    return unittest.skipUnless(find_chrome(), "Chrome or Chromium is unavailable")(cls)


# ---------------------------------------------------------------------------- fixtures

def write(path: Path, value: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
    return path


def box(asset_id: str, size: float, x: float, color: str | None = None) -> dict:
    """A cube primitive asset of edge `size` standing on the ground at `x`."""
    asset = {"id": asset_id, "primitive": {"type": "box", "size": [size, size, size]}, "pose": {"position": [x, size / 2, 0]}}
    if color:
        asset["color"] = color
    return asset


def make_mod(root: Path, name: str, source: str, manifest: dict | None = None) -> Path:
    directory = root / name
    write(directory / "mod.json", {"name": name, "api": 1, "description": f"Test mod {name}.", **(manifest or {})})
    write(directory / "mod.js", source)
    return directory


def brep_box_glb(path: Path, *, face_index_count: int | None = None) -> Path:
    """A 0.1 m box GLB whose primitive carries TM_brep_faces: one analytic plane per side.

    `face_index_count` overrides the faceIndices accessor's count, to make the face data disagree.
    """
    import numpy as np
    import trimesh

    mesh = trimesh.creation.box(extents=[0.1, 0.1, 0.1])
    sides = [tuple(int(c) for c in np.round(normal)) for normal in mesh.face_normals]
    order = sorted(set(sides))
    parsed = glb.parse(trimesh.Scene(mesh).export(file_type="glb"), stage="test")
    document = parsed.document
    primitive = document["meshes"][0]["primitives"][0]
    blocks = [parsed.binary[view.get("byteOffset", 0):view.get("byteOffset", 0) + view["byteLength"]]
              for view in document["bufferViews"]]
    blocks.append(struct.pack(f"<{len(sides)}I", *[order.index(side) for side in sides]))
    document["accessors"].append({"bufferView": len(blocks) - 1, "componentType": 5125, "type": "SCALAR",
                                  "count": len(sides) if face_index_count is None else face_index_count})
    faces = [{"type": "plane", "origin": [0.05 * c for c in side], "normal": list(side)} for side in order]
    primitive["extensions"] = {"TM_brep_faces": {"faceIndices": len(document["accessors"]) - 1, "faces": faces}}
    document["extensionsUsed"] = sorted({*document.get("extensionsUsed", []), "TM_brep_faces"})
    path.write_bytes(glb.pack(document, blocks))
    return path


def glb_with_color(path: Path, rgba: tuple[int, int, int, int]) -> Path:
    """A 0.1 m box GLB with one PBR material of base colour `rgba` (0..255)."""
    import trimesh

    mesh = trimesh.creation.box(extents=[0.1, 0.1, 0.1])
    mesh.visual = trimesh.visual.TextureVisuals(material=trimesh.visual.material.PBRMaterial(baseColorFactor=rgba))
    path.write_bytes(trimesh.Scene(mesh).export(file_type="glb"))
    return path


def encode_png(width: int, height: int, rgb: tuple[int, int, int] = (128, 128, 128)) -> bytes:
    """A flat 8-bit RGB PNG of one colour."""
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    rows = b"".join(b"\0" + bytes(rgb) * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


def decode_png(data: bytes) -> tuple[int, int, list[list[tuple[int, ...]]]]:
    """Decode an 8-bit RGB/RGBA, non-interlaced PNG (Chrome's screenshots) into rows of pixels."""
    width = height = channels = 0
    chunks = b""
    offset = 8
    while offset < len(data):
        length, kind = struct.unpack(">I4s", data[offset:offset + 8])
        body = data[offset + 8:offset + 8 + length]
        if kind == b"IHDR":
            width, height, depth, colour = struct.unpack(">IIBB", body[:10])
            channels = {2: 3, 6: 4}[colour]
            assert depth == 8
        elif kind == b"IDAT":
            chunks += body
        offset += 12 + length
    raw = zlib.decompress(chunks)
    stride = width * channels
    rows, previous = [], bytearray(stride)
    for y in range(height):
        kind = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
        for x in range(stride):
            left = line[x - channels] if x >= channels else 0
            up = previous[x]
            corner = previous[x - channels] if x >= channels else 0
            if kind == 1:
                line[x] = (line[x] + left) & 255
            elif kind == 2:
                line[x] = (line[x] + up) & 255
            elif kind == 3:
                line[x] = (line[x] + (left + up) // 2) & 255
            elif kind == 4:
                p = left + up - corner
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - corner)
                line[x] = (line[x] + (left if pa <= pb and pa <= pc else up if pb <= pc else corner)) & 255
        rows.append([tuple(line[i:i + channels]) for i in range(0, stride, channels)])
        previous = line
    return width, height, rows


# ---------------------------------------------------------------------------- the harness mod

# Listed first in every built spec. Everything here is the documented mod API (references/mods.md).
HARNESS_SOURCE = r"""export function register(on, viewer) {
  const h = window.__harness = {
    viewer, panes: [], statuses: {}, activity: 0, ticks: 0,
    cameraSets: [], cameraLog: [], picks: [], placements: {}, definitions: {}, sectionChanges: [], states: [],
    announced: {}, ui: {}, accents: new WeakMap(),
  };
  const toArray = v => (v ? Array.from(v.toArray ? v.toArray() : v) : null);
  const touch = () => { h.activity += 1; };

  on('pane.create', async (rr, e, next) => {
    const context = await next(e);
    h.statuses[e.id] = context ? context.status || null : null;
    return context;
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    h.panes[rr.pane.index] = rr;
    if (rr.controls) rr.controls.addEventListener('change', () => {
      touch();
      const c = rr.camera;
      h.announced[rr.pane.index] = { position: c.position.toArray(), fov: c.fov, near: c.near, far: c.far, zoom: c.zoom };
    });
  });

  // Loop ticks draw nothing: the harness draws each tick with renderNow (Page.tick, Page.settle).
  on('tick', (rr, e, next) => {
    if (e.reason === 'loop' && h.manual !== false) return undefined;
    h.ticks += 1;
    return next(e);
  });

  on('camera.set', (rr, e, next) => {
    const result = next(e);
    touch();
    const c = e.camera || {};
    h.cameraSets.push({ pane: rr.pane.id, reason: e.reason, subject: e.subject || null,
                        position: toArray(c.position), target: toArray(e.target) });
    return result;
  });

  on('camera.create', (rr, e, next) => {
    const camera = next(e);
    h.cameraLog.push({ event: 'create', pane: rr.pane.id, reason: e.reason, asked: e.projection, got: camera ? camera.type : null });
    return camera;
  });

  on('camera.replaced', (rr, e, next) => {
    h.cameraLog.push({ event: 'replaced', pane: rr.pane.id, projection: e.projection, previous: e.previous.type,
                       current: rr.camera === e.camera });
    return next(e);
  });

  on('pick', (rr, e, next) => {
    const result = next(e);
    const first = result && result.hits && result.hits[0];
    h.picks.push({ pane: rr.pane.index, intent: e.intent, target: result ? result.target : null,
                   cap: Boolean(first && first.section), hit: first ? first.object.name : null });
    return result;
  });

  on('labels.layout', (rr, e, next) => {
    const result = next(e);
    e.labels.forEach(label => { h.definitions[label.id] = label.definition; });
    h.placements[rr.pane.index] = result;
    return result;
  });

  on('section.change', (rr, e, next) => { h.sectionChanges.push({ ...e }); return next(e); });

  // label.create calls that reach the built-in labels (a mod above that replaces it stops them here).
  on('label.create', (rr, e, next) => { h.labelCreates = (h.labelCreates || 0) + 1; return next(e); });

  on('state.set', (rr, e, next) => {
    const result = next(e);
    touch();
    h.states.push([rr.pane ? rr.pane.index : null, e.domain, e.key, result ? result.value : undefined]);
    return result;
  });

  // Accents a mesh carries, as the material.apply states asked for them (hover, selected, highlight, opacity, color).
  on('material.apply', (rr, e, next) => {
    const material = next(e);
    if (e.mesh && e.reason !== 'initial' && e.reason !== 'collision') {
      h.accents.set(e.mesh, { ...(h.accents.get(e.mesh) || {}), ...(e.state || {}) });
    }
    return material;
  });

  // Each panel's model and its later updates, by pane and slot.
  on('ui.render', e => String(e.slot).startsWith('panel:') || e.slot === 'toolbar', (rr, e, next) => {
    const handle = next(e);
    const pane = rr.pane ? rr.pane.index : 'viewer';
    const record = { model: e.model, actions: e.actions, mount: e.mount, updates: [] };
    (h.ui[pane] || (h.ui[pane] = {}))[e.slot] = record;
    if (handle && typeof handle.update === 'function' && !Object.isFrozen(handle)) {
      const update = handle.update.bind(handle);
      handle.update = model => { record.updates.push(model); return update(model); };
    }
    return handle;
  });
}
"""

# In-page helpers, installed once the viewer is ready. Every read of the page goes through these.
PAGE_LIB = r"""window.__h = (() => {
  const H = window.__harness;
  const realNow = performance.now.bind(performance);
  const rr = i => H.panes[i || 0];
  const panes = () => H.panes.filter(Boolean);
  const tick = (n = 1) => { for (let k = 0; k < n; k += 1) H.viewer.renderNow(); return true; };
  // Orbit inertia the controls still hold is applied at once, and each camera's world matrix brought
  // up to date as a draw would (ticks that skip the draw still lay out labels from it).
  const drain = () => panes().forEach(p => {
    if (p.controls) for (let k = 0; k < 4000 && p.controls.update(); k += 1);
    if (p.camera) p.camera.updateMatrixWorld();
  });
  const labelsSettled = () => panes().every(p => !p.mods.has('labels') || !p.state.get('labels', 'shown')
    || p.state.get('labels', 'settled') === true);
  // Ticks until nothing moves: no camera.set, state change or orbit change across `quiet` ticks
  // and every pane's name tags measured for what is on screen.
  const settle = async (quiet = 2, limit = 20000) => {
    const began = realNow();
    let calm = 0, seen = H.activity, busy = '';
    while (realNow() - began < limit) {
      drain();
      tick();
      busy = H.activity !== seen ? 'camera, state or orbit changes kept coming'
        : (labelsSettled() ? '' : 'the name tags were not measured (labels/settled stayed false)');
      seen = H.activity;
      calm = busy ? 0 : calm + 1;
      if (calm >= quiet) return true;
      // One animation frame passes, so work a mod put off to the next frame (a repaint) runs too.
      await new Promise(resolve => requestAnimationFrame(() => setTimeout(resolve, 0)));
    }
    throw new Error(`the viewer did not settle within ${limit} ms: ${busy}`);
  };
  // The render step alone (every mod's render hooks), without a tick: what a page has drawn
  // before anything measures it.
  const draw = () => panes().forEach(p => { const b = p.ui.slots.pane.getBoundingClientRect();
    p.emit('render', { renderer: p.renderer, scene: p.scene, camera: p.camera, viewport: { width: b.width, height: b.height } }); });
  // The page clock (performance.now) held still and stepped by hand, so eased moves are a function of it alone.
  const clock = {
    hold: () => { const t = realNow(); H.clock = { t }; performance.now = () => H.clock.t; return t; },
    set: t => { H.clock.t = t; return t; },
    release: () => { performance.now = realNow; delete H.clock; return true; },
  };
  const project = (point, i) => {
    const p = rr(i); p.camera.updateMatrixWorld();
    return new p.THREE.Vector3().fromArray(point).project(p.camera);
  };
  // Client (page CSS px) coordinates of a world point in a pane.
  const client = (point, i) => {
    const b = rr(i).canvas.getBoundingClientRect(); const v = project(point, i);
    return [b.left + (v.x + 1) / 2 * b.width, b.top + (1 - v.y) / 2 * b.height];
  };
  const canvasRect = i => { const b = rr(i).canvas.getBoundingClientRect(); return [b.left, b.top, b.width, b.height]; };
  const view = i => {
    const p = rr(i), c = p.camera, t = p.controls.target;
    const distance = c.position.distanceTo(t);
    const height = c.isOrthographicCamera ? (c.top - c.bottom) / c.zoom : 2 * distance * Math.tan(c.fov * Math.PI / 360) / c.zoom;
    c.updateMatrixWorld();
    return { type: c.type, direction: c.position.clone().sub(t).normalize().toArray(), height, zoom: c.zoom, fov: c.fov,
             position: c.position.toArray(), target: t.toArray(), up: c.up.toArray(), near: c.near, far: c.far,
             aspect: c.aspect, screenUp: new p.THREE.Vector3(0, 1, 0).applyQuaternion(c.quaternion).toArray(),
             projection: p.state.get('camera', 'projection'), controlsCamera: p.controls.object === c, fromMod: c.userData.fromMod === true };
  };
  // Collision geometry, by the assets' documented layers capability.
  const colliders = p => {
    const set = new Set();
    Object.values(p.assets).forEach(record => ((record.capabilities && record.capabilities.layers && record.capabilities.layers.collision) || [])
      .forEach(object => object.traverse(m => { if (m.isMesh) set.add(m); })));
    return set;
  };
  const shown = o => { for (let n = o; n; n = n.parent) if (!n.visible) return false; return true; };
  // The asset meshes of a pane (an asset's alone when `id`), collision geometry left out.
  const meshes = (i, id, onlyShown) => {
    const p = rr(i); const skip = colliders(p); const out = [];
    Object.entries(p.assets).forEach(([key, record]) => {
      if (id && key !== id) return;
      (record.meshes || []).forEach(m => { if (!skip.has(m) && (!onlyShown || shown(m))) out.push(m); });
    });
    return out;
  };
  const assetOf = (mesh, i) => Object.keys(rr(i).assets).find(key => rr(i).assets[key].meshes.includes(mesh)) || null;
  const meshesUnder = (target, i) => {
    const skip = colliders(rr(i)); const out = [];
    rr(i).resolve(target).forEach(root => root.traverse(m => { if (m.isMesh && !skip.has(m)) out.push(m); }));
    return out;
  };
  // CSS-pixel box of a set of meshes' vertices through the pane camera, with the canvas size.
  const outline = (list, i) => {
    const p = rr(i); const r = p.canvas.getBoundingClientRect(); const v = new p.THREE.Vector3();
    p.camera.updateMatrixWorld();
    let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
    list.forEach(o => {
      o.updateWorldMatrix(true, false);
      const a = o.geometry.attributes.position;
      for (let k = 0; k < a.count; k += 1) {
        v.fromBufferAttribute(a, k).applyMatrix4(o.matrixWorld).project(p.camera);
        const x = (v.x + 1) / 2 * r.width, y = (1 - v.y) / 2 * r.height;
        x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      }
    });
    return { left: x0, right: x1, top: y0, bottom: y1, width: r.width, height: r.height };
  };
  const centre = (target, i) => {
    const p = rr(i); const b = new p.THREE.Box3(); let count = 0;
    meshesUnder(target, i).forEach(m => { b.expandByObject(m); count += 1; });
    return { meshes: count, centre: b.getCenter(new p.THREE.Vector3()).toArray() };
  };
  // The pane's drawn picture: one tick drawn now and copied from its canvas.
  const picture = i => {
    tick();
    const c = rr(i).canvas, copy = document.createElement('canvas');
    copy.width = c.width; copy.height = c.height;
    const ctx = copy.getContext('2d'); ctx.drawImage(c, 0, 0);
    return { data: ctx.getImageData(0, 0, c.width, c.height).data, width: c.width, height: c.height, css: c.getBoundingClientRect() };
  };
  // Canvas pixels at world points or [x, y] canvas pixels, composited over the pane's CSS stage.
  const composite = (points, i) => {
    const pic = picture(i); const c = rr(i).canvas;
    const bg = getComputedStyle(c.parentNode).backgroundColor.match(/[\d.]+/g).map(Number);
    const at = (x, y) => { const k = (Math.round(y) * pic.width + Math.round(x)) * 4; const a = pic.data[k + 3] / 255;
      return [0, 1, 2].map(n => Math.round(pic.data[k + n] * a + bg[n] * (1 - a))); };
    const pixel = point => { if (point.length === 2) return point; const v = project(point, i); return [(v.x + 1) / 2 * pic.width, (1 - v.y) / 2 * pic.height]; };
    return { stage: bg.slice(0, 3), size: [pic.width, pic.height], samples: points.map(point => at(...pixel(point))) };
  };
  // The scene drawn plainly into a stencil-capable target, read at world points (no post effect).
  const plain = (points, i, scale = 0.5) => {
    const p = rr(i); const T = p.THREE; const renderer = p.renderer;
    const w = Math.round(p.canvas.clientWidth * scale), h = Math.round(p.canvas.clientHeight * scale);
    const target = new T.WebGLRenderTarget(w, h, { depthBuffer: true, stencilBuffer: true });
    const previous = renderer.getRenderTarget();
    renderer.setRenderTarget(target); renderer.render(p.scene, p.camera);
    const out = points.map(point => {
      const v = project(point, i);
      const x = Math.round((v.x * 0.5 + 0.5) * (w - 1)), y = Math.round((v.y * 0.5 + 0.5) * (h - 1));
      const px = new Uint8Array(4); renderer.readRenderTargetPixels(target, x, y, 1, 1, px);
      return [px[0], px[1], px[2]];
    });
    renderer.setRenderTarget(previous); target.dispose();
    return out;
  };
  // A run of `count` plainly drawn device pixels going right from a world point.
  const plainRow = (point, count, i) => {
    const p = rr(i); const T = p.THREE; const renderer = p.renderer; const ratio = renderer.getPixelRatio();
    const w = Math.round(p.canvas.clientWidth * ratio), h = Math.round(p.canvas.clientHeight * ratio);
    const target = new T.WebGLRenderTarget(w, h, { depthBuffer: true, stencilBuffer: true });
    const previous = renderer.getRenderTarget();
    renderer.setRenderTarget(target); renderer.render(p.scene, p.camera);
    const v = project(point, i);
    const x = Math.round((v.x * 0.5 + 0.5) * (w - 1)), y = Math.round((v.y * 0.5 + 0.5) * (h - 1));
    const data = new Uint8Array(count * 4); renderer.readRenderTargetPixels(target, x, y, count, 1, data);
    renderer.setRenderTarget(previous); target.dispose();
    const out = []; for (let k = 0; k < count; k += 1) out.push([data[k * 4], data[k * 4 + 1], data[k * 4 + 2]]);
    return out;
  };
  // Name tags on screen now, from the labels.layout placements: text, side and [left, top, right, bottom] in the pane.
  const tags = i => (H.placements[i || 0] || []).filter(p => p.visible).map(p => ({
    id: p.id, text: (H.definitions[p.id] || {}).text, side: p.side, occluded: Boolean(p.occluded), anchor: p.anchor,
    box: p.box ? [p.box[0], p.box[1], p.box[0] + p.box[2], p.box[1] + p.box[3]] : null }));
  const paneId = i => rr(i).pane.id;
  const toolbar = i => document.querySelector(`[data-robo-render-toolbar="${paneId(i)}"]`);
  const cube = i => `[data-robo-render-viewcube="${paneId(i)}"]`;
  const cubeControl = (action, i) => document.querySelector(`${cube(i)}[data-action="${action}"], ${cube(i)} [data-action="${action}"]`);
  const rect = el => { const r = el.getBoundingClientRect(); return [r.left, r.top, r.right, r.bottom]; };
  const centreOf = el => { const r = el.getBoundingClientRect(); return [r.left + r.width / 2, r.top + r.height / 2]; };
  const visible = el => Boolean(el) && el.checkVisibility({ checkOpacity: false, checkVisibilityCSS: true });
  const panel = (key, i) => {
    const scope = H.ui[i === undefined ? 0 : i] || {};
    const record = scope[`panel:${key}`];
    return record && record.mount && record.mount.isConnected ? record.mount : null;
  };
  // Tree rows as drawn, top to bottom: the documented model's label and detail with each row's page hooks.
  const treeRows = i => {
    const record = (H.ui[i || 0] || {})['panel:tree'];
    if (!record || !record.mount.isConnected) return [];
    const byKey = new Map(); const walk = rows => rows.forEach(row => { byKey.set(row.key, row); walk(row.children); });
    walk(record.model.roots);
    return [...record.mount.querySelectorAll('[role=treeitem]')].map(row => {
      const model = byKey.get(row.dataset.target) || {};
      return { target: row.dataset.target, label: model.label, detail: model.detail || '', level: Number(row.getAttribute('aria-level')),
               state: row.dataset.state, active: row.getAttribute('aria-selected') === 'true', hover: row.hasAttribute('data-hover'),
               eye: row.querySelector('button[aria-pressed]').getAttribute('aria-pressed') };
    });
  };
  const treeRow = (target, i) => {
    const record = (H.ui[i || 0] || {})['panel:tree'];
    return record ? record.mount.querySelector(`[role=treeitem][data-target="${CSS.escape(target)}"]`) : null;
  };
  // A tree row's layout in its list: the list's scroll box (the row's nearest sideways-scrolling
  // ancestor; `right` its visible right edge), the row's label text box and whether any ancestor
  // below the list clips it, and the eye's box.
  const treeLayout = (target, i) => {
    const row = treeRow(target, i);
    const model = treeRows(i).find(item => item.target === target);
    let list = row.parentElement;
    while (list && !/(auto|scroll)/.test(getComputedStyle(list).overflowX)) list = list.parentElement;
    const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
    let text = null;
    while (walker.nextNode()) if (walker.currentNode.data === model.label) { text = walker.currentNode; break; }
    const range = document.createRange(); range.selectNodeContents(text);
    const box = range.getBoundingClientRect();
    let clipped = false;
    for (let node = text.parentElement; node && node !== list; node = node.parentElement) {
      if (getComputedStyle(node).overflowX === 'visible') continue;
      const r = node.getBoundingClientRect();
      if (box.left < r.left - 0.5 || box.right > r.right + 0.5) clipped = true;
    }
    const l = list.getBoundingClientRect();
    return { list: { scrollLeft: list.scrollLeft, scrollWidth: list.scrollWidth, clientWidth: list.clientWidth,
                     left: l.left + list.clientLeft, right: l.left + list.clientLeft + list.clientWidth },
             label: { text: text.data, left: box.left, right: box.right }, clipped,
             eye: rect(row.querySelector('button[aria-pressed]')) };
  };
  const treeScroll = (target, left, i) => {
    let list = treeRow(target, i).parentElement;
    while (list && !/(auto|scroll)/.test(getComputedStyle(list).overflowX)) list = list.parentElement;
    list.scrollLeft = left;
    return list.scrollLeft;
  };
  // A viewcube control's box and its icon's drawn box (the path's geometry), [left, top, right, bottom].
  const cubeIcon = (action, i) => {
    const button = cubeControl(action, i);
    return { button: rect(button), icon: rect(button.querySelector('svg path')) };
  };
  const accent = mesh => H.accents.get(mesh) || {};
  return { H, rr, panes, tick, drain, settle, draw, clock, project, client, canvasRect, view, meshes, assetOf, meshesUnder, outline,
           centre, picture, composite, plain, plainRow, tags, toolbar, cube, cubeControl, rect, centreOf, visible, panel,
           treeRows, treeRow, treeLayout, treeScroll, cubeIcon, accent, shown, realNow };
})(); true"""

# The depth-tie lint: which surfaces of a pane's scene tie in depth at a pixel, so that which one
# shows depends on draw order, the depth test's tie rule or the GPU's rounding (z-fighting).
#
# Every drawn mesh and line gets an ID material that keeps its material's coverage (side, clipping
# planes, stencil test and writes) and its depth state: depthTest, depthWrite, and the depth offset
# it is drawn with, polygonOffset factor and units for a polygon and a depth role's pull for a line
# (rr.parts.depthOf; references/mods.md, Depth roles), emulated in the shader so each fragment knows
# its exact depth. Three passes into float targets, each a pure function of the geometry:
#   1. the surfaces that write depth: the nearest one per pixel, its ID and depth;
#   2. the same surfaces without the pixel's nearest one: the runner-up's ID and depth;
#   3. the surfaces that only test depth (a ground, edge lines, overlays): any one whose depth is
#      within the tolerance of the nearest writer's, the closest such.
# A pixel ties two surfaces when the runner-up writer, or a testing-only surface, lies within
# TIE_STEPS steps of a 24-bit depth buffer of the nearest writer: a tie that rounds together here,
# and anything close enough to round together on a GPU with a sixteenth of this one's precision.
# Surfaces drawn without a depth test (`over`) never tie. A pair is reported once it ties on at least
# TIE_MIN_PIXELS pixels: two surfaces that cross tie along their crossing line for a pixel or so,
# which is no fight.
TIE_LIB = r"""window.__ties = (() => {
  const STEP = 2 ** -24;
  const TIE_STEPS = 16;
  const TIE_MIN_PIXELS = 12;
  const VERTEX = `
#include <common>
#include <batching_pars_vertex>
#include <morphtarget_pars_vertex>
#include <skinning_pars_vertex>
#include <clipping_planes_pars_vertex>
uniform vec2 rrPull;
uniform float rrViewHeight;
void main() {
  #include <batching_vertex>
  #include <begin_vertex>
  #include <morphtarget_vertex>
  #include <skinbase_vertex>
  #include <skinning_vertex>
  #include <project_vertex>
  #include <clipping_planes_vertex>
  float s = 2.0 * rrPull.x / (projectionMatrix[1][1] * rrViewHeight);
  if (projectionMatrix[3][3] == 0.0) gl_Position.z += s / (1.0 - s) * projectionMatrix[3][2];
  else gl_Position.z += projectionMatrix[2][2] * s;
  gl_Position.z -= 2.0 * rrPull.y * ${STEP} * gl_Position.w;
}`;
  const FRAGMENT = `
#include <clipping_planes_pars_fragment>
uniform float rrId;
uniform float rrFactor;
uniform float rrUnits;
uniform float rrTolerance;
uniform int rrPass;
uniform highp sampler2D rrFront;
void main() {
  float z = gl_FragCoord.z;
  float slope = max(abs(dFdx(z)), abs(dFdy(z)));
  z += rrFactor * slope + rrUnits * ${STEP};
  #include <clipping_planes_fragment>
  if (rrPass == 1) { gl_FragColor = vec4(rrId, z, 0.0, 1.0); gl_FragDepth = clamp(z, 0.0, 1.0); return; }
  vec4 front = texelFetch(rrFront, ivec2(gl_FragCoord.xy), 0);
  if (rrPass == 2) {
    if (abs(front.r - rrId) < 0.5) discard;
    gl_FragColor = vec4(rrId, z, 0.0, 1.0); gl_FragDepth = clamp(z, 0.0, 1.0); return;
  }
  if (front.r < 0.5) discard;
  float gap = abs(z - front.g);
  if (gap > rrTolerance) discard;
  gl_FragColor = vec4(rrId, gap, 0.0, 1.0);
  gl_FragDepth = gap / rrTolerance * 0.5;
}`;
  // What a material draws that its id material must draw alike: the faces or lines it covers.
  const COVERAGE = ['side', 'wireframe', 'clipIntersection', 'stencilWrite', 'stencilWriteMask', 'stencilFunc', 'stencilRef',
                    'stencilFuncMask', 'stencilFail', 'stencilZFail', 'stencilZPass'];
  // How far a role draws a line toward the camera: [pixels of view depth, depth-buffer steps]
  // (references/mods.md, Depth roles).
  const LINE_PULL = { on: [1, 64], below: [-1, -64] };
  const materials = m => (Array.isArray(m) ? m : [m]);

  // The ties in pane `i` as drawn now: [{a, b, pixels}], `a` and `b` named by target or dressing
  // name. With `detail`: {found, front} where `front` counts the pixels a depth-writing surface covers.
  const scan = (i = 0, detail = false) => {
    const p = window.__h.rr(i); const T = p.THREE; const renderer = p.renderer; const scene = p.scene; const camera = p.camera;
    const size = renderer.getDrawingBufferSize(new T.Vector2()); const w = size.x, h = size.y;
    const common = { pass: { value: 1 }, front: { value: null }, height: { value: h } };
    const hidden = new T.MeshBasicMaterial({ visible: false });
    const drawn = [];   // [object, original material(s), id materials per pass]
    const names = [];
    // A part by its body target; dressing by the name the built-ins give it (references/mods.md,
    // Part model), else by its own or its nearest named ancestor's object name.
    const labels = new Map();
    ['ground', 'grid', 'edge-lines', 'frame-overlay', 'section-cap', 'section-plane', 'section-handle', 'face-selection', 'face-hover']
      .forEach(label => p.parts.named(label).forEach(object => labels.set(object, label)));
    const name = object => {
      const kind = p.parts.kind(object);
      if (kind === 'part' || kind === 'collider') return p.parts.body(object) || p.parts.asset(object) || object.name;
      for (let n = object; n; n = n.parent) if (labels.has(n)) return labels.get(n);
      for (let n = object; n; n = n.parent) if (n.name) return n.name;
      return object.type;
    };
    scene.updateMatrixWorld(true);
    camera.updateMatrixWorld();
    scene.traverseVisible(object => {
      if (!(object.isMesh || object.isLine || object.isPoints) || !object.material || !object.geometry) return;
      if (!camera.layers.test(object.layers)) return;
      const id = names.length + 1;
      names.push(name(object));
      const role = p.parts.depthOf ? p.parts.depthOf(object) : null;
      const byPass = { 1: [], 2: [], 3: [] };
      materials(object.material).forEach(source => {
        const kind = !source || !source.visible ? 'none'
          : source.colorWrite === false ? (source.stencilWrite ? 'stencil' : 'none')
          : !source.depthTest ? 'none' : source.depthWrite ? 'writer' : 'tester';
        // A wireframe material draws a mesh as lines, which polygonOffset does not reach.
        const line = Boolean(object.isLine || object.isPoints || (source && source.wireframe));
        const make = () => {
          const m = new T.ShaderMaterial({
            vertexShader: VERTEX, fragmentShader: FRAGMENT, clipping: true,
            uniforms: {
              rrId: { value: id }, rrPass: common.pass, rrFront: common.front, rrViewHeight: common.height,
              rrFactor: { value: !line && source.polygonOffset ? source.polygonOffsetFactor : 0 },
              rrUnits: { value: !line && source.polygonOffset ? source.polygonOffsetUnits : 0 },
              rrPull: { value: new T.Vector2(...(line && LINE_PULL[role] ? LINE_PULL[role] : [0, 0])) },
              rrTolerance: { value: TIE_STEPS * STEP },
            },
          });
          COVERAGE.forEach(key => { m[key] = source[key]; });
          m.clippingPlanes = source.clippingPlanes;
          m.blending = T.NoBlending; m.depthTest = true; m.depthWrite = true; m.depthFunc = T.LessDepth;
          return m;
        };
        const id3 = kind === 'tester' ? make() : hidden;
        const id12 = kind === 'writer' ? make() : kind === 'stencil' ? source : hidden;
        byPass[1].push(id12); byPass[2].push(id12); byPass[3].push(id3);
      });
      drawn.push([object, object.material, byPass]);
    });
    const target = () => new T.WebGLRenderTarget(w, h, { type: T.FloatType, minFilter: T.NearestFilter, magFilter: T.NearestFilter,
                                                         depthBuffer: true, stencilBuffer: true });
    const targets = [target(), target(), target()];
    const read = [];
    const saved = { background: scene.background, override: scene.overrideMaterial, target: renderer.getRenderTarget(),
                    shadows: renderer.shadowMap.autoUpdate, clear: renderer.getClearColor(new T.Color()), alpha: renderer.getClearAlpha(),
                    autoClear: renderer.autoClear };
    try {
      scene.background = null; scene.overrideMaterial = null;
      renderer.shadowMap.autoUpdate = false; renderer.autoClear = false; renderer.setClearColor(0x000000, 0);
      [1, 2, 3].forEach(pass => {
        common.pass.value = pass;
        common.front.value = pass === 1 ? null : targets[0].texture;
        drawn.forEach(([object, , byPass]) => { object.material = Array.isArray(object.material) ? byPass[pass] : byPass[pass][0]; });
        renderer.setRenderTarget(targets[pass - 1]);
        renderer.clear(true, true, true);
        renderer.render(scene, camera);
        const data = new Float32Array(w * h * 4);
        renderer.readRenderTargetPixels(targets[pass - 1], 0, 0, w, h, data);
        read.push(data);
      });
    } finally {
      drawn.forEach(([object, original]) => { object.material = original; });
      scene.background = saved.background; scene.overrideMaterial = saved.override;
      renderer.setRenderTarget(saved.target); renderer.shadowMap.autoUpdate = saved.shadows; renderer.autoClear = saved.autoClear;
      renderer.setClearColor(saved.clear, saved.alpha);
      targets.forEach(t => t.dispose());
      drawn.forEach(([, , byPass]) => new Set([...byPass[1], ...byPass[3]]).forEach(m => { if (m.isShaderMaterial) m.dispose(); }));
      hidden.dispose();
    }
    const [front, second, testers] = read;
    const tolerance = TIE_STEPS * STEP;
    const pairs = new Map();
    const count = (a, b) => {
      const [x, y] = [names[a - 1], names[b - 1]].sort();
      if (x === y) return;
      const key = `${x}\u0000${y}`;
      pairs.set(key, (pairs.get(key) || 0) + 1);
    };
    let covered = 0;
    for (let k = 0; k < w * h * 4; k += 4) {
      const a = Math.round(front[k]);
      if (!a) continue;
      covered += 1;
      const b = Math.round(second[k]);
      if (b && b !== a && Math.abs(second[k + 1] - front[k + 1]) <= tolerance) count(a, b);
      const c = Math.round(testers[k]);
      if (c && c !== a) count(a, c);
    }
    const found = [...pairs.entries()].map(([key, pixels]) => { const [a, b] = key.split('\u0000'); return { a, b, pixels }; })
      .filter(pair => pair.pixels >= TIE_MIN_PIXELS).sort((x, y) => y.pixels - x.pixels);
    return detail ? { found, front: covered } : found;
  };

  // The ties from four views of the content in each pane: from above, grazing, from below, and
  // orthographic from above. Each view is a camera.set the viewer draws with one tick, so what is
  // scanned is what the viewer shows there (its clip planes, a ground that fades from below).
  const VIEWS = [
    { view: 'above', azimuth: 35, elevation: 35, projection: 'perspective' },
    { view: 'grazing', azimuth: 125, elevation: 2, projection: 'perspective' },
    { view: 'below', azimuth: 215, elevation: -30, projection: 'perspective' },
    { view: 'orthographic', azimuth: 305, elevation: 30, projection: 'orthographic' },
  ];
  const sweep = () => {
    const out = [];
    window.__h.panes().forEach((p, i) => {
      const T = p.THREE;
      const bounds = p.parts.bounds();
      if (bounds.isEmpty()) return;
      const sphere = bounds.getBoundingSphere(new T.Sphere());
      VIEWS.forEach(({ view, azimuth, elevation, projection }) => {
        if (p.state.get('camera', 'projection') !== projection) p.state.set('camera', 'projection', projection);
        const a = T.MathUtils.degToRad(azimuth), e = T.MathUtils.degToRad(elevation);
        const direction = new T.Vector3(Math.cos(e) * Math.cos(a), Math.sin(e), -Math.cos(e) * Math.sin(a));
        const distance = sphere.radius / Math.tan(T.MathUtils.degToRad(21)) * 1.15;
        const position = sphere.center.clone().addScaledVector(direction, distance);
        const camera = { position: position.toArray(), up: [0, 1, 0] };
        if (projection === 'orthographic') Object.assign(camera, { top: sphere.radius * 1.15, bottom: -sphere.radius * 1.15, zoom: 1 });
        p.emit('camera.set', { reason: 'focus', camera, target: sphere.center.toArray() });
        window.__h.tick();
        out.push({ pane: i, view, ties: scan(i) });
      });
      if (p.state.get('camera', 'projection') !== 'perspective') p.state.set('camera', 'projection', 'perspective');
    });
    return out;
  };
  return { scan, sweep, VIEWS };
})(); true"""


# ---------------------------------------------------------------------------- scenes, built once

class _Scenes:
    """Builds each distinct spec once per process; a spec's relative paths resolve against `root`."""

    def __init__(self) -> None:
        self.home = Path(tempfile.mkdtemp(prefix="robo-render-harness-"))
        self.mod = make_mod(self.home, HARNESS_MOD, HARNESS_SOURCE)
        self.built: dict[str, Path] = {}
        atexit.register(shutil.rmtree, self.home, True)

    def build(self, spec: dict, root: Path | None = None, mods: dict[str, str] | None = None,
              harness: bool = True) -> Path:
        """The output folder for `spec`, written into `root` (a scratch folder; the spec's relative
        paths resolve against it), built on the first call only."""
        root = Path(root or self.home)
        key = hashlib.sha256(json.dumps([str(root), spec, mods or {}, harness], sort_keys=True).encode()).hexdigest()[:16]
        if key in self.built and (self.built[key] / "index.html").is_file():
            return self.built[key]
        listed = [str(make_mod(root / f"mods-{key}", name, source)) for name, source in (mods or {}).items()]
        spec = {**spec, "mods": [*([str(self.mod)] if harness else []), *spec.get("mods", []), *listed]}
        output = root / f"out-{key}"
        build(write(root / f"spec-{key}.json", spec), output, force=output.exists())
        self.built[key] = output
        return output


_scenes: _Scenes | None = None


def workdir(name: str) -> Path:
    """A folder for a suite's fixture files, removed when the process ends."""
    folder = scenes().home / name
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def scenes() -> _Scenes:
    global _scenes
    if _scenes is None:
        _scenes = _Scenes()
    return _scenes


def build_scene(spec: dict, root: Path | None = None, mods: dict[str, str] | None = None, harness: bool = True) -> Path:
    """The viewer folder for `spec` (built once per process), with the harness mod listed first."""
    return scenes().build(spec, root, mods, harness)


# ---------------------------------------------------------------------------- the pooled browser

_chrome: Chrome | None = None


def browser() -> Chrome:
    """The process's one headless Chrome, started on first use and again if it has exited."""
    global _chrome
    if _chrome is not None and _chrome.process.poll() is not None:
        _close(_chrome)
        _chrome = None
    if _chrome is None:
        _chrome = Chrome(width=DEFAULT_SIZE[0], height=DEFAULT_SIZE[1]).start()
    return _chrome


def _close(chrome: Chrome) -> None:
    try:
        chrome.close()
    except Exception:
        pass


@atexit.register
def close_browser() -> None:
    global _chrome
    if _chrome is not None:
        _close(_chrome)
        _chrome = None


class Page:
    """One viewer open in the pooled Chrome. All reads and input go through these methods."""

    def __init__(self, chrome: Chrome, verdict: dict) -> None:
        self.chrome = chrome
        self.verdict = verdict

    # ---------------------------------------------------- plumbing

    def js(self, expression: str) -> Any:
        """Evaluate in the page; `h` is the harness's helper object (PAGE_LIB)."""
        return self.chrome.evaluate(expression)

    def call(self, helper: str, *args: Any) -> Any:
        """window.__h[helper](...args), arguments passed as JSON."""
        return self.js(f"window.__h.{helper}({', '.join(json.dumps(arg) for arg in args)})")

    @property
    def errors(self) -> list[str]:
        """Console errors, uncaught exceptions and failed loads since this page opened."""
        return list(self.chrome.errors)

    @property
    def ready(self) -> bool:
        return bool(self.verdict["ready"])

    def diagnostics(self) -> list[dict]:
        return self.js("RoboRender.diagnostics()")

    def until(self, expression: str, timeout: float = 5) -> Any:
        """A page expression's value once it holds, checked on each DOM change and each CSS
        transition or animation that ends; `timeout` is a deadline that fails naming it."""
        return self.chrome.until(expression, timeout)

    def screenshot(self, clip: dict[str, float]) -> bytes:
        """A PNG of a page region as composited (overlays included)."""
        return self.chrome.capture(clip)

    # ---------------------------------------------------- ticks and waiting

    def tick(self, count: int = 1) -> None:
        """Draw `count` ticks now (every pane)."""
        self.call("tick", count)

    def settle(self) -> None:
        """Draw ticks until the view is still and the name tags are measured for it."""
        self.js("window.__h.settle()")

    # ---------------------------------------------------- state (the documented facade)

    def state(self, domain: str, key: str, pane: int = 0) -> Any:
        return self.js(f"window.__roboRender.state.get({json.dumps(domain)}, {json.dumps(key)}, {pane})")

    def set_state(self, domain: str, key: str, value: Any, pane: int = 0) -> Any:
        return self.js(f"window.__roboRender.state.set({json.dumps(domain)}, {json.dumps(key)}, {json.dumps(value)}, {pane})")

    def capture_frame(self, preset: str, time: float = 0) -> None:
        """In a page opened with ?capture, put the camera on a preset and draw the frame at `time`."""
        self.js(f"window.__roboRender.view({json.dumps(preset)})")
        self.js(f"window.__roboRender.frame({json.dumps(time)})")

    def pane_count(self) -> int:
        return self.js("window.__h.H.panes.length")

    # ---------------------------------------------------- what the harness mod recorded

    def camera_sets(self) -> list[dict]:
        return self.js("window.__h.H.cameraSets.slice()")

    def camera_log(self) -> list[dict]:
        return self.js("window.__h.H.cameraLog.slice()")

    def picks(self) -> list[dict]:
        return self.js("window.__h.H.picks.slice()")

    def section_changes(self) -> list[dict]:
        return self.js("window.__h.H.sectionChanges.slice()")

    def states(self, domain: str | None = None) -> list[list]:
        """Every state.set so far: [pane index, domain, key, stored value]."""
        rows = self.js("window.__h.H.states.slice()")
        return [row for row in rows if domain is None or row[1] == domain]

    def placements(self, pane: int = 0) -> list[dict]:
        return self.js(f"window.__h.H.placements[{pane}] || []")

    def tags(self, pane: int = 0) -> list[dict]:
        return self.call("tags", pane)

    def announced(self, pane: int = 0) -> dict | None:
        """The pane's camera as of its orbit controls' last change event."""
        return self.js(f"window.__h.H.announced[{pane}] || null")

    def panel_model(self, key: str, pane: int = 0) -> Any:
        """A panel's model as last given to it (its first model, or its latest update)."""
        return self.js(f"(r => r ? (r.updates.length ? r.updates[r.updates.length - 1] : r.model) : undefined)"
                       f"((window.__h.H.ui[{pane}] || {{}})['panel:{key}'])")

    # ---------------------------------------------------- depth ties (TIE_LIB)

    def ties(self, pane: int = 0) -> list[dict]:
        """The pairs of surfaces that tie in depth in the pane as drawn now: [{a, b, pixels}]."""
        return self.js(f"window.__ties.scan({pane})")

    def tie_sweep(self) -> list[dict]:
        """Ties from above, grazing, below and orthographic in every pane: [{pane, view, ties}]."""
        return self.js("window.__ties.sweep()")

    # ---------------------------------------------------- camera and geometry

    def view(self, pane: int = 0) -> dict:
        return self.call("view", pane)

    def client(self, point: list[float], pane: int = 0) -> tuple[float, float]:
        return tuple(self.call("client", point, pane))

    def canvas_rect(self, pane: int = 0) -> list[float]:
        """[left, top, width, height] of the pane's canvas in page CSS px."""
        return self.call("canvasRect", pane)

    def outline(self, asset: str | None = None, pane: int = 0, shown: bool = False) -> dict:
        """CSS-pixel box of the asset meshes (one asset's with `asset`) through the pane camera."""
        return self.js(f"window.__h.outline(window.__h.meshes({pane}, {json.dumps(asset)}, {json.dumps(shown)}), {pane})")

    def centre(self, target: str, pane: int = 0) -> dict:
        """World centre of the meshes a target resolves to, and how many meshes."""
        return self.call("centre", target, pane)

    # ---------------------------------------------------- input (DevTools input events)

    def mouse(self, kind: str, x: float, y: float, buttons: int = 0) -> None:
        """One DevTools mouse event; after a move, the animation frame it asked for has run too
        (the selection mod picks a hover there)."""
        event: dict[str, Any] = {"type": kind, "x": x, "y": y}
        if kind != "mouseMoved" or buttons:
            event.update({"button": "left", "buttons": buttons, "clickCount": 1})
        self.chrome.call("Input.dispatchMouseEvent", event)
        if kind == "mouseMoved":
            self.frame()

    def frame(self) -> None:
        """Wait for the page's next animation frame: the frame callbacks asked for before this
        call have run (frame callbacks run in the order they were asked for)."""
        self.js("new Promise(resolve => requestAnimationFrame(() => resolve(true)))")

    def click(self, x: float, y: float) -> None:
        """Move to, press and release the left button at client (x, y)."""
        self.mouse("mouseMoved", x, y)
        self.mouse("mousePressed", x, y, 1)
        self.mouse("mouseReleased", x, y, 0)

    def hover(self, x: float, y: float) -> None:
        self.mouse("mouseMoved", x, y)

    def click_world(self, point: list[float], pane: int = 0) -> None:
        self.click(*self.client(point, pane))

    def hover_world(self, point: list[float], pane: int = 0) -> None:
        self.hover(*self.client(point, pane))

    def drag(self, pane: int = 0, dx: float = 120, dy: float = 30, steps: int = 8) -> None:
        """A left-button orbit drag across the middle of a pane's canvas."""
        left, top, width, height = self.canvas_rect(pane)
        self.drag_from(left + width / 2, top + height / 2, dx, dy, steps)

    def drag_from(self, x: float, y: float, dx: float, dy: float, steps: int = 8) -> None:
        self.mouse("mousePressed", x, y, 1)
        for step in range(1, steps + 1):
            self.mouse("mouseMoved", x + dx * step / steps, y + dy * step / steps, 1)
        self.mouse("mouseReleased", x + dx, y + dy, 0)

    def wheel(self, delta: float, pane: int = 0) -> None:
        left, top, width, height = self.canvas_rect(pane)
        self.chrome.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": left + width / 2, "y": top + height / 2,
                                                      "deltaX": 0, "deltaY": delta})

    def key(self, key: str, code: str | None = None, keycode: int | None = None) -> None:
        for kind in ("keyDown", "keyUp"):
            event: dict[str, Any] = {"type": kind, "key": key, "code": code or key}
            if keycode:
                event["windowsVirtualKeyCode"] = keycode
            self.chrome.call("Input.dispatchKeyEvent", event)

    def escape(self) -> None:
        self.key("Escape", keycode=27)

    # ---------------------------------------------------- controls by their page hooks

    def toolbar_exists(self, pane: int = 0) -> bool:
        return self.js(f"Boolean(window.__h.toolbar({pane}))")

    def toolbar_actions(self, pane: int = 0) -> list[str]:
        return self.js(f"[...window.__h.toolbar({pane}).querySelectorAll('[data-action]')].map(b => b.dataset.action)")

    def toolbar_button(self, action: str, pane: int = 0) -> dict:
        """A toolbar button's state: title, text, disabled, aria-pressed, aria-expanded."""
        return self.js(f"(b => b && {{title: b.title, label: b.getAttribute('aria-label'), text: b.textContent, disabled: b.disabled,"
                       f" pressed: b.getAttribute('aria-pressed'), expanded: b.getAttribute('aria-expanded')}})"
                       f"(window.__h.toolbar({pane}).querySelector('[data-action={action}]'))")

    def press(self, action: str, pane: int = 0) -> None:
        """Click a toolbar button by its data-action."""
        self.js(f"window.__h.toolbar({pane}).querySelector('[data-action={action}]').click()")

    def menu_items(self, menu: str, pane: int = 0) -> list[dict]:
        """The items of an open toolbar menu (data-menu): text, data, checked, disabled, title."""
        return self.js(f"[...window.__h.toolbar({pane}).querySelectorAll('[role=menu][data-menu={menu}] [role^=menuitem]')]"
                       ".map(b => ({text: b.textContent.replace('\\u2713', ''), data: {...b.dataset},"
                       " checked: b.getAttribute('aria-checked'), disabled: b.disabled, title: b.title}))")

    def menu_open(self, menu: str, pane: int = 0) -> bool:
        return not self.js(f"window.__h.toolbar({pane}).querySelector('[role=menu][data-menu={menu}]').hidden")

    def choose(self, menu: str, attribute: str, value: str, pane: int = 0) -> None:
        """Open a toolbar menu and click the item whose data-<attribute> is `value`."""
        self.press(menu, pane)
        self.js(f"window.__h.toolbar({pane}).querySelector('[data-menu={menu}] [data-{attribute}={json.dumps(value)}]').click()")

    def preset(self, name: str) -> None:
        """Pick a preset from every pane's toolbar Views menu."""
        for pane in range(self.pane_count()):
            if self.toolbar_exists(pane):
                self.choose("views", "preset", name, pane)

    def fit(self, pane: int = 0) -> None:
        self.press("fit", pane)

    # viewcube

    def cube_count(self) -> int:
        return self.js("document.querySelectorAll('canvas[data-robo-render-viewcube]').length")

    def cube_rect(self, pane: int = 0) -> list[float]:
        """[left, top, width, height] of the pane's viewcube canvas."""
        return self.js(f"(r => [r.left, r.top, r.width, r.height])(document.querySelector('canvas' + window.__h.cube({pane})).getBoundingClientRect())")

    def cube_control(self, action: str, pane: int = 0) -> dict | None:
        """A viewcube control by data-action: its rect, shown (display), opacity, hidden, aria-checked."""
        return self.js(f"(b => b && {{rect: window.__h.rect(b), shown: getComputedStyle(b).display !== 'none' && !b.hidden,"
                       f" opacity: getComputedStyle(b).opacity, checked: b.getAttribute('aria-checked'), hidden: b.hidden}})"
                       f"(window.__h.cubeControl({json.dumps(action)}, {pane}))")

    def cube_press(self, action: str, pane: int = 0) -> None:
        self.js(f"window.__h.cubeControl({json.dumps(action)}, {pane}).click()")

    def cube_icon(self, action: str, pane: int = 0) -> dict:
        """A viewcube control's box and its icon's drawn box: {button, icon}, each [left, top, right, bottom]."""
        return self.call("cubeIcon", action, pane)

    def cube_face_box(self, pane: int = 0) -> list[float]:
        """[left, top, right, bottom] of the cube as drawn now, found through the cube's own hover
        (state viewcube/hover): from the canvas centre, bisect each way to where the hover goes empty."""
        self.tick()
        return self.js(f"""(() => {{
          const c = document.querySelector('canvas' + window.__h.cube({pane}));
          const r = c.getBoundingClientRect(); const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
          const on = (x, y) => {{ c.dispatchEvent(new PointerEvent('pointermove', {{clientX: x, clientY: y, bubbles: true}}));
            return window.__roboRender.state.get('viewcube', 'hover', {pane}) !== null; }};
          const edge = (dx, dy) => {{ let a = 0, b = r.width / 2;
            for (let k = 0; k < 30; k++) {{ const m = (a + b) / 2; if (on(cx + dx * m, cy + dy * m)) a = m; else b = m; }}
            return (a + b) / 2; }};
          const box = [cx - edge(-1, 0), cy - edge(0, -1), cx + edge(1, 0), cy + edge(0, 1)];
          c.dispatchEvent(new PointerEvent('pointerleave', {{bubbles: false}}));
          return box;
        }})()""")

    def cube_menu(self, pane: int = 0) -> dict:
        """The cube's menu: open or not, and its shown items' text."""
        return self.js(f"(m => ({{open: !m.hidden, items: [...m.querySelectorAll('[role^=menuitem]')].filter(b => !b.hidden)"
                       f".map(b => b.textContent.replace('\\u2713', ''))}}))(document.querySelector(window.__h.cube({pane}) + '[role=menu]'))")

    def cube_shown(self, pane: int = 0) -> bool:
        return self.js(f"window.__h.visible(document.querySelector('canvas' + window.__h.cube({pane})))")

    def cube_regions(self, pane: int = 0, steps: int = 18) -> dict[str, tuple[float, float]]:
        """Where each cube region sits on screen now, found through the cube's own hover (state viewcube/hover)."""
        self.tick()
        found = self.js(f"""(() => {{
          const c = document.querySelector('canvas' + window.__h.cube({pane}));
          const r = c.getBoundingClientRect(); const found = {{}};
          for (let i = 1; i < {steps}; i++) for (let j = 1; j < {steps}; j++) {{
            const x = r.left + r.width * i / {steps}, y = r.top + r.height * j / {steps};
            c.dispatchEvent(new PointerEvent('pointermove', {{clientX: x, clientY: y, bubbles: true}}));
            const region = window.__roboRender.state.get('viewcube', 'hover', {pane});
            if (region && !(region in found)) found[region] = [x, y];
          }}
          c.dispatchEvent(new PointerEvent('pointerleave', {{bubbles: false}}));
          return found;
        }})()""")
        return {name: tuple(point) for name, point in found.items()}

    def click_region(self, name: str, pane: int = 0, settle: bool = True) -> list[dict]:
        """Click a cube region with real input events; the camera.set events of the move."""
        where = self.cube_regions(pane)
        if name not in where:
            raise AssertionError(f"region {name} not on screen; visible: {sorted(where)}")
        before = len(self.camera_sets())
        self.click(*where[name])
        if settle:
            self.settle()
        return self.camera_sets()[before:]

    # tree, panels, layers, joints

    def tree_rows(self, pane: int = 0) -> list[dict]:
        return self.call("treeRows", pane)

    def tree_count(self) -> int:
        return self.js("document.querySelectorAll('[role=tree]').length")

    def row_action(self, target: str, part: str = "", event: str = "click", pane: int = 0) -> None:
        """Dispatch a mouse event on a tree row (part `eye` for its visibility button)."""
        inner = ".querySelector('button[aria-pressed]')" if part == "eye" else ""
        kind = "PointerEvent" if event.startswith("pointer") else "MouseEvent"
        self.js(f"window.__h.treeRow({json.dumps(target)}, {pane}){inner}.dispatchEvent(new {kind}({json.dumps(event)}, {{bubbles: true}}))")

    def tree_layout(self, target: str, pane: int = 0) -> dict:
        """A row's layout in its list: {list: {scrollLeft, scrollWidth, clientWidth, left, right}, label: {text, left, right},
        clipped, eye}; `right` is the list's visible right edge, `clipped` whether anything below the list cuts the label."""
        return self.call("treeLayout", target, pane)

    def tree_scroll(self, target: str, left: float, pane: int = 0) -> float:
        """Scroll the list holding a row sideways to `left`; the scrollLeft it took."""
        return self.call("treeScroll", target, left, pane)

    def row_centre(self, target: str, pane: int = 0) -> tuple[float, float]:
        return tuple(self.js(f"window.__h.centreOf(window.__h.treeRow({json.dumps(target)}, {pane}))"))

    def has_row(self, target: str, pane: int = 0) -> bool:
        return self.js(f"Boolean(window.__h.treeRow({json.dumps(target)}, {pane}))")

    def panel_exists(self, key: str, pane: int = 0) -> bool:
        return self.js(f"Boolean(window.__h.panel({json.dumps(key)}, {pane}))")

    def panel_text(self, key: str, pane: int = 0) -> str | None:
        return self.js(f"(p => p ? p.textContent : null)(window.__h.panel({json.dumps(key)}, {pane}))")

    def panels(self, scope: str = "[data-panel]") -> list[str]:
        """data-panel keys of every panel on the page, in page order."""
        return self.js(f"[...document.querySelectorAll({json.dumps(scope)})].map(p => p.dataset.panel)")

    def layer_rows(self, pane: int = 0) -> list[list]:
        """[label, checked] per layer checkbox (data-layer) of the Layers panel."""
        return self.js(f"(p => p ? [...p.querySelectorAll('input[data-layer]')].map(i => [i.labels[0].textContent, i.checked]) : [])"
                       f"(window.__h.panel('layers', {pane}))")

    def toggle_layer(self, layer: str, pane: int = 0) -> None:
        self.js(f"window.__h.panel('layers', {pane}).querySelector('input[data-layer={json.dumps(layer)}]').click()")

    def joint_readout(self, pane: int = 0) -> dict[str, list[float]]:
        """Per joint slider: [shown value, slider value], by joint name."""
        return self.js(f"""(p => Object.fromEntries([...p.querySelectorAll('input[type=range]')].map(input => {{
            const row = input.parentElement;
            return [row.querySelector('label').textContent, [Number(row.querySelector('output').textContent), Number(input.value)]];
          }})))(window.__h.panel('joints', {pane}))""")

    def reset_joints(self, pane: int = 0) -> None:
        self.js(f"window.__h.panel('joints', {pane}).querySelector('[data-action=reset-joints]').click()")


def open_page(output: Path, query: str = "", size: tuple[int, int] = DEFAULT_SIZE, reduced: bool = False,
              file_url: bool = False) -> Page:
    """Navigate the pooled Chrome to a built viewer and wait for ready or a typed runtime error."""
    chrome = browser()
    chrome.viewport(*size)
    chrome.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-reduced-motion", "value": "reduce" if reduced else ""}]})
    url = (Path(output) / "index.html").as_uri() if file_url else f"{chrome.serve(Path(output))}index.html{query}"
    del chrome.errors[:]
    del chrome.console[:]
    chrome.navigate(url)
    page = Page(chrome, verdict(chrome))
    if page.js("Boolean(window.__harness)"):
        page.js(PAGE_LIB)
        page.js(TIE_LIB)
    return page


class DepthTies(AssertionError):
    """Surfaces that tie in depth in a viewer's view (TIE_LIB)."""


_linted: set[tuple] = set()


def assert_no_ties(page: Page, what: str) -> None:
    """Fail naming every pair of surfaces that tie in depth in each pane as drawn now."""
    found = {pane: page.ties(pane) for pane in range(page.pane_count())}
    found = {pane: ties for pane, ties in found.items() if ties}
    if found:
        raise DepthTies(f"{what}: surfaces tie in depth (z-fighting), by pane: {found}")


def viewer(spec: dict, root: Path | None = None, mods: dict[str, str] | None = None, query: str = "",
           size: tuple[int, int] = DEFAULT_SIZE, reduced: bool = False, settle: bool = True) -> Page:
    """Build `spec` (once per process) and open it; with `settle`, the opening view is drawn and
    still, and, the first time the scene opens at that size, held to the depth-tie lint: a scene
    whose surfaces tie in depth there fails with DepthTies, naming them."""
    output = build_scene(spec, root, mods)
    page = open_page(output, query=query, size=size, reduced=reduced)
    if settle and page.ready and page.js("Boolean(window.__h)"):
        page.settle()
        key = (str(output), query, tuple(size))
        if key not in _linted:
            _linted.add(key)
            assert_no_ties(page, f"the opening view of {spec.get('title') or output.name}")
    return page

