/*
 * Inspect: what the selection is, read out in the Inspect panel. It reads only the selection
 * mod's state (selection/filter, selection/face, selection/target); it never picks.
 * Under the Faces filter, a selected B-rep face: its surface type (plane, cylinder, cone, sphere,
 * torus) and that surface's parameters (normal or axis, a point on it, radius, apex angle, …),
 * each exact, from the face's analytic record carried into the world through the part's placement;
 * then its area and its position, each approximate, computed from the face's own triangles (the
 * area their sum, the position their area-weighted centroid). A free-form face has no analytic
 * record: only the approximate rows show. Under a placement that scales unevenly the surface is no
 * longer that analytic shape, so no exact row is given, and the card says why.
 * Under Components or Bodies, a selected part: its bounding size along its own axes (approximate,
 * from its mesh's vertices) and, where the build recorded it, its volume (exact: a STEP part's
 * closed solid, BRepGProp, which its asset's metadata.volumes holds by GLB node index).
 * Directions and points read in the model's own axes (the first asset's source up axis, as
 * rr.parts.axes() gives it), lengths in millimetres. The card follows the selection, the filter and
 * every parts.change (a part moved). Each row is {name, value, basis: 'exact' | 'approximate', how}
 * in the panel model (`inspect`), so a layout mod can draw the same card its own way.
 * Exact edge measurements and new kernel queries stay out of the browser: those come from the
 * fact sheet (the measurements mod).
 */
const STYLE = `
.rr-inspect h3 { margin:0 0 6px; font-size:13px; }
.rr-inspect dl { display:grid; grid-template-columns:auto minmax(0,1fr); gap:3px 10px; margin:0; font-size:12px; }
.rr-inspect dt { color:var(--muted); }
.rr-inspect dd { margin:0; font-variant-numeric:tabular-nums; overflow-wrap:anywhere; }
.rr-inspect dd small { display:block; color:var(--muted); font-size:10.5px; }
.rr-inspect dd small[data-basis=exact] { color:color-mix(in srgb, var(--accent) 80%, var(--ink)); }
.rr-inspect .note { margin:6px 0 0; color:var(--muted); font-size:11px; }
`;

const EXACT = "exact · from the face's analytic record";

// A number to `places` decimals, never "-0".
function number(value, places = 4) {
  const text = value.toFixed(places);
  return Number(text) === 0 ? (0).toFixed(places) : text;
}

function mm(metres) {
  return `${number(metres * 1000, 3)} mm`;
}

// A world vector or point as its components along the model's own axes.
function inModel(axes, vector) {
  const dot = axis => axis[0] * vector.x + axis[1] * vector.y + axis[2] * vector.z;
  return [dot(axes.X), dot(axes.Y), dot(axes.Z)];
}

function direction(axes, vector) {
  return `(${inModel(axes, vector).map(value => number(value)).join(', ')})`;
}

function point(axes, vector) {
  return `(${inModel(axes, vector).map(value => number(value * 1000, 3)).join(', ')}) mm`;
}

// The uniform scale of a world matrix, or null when it stretches unevenly or shears.
function uniformScale(THREE, matrix) {
  const e = matrix.elements;
  const columns = [0, 4, 8].map(k => new THREE.Vector3(e[k], e[k + 1], e[k + 2]));
  const lengths = columns.map(column => column.length());
  const scale = Math.max(...lengths);
  if (!(scale > 0)) return null;
  const sheared = [[0, 1], [0, 2], [1, 2]].some(([i, j]) => Math.abs(columns[i].dot(columns[j])) > 1e-9 * scale * scale);
  return Math.max(...lengths) - Math.min(...lengths) > 1e-9 * scale || sheared ? null : scale;
}

// The analytic record's exact rows in the world (the model's axes, millimetres).
function surfaceRows(THREE, axes, data, matrix, scale) {
  const at = key => new THREE.Vector3().fromArray(data[key]).applyMatrix4(matrix);
  const along = key => new THREE.Vector3().fromArray(data[key]).transformDirection(matrix);
  const rows = [];
  const add = (name, value) => rows.push({ name, value, basis: 'exact', how: EXACT });
  if (data.type === 'plane') {
    const normal = along('normal');
    const origin = at('origin');
    add('surface normal', direction(axes, normal));
    add('a point on it', point(axes, origin));
    add('offset along its normal', mm(normal.dot(origin)));
  } else if (data.type === 'cylinder') {
    add('axis', direction(axes, along('axis')));
    add('a point on the axis', point(axes, at('origin')));
    add('radius', mm(data.radius * scale));
    add('diameter', mm(2 * data.radius * scale));
  } else if (data.type === 'cone') {
    const half = Math.abs(data.semi_angle) * 180 / Math.PI;
    add('apex', point(axes, at('apex')));
    add('axis', direction(axes, along('axis')));
    add('half angle', `${half.toFixed(4)}°`);
    add('apex angle', `${(2 * half).toFixed(4)}°`);
    if (data.ref_radius !== undefined) add('reference radius', mm(data.ref_radius * scale));
  } else if (data.type === 'sphere') {
    add('centre', point(axes, at('center')));
    add('radius', mm(data.radius * scale));
    add('diameter', mm(2 * data.radius * scale));
  } else if (data.type === 'torus') {
    add('centre', point(axes, at('center')));
    add('axis', direction(axes, along('axis')));
    add('major radius', mm(data.major_radius * scale));
    add('minor radius', mm(data.minor_radius * scale));
  }
  return rows;
}

// A face's area and area-weighted centroid in the world, from its own triangles.
function faceTriangles(THREE, mesh, record, index) {
  const position = mesh.geometry.getAttribute('position');
  const indices = mesh.geometry.index;
  const corner = k => (indices ? indices.getX(k) : k);
  const a = new THREE.Vector3();
  const b = new THREE.Vector3();
  const c = new THREE.Vector3();
  const centroid = new THREE.Vector3();
  let area = 0;
  let count = 0;
  for (let triangle = 0; triangle < record.faceIndices.length; triangle += 1) {
    if (record.faceIndices[triangle] !== index) continue;
    a.fromBufferAttribute(position, corner(triangle * 3)).applyMatrix4(mesh.matrixWorld);
    b.fromBufferAttribute(position, corner(triangle * 3 + 1)).applyMatrix4(mesh.matrixWorld);
    c.fromBufferAttribute(position, corner(triangle * 3 + 2)).applyMatrix4(mesh.matrixWorld);
    const piece = b.clone().sub(a).cross(c.clone().sub(a)).length() / 2;
    centroid.addScaledVector(a.clone().add(b).add(c), piece / 3);
    area += piece;
    count += 1;
  }
  return { area, centroid: area > 0 ? centroid.divideScalar(area) : null, count };
}

// The face a selection/face value names, drawn: the mesh its body target names (else the first
// mesh drawing that record) and the record.
function drawnFace(rr, value) {
  if (!value) return null;
  const all = Object.values(rr.assets).flatMap(asset => {
    const brep = asset.capabilities && asset.capabilities.brep;
    return brep && brep.record ? brep.meshes.map(mesh => ({ mesh, record: brep.record(mesh) })) : [];
  }).filter(item => item.record && item.record.meshName === value.mesh);
  const bodies = value.body ? new Set(rr.resolve(value.body)) : null;
  const found = bodies ? all.find(item => bodies.has(item.mesh)) : all[0];
  return found && found.record.faceIndices.includes(value.index) ? found : null;
}

function faceCard(rr, value) {
  const THREE = rr.THREE;
  const found = drawnFace(rr, value);
  if (!found) return null;
  const { mesh, record } = found;
  mesh.updateWorldMatrix(true, false);
  const axes = rr.parts.axes();
  const data = record.faces[value.index] || null;
  const scale = uniformScale(THREE, mesh.matrixWorld);
  const rows = [];
  let note = null;
  if (!data) note = 'A free-form face: it has no analytic record, so only what its triangles give is shown.';
  else if (scale === null) note = 'Its part is scaled unevenly, so the face is no longer the analytic surface its record describes; no exact value is given.';
  else rows.push(...surfaceRows(THREE, axes, data, mesh.matrixWorld, scale));
  const triangles = faceTriangles(THREE, mesh, record, value.index);
  rows.push({ name: 'area', value: `${(triangles.area * 1e6).toFixed(3)} mm²`, basis: 'approximate',
              how: `approximate · the sum of its ${triangles.count} triangles' areas` });
  if (triangles.centroid) {
    rows.push({ name: 'position', value: point(axes, triangles.centroid), basis: 'approximate',
                how: 'approximate · the area-weighted centroid of its triangles' });
  }
  return {
    kind: 'face', mesh: record.meshName, faceIndex: value.index, body: value.body || null,
    title: `Face ${value.index} · ${data ? data.type : 'free-form'}`, type: data ? data.type : null,
    axes: axes.up, rows, note,
  };
}

// A selected part: its bounding size along its own axes and, where recorded, its volume.
function partCard(rr, target) {
  const THREE = rr.THREE;
  const roots = rr.resolve(target);
  if (!roots.length) return null;
  const frame = roots[0];
  const meshes = [...new Set(roots.flatMap(root => rr.parts.meshes(root)))];
  if (!meshes.length) return null;
  frame.updateWorldMatrix(true, false);
  // The frame's axes: the object's own, or the model's axes for an asset's root.
  const isRoot = Object.values(rr.assets).some(asset => asset.root === frame);
  const basis = isRoot
    ? ['X', 'Y', 'Z'].map(name => new THREE.Vector3().fromArray(rr.parts.axes()[name]))
    : [0, 1, 2].map(column => new THREE.Vector3().setFromMatrixColumn(frame.matrixWorld, column).normalize());
  const low = [Infinity, Infinity, Infinity];
  const high = [-Infinity, -Infinity, -Infinity];
  const vertex = new THREE.Vector3();
  let vertices = 0;
  meshes.forEach(mesh => {
    mesh.updateWorldMatrix(true, false);
    const position = mesh.geometry.getAttribute('position');
    for (let k = 0; k < position.count; k += 1) {
      vertex.fromBufferAttribute(position, k).applyMatrix4(mesh.matrixWorld);
      basis.forEach((axis, i) => {
        const value = axis.dot(vertex);
        if (value < low[i]) low[i] = value;
        if (value > high[i]) high[i] = value;
      });
      vertices += 1;
    }
  });
  const size = low.map((value, i) => high[i] - value);
  const rows = [{
    name: 'bounding size', value: `${size.map(value => (value * 1000).toFixed(3)).join(' × ')} mm`, basis: 'approximate',
    how: `approximate · from its mesh's ${vertices} vertices, along ${isRoot ? "the model's" : 'its own'} X, Y and Z`,
  }];
  // Each occurrence's recorded volume, once per occurrence: the nearest GLB node above a mesh that
  // the asset's metadata.volumes records (by GLB node index).
  const holders = new Map();
  let missing = 0;
  meshes.forEach(mesh => {
    const asset = rr.assets[rr.parts.asset(mesh)];
    const gltf = asset && asset.capabilities && asset.capabilities.gltf;
    const volumes = (asset && asset.metadata && asset.metadata.volumes) || {};
    let node = gltf ? mesh : null;
    while (node && !Number.isFinite(volumes[String(gltf.index(node))])) node = node.parent;
    if (node) holders.set(node, volumes[String(gltf.index(node))]);
    else missing += 1;
  });
  let note = null;
  if (holders.size && !missing) {
    let volume = 0;
    let uneven = false;
    holders.forEach((recorded, node) => {
      node.updateWorldMatrix(true, false);
      const scale = uniformScale(THREE, node.matrixWorld);
      if (scale === null) uneven = true;
      else volume += recorded * scale ** 3;
    });
    if (uneven) note = 'A part is scaled unevenly, so its recorded volume no longer applies.';
    else {
      rows.push({ name: 'volume', value: `${(volume * 1e9).toFixed(3)} mm³`, basis: 'exact',
                  how: `exact · ${holders.size > 1 ? "the CAD solids' volumes" : "the CAD solid's volume"}, recorded by the build (OCP BRepGProp)` });
    }
  } else {
    note = holders.size
      ? 'Volume: the build recorded it for only some of these parts, so no total is given.'
      : 'Volume: not recorded by the build (it records the volume of a STEP part that is a closed solid).';
  }
  const name = target.includes('/') ? target.slice(target.indexOf('/') + 1) : target;
  return { kind: 'part', target, title: name, axes: rr.parts.axes().up, rows, note };
}

function card(rr) {
  const filter = rr.state.get('selection', 'filter');
  if (filter === 'faces') {
    const face = rr.state.get('selection', 'face');
    return { filter, ...(face ? faceCard(rr, face) || { kind: null } : { kind: null }) };
  }
  const target = rr.state.get('selection', 'target');
  return { filter, ...(target ? partCard(rr, target) || { kind: null } : { kind: null }) };
}

export function register(on) {
  const panels = new WeakMap();
  const refresh = rr => {
    const panel = panels.get(rr);
    if (panel) panel.update(card(rr));
  };

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    rr.ui.css('rr-inspect-style', STYLE);
    panels.set(rr, rr.ui.mount('inspect', { title: 'Inspect', order: 50, model: card(rr), actions: {} }));
  });

  on('state.set', e => e.domain === 'selection' && ['filter', 'face', 'target'].includes(e.key), (rr, e, next) => {
    const result = next(e);
    refresh(rr);
    return result;
  });

  on('parts.change', (rr, e, next) => {
    const result = next(e);
    if (panels.get(rr) && (rr.state.get('selection', 'face') || rr.state.get('selection', 'target'))) refresh(rr);
    return result;
  });

  on('ui.render', { slot: 'panel:inspect' }, (rr, e, next) => {
    next(e);
    const body = document.createElement('div');
    body.className = 'rr-inspect';
    e.mount.append(body);
    const update = model => {
      body.replaceChildren();
      if (!model || !model.kind) {
        const hint = document.createElement('p');
        hint.className = 'empty';
        hint.textContent = model && model.filter === 'faces'
          ? 'Click a face to read its surface, area and position.'
          : 'Select a part to read its size; switch the filter to Faces to inspect a face.';
        body.append(hint);
        return;
      }
      const title = document.createElement('h3');
      title.textContent = model.title;
      const list = document.createElement('dl');
      model.rows.forEach(row => {
        const name = document.createElement('dt');
        name.textContent = row.name;
        const value = document.createElement('dd');
        value.textContent = row.value;
        const how = document.createElement('small');
        how.dataset.basis = row.basis;
        how.textContent = row.how;
        value.append(how);
        list.append(name, value);
      });
      body.append(title, list);
      const axes = document.createElement('p');
      axes.className = 'note';
      axes.textContent = `In the model's axes (${model.axes} up), in millimetres.`;
      body.append(axes);
      if (model.note) {
        const note = document.createElement('p');
        note.className = 'note';
        note.textContent = model.note;
        body.append(note);
      }
    };
    update(e.model);
    return { update };
  });
}
