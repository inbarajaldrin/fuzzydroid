/*
 * Section outlines: where the live section plane (the `section` mod; it announces every cut with
 * section.change at full precision) cuts the parts, the cut's outline traced as a crisp line over
 * the hatched cap, and its length in the Section panel.
 * The outline is cut from the drawn triangles of every part the caps fill (a shown, solid part:
 * not a collider, not translucent, not a wireframe), in double precision in the world, at the plane
 * the event carries. Its basis is the mesh: it is the tessellation's cut, so it is approximate to
 * the tessellation, and the panel says so, with the deflection where the asset's build recorded it
 * (metadata.tessellation, which a STEP asset carries).
 * A section.change or a parts.change (a part moved, shown, hidden or faded) marks it stale, and the
 * next draw's `render` traces it once before anything is drawn: however many changes come between
 * two draws, the cut is traced once, and no frame ever draws the outline of another cut or pose. A
 * part whose box the plane does not cross is not walked. State `section-outlines`/`outline`:
 * `{enabled, length, segments, assets}` as of the last draw (`length` in metres, null while the
 * cut is off; `assets`: asset id -> its share of the length).
 * The lines are stage dressing named `section-outline` with the depth role `on`, held a hair
 * (OUTLINE_LIFT of the view distance, ten times the section's clip bias and a tenth of a pixel
 * or less) off the plane on the side the caps are seen from, so they never tie with the cap they
 * lie on, they stay in front of a part's own edge lines where the plane runs along a face, and a
 * part in front still hides them. Without the `section` mod this mod does nothing.
 */
const COLOUR = '#f97316';
const OUTLINE_LIFT = 1e-4;   // of the view distance: far above depth rounding, below a pixel
const ON_PLANE = 1e-6;       // of a mesh's coordinates' size: within float32 rounding of the plane

function firstMaterial(mesh) {
  return Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
}

function formatLength(metres) {
  return `${(metres * 1000).toFixed(2)} mm`;
}

// The parts a cap fills, so the outline and the caps trace the same geometry (mods/section).
function cutParts(rr) {
  return rr.parts.meshes().filter(mesh => {
    if (!mesh.geometry || mesh.isInstancedMesh || mesh.isSkinnedMesh || !rr.parts.shown(mesh) || rr.parts.translucent(mesh)) return false;
    const material = firstMaterial(mesh);
    return Boolean(material) && !material.wireframe;
  });
}

// Whether the plane may cross a mesh: its geometry's box, in the world, holds points on both sides
// as cutMesh counts them. A box wholly on the normal's side (all corners at or past the plane) or
// wholly beyond ON_PLANE of it on the other side holds no crossing triangle.
function straddles(mesh, normal, offset) {
  const geometry = mesh.geometry;
  if (!geometry.boundingBox) geometry.computeBoundingBox();
  const { min, max } = geometry.boundingBox;
  if (min.x > max.x) return false;
  mesh.updateWorldMatrix(true, false);
  const m = mesh.matrixWorld.elements;
  let low = Infinity;
  let high = -Infinity;
  let size = Math.abs(offset);
  for (let i = 0; i < 8; i += 1) {
    const x = i & 1 ? max.x : min.x;
    const y = i & 2 ? max.y : min.y;
    const z = i & 4 ? max.z : min.z;
    const wx = m[0] * x + m[4] * y + m[8] * z + m[12];
    const wy = m[1] * x + m[5] * y + m[9] * z + m[13];
    const wz = m[2] * x + m[6] * y + m[10] * z + m[14];
    const distance = normal[0] * wx + normal[1] * wy + normal[2] * wz - offset;
    low = Math.min(low, distance);
    high = Math.max(high, distance);
    size = Math.max(size, Math.abs(wx), Math.abs(wy), Math.abs(wz));
  }
  return low < 0 && high >= -ON_PLANE * size;
}

// The segments where the plane n·x = offset crosses a mesh's triangles, in the world, appended to
// `out` as six numbers each; returns the length added. A vertex on the plane, to within the
// precision its float32 position holds (ON_PLANE of its coordinates' size), counts as on the
// normal's side, the side the section cuts away: so a face lying in the plane is cut away whole,
// as the section draws it, and an edge lying in it is traced once, by the triangle beyond it.
// `scratch` holds the world positions and plane sides, grown as a mesh needs and reused across
// meshes and traces, so a cut allocates nothing per vertex or triangle.
function cutMesh(mesh, normal, offset, out, scratch) {
  mesh.updateWorldMatrix(true, false);
  const m = mesh.matrixWorld.elements;
  const position = mesh.geometry.getAttribute('position');
  const count = position.count;
  if (scratch.side.length < count) {
    scratch.world = new Float64Array(count * 3);
    scratch.side = new Float64Array(count);
  }
  const { world, side } = scratch;
  let size = Math.abs(offset);
  for (let i = 0; i < count; i += 1) {
    const x = position.getX(i);
    const y = position.getY(i);
    const z = position.getZ(i);
    const wx = m[0] * x + m[4] * y + m[8] * z + m[12];
    const wy = m[1] * x + m[5] * y + m[9] * z + m[13];
    const wz = m[2] * x + m[6] * y + m[10] * z + m[14];
    world[i * 3] = wx;
    world[i * 3 + 1] = wy;
    world[i * 3 + 2] = wz;
    side[i] = normal[0] * wx + normal[1] * wy + normal[2] * wz - offset;
    size = Math.max(size, Math.abs(wx), Math.abs(wy), Math.abs(wz));
  }
  const on = ON_PLANE * size;
  const index = mesh.geometry.index;
  const indices = index && !index.isInterleavedBufferAttribute ? index.array : null;
  const triangles = index ? index.count / 3 : count / 3;
  const range = mesh.geometry.drawRange;
  const first = Math.max(0, Math.floor(range.start / 3));
  const last = Math.min(triangles, range.count === Infinity ? triangles : first + Math.floor(range.count / 3));
  let length = 0;
  const { point, v, d, up } = scratch;
  for (let t = first; t < last; t += 1) {
    for (let k = 0; k < 3; k += 1) {
      const at = t * 3 + k;
      v[k] = indices ? indices[at] : index ? index.getX(at) : at;
      d[k] = side[v[k]];
      up[k] = d[k] >= -on ? 1 : 0;
    }
    if (up[0] === up[1] && up[1] === up[2]) continue;
    let found = 0;
    for (let e = 0; e < 3 && found < 2; e += 1) {
      const a = e;
      const b = (e + 1) % 3;
      if (up[a] === up[b]) continue;
      const s = Math.min(1, Math.max(0, d[a] / (d[a] - d[b])));
      for (let c = 0; c < 3; c += 1) {
        const pa = world[v[a] * 3 + c];
        point[found * 3 + c] = pa + s * (world[v[b] * 3 + c] - pa);
      }
      found += 1;
    }
    const dx = point[3] - point[0];
    const dy = point[4] - point[1];
    const dz = point[5] - point[2];
    const piece = Math.sqrt(dx * dx + dy * dy + dz * dz);
    if (!(piece > 0)) continue;
    out.push(point[0], point[1], point[2], point[3], point[4], point[5]);
    length += piece;
  }
  return length;
}

// How far the outline may be off the true section: the coarsest recorded tessellation among the
// cut assets, or null when one of them does not record it.
function deflection(rr, ids) {
  let worst = 0;
  for (const id of ids) {
    const tessellation = rr.assets[id] && rr.assets[id].metadata && rr.assets[id].metadata.tessellation;
    if (!tessellation || !(tessellation.linearDeflectionM > 0)) return null;
    worst = Math.max(worst, tessellation.linearDeflectionM);
  }
  return worst;
}

class Outlines {
  constructor(rr) {
    const THREE = rr.THREE;
    this.rr = rr;
    this.plane = null;
    this.stale = false;
    this.scratch = { world: new Float64Array(0), side: new Float64Array(0), point: new Float64Array(6),
      v: new Int32Array(3), d: new Float64Array(3), up: new Uint8Array(3) };
    this.lines = new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ color: COLOUR }));
    this.lines.name = 'section-outline';
    this.lines.frustumCulled = false;
    this.lines.raycast = () => {};
    rr.parts.depth(rr.parts.dress(this.lines, 'section-outline'), 'on');
    rr.scene.add(this.lines);
    this.readout = document.createElement('div');
    this.readout.className = 'rr-section-outline';
    this.readout.dataset.sectionOutline = '';
  }

  // Trace the cut at the plane the last section.change carried.
  trace() {
    const rr = this.rr;
    const plane = this.plane;
    const segments = [];
    const assets = {};
    let total = 0;
    this.stale = false;
    if (plane && plane.enabled) {
      cutParts(rr).forEach(mesh => {
        if (!straddles(mesh, plane.normal, plane.offset)) return;
        const added = cutMesh(mesh, plane.normal, plane.offset, segments, this.scratch);
        if (added > 0) {
          const id = rr.parts.asset(mesh);
          assets[id] = (assets[id] || 0) + added;
          total += added;
        }
      });
    }
    const geometry = new rr.THREE.BufferGeometry();
    geometry.setAttribute('position', new rr.THREE.Float32BufferAttribute(segments, 3));
    geometry.computeBoundingSphere();
    this.lines.geometry.dispose();
    this.lines.geometry = geometry;
    this.lines.visible = Boolean(plane && plane.enabled && segments.length);
    const outline = {
      enabled: Boolean(plane && plane.enabled), length: plane && plane.enabled ? total : null,
      segments: segments.length / 6, assets,
    };
    rr.state.set('section-outlines', 'outline', outline, 'section-outlines');
    this.show(outline);
  }

  show(outline) {
    const rr = this.rr;
    this.readout.replaceChildren();
    if (!outline.enabled) return;
    const head = document.createElement('strong');
    const note = document.createElement('small');
    if (!outline.segments) {
      head.textContent = 'Cut outline: the plane cuts no part';
    } else {
      head.textContent = `Cut outline: ${formatLength(outline.length)} long`;
      const bound = deflection(rr, Object.keys(outline.assets));
      note.textContent = bound === null
        ? 'approximate · traced on the mesh; the tessellation\'s deflection is not recorded'
        : `approximate · traced on the mesh, each point within ${formatLength(bound)} of the surface (the tessellation's deflection)`;
    }
    this.readout.append(head, note);
    if (this.mount && this.mount.lastChild !== this.readout) this.mount.append(this.readout);
  }

  // Per frame: a hair off the plane toward the side the caps are seen from, in proportion to the
  // view distance (camera to the outline, plus its radius), as the section's clip bias is.
  lift(camera) {
    if (!this.plane || !this.lines.visible) return;
    const sphere = this.lines.geometry.boundingSphere;
    const lift = OUTLINE_LIFT * (camera.position.distanceTo(sphere.center) + sphere.radius);
    const { normal } = this.plane;
    this.lines.position.set(normal[0] * lift, normal[1] * lift, normal[2] * lift);
  }
}

const STYLE = `
.rr-section-outline { margin-top:10px; padding-top:8px; border-top:1px dashed var(--line); }
.rr-section-outline strong { display:block; color:${COLOUR}; font-size:12px; }
.rr-section-outline small { display:block; margin-top:2px; color:var(--muted); font-size:11px; }
`;

export function register(on) {
  const panes = new WeakMap();
  const outlinesOf = rr => {
    if (!panes.has(rr) && rr.scene) {
      rr.ui.css('rr-section-outlines-style', STYLE);
      panes.set(rr, new Outlines(rr));
    }
    return panes.get(rr);
  };

  on('section.change', (rr, e, next) => {
    const result = next(e);
    const outlines = outlinesOf(rr);
    outlines.plane = { normal: e.normal.slice(), offset: e.offset, enabled: Boolean(e.enabled) };
    outlines.stale = true;
    return result;
  });

  // A part moved, shown, hidden or faded: the cut changes with it (the section's own `cut` change
  // follows a section.change, which already marked it).
  on('parts.change', (rr, e, next) => {
    const result = next(e);
    const outlines = panes.get(rr);
    if (outlines && outlines.plane && e.reason !== 'cut') outlines.stale = true;
    return result;
  });

  // The length shows at the foot of the Section panel (the section mod, listed, sits above this
  // built-in and fills the panel after this hook returns; each trace moves the readout to the foot).
  on('ui.render', { slot: 'panel:section' }, (rr, e, next) => {
    const handle = next(e);
    const outlines = outlinesOf(rr);
    if (outlines) {
      outlines.mount = e.mount;
      e.mount.append(outlines.readout);
    }
    return handle;
  });

  // Every draw: a cut that changed since the last one is traced once, before anything is drawn.
  on('render', (rr, e, next) => {
    const outlines = panes.get(rr);
    if (outlines) {
      if (outlines.stale) outlines.trace();
      outlines.lift(e.camera);
    }
    return next(e);
  });
}
