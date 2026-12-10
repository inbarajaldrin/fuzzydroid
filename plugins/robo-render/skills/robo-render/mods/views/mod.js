/*
 * Camera presets, fit-to-content, focus on a part, compare-view camera sync and the projection of
 * each view, all through camera.set and camera.create. Emits views.bounds (others may grow the
 * box) and views.stage (styles fit to it). Owns the spec key `views` (schema.json): the presets,
 * or `{projection, presets}` with a spec-level projection, listed as state camera/presets
 * ([{id, label, projection}]). The buttons that ask for a view live elsewhere (the toolbar, the
 * component tree, the navigation cube); they name an intent and this mod turns it into a pose:
 *   {reason: 'fit'}                       frame all the content
 *   {reason: 'focus', subject}            frame one target the way a fit frames the scene
 *   {reason: 'focus', target}             look at a point from the same direction and distance
 *   {reason: 'preset', subject}           a preset by id
 *   {reason, camera, target}              an explicit pose, as given
 * State camera/projection replaces the pane's camera with one of that projection.
 *
 * A preset is exact and computed once when applied: an explicit position, or an orbit at
 * azimuth/elevation whose distance frames a radius (dist = r / (fit * tan(fovMin / 2))); nothing
 * follows or re-zooms afterwards. An orthographic preset sits where the perspective one would and
 * shows `height` metres vertically, else r / fit across the narrower side (an orbit with `fit`),
 * else what the perspective view shows at the target. Zooming an orthographic view changes
 * camera.zoom, never the distance. Clip planes are the core's: each tick it fits them to what the
 * camera draws.
 *
 * How a fit frames the content is the spec's `views.fit.mode`: `outline` frames what the content
 * covers on screen from that view direction: the target and distance (or orthographic height) are
 * solved so the projected points of the content's hull fill the tighter side of the frame up to
 * the margin, centred both ways; `sphere` frames the content's bounding sphere. Either applies to
 * a Fit, the opening fit, an orbit preset that frames by `fit` and a focus on one part;
 * an explicit position, `distance` or `frameRadius` frames exactly as given. Framing looks at the
 * solid content the part model reports (rr.parts.content): a see-through part does not stretch it,
 * unless everything framed is see-through. Emits views.clip, whose result is the planes that cut
 * content out of framing: what lies behind any of them (three.js clipping-plane sides) is left out,
 * unless that is everything. Emits views.margins, whose
 * result asks for CSS pixels at the view's edges ({left, right, top, bottom}) that a fit, a focus
 * or an outline orbit preset keeps clear: the larger of left and right on both sides, and of top
 * and bottom, so the framing stays centred; at least a third of each side is left to frame in.
 *
 * Replacing the camera (state camera/projection, a preset of the other projection) keeps the view
 * direction, the orbit target and the apparent size at the target.
 * Reference: https://github.com/mrdoob/three.js
 */
const FIT_DIRECTION = [1.35, 0.92, 1.25];
const DEFAULT_FOV = 42;
// Framing when the spec names no `views.fit`: the one place this default lives.
const FIT = { mode: 'outline', margin: 0.08 };
// Hull of a large geometry: its extreme vertices along this many directions.
const HULL_DIRECTIONS = 256;
const HULL_ALL_BELOW = 2048;

function presetsOf(spec) {
  const views = spec.views;
  if (Array.isArray(views)) return views;
  return views && Array.isArray(views.presets) ? views.presets : [];
}

// The spec-level projection, or null when the spec names none.
function specProjection(spec) {
  const views = spec.views;
  return views && !Array.isArray(views) && views.projection ? views.projection : null;
}

function fitOf(spec) {
  const views = spec.views;
  const fit = views && !Array.isArray(views) && views.fit ? views.fit : {};
  return { mode: fit.mode || FIT.mode, margin: fit.margin === undefined ? FIT.margin : fit.margin };
}

function presetProjection(spec, preset) {
  return (preset && preset.projection) || specProjection(spec) || 'perspective';
}

// Indices of `count` points (coordinates from `x`, `y`, `z`) whose convex hull is theirs: all of
// them, or for many points the extreme one along each of a fixed spread of directions.
let spread = null;
function hullIndices(count, x, y, z) {
  if (count <= HULL_ALL_BELOW) return Array.from({ length: count }, (_, i) => i);
  if (!spread) {
    const golden = Math.PI * (3 - Math.sqrt(5));
    spread = new Float64Array(HULL_DIRECTIONS * 3);
    for (let k = 0; k < HULL_DIRECTIONS; k += 1) {
      const h = 1 - (2 * (k + 0.5)) / HULL_DIRECTIONS;
      const ring = Math.sqrt(1 - h * h);
      spread.set([Math.cos(golden * k) * ring, h, Math.sin(golden * k) * ring], k * 3);
    }
  }
  const best = new Int32Array(HULL_DIRECTIONS).fill(-1);
  const score = new Float64Array(HULL_DIRECTIONS).fill(-Infinity);
  for (let i = 0; i < count; i += 1) {
    const px = x(i), py = y(i), pz = z(i);
    for (let k = 0; k < HULL_DIRECTIONS; k += 1) {
      const value = px * spread[k * 3] + py * spread[k * 3 + 1] + pz * spread[k * 3 + 2];
      if (value > score[k]) { score[k] = value; best[k] = i; }
    }
  }
  return [...new Set(best)].filter(index => index >= 0).sort((a, b) => a - b);
}

// Points whose convex hull is the geometry's, or close to it for a large geometry. Local space, cached.
const hulls = new WeakMap();
function hullPoints(geometry) {
  const cached = hulls.get(geometry);
  if (cached) return cached;
  const position = geometry.attributes && geometry.attributes.position;
  const kept = position ? hullIndices(position.count, i => position.getX(i), i => position.getY(i), i => position.getZ(i)) : [];
  const points = new Float64Array(kept.length * 3);
  kept.forEach((index, n) => points.set([position.getX(index), position.getY(index), position.getZ(index)], n * 3));
  hulls.set(geometry, points);
  return points;
}

function pushCorners(points, box) {
  for (let i = 0; i < 8; i += 1) {
    points.push(i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z);
  }
}

function boxCorners(box) {
  const corners = [];
  pushCorners(corners, box);
  return corners;
}

// The 12 edges of a box whose corners are numbered as pushCorners numbers them.
const BOX_EDGES = [0, 1, 2, 3, 4, 5, 6, 7, 0, 2, 1, 3, 4, 6, 5, 7, 0, 4, 1, 5, 2, 6, 3, 7];

// What of one piece of framed content (a geometry in its world pose, or a box's corners) lies on
// the kept side of every plane: its kept vertices and the points where its edges (a mesh's
// triangle edges, a box's edges) cross one plane inside the others, reduced to their hull points
// and appended to `out` in world space.
function cutPiece(piece, planes, out) {
  let world = piece.corners;
  let edges = piece.corners ? BOX_EDGES : null;
  if (!piece.corners) {
    const position = piece.geometry.attributes.position;
    const m = piece.matrix.elements;
    world = new Float64Array(position.count * 3);
    for (let i = 0; i < position.count; i += 1) {
      const x = position.getX(i), y = position.getY(i), z = position.getZ(i);
      world[i * 3] = m[0] * x + m[4] * y + m[8] * z + m[12];
      world[i * 3 + 1] = m[1] * x + m[5] * y + m[9] * z + m[13];
      world[i * 3 + 2] = m[2] * x + m[6] * y + m[10] * z + m[14];
    }
    if (piece.triangles) {
      const index = piece.geometry.index;
      const count = index ? index.count : position.count;
      edges = new Uint32Array(Math.floor(count / 3) * 6);
      for (let t = 0; t + 2 < count; t += 3) {
        const a = index ? index.getX(t) : t;
        const b = index ? index.getX(t + 1) : t + 1;
        const c = index ? index.getX(t + 2) : t + 2;
        edges.set([a, b, b, c, c, a], t * 2);
      }
    }
  }
  const n = world.length / 3;
  const distance = new Float64Array(n * planes.length);
  const inside = new Uint8Array(n).fill(1);
  planes.forEach((plane, p) => {
    const { x, y, z } = plane.normal;
    for (let i = 0; i < n; i += 1) {
      const d = x * world[i * 3] + y * world[i * 3 + 1] + z * world[i * 3 + 2] + plane.constant;
      distance[p * n + i] = d;
      if (d < 0) inside[i] = 0;
    }
  });
  const found = [];
  for (let i = 0; i < n; i += 1) if (inside[i]) found.push(world[i * 3], world[i * 3 + 1], world[i * 3 + 2]);
  for (let e = 0; edges && e < edges.length; e += 2) {
    const a = edges[e], b = edges[e + 1];
    if (inside[a] && inside[b]) continue;
    planes.forEach((plane, p) => {
      const da = distance[p * n + a], db = distance[p * n + b];
      if ((da < 0) === (db < 0)) return;
      const t = da / (da - db);
      const x = world[a * 3] + (world[b * 3] - world[a * 3]) * t;
      const y = world[a * 3 + 1] + (world[b * 3 + 1] - world[a * 3 + 1]) * t;
      const z = world[a * 3 + 2] + (world[b * 3 + 2] - world[a * 3 + 2]) * t;
      const kept = planes.every((other, q) => q === p
        || other.normal.x * x + other.normal.y * y + other.normal.z * z + other.constant >= 0);
      if (kept) found.push(x, y, z);
    });
  }
  hullIndices(found.length / 3, i => found[i * 3], i => found[i * 3 + 1], i => found[i * 3 + 2])
    .forEach(i => out.push(found[i * 3], found[i * 3 + 1], found[i * 3 + 2]));
}

// Grow `bounds` by the content under `object` (rr.parts.content: what is shown, stage dressing
// left out, and with `solid` see-through parts and what hangs under them too). With `points`, also
// append that geometry's hull points in world space, in its current pose; with `pieces`, a record
// of each geometry in that pose, for cutPiece.
function expandByVisible(rr, bounds, object, points, solid = false, pieces = null) {
  const THREE = rr.THREE;
  const box = new THREE.Box3();
  if (rr.parts.shown(object)) object.updateWorldMatrix(true, false);
  rr.parts.content([object], { solid }).forEach(child => {
    child.updateWorldMatrix(false, false);
    const own = child.boundingBox !== undefined;
    if (own) {
      if (child.boundingBox === null) child.computeBoundingBox();
      box.copy(child.boundingBox);
    } else {
      if (child.geometry.boundingBox === null) child.geometry.computeBoundingBox();
      box.copy(child.geometry.boundingBox);
    }
    bounds.union(box.applyMatrix4(child.matrixWorld));
    if (pieces) {
      pieces.push(own || !child.geometry.attributes || !child.geometry.attributes.position
        ? { corners: boxCorners(box) }
        : { geometry: child.geometry, matrix: child.matrixWorld.clone(), triangles: Boolean(child.isMesh) });
    }
    if (!points) return;
    if (own) {
      pushCorners(points, box);
      return;
    }
    const local = hullPoints(child.geometry);
    const m = child.matrixWorld.elements;
    for (let i = 0; i < local.length; i += 3) {
      const x = local[i], y = local[i + 1], z = local[i + 2];
      points.push(
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
      );
    }
  });
  return bounds;
}

// Bounds of the shown geometry under `roots`: its solid parts, else (all of it see-through) all of it.
function framedBounds(rr, roots, points, pieces) {
  const start = points ? points.length : 0;
  const bounds = new rr.THREE.Box3();
  roots.forEach(object => expandByVisible(rr, bounds, object, points, true, pieces));
  if (!bounds.isEmpty()) return bounds;
  if (points) points.length = start;
  if (pieces) pieces.length = 0;
  roots.forEach(object => expandByVisible(rr, bounds, object, points, false, pieces));
  return bounds;
}

// The box a fit frames: the solid content, else (everything see-through) all of it. With
// `points`, also collects the world points whose outline a fit frames; a mod that grows the box
// directly rather than through `add` contributes its corners. With `pieces`, also records that
// content for cutPiece.
function contentBounds(rr, points, pieces = null) {
  const start = points ? points.length : 0;
  const solid = collectBounds(rr, points, true, pieces);
  if (!solid.isEmpty()) return solid;
  if (points) points.length = start;
  if (pieces) pieces.length = 0;
  return collectBounds(rr, points, false, pieces);
}

function collectBounds(rr, points, solid, pieces) {
  const THREE = rr.THREE;
  const bounds = new THREE.Box3();
  rr.scene.updateMatrixWorld(true);
  (rr.spec.assets || []).forEach(asset => {
    rr.resolve(asset.id).forEach(object => expandByVisible(rr, bounds, object, points, solid, pieces));
  });
  const reached = points || pieces ? bounds.clone() : null;
  rr.emit('views.bounds', {
    bounds,
    add: object => {
      if (reached) expandByVisible(rr, reached, object, null, solid);
      return expandByVisible(rr, bounds, object, points, solid, pieces);
    },
  });
  if (reached && !bounds.isEmpty()) {
    const slack = Math.max(bounds.getSize(new THREE.Vector3()).length(), 1e-9) * 1e-9;
    if (!reached.expandByScalar(slack).containsBox(bounds)) {
      if (points) pushCorners(points, bounds);
      if (pieces) pieces.push({ corners: boxCorners(bounds) });
    }
  }
  rr.scene.updateMatrixWorld(true);
  return bounds;
}

// What a fit, preset or focus frames of `bounds` (with `pieces` recording its content) once the
// planes views.clip answers with have cut it: the box of what they keep, with `points` from
// `start` on rewritten to its outline points. Uncut when no plane cuts or they cut everything away.
function cut(rr, bounds, pieces, points, start, input) {
  if (bounds.isEmpty()) return bounds;
  const answer = rr.emit('views.clip', input);
  const planes = (Array.isArray(answer) ? answer : []).filter(plane => plane && plane.isPlane);
  if (!planes.length) return bounds;
  const kept = [];
  pieces.forEach(piece => cutPiece(piece, planes, kept));
  if (!kept.length) return bounds;
  const box = new rr.THREE.Box3();
  const point = new rr.THREE.Vector3();
  for (let i = 0; i < kept.length; i += 3) box.expandByPoint(point.set(kept[i], kept[i + 1], kept[i + 2]));
  if (points) {
    points.length = start;
    kept.forEach(value => points.push(value));
  }
  return box;
}

// The content a fit or a preset frames, cut as views.clip says.
function fitBounds(rr, points, input) {
  const start = points ? points.length : 0;
  const pieces = [];
  return cut(rr, contentBounds(rr, points, pieces), pieces, points, start, input);
}

// The view of `points` from `direction` (unit, target to eye) whose outline fills `fill` of the
// tighter side of the middle `share` ([width, height] fractions) of a frame of `aspect` (width /
// height), centred both ways, with the target on the line of sight at the depth of `centre`. Perspective: each side plane of the frustum is pushed
// until it touches the points; the eye sits where the tighter pair meets and centres the other
// pair at that distance. Orthographic: the points' extent across the view. `fixedTarget` keeps
// the target and solves only the distance (or the height). Null when the view is degenerate.
function outlineView(THREE, points, { direction, up, projection, fill, aspect, fov, fixedTarget, centre, share = [1, 1] }) {
  if (points.length < 3) return null;
  const forward = direction.clone().negate();
  const right = new THREE.Vector3().crossVectors(forward, up);
  if (right.lengthSq() < 1e-12) return null;
  right.normalize();
  const upward = new THREE.Vector3().crossVectors(right, forward).normalize();
  const n = points.length / 3;
  const X = new Float64Array(n), Y = new Float64Array(n), Z = new Float64Array(n);
  let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity, minZ = Infinity, maxZ = -Infinity;
  for (let i = 0; i < n; i += 1) {
    const x = points[i * 3], y = points[i * 3 + 1], z = points[i * 3 + 2];
    X[i] = x * right.x + y * right.y + z * right.z;
    Y[i] = x * upward.x + y * upward.y + z * upward.z;
    Z[i] = x * forward.x + y * forward.y + z * forward.z;
    minX = Math.min(minX, X[i]); maxX = Math.max(maxX, X[i]);
    minY = Math.min(minY, Y[i]); maxY = Math.max(maxY, Y[i]);
    minZ = Math.min(minZ, Z[i]); maxZ = Math.max(maxZ, Z[i]);
  }
  const world = (x, y, z) => new THREE.Vector3().addScaledVector(right, x).addScaledVector(upward, y).addScaledVector(forward, z);
  const span = Math.max(maxX - minX, maxY - minY, maxZ - minZ, 1e-9);
  const depth = centre ? centre.dot(forward) : (minZ + maxZ) / 2;
  if (projection === 'orthographic') {
    let cx = (minX + maxX) / 2;
    let cy = (minY + maxY) / 2;
    if (fixedTarget) {
      cx = fixedTarget.dot(right);
      cy = fixedTarget.dot(upward);
    }
    const halfX = Math.max(maxX - cx, cx - minX);
    const halfY = Math.max(maxY - cy, cy - minY);
    const halfHeight = Math.max(halfY / share[1], halfX / (aspect * share[0]), span * 1e-6) / fill;
    return { target: fixedTarget ? fixedTarget.clone() : world(cx, cy, depth), halfHeight };
  }
  const ty = Math.tan(THREE.MathUtils.degToRad(fov) / 2) * fill * share[1];
  const tx = Math.tan(THREE.MathUtils.degToRad(fov) / 2) * fill * aspect * share[0];
  if (fixedTarget) {
    const cx = fixedTarget.dot(right), cy = fixedTarget.dot(upward), cz = fixedTarget.dot(forward);
    let back = span * 1e-3;
    for (let i = 0; i < n; i += 1) {
      back = Math.max(back, Math.max(Math.abs(X[i] - cx) / tx, Math.abs(Y[i] - cy) / ty) - (Z[i] - cz));
    }
    return { target: fixedTarget.clone(), position: fixedTarget.clone().addScaledVector(forward, -back) };
  }
  // A side plane through an eye at (c, e) along one screen axis, with slope t, touches the points
  // when c - t e = max(V - t Z) (one side) and -c - t e = max(-V - t Z) (the other).
  const sides = (V, t) => {
    let a = -Infinity, b = -Infinity;
    for (let i = 0; i < n; i += 1) {
      a = Math.max(a, V[i] - t * Z[i]);
      b = Math.max(b, -V[i] - t * Z[i]);
    }
    return [a, b];
  };
  const [ax, bx] = sides(X, tx);
  const [ay, by] = sides(Y, ty);
  const eye = Math.min(-(ax + bx) / (2 * tx), -(ay + by) / (2 * ty));
  // At that eye depth, the slope at which both sides of an axis touch gives its centre.
  const centred = (V, limit) => {
    let low = 0, high = limit;
    for (let k = 0; k < 60; k += 1) {
      const middle = (low + high) / 2;
      const [a, b] = sides(V, middle);
      if (a + b + 2 * middle * eye <= 0) high = middle; else low = middle;
    }
    const [a, b] = sides(V, high);
    return (a - b) / 2;
  };
  const eyeX = centred(X, tx);
  const eyeY = centred(Y, ty);
  return { position: world(eyeX, eyeY, eye), target: world(eyeX, eyeY, Math.max(depth, eye + span * 1e-3)) };
}

// The share of the view's width and height a framing may fill once the margins views.margins
// asks for are kept clear on both sides; never less than a third.
function shareOf(rr, input) {
  const canvas = rr.canvas;
  const width = canvas ? canvas.clientWidth : 0;
  const height = canvas ? canvas.clientHeight : 0;
  if (!width || !height) return [1, 1];
  const answer = rr.emit('views.margins', { reason: input.reason, subject: input.subject || null, viewport: { width, height } }) || {};
  const px = key => Math.max(Number(answer[key]) || 0, 0);
  const x = Math.max(px('left'), px('right'));
  const y = Math.max(px('top'), px('bottom'));
  return [Math.max(1 - 2 * x / width, 1 / 3), Math.max(1 - 2 * y / height, 1 / 3)];
}

function stage(rr, bounds) {
  const sphere = bounds.getBoundingSphere(new rr.THREE.Sphere());
  rr.emit('views.stage', { bounds, center: sphere.center.clone(), radius: Math.max(sphere.radius, 1e-7) });
}

function projectionOf(camera) {
  if (!camera) return null;
  if (camera.isOrthographicCamera) return 'orthographic';
  if (camera.isPerspectiveCamera) return 'perspective';
  return camera.type || 'custom';
}

// Width / height of the pane, whatever the camera.
function aspectOf(camera) {
  if (camera.isOrthographicCamera) return (camera.right - camera.left) / Math.max(camera.top - camera.bottom, 1e-12);
  return camera.aspect || 1;
}

// Projection-appropriate camera fields: `halfHeight` metres visible above the target when orthographic.
function viewFields(projection, halfHeight) {
  if (projection !== 'orthographic') return { projection };
  return { projection, top: halfHeight, bottom: -halfHeight, zoom: 1 };
}

export function register(on, viewer) {
  const compare = viewer.spec.lens === 'compare';
  let syncing = false;
  // Panes sync only once every pane has its opening view, so loading never overwrites one. With
  // sync on, the panes then open on one shared view: the first pane's preset, else a fit to every
  // pane's content together.
  let live = false;
  // Per pane: the last perspective field of view (an orthographic view turns back into it).
  const memory = new WeakMap();
  const followers = new WeakMap();
  const remember = rr => {
    if (!memory.has(rr)) memory.set(rr, { fov: DEFAULT_FOV });
    return memory.get(rr);
  };

  // A fit from the fixed fit direction: the bounding sphere, padded, or with `points` (outline
  // mode) their outline at the spec's margin, inside what views.margins leaves of the view.
  function framing(rr, bounds, padding, points, input) {
    const THREE = rr.THREE;
    const sphere = bounds.getBoundingSphere(new THREE.Sphere());
    const radius = Math.max(sphere.radius, 1e-7);
    const camera = rr.camera;
    const aspect = aspectOf(camera);
    const fov = camera.isPerspectiveCamera ? camera.fov : remember(rr).fov;
    const share = shareOf(rr, input);
    // The sphere fits the middle of the view: a narrower field of view and aspect.
    const shareFov = 2 * Math.atan(Math.tan(THREE.MathUtils.degToRad(fov) / 2) * share[1]);
    const sphereDistance = rr.track.frameDistance(radius, shareFov, aspect * share[0] / share[1], padding);
    const direction = new THREE.Vector3().fromArray(FIT_DIRECTION).normalize();
    const projection = camera.isOrthographicCamera ? 'orthographic' : 'perspective';
    // Orthographic: the sphere's silhouette, padded, across the narrower side.
    let halfHeight = radius * padding / Math.min(share[1], aspect * share[0]);
    let target = sphere.center.clone();
    let position = sphere.center.clone().addScaledVector(direction, sphereDistance);
    const outline = points && outlineView(THREE, points, {
      direction, up: new THREE.Vector3(0, 1, 0), projection, fill: 1 - 2 * fitOf(rr.spec).margin, aspect, fov, centre: sphere.center, share,
    });
    if (outline) {
      target = outline.target;
      if (outline.position) position = outline.position;
      else {
        halfHeight = outline.halfHeight;
        position = target.clone().addScaledVector(direction, sphereDistance);
      }
    }
    return { camera: { position, ...viewFields(projection, halfHeight) }, target };
  }

  // The world points an outline fit frames, or null when fits frame the bounding sphere.
  function outlinePoints(rr) {
    return fitOf(rr.spec).mode === 'outline' ? [] : null;
  }

  // The full camera for a preset. Fields the input already states (a mod above may have rewritten
  // them) win over the preset's.
  function presetView(rr, preset, e) {
    const THREE = rr.THREE;
    const given = e.camera || {};
    const projection = given.projection || presetProjection(rr.spec, preset);
    const up = new THREE.Vector3().fromArray(preset.up || [0, 1, 0]);
    if (up.lengthSq() < 1e-12) up.set(0, 1, 0);
    const fov = given.fov || preset.fov || DEFAULT_FOV;
    const camera = { ...given, fov, up: up.normalize().toArray(), projection };
    const aspect = preset.aspect || aspectOf(rr.camera);
    const vertical = THREE.MathUtils.degToRad(fov);
    const orthographic = projection === 'orthographic';
    if (!preset.orbit || camera.position) {
      const position = camera.position || preset.position;
      const target = e.target || preset.target || [0, 0, 0];
      if (!orthographic) return { camera: { ...camera, position }, target };
      const eye = new THREE.Vector3().fromArray(position);
      const centre = new THREE.Vector3().fromArray(target);
      const halfHeight = preset.height ? preset.height / 2 : eye.distanceTo(centre) * Math.tan(vertical / 2);
      return { camera: { ...camera, position, ...viewFields(projection, halfHeight) }, target };
    }
    const orbit = preset.orbit;
    const byOutline = !orbit.distance && !orbit.frameRadius && fitOf(rr.spec).mode === 'outline';
    const points = byOutline ? [] : null;
    const bounds = fitBounds(rr, points, { reason: 'preset', subject: preset.id });
    const sphere = bounds.isEmpty() ? null : bounds.getBoundingSphere(new THREE.Sphere());
    const radius = orbit.frameRadius || (sphere ? Math.max(sphere.radius, 1e-7) : 1);
    const fixed = e.target || preset.target;
    let centre = new THREE.Vector3();
    if (fixed) centre.fromArray(fixed);
    else if (sphere) centre.copy(sphere.center);
    const horizontal = 2 * Math.atan(Math.tan(vertical / 2) * aspect);
    const fit = orbit.fit || 0.8;
    let distance = orbit.distance || radius / (fit * Math.tan(Math.min(vertical, horizontal) / 2));
    const azimuth = THREE.MathUtils.degToRad(orbit.azimuth);
    const elevation = THREE.MathUtils.degToRad(orbit.elevation);
    // Y-up: azimuth 0 looks from +X, positive azimuth turns toward -Z (counterclockwise from above).
    const direction = new THREE.Vector3(
      Math.cos(elevation) * Math.cos(azimuth), Math.sin(elevation), -Math.cos(elevation) * Math.sin(azimuth),
    );
    let position = centre.clone().addScaledVector(direction, distance);
    let halfHeight = distance * Math.tan(vertical / 2);
    if (preset.height) halfHeight = preset.height / 2;
    else if (!orbit.distance) halfHeight = radius / fit / Math.min(aspect, 1);
    // Outline mode: the outline fills `fit` of the tighter side of the frame.
    const outline = byOutline && sphere && outlineView(THREE, points, {
      direction, up, projection, fill: fit, aspect, fov,
      fixedTarget: fixed ? centre.clone() : null, centre: sphere.center, share: shareOf(rr, { reason: 'preset', subject: preset.id }),
    });
    if (outline) {
      centre = outline.target;
      if (outline.position) {
        position = outline.position;
        distance = position.distanceTo(centre);
      } else {
        if (!preset.height) halfHeight = outline.halfHeight;
        position = centre.clone().addScaledVector(direction, distance);
      }
    }
    return {
      camera: { ...camera, position: position.toArray(), ...viewFields(projection, halfHeight) },
      target: centre.toArray(),
    };
  }

  // Everything camera.set commits, so a synced pane matches its source exactly.
  function snapshot(camera) {
    const base = {
      position: camera.position.toArray(), quaternion: camera.quaternion.toArray(), up: camera.up.toArray(),
      near: camera.near, far: camera.far, zoom: camera.zoom,
    };
    if (camera.isOrthographicCamera) return { ...base, projection: 'orthographic', top: camera.top, bottom: camera.bottom };
    return { ...base, projection: 'perspective', fov: camera.fov };
  }

  // A replacement camera shows what the one it replaces showed: same eye direction and orbit
  // target, same height of view at the target.
  function carryView(rr, previous, camera) {
    const THREE = rr.THREE;
    const state = remember(rr);
    const target = rr.controls ? rr.controls.target.clone() : new THREE.Vector3();
    const offset = previous.position.clone().sub(target);
    const distance = Math.max(offset.length(), 1e-9);
    const direction = offset.divideScalar(distance);
    const zoom = previous.zoom || 1;
    const halfHeight = previous.isOrthographicCamera
      ? (previous.top - previous.bottom) / 2 / zoom
      : distance * Math.tan(THREE.MathUtils.degToRad(previous.fov) / 2) / zoom;
    if (previous.isPerspectiveCamera) state.fov = previous.fov;
    if (camera.isOrthographicCamera) {
      const aspect = aspectOf(previous);
      camera.top = halfHeight;
      camera.bottom = -halfHeight;
      camera.left = -halfHeight * aspect;
      camera.right = halfHeight * aspect;
      camera.zoom = 1;
    } else if (camera.isPerspectiveCamera) {
      camera.fov = state.fov;
      camera.zoom = 1;
      const away = halfHeight / Math.tan(THREE.MathUtils.degToRad(state.fov) / 2);
      camera.position.copy(target).addScaledVector(direction, away);
    }
    camera.updateProjectionMatrix();
  }

  // State camera/projection replaces the pane's camera with one of that projection (camera.create,
  // reason replace) and stores the projection the pane's camera then has.
  on('state.set', { domain: 'camera', key: 'projection' }, (rr, e, next) => {
    const camera = rr.camera;
    if (camera && String(e.value) !== projectionOf(camera)) {
      rr.emit('camera.create', { projection: String(e.value), aspect: aspectOf(camera), reason: 'replace', previous: camera });
    }
    return next({ ...e, value: projectionOf(rr.camera) });
  });

  // The opening camera has the opening view's projection: the first preset's, else the spec's.
  on('camera.create', (rr, e, next) => {
    if (e.reason === 'initial') {
      const preset = presetsOf(rr.spec)[0];
      const named = (preset && preset.projection) || specProjection(rr.spec);
      return next(named ? { ...e, projection: named } : e);
    }
    const camera = next(e);
    if (e.reason === 'replace' && e.previous && camera && camera !== e.previous) carryView(rr, e.previous, camera);
    return camera;
  });

  on('ready', async (rr, e, next) => {
    await next(e);
    const panes = rr.panes;
    if (compare && panes.length > 1 && viewer.state.get('compare', 'sync') !== false) {
      const first = panes[0];
      if (presetsOf(first.spec).length) {
        panes.slice(1).forEach(other => other.emit('camera.set', {
          camera: snapshot(first.camera), target: first.controls.target.toArray(),
          reason: 'sync', sourcePaneId: first.pane.id, subject: null,
        }));
      } else {
        const bounds = new rr.THREE.Box3();
        const points = outlinePoints(first);
        panes.forEach(pane => bounds.union(fitBounds(pane, points, { reason: 'fit', subject: null })));
        if (!bounds.isEmpty()) {
          panes.forEach(pane => pane.emit('camera.set', {
            ...framing(pane, bounds, 1.2, points, { reason: 'fit', subject: null }), reason: 'fit', sourcePaneId: pane.pane.id, subject: null,
          }));
        }
      }
    }
    live = true;
  });

  on('camera.set', (rr, e, next) => {
    const result = route(rr, e, next);
    const camera = result && result.camera;
    if (camera && camera.fov && camera.projection !== 'orthographic') remember(rr).fov = camera.fov;
    return result;
  });

  function route(rr, e, next) {
    if (e.reason === 'preset') {
      const preset = presetsOf(rr.spec).find(item => item.id === e.subject);
      const input = preset ? { ...e, ...presetView(rr, preset, e) } : e;
      if (e.initial && input.camera) {
        const bounds = contentBounds(rr);
        if (!bounds.isEmpty()) stage(rr, bounds);
      }
      return next(input);
    }
    if (e.camera) return next(e);
    if (e.reason === 'fit') {
      // The stage fits all the content; the view frames what a cut keeps of it.
      const points = outlinePoints(rr);
      const pieces = [];
      const bounds = contentBounds(rr, points, pieces);
      if (bounds.isEmpty()) return next(e);
      stage(rr, bounds);
      const framed = cut(rr, bounds, pieces, points, 0, { reason: 'fit', subject: null });
      return next({ ...e, ...framing(rr, framed, 1.2, points, e) });
    }
    if (e.reason === 'focus') {
      // A focus frames the part the way a fit frames the scene, in the same mode.
      const points = outlinePoints(rr);
      const pieces = [];
      const bounds = e.subject ? framedBounds(rr, rr.resolve(e.subject), points, pieces) : new rr.THREE.Box3();
      if (!bounds.isEmpty()) {
        const framed = cut(rr, bounds, pieces, points, 0, { reason: 'focus', subject: e.subject });
        return next({ ...e, ...framing(rr, framed, 1.32, points, e) });
      }
      // A focus on a point (a `target` and nothing to frame): look at it from the same direction
      // and distance.
      if (e.target && rr.controls) {
        const target = Array.isArray(e.target) ? new rr.THREE.Vector3().fromArray(e.target) : e.target.clone();
        const position = target.clone().add(rr.camera.position.clone().sub(rr.controls.target));
        return next({ ...e, camera: { position: position.toArray() }, target: target.toArray() });
      }
    }
    return next(e);
  }

  // A compare pane that changes projection takes the others with it.
  on('camera.replaced', (rr, e, next) => {
    const result = next(e);
    const follow = followers.get(rr);
    if (follow) follow();
    return result;
  });

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    // The presets a camera.set preset may name, for whatever lists or picks them.
    rr.state.set('camera', 'presets', presetsOf(rr.spec).map(preset => ({
      id: preset.id, label: preset.label || preset.id, projection: presetProjection(rr.spec, preset),
    })));
    if (compare) {
      const follow = () => {
        if (!live || syncing || viewer.state.get('compare', 'sync') === false) return;
        syncing = true;
        try {
          rr.panes.filter(other => other.pane.id !== rr.pane.id).forEach(other => other.emit('camera.set', {
            camera: snapshot(rr.camera),
            target: rr.controls.target.toArray(), reason: 'sync', sourcePaneId: rr.pane.id, subject: null,
          }));
        } finally {
          syncing = false;
        }
      };
      rr.controls.addEventListener('change', follow);
      followers.set(rr, follow);
    }
    return scene;
  });

  // The compare view's Comparison panel lives at viewer scope, under the controls slot.
  on('ui.render', { slot: 'controls' }, (rr, e, next) => {
    const result = next(e);
    if (compare) {
      rr.state.set('compare', 'sync', true);
      rr.ui.mount('comparison', {
        title: 'Comparison', order: 1000, model: { sync: true },
        actions: { setSync: value => rr.state.set('compare', 'sync', Boolean(value)) },
      });
    }
    return result;
  });

  on('ui.render', { slot: 'panel:comparison' }, (rr, e, next) => {
    next(e);
    const label = document.createElement('label');
    label.className = 'toggle-row';
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.checked = e.model.sync;
    checkbox.addEventListener('change', () => e.actions.setSync(checkbox.checked));
    label.append(checkbox, document.createTextNode('Synchronize views'));
    e.mount.append(label);
    return { update(model) { checkbox.checked = model.sync; } };
  });
}
