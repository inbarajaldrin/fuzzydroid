/*
 * Measurements: the measurement document build_viewer.py packaged for this pane (the fact sheet
 * the spec's `measurements.factsheet` names; references/measurements.md), drawn on the model.
 * At scene.ready the mod loads the document (state `measurements`/`document`; the build's subject
 * binding is `measurements`/`resolved`) and every overlap-region GLB it names, and draws each
 * measurement where the document places it in the world:
 *   dimension         witness lines through both witness points, a dimension line between them with
 *                     an arrowhead at each (outside, pointing in, when the gap is too small on screen)
 *   arrow             a line from the first witness to the second with an arrowhead there
 *   section-polyline  the cut's outline
 *   overlap-region    the packaged GLB as a translucent solid
 * Each has a label: its fact's label and display value, and its basis in words (exact from the
 * CAD geometry, from a face's exact surface, or approximate from the mesh) with its tolerance.
 * Labels are laid out in the labels.layout seam after the name tags, clear of every tag box and of
 * each other. Witness lines, arrowheads and dashes keep their size on screen.
 * Stale: a measurement holds where its subjects sat when it was measured. At scene.ready and on
 * every parts.change the mod compares each bound object's world matrix (the asset's root, or the
 * occurrence's GLB node, capabilities.gltf) with its resolved `world` by the build's rule: each of
 * the 12 numbers of the top three rows, row by row, within `placementTolerance`. A measurement whose
 * subjects moved is drawn grey and dashed, labelled "stale: parts moved since measured", and is
 * live again once they agree (a joint reset, a pose track back at its start). State
 * `measurements`/`stale` lists the stale ids.
 * The Measurements panel lists every measurement with a show/hide box: state
 * `measurements`/`shown` (id -> bool).
 * Every drawing is stage dressing named `measurement`, drawn with the depth role `over`: an
 * annotation reads over the parts, as a CAD application draws its dimensions, and never ties with
 * them in depth (an overlap region lies inside both parts it measures). A document or resource
 * that does not load, or a binding the loaded scene does not have, stops the viewer with
 * MEASUREMENTS_UNAVAILABLE.
 */
const LIVE = '#e11d48';
const STALE = '#6b7280';
const OVERLAP_OPACITY = 0.42;
const ARROW_PX = 10;           // arrowhead length on screen
const ARROW_HALF_PX = 3.5;     // arrowhead half width
const WITNESS_PX = 9;          // each witness line reaches this far either side of its point
const OUTSIDE_PX = 12;         // the dimension line runs on past an outside arrowhead
const DASH_PX = 6;
const GAP_PX = 4;
const LABEL_GAP_PX = 10;       // between a label box and the point it describes
const EDGE_PX = 6;             // kept clear at the pane edge
const UNIT_SCALE = { m: 1, cm: 0.01, mm: 0.001, um: 1e-6, 'µm': 1e-6, in: 0.0254, ft: 0.3048 };
const STALE_TEXT = 'stale: parts moved since measured';

const STYLE = `
.rr-measure-labels { position:absolute; inset:0; pointer-events:none; z-index:4; overflow:hidden; }
.rr-measure-labels svg { position:absolute; inset:0; width:100%; height:100%; overflow:visible; }
.rr-measure-labels line { stroke:var(--rr-measure-color); stroke-width:1; stroke-opacity:.8; }
.rr-measure-label { position:absolute; left:0; top:0; box-sizing:border-box; max-width:260px; padding:4px 8px 5px;
  border:1.5px solid var(--rr-measure-color); border-radius:5px; background:var(--label-bg, color-mix(in srgb, var(--panel) 95%, transparent));
  color:var(--label-ink, var(--ink)); font:500 11px/1.3 var(--label-font, inherit); white-space:nowrap; visibility:hidden;
  box-shadow:0 1px 2px rgba(0,0,0,.10), 0 3px 10px rgba(0,0,0,.08); }
.rr-measure-label b { display:block; color:var(--rr-measure-color); font-weight:700; font-size:12px; }
.rr-measure-label span { display:block; color:var(--muted); font-size:10.5px; }
.rr-measure-label[data-stale] { border-style:dashed; }
.rr-measurement-row { margin:7px 0; }
.rr-measurement-row .toggle-row { margin:0; align-items:flex-start; }
.rr-measurement-row small { display:block; margin:1px 0 0 24px; color:var(--muted); font-size:11px; }
.rr-measurement-row small[data-stale] { color:var(--warning); }
`;

// ---------------------------------------------------------------- words

function trimZeros(text) {
  return text.includes('.') ? text.replace(/0+$/, '').replace(/\.$/, '') : text;
}

// A number as Python's '{:g}' writes it (six significant digits), as Fact.shown does.
function formatG(value) {
  if (value === 0) return '0';
  const exponent = Math.floor(Math.log10(Math.abs(Number(value.toPrecision(6)))));
  if (exponent < -4 || exponent >= 6) {
    const [mantissa, power] = value.toExponential(5).split('e');
    const sign = power[0] === '-' ? '-' : '+';
    return `${trimZeros(mantissa)}e${sign}${String(Math.abs(Number(power))).padStart(2, '0')}`;
  }
  return trimZeros(value.toFixed(Math.max(0, 5 - exponent)));
}

// What the page shows for a fact (measurements.Fact.shown).
function shown(fact) {
  if (fact.display !== null && fact.display !== undefined) return fact.display;
  if (fact.value === null || fact.value === undefined) return '—';
  return `${formatG(fact.value)} ${fact.units}`.trim();
}

// The length unit a fact is written in (a volume's base length), else millimetres.
function lengthUnit(units) {
  const base = String(units || '').replace(/(\^3|³|3)$/, '');
  return UNIT_SCALE[base] ? base : 'mm';
}

function lengthText(metres, units) {
  const unit = lengthUnit(units);
  const value = metres / UNIT_SCALE[unit];
  const text = value === 0 || (value >= 1e-3 && value < 1e5) ? formatG(value) : value.toExponential(0);
  return `${text} ${unit}`;
}

const BASIS = {
  brep: 'exact · from the CAD geometry',
  analytic: "exact · from a face's exact surface",
  mesh: 'approximate · from the mesh',
};

// How a measurement's number was obtained, in words. An approximate number carries its tolerance;
// an exact one (the CAD kernel's, a face's exact surface) is exact to far below any shown digit, so
// its tolerance stays in the document and off the label.
function basisWords(quality, units) {
  const claim = quality.assertion === 'measured' ? '' : `${quality.assertion} · `;
  if (quality.basis !== 'mesh') return `${claim}${BASIS[quality.basis]}`;
  const tolerance = quality.toleranceM === null ? 'tolerance unknown' : `to ±${lengthText(quality.toleranceM, units)}`;
  return `${claim}${BASIS[quality.basis]}, ${tolerance}`;
}

// ---------------------------------------------------------------- geometry

// Metres per CSS pixel at a world point.
function perPixel(camera, point, height) {
  if (camera.isOrthographicCamera) return (camera.top - camera.bottom) / (camera.zoom || 1) / height;
  return (2 * camera.position.distanceTo(point) * Math.tan((camera.fov * Math.PI) / 360)) / Math.max(camera.zoom || 1, 1e-9) / height;
}

function project(point, camera, viewport, out) {
  const ndc = out.copy(point).project(camera);
  return { x: (ndc.x * 0.5 + 0.5) * viewport.width, y: (-ndc.y * 0.5 + 0.5) * viewport.height, front: ndc.z > -1 && ndc.z < 1 };
}

function overlaps(a, b) {
  return a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3];
}

// One drawn measurement: its lines (dynamic for a dimension or an arrow), arrowheads, region and label.
class Drawing {
  constructor(pane, measurement, fact, records) {
    const THREE = pane.rr.THREE;
    this.pane = pane;
    this.id = measurement.id;
    this.measurement = measurement;
    this.fact = fact;
    this.records = records;
    this.kind = measurement.drawing.kind;
    this.stale = false;
    this.shown = true;
    this.group = new THREE.Group();
    this.group.name = `measurement-${measurement.id}`;
    this.solid = new THREE.LineBasicMaterial({ color: LIVE });
    this.dashed = new THREE.LineDashedMaterial({ color: STALE, dashSize: 1, gapSize: 1 });
    this.fill = new THREE.MeshBasicMaterial({ color: LIVE, side: THREE.DoubleSide });
    const witnesses = measurement.drawing.witnesses;
    if (witnesses) {
      this.a = new THREE.Vector3().fromArray(witnesses[0]);
      this.b = new THREE.Vector3().fromArray(witnesses[1]);
      this.anchor = this.a.clone().add(this.b).multiplyScalar(0.5);
      this.lines = new THREE.LineSegments(new THREE.BufferGeometry(), this.solid);
      this.lines.geometry.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(10 * 3), 3));
      this.heads = new THREE.Mesh(new THREE.BufferGeometry(), this.fill);
      this.heads.geometry.setAttribute('position', new THREE.Float32BufferAttribute(new Float32Array(6 * 3), 3));
      [this.lines, this.heads].forEach(object => { object.frustumCulled = false; this.group.add(object); });
    } else if (measurement.drawing.polylines) {
      const points = [];
      measurement.drawing.polylines.forEach(line => {
        for (let index = 1; index < line.length; index += 1) points.push(...line[index - 1], ...line[index]);
      });
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute(points, 3));
      this.lines = new THREE.LineSegments(geometry, this.solid);
      this.lines.computeLineDistances();
      this.group.add(this.lines);
      geometry.computeBoundingBox();
      this.anchor = geometry.boundingBox.getCenter(new THREE.Vector3());
      this.points = measurement.drawing.polylines.flat().map(point => new THREE.Vector3().fromArray(point));
    }
    pane.rr.parts.depth(pane.rr.parts.dress(this.group, 'measurement'), 'over');
    this.label = document.createElement('div');
    this.label.className = 'rr-measure-label';
    this.label.dataset.measurement = measurement.id;
    this.title = document.createElement('b');
    this.title.textContent = `${fact.label || fact.key}: ${shown(fact)}`;
    this.basis = document.createElement('span');
    this.label.append(this.title, this.basis);
    this.leader = document.createElementNS('http://www.w3.org/2000/svg', 'line');
    pane.labels.append(this.label);
    pane.leaders.append(this.leader);
    this.look();
  }

  // An overlap region: the packaged solid, translucent, in its own GLB's colour while live.
  region(scene) {
    const THREE = this.pane.rr.THREE;
    this.materials = [];
    scene.traverse(object => {
      if (!object.isMesh) return;
      const source = Array.isArray(object.material) ? object.material[0] : object.material;
      const material = new THREE.MeshStandardMaterial({
        color: source && source.color ? source.color.clone() : new THREE.Color(LIVE), roughness: 0.6, metalness: 0,
        transparent: true, opacity: OVERLAP_OPACITY, depthWrite: false, side: THREE.FrontSide,
      });
      material.userData.live = material.color.clone();
      object.material = material;
      object.castShadow = false;
      object.receiveShadow = false;
      object.raycast = () => {};
      this.materials.push(material);
    });
    this.group.add(scene);
    const box = new THREE.Box3().setFromObject(scene);
    this.anchor = box.getCenter(new THREE.Vector3());
    this.look();
  }

  // Live or stale: colour, dashes and the label's second line.
  look() {
    const colour = this.stale ? STALE : LIVE;
    if (this.lines) this.lines.material = this.stale ? this.dashed : this.solid;
    this.fill.color.set(colour);
    (this.materials || []).forEach(material => {
      material.color.copy(this.stale ? new this.pane.rr.THREE.Color(STALE) : material.userData.live);
    });
    this.label.style.setProperty('--rr-measure-color', colour);
    this.leader.style.setProperty('--rr-measure-color', colour);
    this.label.toggleAttribute('data-stale', this.stale);
    this.basis.textContent = this.stale ? STALE_TEXT : basisWords(this.measurement.quality, this.fact.units);
  }

  // The bound objects agree with the world matrices they were resolved at.
  check(tolerance) {
    return this.records.every((record, index) => {
      const object = this.objects[index];
      object.updateWorldMatrix(true, false);
      const e = object.matrixWorld.elements;
      for (let row = 0; row < 3; row += 1) {
        for (let column = 0; column < 4; column += 1) {
          if (!(Math.abs(e[column * 4 + row] - record.world[row * 4 + column]) <= tolerance)) return false;
        }
      }
      return true;
    });
  }

  // Per frame: witness lines, arrowheads and dashes at their size on screen.
  frame(camera, viewport) {
    const THREE = this.pane.rr.THREE;
    if (!this.group.visible) return;
    const px = perPixel(camera, this.anchor, Math.max(viewport.height, 1));
    if (this.a) {
      const scratch = new THREE.Vector3();
      const a = this.a;
      const b = this.b;
      const along = b.clone().sub(a);
      const length = along.length();
      if (length > 1e-12) along.divideScalar(length);
      else along.set(1, 0, 0);
      const sight = camera.isOrthographicCamera
        ? camera.getWorldDirection(new THREE.Vector3())
        : this.anchor.clone().sub(camera.position).normalize();
      const across = along.clone().cross(sight);
      if (across.lengthSq() < 1e-12) across.set(0, 1, 0).applyQuaternion(camera.quaternion);
      across.normalize();
      const pa = project(a, camera, viewport, scratch);
      const pb = project(b, camera, viewport, scratch);
      const screen = Math.hypot(pb.x - pa.x, pb.y - pa.y);
      const arrow = ARROW_PX * px;
      const half = ARROW_HALF_PX * px;
      const lines = [];
      const heads = [];
      const head = (tip, direction) => {
        const base = tip.clone().addScaledVector(direction, -arrow);
        heads.push(tip, base.clone().addScaledVector(across, half), base.clone().addScaledVector(across, -half));
      };
      if (this.kind === 'dimension') {
        const witness = WITNESS_PX * px;
        lines.push(a.clone().addScaledVector(across, -witness), a.clone().addScaledVector(across, witness));
        lines.push(b.clone().addScaledVector(across, -witness), b.clone().addScaledVector(across, witness));
        if (screen >= 2 * ARROW_PX + 6) {
          lines.push(a, b);
          head(a, along.clone().negate());
          head(b, along);
        } else {
          // Too small on screen for arrows inside: they point in from outside, on a line that runs on.
          const reach = (ARROW_PX + OUTSIDE_PX) * px;
          lines.push(a.clone().addScaledVector(along, -reach), b.clone().addScaledVector(along, reach));
          head(a, along);
          head(b, along.clone().negate());
        }
      } else {
        lines.push(a, b);
        head(b, along);
      }
      const positions = this.lines.geometry.getAttribute('position');
      lines.forEach((point, index) => positions.setXYZ(index, point.x, point.y, point.z));
      this.lines.geometry.setDrawRange(0, lines.length);
      positions.needsUpdate = true;
      this.lines.geometry.computeBoundingSphere();
      if (this.stale) this.lines.computeLineDistances();
      const corners = this.heads.geometry.getAttribute('position');
      heads.forEach((point, index) => corners.setXYZ(index, point.x, point.y, point.z));
      this.heads.geometry.setDrawRange(0, heads.length);
      corners.needsUpdate = true;
      this.heads.geometry.computeBoundingSphere();
    }
    this.dashed.dashSize = DASH_PX * px;
    this.dashed.gapSize = GAP_PX * px;
  }

  // Where the label points on screen: a dimension's or an arrow's middle, a section's topmost point,
  // a region's centre.
  target(camera, viewport) {
    const THREE = this.pane.rr.THREE;
    const scratch = new THREE.Vector3();
    if (this.points) {
      let best = null;
      this.points.forEach(point => {
        const at = project(point, camera, viewport, scratch);
        if (at.front && (!best || at.y < best.y)) best = at;
      });
      return best;
    }
    const at = project(this.anchor, camera, viewport, scratch);
    return at.front ? at : null;
  }
}

class PaneMeasurements {
  constructor(rr, config, document) {
    this.rr = rr;
    this.config = config;
    this.document = document;
    this.tolerance = config.placementTolerance;
    this.root = new rr.THREE.Group();
    this.root.name = 'measurements';
    rr.ui.css('rr-measurements-style', STYLE);
    this.labels = window.document.createElement('div');
    this.labels.className = 'rr-measure-labels';
    this.leaders = window.document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    this.labels.append(this.leaders);
    rr.ui.slots.overlay.append(this.labels);
    const facts = new Map(document.facts.map(fact => [fact.key, fact]));
    const resolved = config.resolved || {};
    this.drawings = document.measurements.map(measurement => {
      const records = resolved[measurement.id];
      if (!records || records.length !== measurement.subjects.length) {
        rr.refuse('MEASUREMENTS_UNAVAILABLE', `Measurement ${measurement.id} has no binding for each of its subjects in the packaged config; rebuild the viewer.`);
      }
      const drawing = new Drawing(this, measurement, facts.get(measurement.fact), records);
      drawing.objects = records.map((record, index) => {
        const asset = rr.assets[record.asset];
        const gltf = asset && asset.capabilities && asset.capabilities.gltf;
        const object = !asset ? null : record.binding === 'asset' ? asset.root : (gltf ? gltf.node(record.nodeIndex) : null);
        if (!object) {
          rr.refuse('MEASUREMENTS_UNAVAILABLE', `Measurement ${measurement.id}, subject ${index}, binds to `
            + `${record.binding === 'asset' ? '' : `node ${record.nodeIndex} (${record.node}) of `}asset ${record.asset}, which the loaded scene does not draw; rebuild the viewer.`);
        }
        return object;
      });
      this.root.add(drawing.group);
      return drawing;
    });
    this.byId = new Map(this.drawings.map(drawing => [drawing.id, drawing]));
  }

  // Load every overlap region's GLB beside the document.
  async regions() {
    const base = new URL(this.config.document, window.location.href);
    await Promise.all(this.drawings.filter(drawing => drawing.kind === 'overlap-region').map(async drawing => {
      const url = new URL(drawing.measurement.drawing.resource, base).href;
      let gltf;
      try {
        gltf = await new this.rr.vendor.GLTFLoader().loadAsync(url);
      } catch (error) {
        this.rr.refuse('MEASUREMENTS_UNAVAILABLE', `Measurement ${drawing.id}'s overlap region ${drawing.measurement.drawing.resource} did not load (${error.message || error}).`);
      }
      drawing.region(gltf.scene);
    }));
  }

  // Compare every measurement's bound objects with where they were measured; publish the stale ids.
  recheck() {
    let changed = false;
    this.drawings.forEach(drawing => {
      const stale = !drawing.check(this.tolerance);
      if (stale !== drawing.stale) {
        drawing.stale = stale;
        drawing.look();
        changed = true;
      }
    });
    const ids = this.drawings.filter(drawing => drawing.stale).map(drawing => drawing.id);
    const current = this.rr.state.get('measurements', 'stale');
    if (changed || !Array.isArray(current)) this.rr.state.set('measurements', 'stale', ids, 'measurements');
    if (changed && this.panel) this.panel.update(this.model());
  }

  show(map) {
    this.drawings.forEach(drawing => {
      drawing.shown = !map || map[drawing.id] !== false;
      drawing.group.visible = drawing.shown;
    });
    if (this.panel) this.panel.update(this.model());
  }

  model() {
    return {
      items: this.drawings.map(drawing => ({
        id: drawing.id, label: drawing.fact.label || drawing.fact.key, display: shown(drawing.fact),
        kind: drawing.kind, basis: basisWords(drawing.measurement.quality, drawing.fact.units),
        stale: drawing.stale, shown: drawing.shown,
      })),
    };
  }

  // Each frame, after the name tags are placed: the drawings at their screen size, and each label
  // beside what it describes, clear of every tag box and every label placed before it.
  layout(placements, camera, viewport) {
    const taken = placements.filter(placement => placement && placement.visible && placement.box).map(placement => placement.box);
    this.leaders.setAttribute('viewBox', `0 0 ${Math.max(viewport.width, 1)} ${Math.max(viewport.height, 1)}`);
    this.drawings.forEach(drawing => {
      drawing.frame(camera, viewport);
      const at = drawing.shown ? drawing.target(camera, viewport) : null;
      const box = at && this.place(drawing, at, taken, viewport);
      drawing.label.style.visibility = box ? 'visible' : 'hidden';
      drawing.leader.style.visibility = box ? 'visible' : 'hidden';
      drawing.box = box;
      if (!box) return;
      taken.push(box);
      drawing.label.style.transform = `translate(${box[0].toFixed(1)}px, ${box[1].toFixed(1)}px)`;
      const near = [Math.min(Math.max(at.x, box[0]), box[0] + box[2]), Math.min(Math.max(at.y, box[1]), box[1] + box[3])];
      drawing.leader.setAttribute('x1', at.x.toFixed(1));
      drawing.leader.setAttribute('y1', at.y.toFixed(1));
      drawing.leader.setAttribute('x2', near[0].toFixed(1));
      drawing.leader.setAttribute('y2', near[1].toFixed(1));
    });
  }

  // The first box around the point, at growing distances below, above, right and left, that fits in
  // the pane and overlaps nothing taken; null when none does.
  place(drawing, at, taken, viewport) {
    if (at.x < 0 || at.y < 0 || at.x > viewport.width || at.y > viewport.height) return null;
    const width = drawing.label.offsetWidth;
    const height = drawing.label.offsetHeight;
    const fits = box => box[0] >= EDGE_PX && box[1] >= EDGE_PX && box[0] + box[2] <= viewport.width - EDGE_PX
      && box[1] + box[3] <= viewport.height - EDGE_PX && !taken.some(other => overlaps(box, other));
    for (let step = 0; step < 12; step += 1) {
      const gap = LABEL_GAP_PX + step * (height * 0.75);
      const candidates = [
        [at.x - width / 2, at.y + gap, width, height],
        [at.x - width / 2, at.y - gap - height, width, height],
        [at.x + gap, at.y - height / 2, width, height],
        [at.x - gap - width, at.y - height / 2, width, height],
      ];
      const found = candidates.find(fits);
      if (found) return found;
    }
    return null;
  }
}

export function register(on) {
  const panes = new WeakMap();

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const config = rr.mods.config('measurements');
    if (!config || !config.document) return;
    let document;
    try {
      const response = await fetch(config.document);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      document = await response.json();
    } catch (error) {
      rr.refuse('MEASUREMENTS_UNAVAILABLE', `The measurement document ${config.document} did not load (${error.message}).`);
    }
    rr.state.set('measurements', 'document', document);
    rr.state.set('measurements', 'resolved', config.resolved || {});
    if (!document.measurements.length) return;
    const pane = new PaneMeasurements(rr, config, document);
    await pane.regions();
    rr.scene.add(pane.root);
    panes.set(rr, pane);
    pane.panel = rr.ui.mount('measurements', {
      title: 'Measurements', order: 32, model: pane.model(),
      actions: {
        setShown: (id, value) => rr.state.set('measurements', 'shown',
          { ...(rr.state.get('measurements', 'shown') || {}), [id]: Boolean(value) }, 'measurements'),
      },
    });
    rr.state.set('measurements', 'shown', Object.fromEntries(pane.drawings.map(drawing => [drawing.id, true])), 'measurements');
    pane.recheck();
  });

  on('state.set', { domain: 'measurements', key: 'shown' }, (rr, e, next) => {
    const result = next(e);
    const pane = panes.get(rr);
    if (pane) pane.show(result.value);
    return result;
  });

  // Anything that moves, shows or hides parts: compare the bound objects again.
  on('parts.change', (rr, e, next) => {
    const result = next(e);
    const pane = panes.get(rr);
    if (pane) pane.recheck();
    return result;
  });

  on('labels.layout', (rr, e, next) => {
    const placements = next(e);
    const pane = panes.get(rr);
    if (pane) pane.layout(Array.isArray(placements) ? placements : [], e.camera, e.viewport);
    return placements;
  });

  on('ui.render', { slot: 'panel:measurements' }, (rr, e, next) => {
    next(e);
    const list = document.createElement('div');
    e.mount.append(list);
    const update = model => {
      list.replaceChildren(...model.items.map(item => {
        const row = document.createElement('div');
        row.className = 'rr-measurement-row';
        const label = document.createElement('label');
        label.className = 'toggle-row';
        const input = document.createElement('input');
        input.type = 'checkbox';
        input.checked = item.shown;
        input.dataset.measurement = item.id;
        input.addEventListener('change', () => e.actions.setShown(item.id, input.checked));
        const text = document.createElement('span');
        text.textContent = `${item.label}: ${item.display}`;
        label.append(input, text);
        const detail = document.createElement('small');
        detail.textContent = item.stale ? STALE_TEXT : item.basis;
        detail.toggleAttribute('data-stale', item.stale);
        row.append(label, detail);
        return row;
      }));
    };
    update(e.model);
    return { update };
  });
}
