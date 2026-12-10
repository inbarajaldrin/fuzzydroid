/*
 * Section: one live cut plane n·x = offset. Every part material is clipped (whatever mod made
 * it), cut parts are filled with solid caps (stencil caps: back faces count up, front faces count
 * down, a plane drawn where the count is non-zero) in each part's own hue, shifted in CIELAB
 * lightness away from the part's (darker on a light part, lighter on a dark one) and hatched
 * unless `capHatch` is false, so cut faces read on a one-colour assembly; or all in one
 * `capColor`. A handle on the plane drags it along its normal, and a Section panel picks the
 * axis, offset, side and caps.
 * State lives in state domain 'section' (keys enabled, caps, handle, normal, offset), so any mod
 * may drive the cut; every change is announced as section.change.
 * Picks ignore the cut-away half, and a click on a cap picks the part it belongs to. While the
 * cut is on, framing (views.clip) leaves the cut-away half out, so the kept part sits centred.
 * Faces that lie in the cut plane (a CAD model's are often at round offsets the slider lands on)
 * would be clipped pixel by pixel by rounding noise, so parts are clipped a hair (CLIP_BIAS of
 * the view distance) inside the kept half. Caps declare the depth role `on` (rr.parts.depth), so
 * they win every depth tie with a face lying in the plane; the plane's tinted sheet and border
 * declare `below`, so a cap always hides them; the handle is `over`, drawn above everything.
 * Reference: https://threejs.org/examples/#webgl_clipping_stencil
 */
const AXES = { X: [1, 0, 0], Y: [0, 1, 0], Z: [0, 0, 1] };
const KEEP_ALL = 1e6;   // plane constant that keeps everything while the cut is off
// Each cap colour draws its stencil counters, then its cap (renderOrder), after the opaque parts
// (renderOrder 0) and before transparent ones.
const CAP_ORDER = 900;
const HANDLE_PX = 70;   // on-screen length of the drag handle
const PLANE_FILL = 0.12; // opacity of the tinted sheet that shows where the cut plane lies
// Parts are clipped this fraction of the view distance (camera to plane, plus the content's
// radius) inside the kept half: far above the shader's rounding noise (~1e-7 of the view
// distance), far below a pixel. A face lying exactly in the requested plane is then cut away
// whole, in every pixel and in the shadow maps, instead of a speckle of clipped and kept pixels.
const CLIP_BIAS = 1e-5;
// A cap's CIELAB lightness differs from its part's by this much (darker on a light part, lighter
// on a dark one), so a cut face reads even where every part shares one colour.
const CAP_CONTRAST = 30;
// Hatch (on unless capHatch is false): line pitch and width in CSS pixels, and how much a line darkens the cap.
const HATCH_PX = 7;
const HATCH_LINE_PX = 1.25;
const HATCH_SHADE = 0.72;

// Linear sRGB (three.js's working colour space) <-> CIELAB (D65), for shifting a colour's
// perceptual lightness and keeping its hue.
const D65 = [0.95047, 1, 1.08883];
function toLab(color) {
  const { r, g, b } = color;
  const xyz = [
    0.4124 * r + 0.3576 * g + 0.1805 * b,
    0.2126 * r + 0.7152 * g + 0.0722 * b,
    0.0193 * r + 0.1192 * g + 0.9505 * b,
  ].map((value, i) => value / D65[i]);
  const f = t => (t > (6 / 29) ** 3 ? Math.cbrt(t) : t / (3 * (6 / 29) ** 2) + 4 / 29);
  const [fx, fy, fz] = xyz.map(f);
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
}
function fromLab(THREE, [L, a, b]) {
  const fy = (L + 16) / 116;
  const inverse = t => (t > 6 / 29 ? t ** 3 : 3 * (6 / 29) ** 2 * (t - 4 / 29));
  const [x, y, z] = [fy + a / 500, fy, fy - b / 200].map(inverse).map((value, i) => value * D65[i]);
  const linear = [
    3.2406 * x - 1.5372 * y - 0.4986 * z,
    -0.9689 * x + 1.8758 * y + 0.0415 * z,
    0.0557 * x - 0.2040 * y + 1.0570 * z,
  ].map(c => THREE.MathUtils.clamp(c, 0, 1));
  return new THREE.Color(linear[0], linear[1], linear[2]);   // linear working colour space
}

// A part's cap colour: its own hue, CAP_CONTRAST lighter or darker in perceptual lightness.
function capShade(THREE, color, contrast) {
  const [L, a, b] = toLab(color);
  const capL = L >= 50 ? Math.max(L - contrast, 4) : Math.min(L + contrast, 96);
  return fromLab(THREE, [capL, a, b]);
}

function firstMaterial(mesh) {
  return Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
}

function materialsOf(mesh) {
  return Array.isArray(mesh.material) ? mesh.material : [mesh.material];
}

function clippedAway(mesh, point) {
  const material = firstMaterial(mesh);
  const planes = material && material.clippingPlanes;
  if (!planes || !planes.length) return false;
  const outside = planes.map(plane => plane.distanceToPoint(point) < 0);
  return material.clipIntersection ? outside.every(Boolean) : outside.some(Boolean);
}

function round(value) {
  return Math.round(value * 1e6) / 1e6;
}

class Section {
  constructor(rr, config, stencil) {
    const THREE = rr.THREE;
    this.rr = rr;
    this.THREE = THREE;
    this.stencil = stencil;
    this.normal = new THREE.Vector3(0, 0, 1);
    if (config && config.normal) {
      const normal = new THREE.Vector3().fromArray(config.normal);
      if (normal.lengthSq() > 1e-12) this.normal.copy(normal.normalize());
      else rr.diagnostic('SECTION_NORMAL_INVALID', 'section.normal has zero length; cutting along +Z instead.');
    }
    this.offset = config && typeof config.offset === 'number' ? config.offset : null;
    this.enabled = !config || config.enabled !== false;
    this.caps = !config || config.caps !== false;
    this.handleShown = !config || config.handle !== false;
    this.capColor = config && config.capColor ? new THREE.Color(config.capColor) : null;
    this.capContrast = config && typeof config.capContrast === 'number' ? config.capContrast : CAP_CONTRAST;
    this.capHatch = !config || config.capHatch !== false;
    this.hatchPitch = { value: HATCH_PX };
    this.hatchLine = { value: HATCH_LINE_PX };
    // three.js keeps the side a clipping plane's normal points to; the spec's normal points at
    // the half that is cut away.
    this.plane = new THREE.Plane(this.normal.clone().negate(), KEEP_ALL);
    this.bias = 0;   // how far inside the kept half parts are clipped (metres); set per frame
    this.tracked = new Set();
    this.groups = new Map();
    this.root = new THREE.Group();
    this.root.name = 'section';
    this.ready = false;
  }

  // -------------------------------------------- materials and caps

  clip(material) {
    const planes = (material.clippingPlanes || []).filter(plane => plane !== this.plane);
    material.clippingPlanes = planes.concat(this.plane);
    material.clipShadows = true;
  }

  capGroup(color) {
    const THREE = this.THREE;
    const key = color.getHexString();
    if (this.groups.has(key)) return this.groups.get(key);
    const order = CAP_ORDER + this.groups.size * 3;
    const counter = (side, op) => new THREE.MeshBasicMaterial({
      side, colorWrite: false, depthWrite: false, depthTest: false,
      stencilWrite: true, stencilFunc: THREE.AlwaysStencilFunc,
      stencilFail: op, stencilZFail: op, stencilZPass: op, clippingPlanes: [this.plane],
    });
    const capMaterial = new THREE.MeshStandardMaterial({
      color, roughness: 0.9, metalness: 0, side: THREE.DoubleSide,
      stencilWrite: true, stencilRef: 0, stencilFunc: THREE.NotEqualStencilFunc,
      stencilFail: THREE.ReplaceStencilOp, stencilZFail: THREE.ReplaceStencilOp, stencilZPass: THREE.ReplaceStencilOp,
    });
    if (this.capHatch) {
      // 45° hatch lines at a fixed pitch on screen, a shade darker than the cap.
      capMaterial.onBeforeCompile = shader => {
        shader.uniforms.hatchPitch = this.hatchPitch;
        shader.uniforms.hatchLine = this.hatchLine;
        shader.fragmentShader = `uniform float hatchPitch;\nuniform float hatchLine;\n${shader.fragmentShader}`.replace(
          '#include <dithering_fragment>',
          `#include <dithering_fragment>\n\tif ( mod( gl_FragCoord.x + gl_FragCoord.y, hatchPitch ) < hatchLine ) gl_FragColor.rgb *= ${HATCH_SHADE.toFixed(2)};`,
        );
      };
      capMaterial.customProgramCacheKey = () => 'robo-render-section-hatch';
    }
    const quad = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), capMaterial);
    quad.name = `section-cap-${key}`;
    quad.renderOrder = order + 1;
    quad.frustumCulled = false;
    this.rr.parts.name(quad, 'section-cap');
    this.rr.parts.depth(quad, 'on');   // a cap wins every depth tie with a face lying in the plane
    this.root.add(quad);
    const group = {
      color, quad, order, helpers: [],
      back: counter(THREE.BackSide, THREE.IncrementWrapStencilOp),
      front: counter(THREE.FrontSide, THREE.DecrementWrapStencilOp),
    };
    this.groups.set(key, group);
    return group;
  }

  buildCaps() {
    const THREE = this.THREE;
    const parts = this.rr.parts;
    this.tracked.forEach(mesh => {
      // Solid parts only: no collider, no translucent part (it writes no depth).
      if (!mesh.geometry || mesh.isInstancedMesh || mesh.isSkinnedMesh || parts.kind(mesh) !== 'part' || parts.translucent(mesh)) return;
      const material = firstMaterial(mesh);
      if (!material || material.wireframe) return;
      // The part's own base colour (before any hover or highlight tint), shifted in lightness.
      const base = parts.color(material);
      const color = this.capColor || (base ? capShade(THREE, base, this.capContrast) : new THREE.Color(0x888888));
      const group = this.capGroup(color);
      const helper = counterMaterial => {
        const copy = new THREE.Mesh(mesh.geometry, counterMaterial);
        copy.matrixAutoUpdate = false;
        copy.frustumCulled = false;
        copy.renderOrder = group.order;
        copy.onBeforeRender = () => { copy.matrixWorld.copy(mesh.matrixWorld); };
        this.root.add(copy);
        return copy;
      };
      group.helpers.push({ mesh, back: helper(group.back), front: helper(group.front) });
    });
  }

  // -------------------------------------------- the plane, its handle and bounds

  // Everything shown, see-through parts included: the plane spans it and the slider reaches across it.
  contentBounds() {
    const THREE = this.THREE;
    this.rr.scene.updateMatrixWorld(true);
    const bounds = this.rr.parts.bounds();
    if (bounds.isEmpty()) bounds.setFromCenterAndSize(new THREE.Vector3(), new THREE.Vector3(1, 1, 1));
    this.bounds = bounds;
    this.sphere = bounds.getBoundingSphere(new THREE.Sphere());
    this.sphere.radius = Math.max(this.sphere.radius, 1e-6);
  }

  range() {
    const { min, max } = this.bounds;
    const values = [];
    for (let i = 0; i < 8; i += 1) {
      values.push(this.normal.x * (i & 1 ? max.x : min.x) + this.normal.y * (i & 2 ? max.y : min.y) + this.normal.z * (i & 4 ? max.z : min.z));
    }
    const pad = this.sphere.radius * 0.02;
    return [round(Math.min(...values) - pad), round(Math.max(...values) + pad)];
  }

  centreOffset() {
    return round(this.normal.dot(this.sphere.center));
  }

  // The point of the plane nearest the content's centre.
  planePoint(out) {
    return out.copy(this.sphere.center).addScaledVector(this.normal, this.offset - this.normal.dot(this.sphere.center));
  }

  buildHandle() {
    const THREE = this.THREE;
    const accent = this.rr.ui.theme.get('sceneAccent');
    if (accent === undefined) throw new Error("the pane's style sets no sceneAccent token");
    this.accent = new THREE.Color(accent);
    const corners = [[-0.5, -0.5, 0], [0.5, -0.5, 0], [0.5, 0.5, 0], [-0.5, 0.5, 0]].flat();
    const outlineGeometry = new THREE.BufferGeometry();
    outlineGeometry.setAttribute('position', new THREE.Float32BufferAttribute(corners, 3));
    this.outline = new THREE.LineLoop(outlineGeometry, new THREE.LineBasicMaterial({ color: this.accent, transparent: true, opacity: 0.7, depthWrite: false }));
    // A light tinted sheet inside the border, so the plane reads as a surface and not just a frame.
    // It writes no depth, so parts behind it stay visible, and it is not a pick target. Caps lie in
    // the same plane: the sheet and its border are `below` them, so every cap hides them.
    const fill = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({
      color: this.accent, transparent: true, opacity: PLANE_FILL, side: THREE.DoubleSide, depthWrite: false,
    }));
    fill.name = 'section-plane-fill';
    fill.raycast = () => {};
    this.outline.add(fill);
    this.outline.name = 'section-plane-border';
    this.rr.parts.dress(this.outline);
    this.rr.parts.name(fill, 'section-plane');
    this.rr.parts.depth(this.outline, 'below');
    const look = new THREE.MeshBasicMaterial({ color: this.accent, transparent: true, opacity: 0.95 });
    this.handleMaterial = look;
    const shaft = new THREE.Mesh(new THREE.CylinderGeometry(0.03, 0.03, 0.72, 12), look);
    shaft.position.y = 0.36;
    const head = new THREE.Mesh(new THREE.ConeGeometry(0.1, 0.28, 20), look);
    head.position.y = 0.86;
    const base = new THREE.Mesh(new THREE.SphereGeometry(0.075, 16, 12), look);
    const grab = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.18, 1.1, 8), new THREE.MeshBasicMaterial({ visible: false }));
    grab.position.y = 0.5;
    this.handle = new THREE.Group();
    this.handle.name = 'section-handle';
    this.handle.add(shaft, head, base, grab);
    this.rr.parts.dress(this.handle, 'section-handle');
    this.rr.parts.depth(this.handle, 'over');   // the handle draws over everything, so it is always there to grab
    this.root.add(this.outline, this.handle);
  }

  place() {
    const THREE = this.THREE;
    this.plane.normal.copy(this.normal).negate();
    this.plane.constant = this.enabled ? this.offset - this.bias : KEEP_ALL;
    const centre = this.planePoint(new THREE.Vector3());
    const turn = new THREE.Quaternion().setFromUnitVectors(new THREE.Vector3(0, 0, 1), this.normal);
    const size = this.sphere.radius * 2.3;
    const frame = this.sphere.radius * 2;
    this.groups.forEach(group => {
      group.quad.position.copy(centre);
      group.quad.quaternion.copy(turn);
      group.quad.scale.setScalar(size);
    });
    if (this.outline) {
      this.outline.position.copy(centre);
      this.outline.quaternion.copy(turn);
      this.outline.scale.setScalar(frame);
      this.handle.position.copy(centre);
      this.handle.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), this.normal);
    }
  }

  // Per frame: caps follow their part's visibility, the hatch and the handle keep their on-screen size.
  sync(camera, viewport, renderer) {
    const caps = this.enabled && this.caps && this.stencil;
    const reach = camera.position.distanceTo(this.planePoint(new this.THREE.Vector3())) + this.sphere.radius;
    this.bias = CLIP_BIAS * reach;
    if (this.enabled) this.plane.constant = this.offset - this.bias;
    const ratio = renderer && renderer.getPixelRatio ? renderer.getPixelRatio() : 1;
    this.hatchPitch.value = HATCH_PX * ratio;
    this.hatchLine.value = HATCH_LINE_PX * ratio;
    this.groups.forEach(group => {
      let any = false;
      group.helpers.forEach(helper => {
        const shown = caps && this.rr.parts.shown(helper.mesh);
        helper.back.visible = shown;
        helper.front.visible = shown;
        any = any || shown;
      });
      group.quad.visible = any;
    });
    if (!this.outline) return;
    const shown = this.enabled && this.handleShown;
    this.outline.visible = shown;
    this.handle.visible = shown;
    if (shown && (camera.isPerspectiveCamera || camera.isOrthographicCamera) && viewport.height > 0) {
      // Metres per CSS pixel at the handle: an orthographic view's height over its zoom.
      const perPixel = camera.isOrthographicCamera
        ? (camera.top - camera.bottom) / (camera.zoom || 1) / viewport.height
        : (2 * camera.position.distanceTo(this.handle.position) * Math.tan(this.THREE.MathUtils.degToRad(camera.fov) / 2)) / viewport.height;
      this.handle.scale.setScalar(Math.max(perPixel * HANDLE_PX, 1e-6));
    }
  }

  model() {
    return {
      enabled: this.enabled, caps: this.caps, handle: this.handleShown, capsAvailable: this.stencil,
      normal: this.normal.toArray().map(round), offset: round(this.offset), range: this.range(),
    };
  }

  // A state.set('section', key) landed: apply it, refresh the panel, announce it.
  assign(key, value, source) {
    const THREE = this.THREE;
    if (key === 'enabled') this.enabled = Boolean(value);
    else if (key === 'caps') this.caps = Boolean(value);
    else if (key === 'handle') this.handleShown = Boolean(value);
    else if (key === 'offset' && Number.isFinite(Number(value))) this.offset = Number(value);
    else if (key === 'normal' && Array.isArray(value)) {
      const normal = new THREE.Vector3().fromArray(value.map(Number));
      if (!(normal.lengthSq() > 1e-12)) return;
      normal.normalize();
      // Flipping keeps the plane where it is; any other new normal starts through the centre.
      this.offset = normal.dot(this.normal) < -0.9999 ? -this.offset : null;
      this.normal.copy(normal);
      if (this.offset === null) this.offset = this.centreOffset();
    } else return;
    this.place();
    if (this.panel) this.panel.update(this.model());
    this.announce(source);
  }

  // The plane at full precision: a mod that computes from it (section outlines) cuts where the caps do.
  announce(source) {
    this.rr.emit('section.change', {
      normal: this.normal.toArray(), offset: this.offset,
      enabled: this.enabled, caps: this.caps, source: source || 'section',
    });
    this.rr.emit('parts.change', { reason: 'cut' });
  }

  // -------------------------------------------- picks

  // A click that meets the plane inside a cut part lands on that part's cap.
  capHit(ray) {
    const THREE = this.THREE;
    if (!this.enabled || !this.caps || !this.stencil) return null;
    const origin = ray.ray.origin;
    const direction = ray.ray.direction;
    if (this.normal.dot(origin) - this.offset <= 0) return null;   // looking from the kept side
    const point = ray.ray.intersectPlane(new THREE.Plane(this.normal, -this.offset), new THREE.Vector3());
    if (!point) return null;
    const meshes = [];
    this.groups.forEach(group => group.helpers.forEach(helper => { if (this.rr.parts.shown(helper.mesh)) meshes.push(helper.mesh); }));
    if (!meshes.length) return null;
    const probe = new THREE.Raycaster(point.clone().addScaledVector(direction, this.sphere.radius * 1e-6), direction);
    const sides = new Map();
    meshes.forEach(mesh => materialsOf(mesh).forEach(material => {
      if (material && !sides.has(material)) { sides.set(material, material.side); material.side = THREE.DoubleSide; }
    }));
    let first;
    try {
      first = probe.intersectObjects(meshes, false)[0];
    } finally {
      sides.forEach((side, material) => { material.side = side; });
    }
    if (!first || !first.face) return null;
    const faceNormal = first.face.normal.clone().transformDirection(first.object.matrixWorld);
    if (faceNormal.dot(direction) <= 0) return null;   // entering a part: the point is outside every part
    return { distance: origin.distanceTo(point), point, object: first.object, face: null, faceIndex: undefined, section: 'cap' };
  }

  // The pick ray every lower mod sees: hits on the cut-away half are gone, caps are added.
  ray(original) {
    const keep = hit => !clippedAway(hit.object, hit.point);
    const withCaps = (hits, objects, recursive) => {
      const cap = this.capHit(original);
      if (!cap) return hits;
      const inside = objects.some(object => object === cap.object || (recursive && cap.object.parent && (() => {
        for (let node = cap.object.parent; node; node = node.parent) if (node === object) return true;
        return false;
      })()));
      if (!inside || (hits[0] && hits[0].distance <= cap.distance)) return hits;
      return [cap, ...hits];
    };
    const proxy = Object.create(original);
    proxy.intersectObject = (object, recursive = true, target = []) => {
      target.push(...withCaps(original.intersectObject(object, recursive).filter(keep), [object], recursive));
      return target;
    };
    proxy.intersectObjects = (objects, recursive = true, target = []) => {
      target.push(...withCaps(original.intersectObjects(objects, recursive).filter(keep), objects, recursive));
      return target;
    };
    return proxy;
  }

  // -------------------------------------------- dragging the handle

  listen() {
    const THREE = this.THREE;
    const rr = this.rr;
    const canvas = rr.canvas;
    const host = canvas && canvas.parentNode;
    if (!host) return;
    const ray = new THREE.Raycaster();
    const aim = event => {
      const bounds = canvas.getBoundingClientRect();
      ray.setFromCamera(new THREE.Vector2(
        ((event.clientX - bounds.left) / bounds.width) * 2 - 1,
        -((event.clientY - bounds.top) / bounds.height) * 2 + 1,
      ), rr.camera);
      return ray.ray;
    };
    const overHandle = event => this.handle.visible && Boolean(aim(event)) && ray.intersectObject(this.handle, true).length > 0;
    // Where along the handle's line (fixed at drag start) the pointer ray passes closest.
    const along = (event, line) => {
      const { origin, direction } = aim(event);
      const w = line.point.clone().sub(origin);
      const b = this.normal.dot(direction);
      const denominator = 1 - b * b;
      if (denominator < 1e-6) return null;
      return (b * direction.dot(w) - this.normal.dot(w)) / denominator;
    };
    let drag = null;
    let hovering = false;
    const highlight = on => {
      hovering = on;
      this.handleMaterial.color.copy(on ? this.accent.clone().offsetHSL(0, 0, 0.15) : this.accent);
    };
    host.addEventListener('pointerdown', event => {
      if (event.target !== canvas || event.button !== 0 || !overHandle(event)) return;
      event.stopPropagation();
      event.preventDefault();
      const line = { point: this.planePoint(new THREE.Vector3()) };
      const start = along(event, line);
      if (start === null) return;
      drag = { line, start, offset: this.offset, range: this.range() };
      if (rr.controls) rr.controls.enabled = false;
      canvas.style.cursor = 'grabbing';
      try {
        canvas.setPointerCapture(event.pointerId);
      } catch (error) {
        // a synthetic or already-released pointer: the drag still follows events on the pane
      }
    }, true);
    host.addEventListener('pointermove', event => {
      if (drag) {
        event.stopPropagation();
        const s = along(event, drag.line);
        if (s === null) return;
        const offset = THREE.MathUtils.clamp(drag.offset + s - drag.start, drag.range[0], drag.range[1]);
        rr.state.set('section', 'offset', round(offset), 'drag');
        return;
      }
      if (event.target !== canvas) return;
      const over = overHandle(event);
      if (over !== hovering) highlight(over);
      if (over) {
        event.stopPropagation();
        canvas.style.cursor = 'grab';
      }
    }, true);
    const end = event => {
      if (!drag) return;
      event.stopPropagation();
      drag = null;
      if (rr.controls) rr.controls.enabled = true;
      canvas.style.cursor = 'grab';
    };
    host.addEventListener('pointerup', end, true);
    host.addEventListener('pointercancel', end, true);
  }
}

export function register(on) {
  const panes = new WeakMap();

  on('renderer.create', async (rr, e, next) => {
    const renderer = await next({ ...e, options: { ...e.options, stencil: true } });
    renderer.localClippingEnabled = true;
    const context = renderer.getContext && renderer.getContext();
    const attributes = context && context.getContextAttributes && context.getContextAttributes();
    const stencil = !attributes || Boolean(attributes.stencil);
    if (!stencil) rr.diagnostic('SECTION_CAPS_UNAVAILABLE', 'The renderer has no stencil buffer; the cut shows without caps.');
    panes.set(rr, new Section(rr, rr.mods.config(), stencil));
    return renderer;
  });

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    const section = panes.get(rr);
    if (section) scene.add(section.root);
    return scene;
  });

  on('material.apply', (rr, e, next) => {
    const material = next(e);
    const section = panes.get(rr);
    if (!section || !material) return material;
    section.clip(material);
    if (e.reason === 'initial' && e.mesh) section.tracked.add(e.mesh);
    return material;
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const section = panes.get(rr);
    if (!section) return;
    section.contentBounds();
    if (section.offset === null) section.offset = section.centreOffset();
    section.buildCaps();
    section.buildHandle();
    section.place();
    section.listen();
    section.ready = true;
    section.panel = rr.ui.mount('section', {
      title: 'Section', order: 35, model: section.model(),
      actions: {
        set: (key, value) => rr.state.set('section', key, value, 'section'),
        axis: name => rr.state.set('section', 'normal', AXES[name], 'section'),
        flip: () => rr.state.set('section', 'normal', section.normal.clone().negate().toArray(), 'section'),
      },
    });
    section.announce('config');
  });

  on('state.set', { domain: 'section' }, (rr, e, next) => {
    const result = next(e);
    const section = panes.get(rr);
    if (section && section.ready) section.assign(e.key, result.value, e.source);
    return result;
  });

  on('render', (rr, e, next) => {
    const section = panes.get(rr);
    if (section && section.ready) section.sync(e.camera, e.viewport, e.renderer);
    return next(e);
  });

  // While the cut is on, framing leaves out the half it cuts away. Moving the plane never re-frames.
  on('views.clip', (rr, e, next) => {
    const planes = next(e);
    const section = panes.get(rr);
    const kept = Array.isArray(planes) ? planes : [];
    if (!section || !section.ready || !section.enabled) return planes;
    // The requested plane, without the drawing's hair of bias into the kept half.
    const plane = section.plane.clone();
    plane.constant = section.offset;
    return [...kept, plane];
  });

  on('pick', (rr, e, next) => {
    const section = panes.get(rr);
    if (!section || !section.ready || !section.enabled || !e.ray) return next(e);
    return next({ ...e, ray: section.ray(e.ray) });
  });

  on('ui.render', { slot: 'panel:section' }, (rr, e, next) => {
    next(e);
    const toggle = (key, text) => {
      const label = document.createElement('label');
      label.className = 'toggle-row';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.addEventListener('change', () => e.actions.set(key, input.checked));
      label.append(input, document.createTextNode(text));
      e.mount.append(label);
      return input;
    };
    const enabled = toggle('enabled', 'Cut');
    const caps = toggle('caps', 'Solid caps');
    const handle = toggle('handle', 'Plane handle');
    const row = document.createElement('div');
    row.className = 'button-row';
    const buttons = {};
    ['X', 'Y', 'Z'].forEach(name => {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = name;
      button.title = `Cut across the ${name} axis`;
      button.addEventListener('click', () => e.actions.axis(name));
      buttons[name] = button;
      row.append(button);
    });
    const flip = document.createElement('button');
    flip.type = 'button';
    flip.textContent = 'Flip';
    flip.title = 'Keep the other half';
    flip.addEventListener('click', () => e.actions.flip());
    row.append(flip);
    e.mount.append(row);
    const normalRow = document.createElement('label');
    normalRow.className = 'toggle-row';
    normalRow.append(document.createTextNode('Normal'));
    const normal = document.createElement('input');
    normal.type = 'text';
    normal.size = 16;
    normal.spellcheck = false;
    normal.title = 'Custom normal: x, y, z';
    normal.addEventListener('change', () => {
      const values = normal.value.split(/[\s,]+/).filter(Boolean).map(Number);
      if (values.length === 3 && values.every(Number.isFinite)) e.actions.set('normal', values);
    });
    normalRow.append(normal);
    e.mount.append(normalRow);
    const offsetRow = document.createElement('div');
    offsetRow.className = 'joint';
    const offsetLabel = document.createElement('label');
    offsetLabel.textContent = 'Offset';
    const output = document.createElement('output');
    const slider = document.createElement('input');
    slider.type = 'range';
    slider.addEventListener('input', () => e.actions.set('offset', Number(slider.value)));
    offsetRow.append(offsetLabel, output, slider);
    e.mount.append(offsetRow);
    const update = model => {
      enabled.checked = model.enabled;
      caps.checked = model.caps && model.capsAvailable;
      caps.disabled = !model.capsAvailable;
      handle.checked = model.handle;
      const axis = Object.keys(AXES).find(name => AXES[name].every((value, index) => Math.abs(Math.abs(model.normal[index]) - value) < 1e-6));
      Object.entries(buttons).forEach(([name, button]) => button.setAttribute('aria-pressed', String(name === axis)));
      if (document.activeElement !== normal) normal.value = model.normal.map(value => Number(value.toFixed(3))).join(', ');
      slider.min = String(model.range[0]);
      slider.max = String(model.range[1]);
      slider.step = String(Math.max((model.range[1] - model.range[0]) / 1000, 1e-6));
      if (Number(slider.value) !== model.offset) slider.value = String(model.offset);
      output.textContent = `${(model.offset * 1000).toFixed(1)} mm`;
    };
    update(e.model);
    return { update };
  });
}
