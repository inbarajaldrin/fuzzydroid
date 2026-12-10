/*
 * ID pass: on request, every asset draws in its own flat, unlit colour on a plain background, with
 * stage dressing, edge lines and other decorations hidden, so a frame can be checked as a mask.
 *
 *   rr.state.set('id-pass', 'enabled', true)    turn it on (again: re-read) in this pane
 *   rr.state.set('id-pass', 'enabled', false)   restore the normal look
 *   rr.state.get('id-pass', 'result')           the last exact read (below)
 *
 * Each time it turns on, it also renders once into a non-multisampled target, counts the pixels of
 * every asset's colour exactly, stores that as state id-pass/result and emits id-pass.render with it:
 * {width, height, background, legend: {assetId: '#rrggbb'}, pixels: {assetId: n},
 *  backgroundPixels, otherPixels}. While on, it sets state render/flat so post effects draw plain.
 * Reference: https://github.com/mrdoob/three.js
 */
const NAME = 'id-pass';
const TOLERANCE = 2;

function legend(THREE, ids, background) {
  const used = [new THREE.Color(background)];
  const result = {};
  let step = 0;
  ids.forEach(id => {
    for (;;) {
      const color = new THREE.Color().setHSL(((step * 137.508) % 360) / 360, 0.72, [0.5, 0.36, 0.64][Math.floor(step / 7) % 3]);
      step += 1;
      const hex = `#${color.getHexString()}`;
      const rgb = new THREE.Color(hex);
      const distinct = used.every(other => Math.max(
        Math.abs(other.r - rgb.r), Math.abs(other.g - rgb.g), Math.abs(other.b - rgb.b)) * 255 > 3 * TOLERANCE);
      if (distinct) {
        used.push(rgb);
        result[id] = hex;
        break;
      }
    }
  });
  return result;
}

function bytes(hex) {
  const value = parseInt(hex.slice(1), 16);
  return [(value >> 16) & 255, (value >> 8) & 255, value & 255];
}

function materialsFor(THREE, original, hex) {
  const make = source => new THREE.MeshBasicMaterial({
    color: new THREE.Color(hex), toneMapped: false, fog: false,
    side: source && source.side !== undefined ? source.side : THREE.FrontSide,
    clippingPlanes: source && source.clippingPlanes ? source.clippingPlanes : null,
  });
  return Array.isArray(original) ? original.map(make) : make(original);
}

export function register(on) {
  const panes = new WeakMap();

  function enable(rr, pass) {
    const THREE = rr.THREE;
    const config = rr.mods.config(NAME) || {};
    const background = config.background || '#000000';
    const exclude = new Set(config.exclude || []);
    if (!pass.active) {
      const ids = Object.keys(rr.assets).filter(id => !exclude.has(id));
      pass.legend = legend(THREE, ids, background);
      pass.background = background;
      const owner = new Map();
      // Walk each asset's tree rather than its meshes list: a loader may build meshes it does not list.
      Object.values(rr.assets).forEach(record => record.root.traverse(object => {
        if (object.isMesh && rr.parts.kind(object) !== 'dressing') owner.set(object, record.id);
      }));
      rr.scene.traverse(object => {
        const id = owner.get(object);
        if (id !== undefined && !exclude.has(id)) {
          pass.swapped.set(object, object.material);
          pass.flat.set(object, materialsFor(THREE, object.material, pass.legend[id]));
          object.material = pass.flat.get(object);
        } else if ((object.isMesh || object.isLine || object.isPoints || object.isSprite) && object.visible) {
          pass.hidden.push(object);
        }
      });
      pass.hidden.forEach(object => { object.visible = false; });
      pass.scene = { background: rr.scene.background, fog: rr.scene.fog };
      rr.scene.background = new THREE.Color(background);
      rr.scene.fog = null;
      pass.active = true;
      rr.state.set('render', 'flat', true);
    }
    const result = read(rr, pass);
    rr.state.set(NAME, 'result', result);
    rr.emit('id-pass.render', result);
  }

  function disable(rr, pass) {
    if (!pass.active) return;
    pass.swapped.forEach((material, mesh) => { mesh.material = material; });
    pass.flat.forEach(material => (Array.isArray(material) ? material : [material]).forEach(item => item.dispose()));
    pass.hidden.forEach(object => { object.visible = true; });
    rr.scene.background = pass.scene.background;
    rr.scene.fog = pass.scene.fog;
    pass.swapped.clear();
    pass.flat.clear();
    pass.hidden = [];
    pass.active = false;
    rr.state.set('render', 'flat', false);
  }

  // One exact frame: no multisampling, so every pixel is an asset's colour or the background.
  function read(rr, pass) {
    const THREE = rr.THREE;
    const renderer = rr.renderer;
    const size = renderer.getDrawingBufferSize(new THREE.Vector2());
    const target = new THREE.WebGLRenderTarget(size.x, size.y);
    target.texture.colorSpace = THREE.SRGBColorSpace;
    const previous = renderer.getRenderTarget();
    renderer.setRenderTarget(target);
    renderer.render(rr.scene, rr.camera);
    const data = new Uint8Array(size.x * size.y * 4);
    renderer.readRenderTargetPixels(target, 0, 0, size.x, size.y, data);
    renderer.setRenderTarget(previous);
    target.dispose();
    const counts = new Map();
    for (let i = 0; i < data.length; i += 4) {
      const key = (data[i] << 16) | (data[i + 1] << 8) | data[i + 2];
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    const keys = Object.entries(pass.legend).map(([id, hex]) => [id, bytes(hex)]);
    const back = bytes(pass.background);
    const near = (rgb, ref) => Math.abs(rgb[0] - ref[0]) <= TOLERANCE && Math.abs(rgb[1] - ref[1]) <= TOLERANCE && Math.abs(rgb[2] - ref[2]) <= TOLERANCE;
    const pixels = Object.fromEntries(keys.map(([id]) => [id, 0]));
    let backgroundPixels = 0;
    let otherPixels = 0;
    counts.forEach((count, key) => {
      const rgb = [(key >> 16) & 255, (key >> 8) & 255, key & 255];
      const hit = keys.find(([, ref]) => near(rgb, ref));
      if (hit) pixels[hit[0]] += count;
      else if (near(rgb, back)) backgroundPixels += count;
      else otherPixels += count;
    });
    return {
      width: size.x, height: size.y, background: pass.background, legend: { ...pass.legend },
      pixels, backgroundPixels, otherPixels,
    };
  }

  const passOf = rr => {
    if (!panes.has(rr)) panes.set(rr, { active: false, swapped: new Map(), flat: new Map(), hidden: [], legend: {} });
    return panes.get(rr);
  };

  on('state.set', { domain: NAME, key: 'enabled' }, (rr, e, next) => {
    const result = next(e);
    if (!rr.scene || !rr.renderer) return result;
    if (result.value) enable(rr, passOf(rr));
    else disable(rr, passOf(rr));
    return result;
  });

  // Accents (hover, selection, highlight, opacity) keep applying to the real material underneath.
  on('material.apply', (rr, e, next) => {
    const pass = panes.get(rr);
    if (!pass || !pass.active || !pass.swapped.has(e.mesh)) return next(e);
    const original = pass.swapped.get(e.mesh);
    const slot = e.slot || 0;
    const updated = next({ ...e, material: Array.isArray(original) ? original[slot] : original });
    if (Array.isArray(original)) original[slot] = updated;
    else pass.swapped.set(e.mesh, updated);
    const flat = pass.flat.get(e.mesh);
    return Array.isArray(flat) ? flat[slot] : flat;
  });

  on('ready', async (rr, e, next) => {
    await next(e);
    if ((rr.mods.config(NAME) || {}).enabled) rr.panes.forEach(pane => pane.state.set(NAME, 'enabled', true));
  });
}
