/*
 * Name tags with leader lines. Each tag points at a visible surface point of its own part (a URDF
 * link's own meshes, not the links below it), found from a low-resolution part-ID render: the
 * anchor is the most interior visible pixel of the part and stays put while it remains visible.
 * Tags stack in two columns beside the model's screen bounds, ordered so leaders never cross and
 * boxes never overlap; tags whose part is hidden are dimmed (or hidden), and when a column runs
 * out of room the lowest-priority tags give way.
 * Tags show while state labels/shown is true: false when the viewer opens unless the spec's
 * `labels` is `{show: true, items}` (the plain array of tags opens hidden); the toolbar's Labels
 * button toggles it. While they show, the mod answers views.margins with the width of a tag
 * column on each side, so a fit leaves room for the tags beside the model. State labels/settled is
 * false from a change the tags follow (a camera move or resize, a parts.change: a part shown,
 * hidden, moved, faded or cut, a web font that loads) until a visibility pass has measured it, then
 * true. Nothing else starts a pass: a tick drawn on request (`now`) measures a change at once, and
 * the loop on its first tick after the change stops, and at most every PASS_INTERVAL while it goes on.
 * Reference: https://github.com/mrdoob/three.js
 * Reference: https://en.wikipedia.org/wiki/Distance_transform (chamfer distance, pole of the visible region)
 */
const SVG = 'http://www.w3.org/2000/svg';
let clippingOn = false;
const ID_LAYER = 31;            // camera layer the part-ID pass renders
const ID_PIXELS = 110000;       // part-ID buffer budget (pixels)
const PASS_INTERVAL = 90;       // ms between part-ID passes on loop ticks while the view keeps changing
const PAD = 10;                 // px kept clear at the pane edge
const COLUMN_GAP = 30;          // px between the model's screen bounds and a column
const ROW_GAP = 5;              // px between stacked tags
const SIDE_HYSTERESIS = 0.12;   // fraction of the model's screen width an anchor must cross to switch sides
const CROSS_MARGIN = 6;         // px around an anchor inside which two leaders may meet,
const CROSS_SHARE = 0.14;       // or this share of the shorter leader, whichever is larger

const STYLE = `
.rr-labels { position:absolute; inset:0; pointer-events:none; z-index:4; overflow:hidden; }
.rr-label-leaders { position:absolute; inset:0; width:100%; height:100%; overflow:visible; pointer-events:none; z-index:4; }
.rr-label { position:absolute; left:0; top:0; box-sizing:border-box; max-width:var(--label-max-width, 220px);
  padding:3px 8px 4px; border-radius:4px; border:1px solid var(--label-border, var(--line-strong));
  background:var(--label-bg, color-mix(in srgb, var(--panel) 94%, transparent)); color:var(--label-ink, var(--ink));
  font:600 var(--label-font-size, 11.5px)/1.3 var(--label-font, inherit); letter-spacing:.01em;
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; visibility:hidden;
  box-shadow:0 1px 2px rgba(0,0,0,.10), 0 3px 10px rgba(0,0,0,.08); transition:opacity .18s ease; }
.rr-label[data-side=right] { border-left:3px solid var(--rr-label-color, var(--label-accent, var(--accent))); }
.rr-label[data-side=left] { border-right:3px solid var(--rr-label-color, var(--label-accent, var(--accent))); }
.rr-label[data-occluded] { opacity:var(--label-occluded-opacity, .52); }
.rr-label-leaders g { visibility:hidden; }
.rr-label-leaders .halo { fill:none; stroke:var(--label-halo, var(--panel)); stroke-width:3.6; stroke-opacity:.9; stroke-linecap:round; }
.rr-label-leaders .line { fill:none; stroke:var(--rr-label-color, var(--label-leader, var(--ink))); stroke-width:1.2; stroke-opacity:.85; }
.rr-label-leaders .dot { fill:var(--rr-label-color, var(--label-leader, var(--ink))); stroke:var(--label-halo, var(--panel)); stroke-width:1.6; }
.rr-label-leaders g[data-occluded] .line { stroke-dasharray:3 3; stroke-opacity:.55; }
.rr-label-leaders g[data-occluded] .dot { fill:var(--label-halo, var(--panel)); stroke:var(--rr-label-color, var(--label-leader, var(--ink))); stroke-width:1.2; }
`;


// ---------------------------------------------------------------- geometry helpers

function firstMaterial(mesh) {
  return Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
}

// A point a mesh's own clipping planes cut away is not on the visible surface (local clipping
// must be on for those planes to cut anything).
function clippedAway(mesh, point) {
  if (!clippingOn) return false;
  const material = firstMaterial(mesh);
  const planes = material && material.clippingPlanes;
  if (!planes || !planes.length) return false;
  const outside = planes.map(plane => plane.distanceToPoint(point) < 0);
  return material.clipIntersection ? outside.every(Boolean) : outside.some(Boolean);
}

// The meshes a target owns: its subtree, except that a URDF link stops at its child joints so a
// link label never stands for the links below it. Collision meshes only when no visual is shown.
function ownMeshes(rr, target) {
  const visual = [];
  const collision = [];
  const walk = object => {
    if (object !== target && target.isURDFLink && object.isURDFJoint) return;
    if (object.isMesh) {
      const kind = rr.parts.kind(object);
      if (kind === 'collider') collision.push(object);
      else if (kind !== 'dressing') visual.push(object);
    }
    object.children.forEach(walk);
  };
  walk(target);
  return { visual, collision };
}

function segmentsCross(a, b, c, d) {
  const cross = (p, q, r) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
  const d1 = cross(c, d, a);
  const d2 = cross(c, d, b);
  const d3 = cross(a, b, c);
  const d4 = cross(a, b, d);
  return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
}

// Leaders a0->a1 and b0->b1 cross away from their anchors. Two leaders leaving neighbouring
// anchors may meet right beside them: that reads as one cluster, and reordering the tags for it
// makes them swap back and forth while the view turns.
function leadersCross(a0, a1, b0, b1) {
  if (!segmentsCross(a0, a1, b0, b1)) return false;
  const rx = a1[0] - a0[0];
  const ry = a1[1] - a0[1];
  const sx = b1[0] - b0[0];
  const sy = b1[1] - b0[1];
  const t = ((b0[0] - a0[0]) * sy - (b0[1] - a0[1]) * sx) / (rx * sy - ry * sx);
  const x = a0[0] + t * rx;
  const y = a0[1] + t * ry;
  const margin = Math.max(CROSS_MARGIN, CROSS_SHARE * Math.min(Math.hypot(rx, ry), Math.hypot(sx, sy)));
  return Math.hypot(x - a0[0], y - a0[1]) > margin && Math.hypot(x - b0[0], y - b0[1]) > margin;
}

// Chamfer distance to the region's edge over a mask (1 = inside), in buffer pixels.
function distanceField(mask, width, height) {
  const field = new Float32Array(width * height);
  const D = 1;
  const E = Math.SQRT2;
  const at = (x, y) => (x < 0 || y < 0 || x >= width || y >= height ? 0 : field[y * width + x]);
  for (let index = 0; index < mask.length; index += 1) field[index] = mask[index] ? 1e9 : 0;
  for (let y = 0; y < height; y += 1) {
    for (let x = 0; x < width; x += 1) {
      const index = y * width + x;
      if (!field[index]) continue;
      field[index] = Math.min(field[index], at(x - 1, y) + D, at(x, y - 1) + D, at(x - 1, y - 1) + E, at(x + 1, y - 1) + E);
    }
  }
  for (let y = height - 1; y >= 0; y -= 1) {
    for (let x = width - 1; x >= 0; x -= 1) {
      const index = y * width + x;
      if (!field[index]) continue;
      field[index] = Math.min(field[index], at(x + 1, y) + D, at(x, y + 1) + D, at(x + 1, y + 1) + E, at(x - 1, y + 1) + E);
    }
  }
  return field;
}

// Pool-adjacent stacking: boxes keep their order, sit as close to their wanted centre as they
// can without overlapping, and stay inside [top, bottom].
function stack(items, top, bottom) {
  const clusters = [];
  items.forEach(item => {
    let cluster = { items: [item], height: item.h, sum: item.want - item.h / 2, count: 1 };
    while (clusters.length) {
      const previous = clusters[clusters.length - 1];
      const previousTop = previous.sum / previous.count;
      if (previousTop + previous.height + ROW_GAP <= cluster.sum / cluster.count) break;
      clusters.pop();
      const shift = previous.height + ROW_GAP;
      cluster = {
        items: previous.items.concat(cluster.items), height: shift + cluster.height,
        sum: previous.sum + cluster.sum - cluster.count * shift, count: previous.count + cluster.count,
      };
    }
    clusters.push(cluster);
  });
  const placed = [];
  clusters.forEach(cluster => {
    let y = cluster.sum / cluster.count;
    cluster.items.forEach(item => { placed.push(item); item.y = y; y += item.h + ROW_GAP; });
  });
  for (let index = 0; index < placed.length; index += 1) {
    const floor = index ? placed[index - 1].y + placed[index - 1].h + ROW_GAP : top;
    placed[index].y = Math.max(placed[index].y, floor);
  }
  for (let index = placed.length - 1; index >= 0; index -= 1) {
    const ceiling = index < placed.length - 1 ? placed[index + 1].y - ROW_GAP - placed[index].h : bottom - placed[index].h;
    placed[index].y = Math.min(placed[index].y, ceiling);
  }
}

// ---------------------------------------------------------------- per-pane state

class PaneLabels {
  constructor(rr, overlay) {
    rr.ui.css('rr-labels-style', STYLE);
    this.rr = rr;
    this.leaders = document.createElementNS(SVG, 'svg');
    this.leaders.setAttribute('class', 'rr-label-leaders');
    this.tags = document.createElement('div');
    this.tags.className = 'rr-labels';
    overlay.append(this.leaders, this.tags);
    this.records = new Map();
    this.viewBox = '';
    this.dirty = true;    // something the tags follow changed since the last pass measured it
    this.moved = false;   // ...and it changed since the last layout (the change has not stopped)
    this.tickReason = 'loop';
    this.drawn = false;   // the pane has drawn a frame: measured before that, a pass sees no finished scene
    this.lastPass = -Infinity;
    this.lastView = '';
    this.meshes = null;
    this.idMaterials = new WeakMap();
    this.target = null;
    this.buffer = null;
    this.ids = null;
    this.order = { left: [], right: [] };
    // A web font that finishes loading resizes the tags: measure them again.
    if (document.fonts) {
      const resized = () => { this.records.forEach(record => { record.size = null; }); this.change(); };
      document.fonts.ready.then(resized);
      document.fonts.addEventListener('loadingdone', resized);
    }
  }

  // Something the tags follow changed: a part, the camera, the viewport, the tags' own size.
  // The tags are unsettled from that moment until a pass measures it.
  change(now) {
    this.dirty = true;
    this.moved = true;
    if (now) this.lastPass = -Infinity;
    if (this.settled) {
      this.settled = false;
      this.rr.state.set('labels', 'settled', false);
    }
  }

  record(label) {
    let record = this.records.get(label.id);
    if (record) return record;
    const definition = label.definition;
    const offset = definition.offset || [0, 0, 0];
    record = {
      id: label.id, definition, targets: label.targets, handle: label.handle,
      priority: Number(definition.priority) || 0,
      occluded: definition.occluded || 'dim',
      fixedSide: definition.side === 'left' || definition.side === 'right' ? definition.side : null,
      offset: offset.some(value => value !== 0) ? new this.rr.THREE.Vector3().fromArray(offset) : null,
      own: null, anchor: null, state: 'pending', side: null, shown: false, size: null, index: this.records.size,
    };
    this.records.set(label.id, record);
    return record;
  }

  own(record) {
    const visual = [];
    const collision = [];
    record.targets.forEach(target => {
      const meshes = ownMeshes(this.rr, target);
      visual.push(...meshes.visual);
      collision.push(...meshes.collision);
    });
    const shown = mesh => this.rr.parts.shown(mesh);
    const shownVisual = visual.filter(shown);
    return shownVisual.length ? shownVisual : collision.filter(shown);
  }

  size(record) {
    if (!record.size || !record.size.width) {
      const element = record.handle.element;
      record.size = element ? { width: element.offsetWidth, height: element.offsetHeight }
        : (record.handle.size ? record.handle.size() : { width: 80, height: 22 });
    }
    return record.size;
  }

  // -------------------------------------------- part-ID pass

  allMeshes() {
    const assets = Object.values(this.rr.assets);
    const key = assets.map(asset => `${asset.id}:${asset.meshes.length}`).join('|');
    if (this.meshes && this.meshesKey === key) return this.meshes;
    this.meshesKey = key;
    this.meshes = assets.flatMap(asset => asset.meshes);
    this.meshIndex = new Map(this.meshes.map((mesh, index) => [mesh, index]));
    this.meshes.forEach(mesh => mesh.layers.enable(ID_LAYER));
    return this.meshes;
  }

  idMaterial(mesh, index) {
    const THREE = this.rr.THREE;
    let material = this.idMaterials.get(mesh);
    if (!material) {
      const id = index + 1;
      material = new THREE.MeshBasicMaterial({ toneMapped: false, fog: false });
      material.color.setRGB((id & 255) / 255, ((id >> 8) & 255) / 255, ((id >> 16) & 255) / 255, THREE.LinearSRGBColorSpace);
      this.idMaterials.set(mesh, material);
    }
    const source = firstMaterial(mesh) || {};
    material.side = source.side === undefined ? THREE.FrontSide : source.side;
    material.wireframe = Boolean(source.wireframe);
    material.clippingPlanes = source.clippingPlanes || null;
    material.clipIntersection = Boolean(source.clipIntersection);
    // The pass looks through see-through parts, unless a tag points at one.
    material.visible = source.visible !== false && !(this.rr.parts.seeThrough(mesh) && !this.targeted.has(mesh));
    return material;
  }

  pass(camera, viewport) {
    const THREE = this.rr.THREE;
    const renderer = this.rr.renderer;
    const scene = this.rr.scene;
    if (!renderer || !renderer.readRenderTargetPixels || !scene) return false;
    const meshes = this.allMeshes();
    const scale = Math.max(1, Math.sqrt((viewport.width * viewport.height) / ID_PIXELS));
    const width = Math.max(8, Math.round(viewport.width / scale));
    const height = Math.max(8, Math.round(viewport.height / scale));
    if (!this.target || this.target.width !== width || this.target.height !== height) {
      if (this.target) this.target.dispose();
      this.target = new THREE.WebGLRenderTarget(width, height, { depthBuffer: true });
      this.buffer = new Uint8Array(width * height * 4);
      this.ids = new Int32Array(width * height);
    }
    clippingOn = Boolean(renderer.localClippingEnabled);
    // Lights join the ID layer too, so the renderer's light setup (and every lit material's
    // program state) is the same in this pass as in the frame.
    scene.traverse(object => { if (object.isLight) object.layers.enable(ID_LAYER); });
    const saved = {
      target: renderer.getRenderTarget(), clear: renderer.getClearColor(new THREE.Color()),
      alpha: renderer.getClearAlpha(), autoClear: renderer.autoClear, shadow: renderer.shadowMap.autoUpdate,
      background: scene.background, override: scene.overrideMaterial, mask: camera.layers.mask,
      materials: meshes.map(mesh => mesh.material),
    };
    try {
      meshes.forEach((mesh, index) => { mesh.material = this.idMaterial(mesh, index); });
      scene.background = null;
      scene.overrideMaterial = null;
      renderer.shadowMap.autoUpdate = false;
      camera.layers.set(ID_LAYER);
      renderer.setRenderTarget(this.target);
      renderer.setClearColor(0x000000, 1);
      renderer.clear(true, true, true);
      renderer.autoClear = false;
      renderer.render(scene, camera);
      renderer.readRenderTargetPixels(this.target, 0, 0, width, height, this.buffer);
    } finally {
      meshes.forEach((mesh, index) => { mesh.material = saved.materials[index]; });
      camera.layers.mask = saved.mask;
      renderer.setRenderTarget(saved.target);
      renderer.setClearColor(saved.clear, saved.alpha);
      renderer.autoClear = saved.autoClear;
      renderer.shadowMap.autoUpdate = saved.shadow;
      scene.background = saved.background;
      scene.overrideMaterial = saved.override;
    }
    const buffer = this.buffer;
    for (let y = 0; y < height; y += 1) {
      const row = (height - 1 - y) * width;   // GL rows run bottom-up
      for (let x = 0; x < width; x += 1) {
        const source = (row + x) * 4;
        this.ids[y * width + x] = (buffer[source] | (buffer[source + 1] << 8) | (buffer[source + 2] << 16)) - 1;
      }
    }
    this.grid = { width, height, scale: viewport.width / width, scaleY: viewport.height / height };
    return true;
  }

  // -------------------------------------------- anchors

  project(point, camera, viewport, out) {
    const projected = out.copy(point).project(camera);
    return {
      x: (projected.x * 0.5 + 0.5) * viewport.width,
      y: (-projected.y * 0.5 + 0.5) * viewport.height,
      front: projected.z > -1 && projected.z < 1,
    };
  }

  anchorWorld(record, out) {
    if (record.offset || !record.anchor) {
      const box = new this.rr.THREE.Box3();
      const meshes = record.own;
      if (meshes && meshes.length) meshes.forEach(mesh => box.expandByObject(mesh));
      if (box.isEmpty()) record.targets[0].getWorldPosition(out);
      else box.getCenter(out);
      if (record.offset) out.add(record.offset);
      return out;
    }
    return record.anchor.mesh.localToWorld(out.copy(record.anchor.local));
  }

  // Refresh every label's visible region, anchor and state from a fresh part-ID buffer.
  analyse(records, camera) {
    const THREE = this.rr.THREE;
    const { width, height } = this.grid;
    const ids = this.ids;
    const ray = new THREE.Raycaster();
    const world = new THREE.Vector3();
    const regions = records.map(record => {
      const own = this.own(record);
      record.own = own;
      const membership = new Uint8Array(this.meshes.length);
      own.forEach(mesh => { const index = this.meshIndex.get(mesh); if (index !== undefined) membership[index] = 1; });
      return { record, membership, count: 0, minX: width, minY: height, maxX: -1, maxY: -1, sumX: 0, sumY: 0 };
    });
    const owners = new Map();
    regions.forEach(region => region.record.own.forEach(mesh => {
      const index = this.meshIndex.get(mesh);
      if (index === undefined) return;
      if (!owners.has(index)) owners.set(index, []);
      owners.get(index).push(region);
    }));
    for (let y = 0; y < height; y += 1) {
      for (let x = 0; x < width; x += 1) {
        const list = owners.get(ids[y * width + x]);
        if (!list) continue;
        list.forEach(region => {
          region.count += 1;
          region.sumX += x;
          region.sumY += y;
          if (x < region.minX) region.minX = x;
          if (y < region.minY) region.minY = y;
          if (x > region.maxX) region.maxX = x;
          if (y > region.maxY) region.maxY = y;
        });
      }
    }
    regions.forEach(region => {
      const record = region.record;
      if (record.offset || !record.own.length) {
        record.state = this.pointState(record, camera, ray, world);
        return;
      }
      if (!region.count) {
        record.state = this.hiddenState(record, world);
        return;
      }
      record.state = 'visible';
      this.chooseAnchor(record, region, camera, ray, world);
    });
  }

  hiddenState(record, world) {
    if (!record.own.length) return 'hidden';
    if (record.anchor && clippedAway(record.anchor.mesh, this.anchorWorld(record, world))) return 'clipped';
    if (record.own.every(mesh => this.rr.parts.cut(mesh))) return 'clipped';
    return 'occluded';
  }

  // A point anchor (an explicit offset, or a frame with no geometry): occluded when the surface
  // drawn at its pixel lies in front of it.
  pointState(record, camera, ray, world) {
    this.anchorWorld(record, world);
    const { width, height } = this.grid;
    const ndc = world.clone().project(camera);
    if (!(ndc.z > -1 && ndc.z < 1) || Math.abs(ndc.x) > 1 || Math.abs(ndc.y) > 1) return 'offscreen';
    const x = Math.min(width - 1, Math.max(0, Math.floor((ndc.x * 0.5 + 0.5) * width)));
    const y = Math.min(height - 1, Math.max(0, Math.floor((-ndc.y * 0.5 + 0.5) * height)));
    const front = this.meshes[this.ids[y * width + x]];
    if (!front) return 'visible';
    ray.setFromCamera(new this.rr.THREE.Vector2(ndc.x, ndc.y), camera);
    const distance = ray.ray.origin.distanceTo(world);
    const hit = ray.intersectObject(front, false).find(item => !clippedAway(front, item.point));
    return hit && hit.distance < distance - Math.max(distance * 1e-3, 1e-5) ? 'occluded' : 'visible';
  }

  chooseAnchor(record, region, camera, ray, world) {
    const { width } = this.grid;
    const w = region.maxX - region.minX + 1;
    const h = region.maxY - region.minY + 1;
    const mask = new Uint8Array(w * h);
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        const id = this.ids[(region.minY + y) * width + region.minX + x];
        mask[y * w + x] = id >= 0 && region.membership[id] ? 1 : 0;
      }
    }
    const field = distanceField(mask, w, h);
    let best = 0;
    for (let index = 0; index < field.length; index += 1) if (field[index] > best) best = field[index];
    if (record.anchor && !clippedAway(record.anchor.mesh, this.anchorWorld(record, world))) {
      const ndc = world.clone().project(camera);
      const x = Math.floor((ndc.x * 0.5 + 0.5) * this.grid.width) - region.minX;
      const y = Math.floor((-ndc.y * 0.5 + 0.5) * this.grid.height) - region.minY;
      const inside = x >= 0 && y >= 0 && x < w && y < h;
      if (inside && field[y * w + x] >= Math.min(2, best) && field[y * w + x] >= best * 0.3) return;
    }
    const centreX = region.sumX / region.count - region.minX;
    const centreY = region.sumY / region.count - region.minY;
    const candidates = [];
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        const value = field[y * w + x];
        if (value >= best * 0.8 && value > 0) candidates.push({ x, y, score: value - 0.02 * Math.hypot(x - centreX, y - centreY) });
      }
    }
    candidates.sort((a, b) => b.score - a.score);
    for (const candidate of candidates.slice(0, 6)) {
      const hit = this.surfaceAt(record, region.minX + candidate.x, region.minY + candidate.y, camera, ray);
      if (hit) {
        record.anchor = { mesh: hit.object, local: hit.object.worldToLocal(hit.point.clone()) };
        return;
      }
    }
  }

  surfaceAt(record, x, y, camera, ray) {
    const { width, height } = this.grid;
    const ndc = new this.rr.THREE.Vector2(((x + 0.5) / width) * 2 - 1, -(((y + 0.5) / height) * 2 - 1));
    ray.setFromCamera(ndc, camera);
    return ray.intersectObjects(record.own, false).find(hit => !clippedAway(hit.object, hit.point)) || null;
  }

  // -------------------------------------------- layout

  modelBounds(camera, viewport) {
    const THREE = this.rr.THREE;
    const box = new THREE.Box3();
    const point = new THREE.Vector3();
    let minX = Infinity;
    let minY = Infinity;
    let maxX = -Infinity;
    let maxY = -Infinity;
    (this.meshes || []).forEach(mesh => {
      if (!this.rr.parts.shown(mesh) || !mesh.geometry) return;
      if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
      box.copy(mesh.geometry.boundingBox).applyMatrix4(mesh.matrixWorld);
      for (let i = 0; i < 8; i += 1) {
        point.set(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z).project(camera);
        if (point.z < -1 || point.z > 1) continue;
        const x = (point.x * 0.5 + 0.5) * viewport.width;
        const y = (-point.y * 0.5 + 0.5) * viewport.height;
        minX = Math.min(minX, x); maxX = Math.max(maxX, x);
        minY = Math.min(minY, y); maxY = Math.max(maxY, y);
      }
    });
    if (!Number.isFinite(minX)) return { left: viewport.width / 2, right: viewport.width / 2 };
    return { left: Math.max(0, minX), right: Math.min(viewport.width, maxX) };
  }

  // CSS px a tag column takes beside the model: the widest tag, its gap and the edge pad.
  columnWidth() {
    let widest = 0;
    this.tags.querySelectorAll('.rr-label').forEach(tag => { widest = Math.max(widest, tag.offsetWidth); });
    return widest ? widest + COLUMN_GAP + PAD : 0;
  }

  layout(e) {
    const THREE = this.rr.THREE;
    const { camera, viewport } = e;
    const records = e.labels.map(label => this.record(label));
    if (!this.rr.state.get('labels', 'shown')) {
      records.forEach(record => { record.shown = false; });
      return records.map(record => ({ id: record.id, visible: false }));
    }
    const viewBox = `0 0 ${Math.max(viewport.width, 1)} ${Math.max(viewport.height, 1)}`;
    if (viewBox !== this.viewBox) { this.leaders.setAttribute('viewBox', viewBox); this.viewBox = viewBox; }
    const view = camera.matrixWorld.elements.concat(camera.projectionMatrix.elements).map(value => value.toFixed(5)).join(',') + viewBox;
    if (view !== this.lastView) { this.lastView = view; this.change(); }
    const now = performance.now();
    this.allMeshes();
    this.targeted = new Set(records.flatMap(record => (record.own || [])));
    // Every change is measured: at once in a tick drawn on request and once the change stops;
    // while a loop keeps changing the view, at most every PASS_INTERVAL (the pass is costly).
    const moving = this.moved;
    this.moved = false;
    const due = this.dirty && (this.tickReason !== 'loop' || !moving || now - this.lastPass >= PASS_INTERVAL);
    if (due && viewport.width > 0 && viewport.height > 0) {
      if (this.pass(camera, viewport)) {
        this.analyse(records, camera);
        this.dirty = false;
      }
      this.lastPass = now;
    }
    // State labels/settled: whether the tags are measured for what is on screen now.
    if (this.settled !== (this.drawn && !this.dirty)) {
      this.settled = this.drawn && !this.dirty;
      this.rr.state.set('labels', 'settled', this.settled);
    }
    const world = new THREE.Vector3();
    const scratch = new THREE.Vector3();
    const bounds = this.modelBounds(camera, viewport);
    const divide = (bounds.left + bounds.right) / 2;
    const hysteresis = Math.max(12, (bounds.right - bounds.left) * SIDE_HYSTERESIS);
    const items = [];
    const placements = [];
    records.forEach(record => {
      const shown = record.state === 'visible' || (record.state === 'occluded' && record.occluded !== 'hide');
      const anchor = shown ? this.project(this.anchorWorld(record, world), camera, viewport, scratch) : null;
      if (!anchor || !anchor.front || anchor.x < 0 || anchor.y < 0 || anchor.x > viewport.width || anchor.y > viewport.height) {
        record.shown = false;
        placements.push({ id: record.id, visible: false });
        return;
      }
      const size = this.size(record);
      let side = record.fixedSide;
      if (!side) {
        side = record.side;
        if (!side || (side === 'left' && anchor.x > divide + hysteresis) || (side === 'right' && anchor.x < divide - hysteresis)) {
          side = anchor.x < divide ? 'left' : 'right';
        }
      }
      items.push({
        record, side, anchor: [anchor.x, anchor.y], want: anchor.y, w: size.width, h: size.height,
        occluded: record.state === 'occluded' && record.occluded === 'dim',
      });
    });
    const fitted = this.fit(items, viewport, divide);
    for (let attempt = 0; attempt < 2; attempt += 1) {
      this.arrange(fitted, bounds, viewport);
      const flipped = this.uncrossSides(fitted, divide);
      if (!flipped) break;
    }
    fitted.forEach(item => {
      item.record.side = item.side;
      item.record.shown = true;
    });
    const kept = new Set(fitted);
    items.filter(item => !kept.has(item)).forEach(item => {
      item.record.shown = false;
      placements.push({ id: item.record.id, visible: false });
    });
    fitted.forEach(item => {
      const end = item.side === 'right' ? [item.x, item.y + item.h / 2] : [item.x + item.w, item.y + item.h / 2];
      placements.push({
        id: item.record.id, visible: true, occluded: item.occluded, side: item.side,
        anchor: item.anchor, position: end, box: [item.x, item.y, item.w, item.h], leader: [item.anchor, end],
      });
    });
    return placements;
  }

  // Keep what fits each column: overflow moves to the other side, then the lowest priority goes.
  fit(items, viewport, divide) {
    const room = viewport.height - 2 * PAD;
    const need = list => list.reduce((sum, item) => sum + item.h + ROW_GAP, -ROW_GAP);
    const rank = (a, b) => (b.record.priority - a.record.priority) || (a.occluded - b.occluded)
      || (b.record.shown - a.record.shown) || (a.record.index - b.record.index);
    const kept = items.slice().sort(rank);
    const sideOf = side => kept.filter(item => item.side === side);
    for (const side of ['left', 'right']) {
      const other = side === 'left' ? 'right' : 'left';
      while (need(sideOf(side)) > room) {
        const movable = sideOf(side).filter(item => !item.record.fixedSide)
          .sort((a, b) => Math.abs(a.anchor[0] - divide) - Math.abs(b.anchor[0] - divide))[0];
        if (movable && need(sideOf(other)) + movable.h + ROW_GAP <= room) {
          movable.side = other;
          continue;
        }
        const drop = sideOf(side).sort(rank).pop();
        kept.splice(kept.indexOf(drop), 1);
      }
    }
    return kept;
  }

  arrange(items, bounds, viewport) {
    for (const side of ['left', 'right']) {
      const previous = this.order[side];
      const column = items.filter(item => item.side === side);
      const rankOf = item => {
        const index = previous.indexOf(item.record.id);
        return index < 0 ? Infinity : index;
      };
      // Keep last frame's order (no swaps from tiny moves); newcomers slot in by anchor height.
      const known = column.filter(item => rankOf(item) !== Infinity).sort((a, b) => rankOf(a) - rankOf(b));
      column.filter(item => rankOf(item) === Infinity).sort((a, b) => a.want - b.want).forEach(item => {
        const at = known.findIndex(other => other.want > item.want);
        known.splice(at < 0 ? known.length : at, 0, item);
      });
      const place = () => {
        stack(known, PAD, viewport.height - PAD);
        known.forEach(item => {
          item.x = side === 'right'
            ? Math.min(bounds.right + COLUMN_GAP, viewport.width - PAD - item.w)
            : Math.max(bounds.left - COLUMN_GAP - item.w, PAD);
          item.x = Math.max(PAD, item.x);
          item.end = side === 'right' ? [item.x, item.y + item.h / 2] : [item.x + item.w, item.y + item.h / 2];
        });
      };
      place();
      // Swapping the ends of two crossing leaders shortens them, so this settles.
      for (let round = 0; round < known.length * known.length; round += 1) {
        let crossing = null;
        for (let i = 0; i < known.length && !crossing; i += 1) {
          for (let j = i + 1; j < known.length; j += 1) {
            if (leadersCross(known[i].anchor, known[i].end, known[j].anchor, known[j].end)) { crossing = [i, j]; break; }
          }
        }
        if (!crossing) break;
        const [i, j] = crossing;
        [known[i], known[j]] = [known[j], known[i]];
        place();
      }
      this.order[side] = known.map(item => item.record.id);
    }
  }

  // Leaders from opposite columns can only cross when an anchor sits on the far side of the
  // divide (side hysteresis); move such a label across.
  uncrossSides(items, divide) {
    const left = items.filter(item => item.side === 'left');
    const right = items.filter(item => item.side === 'right');
    let flipped = false;
    left.forEach(a => right.forEach(b => {
      if (a.side !== 'left' || b.side !== 'right' || !leadersCross(a.anchor, a.end, b.anchor, b.end)) return;
      if (!a.record.fixedSide && a.anchor[0] >= divide) { a.side = 'right'; flipped = true; }
      else if (!b.record.fixedSide && b.anchor[0] < divide) { b.side = 'left'; flipped = true; }
    }));
    return flipped;
  }
}

// ---------------------------------------------------------------- mod

// The evidence for a target that resolves to nothing: the scene's asset ids, or the named nodes
// of the asset the target names (as `asset/node` targets).
function knownTargets(rr, target) {
  const assetId = String(target).split('/')[0];
  const asset = rr.assets[assetId];
  if (!asset) return `The assets are: ${Object.keys(rr.assets).join(', ')}.`;
  const names = new Set();
  asset.root.traverse(object => {
    if (object !== asset.root && object.name && rr.resolve(`${assetId}/${object.name}`).length) names.add(`${assetId}/${object.name}`);
  });
  const listed = [...names];
  return listed.length ? `${assetId}'s node targets are: ${listed.slice(0, 40).join(', ')}${listed.length > 40 ? `, and ${listed.length - 40} more` : ''}.`
    : `${assetId} has no named nodes; only ${assetId} itself is a target.`;
}

function tagsOf(config) {
  if (Array.isArray(config)) return config;
  return config && Array.isArray(config.items) ? config.items : [];
}

export function register(on) {
  const panes = new WeakMap();
  const paneOf = (rr, overlay) => {
    if (!panes.has(rr) && overlay) panes.set(rr, new PaneLabels(rr, overlay));
    return panes.get(rr);
  };

  on('label.create', (rr, e, next) => {
    next(e);
    if (!e.targets.length) {
      const index = Number(String(e.id).replace('label-', ''));
      const field = Array.isArray(rr.mods.config()) ? `labels[${index}]` : `labels.items[${index}]`;
      rr.refuse('TARGET_NOT_FOUND', `${field}.target ${JSON.stringify(e.definition.target)} resolves to nothing in the loaded model. ${knownTargets(rr, e.definition.target)}`);
    }
    const pane = paneOf(rr, e.mounts.overlay);
    const definition = e.definition;
    const element = document.createElement('div');
    element.className = 'rr-label';
    element.textContent = definition.text;
    if (definition.color) element.style.setProperty('--rr-label-color', definition.color);
    pane.tags.append(element);
    const group = document.createElementNS(SVG, 'g');
    if (definition.color) group.style.setProperty('--rr-label-color', definition.color);
    const halo = document.createElementNS(SVG, 'polyline');
    halo.setAttribute('class', 'halo');
    const line = document.createElementNS(SVG, 'polyline');
    line.setAttribute('class', 'line');
    const dot = document.createElementNS(SVG, 'circle');
    dot.setAttribute('class', 'dot');
    dot.setAttribute('r', '3');
    group.append(halo, line, dot);
    pane.leaders.append(group);
    return {
      element,
      size: () => ({ width: element.offsetWidth, height: element.offsetHeight }),
      place(placement) {
        const visible = Boolean(placement.visible);
        element.style.visibility = visible ? 'visible' : 'hidden';
        group.style.visibility = visible ? 'visible' : 'hidden';
        if (!visible) return;
        const [anchorX, anchorY] = placement.anchor;
        const box = placement.box || [placement.position[0], placement.position[1], 0, 0];
        element.dataset.side = placement.side || 'right';
        element.style.transform = `translate(${box[0].toFixed(1)}px, ${box[1].toFixed(1)}px)`;
        element.toggleAttribute('data-occluded', Boolean(placement.occluded));
        group.toggleAttribute('data-occluded', Boolean(placement.occluded));
        const points = (placement.leader || [placement.anchor, placement.position]).map(point => `${point[0].toFixed(1)},${point[1].toFixed(1)}`).join(' ');
        halo.setAttribute('points', points);
        line.setAttribute('points', points);
        dot.setAttribute('cx', anchorX.toFixed(1));
        dot.setAttribute('cy', anchorY.toFixed(1));
      },
      dispose() {
        element.remove();
        group.remove();
      },
    };
  });

  on('labels.layout', (rr, e, next) => {
    next(e);
    const pane = paneOf(rr);
    return pane ? pane.layout(e) : [];
  });

  // Shown or hidden as the spec asks when the viewer opens (hidden unless `show` is true).
  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const config = rr.mods.config();
    if (rr.state.get('labels', 'shown') === undefined) {
      rr.state.set('labels', 'shown', Boolean(config && !Array.isArray(config) && config.show && tagsOf(config).length));
    }
  });

  on('state.set', { domain: 'labels', key: 'shown' }, (rr, e, next) => {
    const result = next({ ...e, value: Boolean(e.value) });
    const pane = paneOf(rr);
    if (pane) pane.change(true);
    return result;
  });

  // Whether this tick was drawn on request (`now`: measure any change at once) or by the loop.
  on('tick', (rr, e, next) => {
    const pane = paneOf(rr);
    if (pane) pane.tickReason = e.reason;
    return next(e);
  });

  // While tags show, a fit keeps a tag column clear on each side of the model.
  on('views.margins', (rr, e, next) => {
    const answer = next(e) || {};
    const pane = paneOf(rr);
    const width = pane && rr.state.get('labels', 'shown') ? pane.columnWidth() : 0;
    if (!width) return answer;
    return { ...answer, left: Math.max(Number(answer.left) || 0, width), right: Math.max(Number(answer.right) || 0, width) };
  });

  // Anything that shows, hides, moves, fades or cuts parts re-measures visibility.
  on('parts.change', (rr, e, next) => {
    const result = next(e);
    const pane = paneOf(rr);
    if (pane) pane.change();
    return result;
  });

  // The first draw finishes the scene the first pass measured (shadows, materials, matrices):
  // measure again at once after it.
  on('render', (rr, e, next) => {
    const result = next(e);
    const pane = paneOf(rr);
    if (pane && !pane.drawn) {
      pane.drawn = true;
      pane.change(true);
    }
    return result;
  });

  // A new camera (another projection) sees the parts differently: measure again at once.
  on('camera.replaced', (rr, e, next) => {
    const result = next(e);
    const pane = paneOf(rr);
    if (pane) pane.change(true);
    return result;
  });
}
