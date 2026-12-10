/*
 * B-rep faces: bind TM_brep_faces records to rendered meshes (the asset record's
 * capabilities.brep) and, while the selection filter is `faces`, answer a pick with the analytic
 * face under the pointer: its `face` carries `name` (the record's mesh name), `index` (the B-rep
 * face), `mesh` (the drawn mesh it lies on) and `data` (its analytic record). The selection mod
 * turns that into state hover/face and selection/face; this mod draws them on the occurrence the
 * state's `body` names: a faint wash on the hovered face, and a strong wash with a border and the
 * face's analytic frame on the selected one. The inspect mod reads the selected face out. The
 * overlays are stage dressing named `face-hover` and `face-selection` (rr.parts).
 * Reference: https://github.com/trimesh/cascadio/tree/main/extensions/TM_brep_faces
 */
const SELECTED_FILL = 0.55;   // the selected face: a solid wash in the accent with a darker border
const HOVER_FILL = 0.2;       // the face under the pointer: a faint wash, no border

function triangleCount(geometry) {
  if (geometry.index) return Math.floor(geometry.index.count / 3);
  const position = geometry.getAttribute('position');
  return position ? Math.floor(position.count / 3) : 0;
}

function faceFrame(THREE, face) {
  const group = new THREE.Group();
  group.name = 'face-frame';
  const origin = new THREE.Vector3().fromArray(face.origin || face.center || face.apex || [0, 0, 0]);
  const axis = new THREE.Vector3().fromArray(face.normal || face.axis || [0, 1, 0]).normalize();
  const length = Math.max(Number(face.radius || face.major_radius || 0.03) * 0.8, 0.025);
  group.add(new THREE.ArrowHelper(axis, origin, length, 0x22d3ee, length * 0.22, length * 0.12));
  if (face.x_dir) {
    const xdir = new THREE.Vector3().fromArray(face.x_dir).normalize();
    group.add(new THREE.ArrowHelper(xdir, origin, length, 0xf43f5e, length * 0.22, length * 0.12));
  }
  return group;
}

function firstMaterial(mesh) {
  return Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
}

function sameFace(a, b) {
  return Boolean(a && b && a.mesh === b.mesh && a.index === b.index);
}

// The triangles of one B-rep face, in the mesh's own space, and the edges on the face's border
// (the edges only one of its triangles uses).
function faceGeometry(THREE, mesh, faceIndex) {
  const record = mesh.userData.roboRenderBrep;
  const positions = mesh.geometry.getAttribute('position');
  const sourceIndex = mesh.geometry.index;
  const corners = [];
  for (let triangle = 0; triangle < record.faceIndices.length; triangle += 1) {
    if (record.faceIndices[triangle] !== faceIndex) continue;
    for (let corner = 0; corner < 3; corner += 1) {
      const index = sourceIndex ? sourceIndex.getX(triangle * 3 + corner) : triangle * 3 + corner;
      corners.push([positions.getX(index), positions.getY(index), positions.getZ(index)]);
    }
  }
  const key = point => point.map(value => value.toFixed(7)).join(',');
  const edges = new Map();
  for (let i = 0; i < corners.length; i += 3) {
    for (let k = 0; k < 3; k += 1) {
      const a = corners[i + k];
      const b = corners[i + ((k + 1) % 3)];
      const ka = key(a);
      const kb = key(b);
      const id = ka < kb ? `${ka}|${kb}` : `${kb}|${ka}`;
      const edge = edges.get(id);
      if (edge) edge.count += 1;
      else edges.set(id, { a, b, count: 1 });
    }
  }
  const segments = [];
  edges.forEach(edge => { if (edge.count === 1) segments.push(...edge.a, ...edge.b); });
  return { corners: corners.flat(), segments };
}

// A face's overlay, drawn on the face itself and clipped like its mesh, so it never shows through
// the part or on a section's cut-away half. Its caller declares it `on` the face (rr.parts.depth),
// so it wins every depth tie with the face it lies on.
function overlay(THREE, mesh, faceIndex, accent, selected) {
  const { corners, segments } = faceGeometry(THREE, mesh, faceIndex);
  const own = firstMaterial(mesh) || {};
  const clipping = { clippingPlanes: own.clippingPlanes || null, clipIntersection: Boolean(own.clipIntersection) };
  const group = new THREE.Group();
  group.name = selected ? 'face-selection' : 'face-hover';
  const fill = new THREE.BufferGeometry();
  fill.setAttribute('position', new THREE.Float32BufferAttribute(corners, 3));
  const wash = new THREE.Mesh(fill, new THREE.MeshBasicMaterial({
    color: accent, transparent: true, opacity: selected ? SELECTED_FILL : HOVER_FILL, side: THREE.DoubleSide,
    depthWrite: false, ...clipping,
  }));
  wash.raycast = () => {};
  group.add(wash);
  if (selected) {
    const border = new THREE.BufferGeometry();
    border.setAttribute('position', new THREE.Float32BufferAttribute(segments, 3));
    const line = new THREE.LineSegments(border, new THREE.LineBasicMaterial({ color: accent.clone().multiplyScalar(0.5), depthWrite: false, ...clipping }));
    line.raycast = () => {};
    group.add(line);
  }
  mesh.add(group);
  return group;
}

// Remove an overlay or frame and free what it owns on the GPU. The arrow helpers share three.js's
// static arrow geometry, so only their materials are theirs to free.
function release(object) {
  if (!object) return;
  object.removeFromParent();
  object.traverse(node => {
    if (node.material) node.material.dispose();
    if (node.geometry && !(node.parent && node.parent.type === 'ArrowHelper')) node.geometry.dispose();
  });
}

export function register(on) {
  const panes = new WeakMap();
  const entryOf = rr => {
    if (!panes.has(rr)) panes.set(rr, { pickables: [], selected: null, hovered: null });
    return panes.get(rr);
  };
  const accentOf = rr => {
    const value = rr.ui.theme.get('sceneAccent');
    if (value === undefined) throw new Error("the pane's style sets no sceneAccent token");
    return new rr.THREE.Color(value);
  };

  // The B-rep face a pick ray meets first ({mesh, index, triangle, data}), with the ray's hits;
  // `unsupported` names a hit triangle that has no analytic face.
  const faceUnder = (rr, ray) => {
    const hits = ray.intersectObjects(entryOf(rr).pickables.filter(mesh => rr.parts.shown(mesh)), false);
    const hit = hits[0];
    if (!hit || !hit.object.userData.roboRenderBrep) return { hits, face: null };
    const record = hit.object.userData.roboRenderBrep;
    const index = record.faceIndices[hit.faceIndex];
    const data = record.faces[index];
    if (index === 0xFFFFFFFF || !data) return { hits, face: null, unsupported: hit.faceIndex };
    return { hits, face: { mesh: hit.object, index, triangle: hit.faceIndex, data } };
  };

  const showHover = (rr, face) => {
    const entry = entryOf(rr);
    const shown = face && !sameFace(face, entry.selected) ? face : null;
    if (sameFace(shown, entry.hovered) || (!shown && !entry.hovered)) return;
    if (entry.hovered) release(entry.hovered.overlay);
    entry.hovered = shown
      ? { mesh: shown.mesh, index: shown.index, overlay: rr.parts.depth(rr.parts.dress(overlay(rr.THREE, shown.mesh, shown.index, accentOf(rr), false), 'face-hover'), 'on') }
      : null;
  };

  // Draw (or clear) the selected face: its wash and border, and its analytic frame.
  const showSelected = (rr, face) => {
    const entry = entryOf(rr);
    if (entry.selected) {
      release(entry.selected.overlay);
      release(entry.selected.frame);
      entry.selected = null;
    }
    if (!face) return;
    const record = face.mesh.userData.roboRenderBrep;
    const data = record.faces[face.index];
    const frame = rr.parts.dress(faceFrame(rr.THREE, data));
    face.mesh.add(frame);
    if (sameFace(entry.hovered, face)) showHover(rr, null);
    entry.selected = {
      mesh: face.mesh, index: face.index, frame,
      overlay: rr.parts.depth(rr.parts.dress(overlay(rr.THREE, face.mesh, face.index, accentOf(rr), true), 'face-selection'), 'on'),
    };
  };

  on('asset.load', async (rr, e, next) => {
    const record = await next(e);
    const brep = e.asset.brep;
    if (!record || !brep || !brep.records) return record;
    // A drawn primitive keeps its glTF extensions in userData; its TM_brep_faces names the
    // faceIndices accessor, which is the record's own. The spec's record carries the analytic
    // faces; the face of each triangle is read from that accessor in the GLB. Every occurrence of
    // an instanced part binds to the one record of the primitive it draws.
    const gltf = record.capabilities && record.capabilities.gltf;
    const items = await Promise.all(brep.records.map(async item => (
      Object.freeze({ ...item, faceIndices: await gltf.accessor(item.accessor) }))));
    const byAccessor = new Map(items.map(item => [item.accessor, item]));
    const bound = new Set();
    const entry = entryOf(rr);
    (record.meshes || []).forEach(mesh => {
      const extension = mesh.userData.gltfExtensions && mesh.userData.gltfExtensions.TM_brep_faces;
      if (!extension) return;
      const item = byAccessor.get(extension.faceIndices);
      if (!item || triangleCount(mesh.geometry) !== item.faceIndices.length) {
        rr.diagnostic('BREP_FACES_INVALID', `${mesh.name || 'A mesh'} draws B-rep faces no record describes one to one.`, 'error');
        return;
      }
      bound.add(item);
      mesh.userData.roboRenderBrep = item;
      entry.pickables.push(mesh);
    });
    items.filter(item => !bound.has(item)).forEach(item => {
      rr.diagnostic('BREP_FACES_INVALID', `No drawn mesh carries the B-rep faces of ${item.meshName} primitive ${item.primitiveIndex}.`, 'error');
    });
    // capabilities.brep: the meshes that draw B-rep faces, and each one's record (meshName, faceIndices
    // per triangle, faces: the analytic record of each face, null for a free-form one).
    const meshes = entry.pickables.filter(mesh => record.meshes.includes(mesh));
    const recordOf = mesh => (meshes.includes(mesh) ? mesh.userData.roboRenderBrep : null);
    return { ...record, capabilities: { ...(record.capabilities || {}), brep: Object.freeze({ meshes, record: recordOf }) } };
  });

  // A face state value ({mesh: the B-rep record's mesh name, index: its B-rep face, body: the
  // drawn mesh's body target}) as a drawn face: the mesh `body` names, else the first that draws
  // that record (a value set without `body`).
  const resolveFace = (rr, value) => {
    if (!value) return null;
    const pickables = entryOf(rr).pickables;
    const named = item => item.userData.roboRenderBrep.meshName === value.mesh;
    const mesh = value.body
      ? rr.resolve(value.body).find(item => pickables.includes(item) && named(item))
      : pickables.find(named);
    return mesh && mesh.userData.roboRenderBrep.faces[value.index] ? { mesh, index: value.index } : null;
  };

  // Under the faces filter a pick names the analytic face under the pointer and no part; a click
  // on a triangle with no analytic face is a notice.
  on('pick', (rr, e, next) => {
    if (rr.state.get('selection', 'filter') !== 'faces' || !e.ray || (e.intent !== 'hover' && e.intent !== 'click')) return next(e);
    const found = faceUnder(rr, e.ray);
    if (e.intent === 'click' && found.unsupported !== undefined) {
      rr.diagnostic('FACE_NOT_ANALYTIC', `Triangle ${found.unsupported} has no supported analytic face.`);
    }
    const face = found.face && { ...found.face, name: found.face.mesh.userData.roboRenderBrep.meshName };
    return { hits: found.hits, target: null, face: face || null };
  });

  on('state.set', { domain: 'hover', key: 'face' }, (rr, e, next) => {
    const result = next(e);
    showHover(rr, resolveFace(rr, result.value));
    return result;
  });

  on('state.set', { domain: 'selection', key: 'face' }, (rr, e, next) => {
    const result = next(e);
    const face = resolveFace(rr, result.value);
    if (!sameFace(face, entryOf(rr).selected)) showSelected(rr, face);
    return result;
  });
}
