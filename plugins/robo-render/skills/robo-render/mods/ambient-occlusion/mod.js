/*
 * Screen-space ambient occlusion in the render step. The render steps of the mods below still run,
 * and the draw they end in lands in a multisampled target with depth and stencil; SSAOPass then
 * darkens creases and contact points in it, and OutputPass applies the renderer's own tone mapping
 * and sRGB encode once. The occlusion's normal/depth pass sees the surfaces the draw showed: each
 * material's clipping planes, stencil test and write masks carry over, so a section cut or any
 * other clipped or stencilled surface occludes only where it is drawn.
 * Distances are in scene metres, whatever the camera's near/far. Perspective and orthographic
 * cameras both work: the shaders' PERSPECTIVE_CAMERA define follows the pane's camera every frame
 * (an orthographic depth buffer is already linear), so a replaced camera needs no rebuild.
 * While state render/flat is true (an ID or mask pass), the draw stays plain.
 * Reference: https://github.com/mrdoob/three.js/blob/r185/examples/jsm/postprocessing/SSAOPass.js
 */
const NAME = 'ambient-occlusion';
const DEFAULTS = { radius: 0.025, minDistance: 0.0005, maxDistance: 0.04, samples: 32, ground: false };

// What a material decides about which pixels it covers, beyond its geometry.
const COVERAGE = [
  'side', 'visible', 'clipIntersection', 'colorWrite', 'depthWrite', 'depthTest', 'depthFunc',
  'stencilWrite', 'stencilWriteMask', 'stencilFunc', 'stencilRef', 'stencilFuncMask',
  'stencilFail', 'stencilZFail', 'stencilZPass', 'polygonOffset', 'polygonOffsetFactor', 'polygonOffsetUnits',
];

function settings(rr) {
  return { ...DEFAULTS, ...(rr.mods.config(NAME) || {}) };
}

// A transparent stage (a style that leaves scene.background empty and paints the pane in CSS)
// leaves premultiplied linear colour in the composer's target. OutputPass would encode that
// as-is, which brightens every see-through pixel; divide alpha out first and put it back after,
// as the canvas expects premultiplied sRGB. Opaque pixels are unchanged.
function premultipliedOutput(vendor) {
  const pass = new vendor.OutputPass();
  const source = pass.material.fragmentShader;
  const read = 'gl_FragColor = texture2D( tDiffuse, vUv );';
  const end = source.lastIndexOf('}');
  if (source.includes(read) && end > 0) {
    pass.material.fragmentShader = `${source.slice(0, end).replace(read,
      'gl_FragColor = texture2D( tDiffuse, vUv );\n\t\t\tif ( gl_FragColor.a > 0.0 ) gl_FragColor.rgb /= gl_FragColor.a;',
    )}\n\t\t\tgl_FragColor.rgb *= gl_FragColor.a;\n\t\t}`;
  }
  return pass;
}

// The normal-pass stand-in for one material: view-space normals, with the material's coverage.
function standIn(THREE, cache, material) {
  let normal = cache.get(material);
  if (!normal) {
    normal = new THREE.MeshNormalMaterial({ blending: THREE.NoBlending });
    normal.allowOverride = false;   // SSAOPass's own override material must not replace it
    cache.set(material, normal);
  }
  if (normal.side !== material.side) normal.needsUpdate = true;
  COVERAGE.forEach(key => { normal[key] = material[key]; });
  normal.clippingPlanes = material.clippingPlanes;
  return normal;
}

// SSAOPass draws its sample kernel and noise from Math.random. Building it under a seeded
// generator (mulberry32) makes the occlusion pattern, and so every frame, the same on every run.
function seeded(seed, make) {
  const random = Math.random;
  let state = seed >>> 0;
  Math.random = () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = Math.imul(state ^ (state >>> 15), 1 | state);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  try {
    return make();
  } finally {
    Math.random = random;
  }
}

function build(rr, e, look) {
  const { THREE, vendor } = rr;
  const size = e.renderer.getDrawingBufferSize(new THREE.Vector2());
  // The stencil buffer keeps stencil-masked draws (section caps among them) masked.
  const target = new THREE.WebGLRenderTarget(size.x, size.y, { type: THREE.HalfFloatType, samples: 4, stencilBuffer: true });
  const composer = new vendor.EffectComposer(e.renderer, target);
  const seed = 0x5a0c + (rr.pane ? rr.pane.index : 0);
  const ssao = seeded(seed, () => new vendor.SSAOPass(e.scene, e.camera, size.x, size.y, look.samples));
  if (typeof ssao._overrideVisibility === 'function') {
    // The normal/depth pass the occlusion reads sees only surfaces that write depth in the beauty
    // pass: lines stay out, wireframe meshes (drawn as lines) among them, translucent volumes stay
    // out, and so does stage dressing (grid, shadow ground) unless config.ground asks for it (a
    // grazing ground plane bands the backdrop).
    const hideLinesAndPoints = ssao._overrideVisibility.bind(ssao);
    const parts = rr.parts;
    const wireframe = object => object.isMesh && [].concat(object.material).every(material => material && material.wireframe);
    ssao._overrideVisibility = function overrideVisibility() {
      hideLinesAndPoints();
      this.scene.traverse(object => {
        if (!object.visible || object.isLight) return;
        const dressing = !look.ground && parts.kind(object) === 'dressing';
        if (dressing || parts.translucent(object) || wireframe(object)) {
          object.visible = false;
          this._visibilityCache.push(object);
        }
      });
    };
  }
  const standIns = new WeakMap();
  if (typeof ssao._renderOverride === 'function') {
    // Each mesh draws its normals through a stand-in that keeps its material's coverage, rather
    // than through one shared override material that ignores clipping and stencil.
    const renderOverride = ssao._renderOverride.bind(ssao);
    ssao._renderOverride = function renderNormals(...args) {
      const swapped = [];
      const swap = material => (material && material.allowOverride !== false ? standIn(THREE, standIns, material) : material);
      this.scene.traverseVisible(object => {
        if (!object.isMesh || !object.material) return;
        swapped.push([object, object.material]);
        object.material = Array.isArray(object.material) ? object.material.map(swap) : swap(object.material);
      });
      try {
        renderOverride(...args);
      } finally {
        swapped.forEach(([object, material]) => { object.material = material; });
      }
    };
  }
  composer.addPass(ssao);
  composer.addPass(premultipliedOutput(vendor));
  return { renderer: e.renderer, composer, ssao, width: 0, height: 0, ratio: 0 };
}

function sync(rr, fx, e, look) {
  const size = e.renderer.getSize(new rr.THREE.Vector2());
  const ratio = e.renderer.getPixelRatio();
  if (size.x !== fx.width || size.y !== fx.height || ratio !== fx.ratio) {
    fx.composer.setPixelRatio(ratio);
    fx.composer.setSize(size.x, size.y);
    Object.assign(fx, { width: size.x, height: size.y, ratio });
  }
  fx.ssao.scene = e.scene;
  fx.ssao.camera = e.camera;
  const camera = e.camera;
  // SSAOShader and SSAODepthShader reconstruct view depth per projection; the define picks which.
  const perspective = camera.isOrthographicCamera ? 0 : 1;
  [fx.ssao.ssaoMaterial, fx.ssao.depthRenderMaterial].forEach(material => {
    if (material.defines.PERSPECTIVE_CAMERA !== perspective) {
      material.defines.PERSPECTIVE_CAMERA = perspective;
      material.needsUpdate = true;
    }
  });
  const uniforms = fx.ssao.ssaoMaterial.uniforms;
  uniforms.cameraNear.value = camera.near;
  uniforms.cameraFar.value = camera.far;
  uniforms.cameraProjectionMatrix.value.copy(camera.projectionMatrix);
  uniforms.cameraInverseProjectionMatrix.value.copy(camera.projectionMatrixInverse);
  // SSAOShader compares depths normalised to [near, far]; convert the metre thresholds.
  const depth = Math.max(camera.far - camera.near, 1e-9);
  fx.ssao.kernelRadius = look.radius;
  fx.ssao.minDistance = look.minDistance / depth;
  fx.ssao.maxDistance = look.maxDistance / depth;
}

export function register(on) {
  const effects = new WeakMap();
  const unsupported = new WeakSet();

  on('render', (rr, e, next) => {
    if (rr.state.get('render', 'flat')) return next(e);
    if (!e.camera.isPerspectiveCamera && !e.camera.isOrthographicCamera) {
      // A camera of another projection: the occlusion cannot rebuild its depth, so the draw stays plain.
      if (!unsupported.has(rr)) {
        unsupported.add(rr);
        rr.diagnostic('AO_CAMERA_UNSUPPORTED', 'ambient-occlusion needs a perspective or orthographic camera; this pane draws without it.');
      }
      return next(e);
    }
    const look = settings(rr);
    let fx = effects.get(rr);
    if (!fx || fx.renderer !== e.renderer) {
      fx = build(rr, e, look);
      effects.set(rr, fx);
    }
    sync(rr, fx, e, look);
    // The rest of the render chain runs as usual (mods below keep their per-frame work); its
    // draw goes into the composer's input, and the effect chain takes that to the screen.
    const previous = e.renderer.getRenderTarget();
    e.renderer.setRenderTarget(fx.composer.readBuffer);
    try {
      next(e);
    } finally {
      e.renderer.setRenderTarget(previous);
    }
    fx.composer.render();
    return undefined;
  });

  on('dispose', (rr, e, next) => {
    const fx = effects.get(rr);
    if (fx) {
      fx.composer.dispose();
      fx.ssao.dispose();
      effects.delete(rr);
    }
    return next(e);
  });
}
