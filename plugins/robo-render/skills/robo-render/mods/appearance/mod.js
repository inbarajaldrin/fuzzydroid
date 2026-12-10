/*
 * Base part materials from the style tokens, and the hover / selection / highlight / opacity
 * accents every other mod requests through material.apply. A part without a colour of its own
 * takes one from the `palette` token by its asset id; the palette `model` keeps every part's
 * colour from its model (a STEP face without one is the converter's grey, a primitive the same).
 * The spec's `appearance` (schema.json) sets opacity and base colour per asset or part once every
 * asset exists, through the same material.apply path (reason `opacity`).
 * Reference: https://github.com/mrdoob/three.js
 */
const FLAGS = { hover: 'roboRenderHover', selected: 'roboRenderSelected', highlight: 'roboRenderHighlight' };
const ACCENT_REASONS = new Set(['hover', 'select', 'highlight', 'opacity']);

// A primitive's colour under the `model` palette: the STEP converter's colour for a face its file
// leaves uncoloured (scripts/step_glb.py UNSTYLED).
const MODEL_GREY = '#cccccc';

// The pane style's scene tokens; every style sets them (the build refuses one that does not).
function look(rr) {
  const token = name => {
    const value = rr.ui.theme.get(name);
    if (value === undefined) throw new Error(`the pane's style sets no ${name} token`);
    return value;
  };
  const palette = token('palette');
  if (palette !== 'model' && !(Array.isArray(palette) && palette.length)) {
    throw new Error(`the style's palette token must be 'model' or a list of colours, not ${JSON.stringify(palette)}`);
  }
  return { palette, roughness: token('roughness'), metalness: token('metalness'), sceneAccent: token('sceneAccent') };
}

function paletteColor(asset, palette) {
  if (palette === 'model') return MODEL_GREY;
  let hash = 2166136261;
  for (const character of asset.id) hash = Math.imul(hash ^ character.charCodeAt(0), 16777619);
  return palette[Math.abs(hash) % palette.length];
}

// Each material's own look before any accent: its colour (what rr.parts.color reports), emissive
// colour and intensity.
const bases = new WeakMap();

function remember(material) {
  if (!material || !material.color || bases.has(material)) return;
  bases.set(material, {
    color: material.color.clone(),
    emissive: material.emissive ? material.emissive.clone() : null,
    emissiveIntensity: material.emissiveIntensity || 0,
  });
}

function updateAccent(THREE, material) {
  if (!material || !material.color) return;
  remember(material);
  const base = bases.get(material);
  material.color.copy(base.color);
  if (material.emissive && base.emissive) {
    material.emissive.copy(base.emissive);
    material.emissiveIntensity = base.emissiveIntensity;
  }
  const accent = material.userData.roboRenderHighlight || material.userData.roboRenderSelected || material.userData.roboRenderHover;
  if (!accent) return;
  const color = new THREE.Color(accent);
  const strong = material.userData.roboRenderHighlight || material.userData.roboRenderSelected;
  material.color.lerp(color, strong ? 0.32 : 0.14);
  if (material.emissive) {
    material.emissive.copy(color).multiplyScalar(0.42);
    material.emissiveIntensity = strong ? 0.62 : 0.26;
  }
}

function primitiveMaterial(THREE, asset, style) {
  const color = asset.color ? new THREE.Color(asset.color) : new THREE.Color(paletteColor(asset, style.palette));
  const opacity = asset.opacity === undefined ? 1 : asset.opacity;
  const material = new THREE.MeshStandardMaterial({
    color, roughness: style.roughness, metalness: style.metalness,
    transparent: opacity < 1, opacity, depthWrite: opacity >= 0.96,
  });
  remember(material);
  return material;
}

function meshMaterial(THREE, asset, source, style) {
  const textured = source && (source.map || source.normalMap || source.metalnessMap || source.roughnessMap);
  const result = source && source.isMeshStandardMaterial
    ? source.clone()
    : new THREE.MeshStandardMaterial({ color: source && source.color ? source.color : 0xffffff });
  const sourceFormat = asset.metadata && asset.metadata.sourceFormat;
  const cadLike = asset.brep || (sourceFormat && sourceFormat !== 'glb');
  if (asset.color) result.color.set(asset.color);
  else if (cadLike && !textured && style.palette !== 'model') result.color.set(paletteColor(asset, style.palette));
  result.roughness = cadLike ? style.roughness : THREE.MathUtils.clamp(Number(result.roughness || style.roughness), 0.32, 0.76);
  result.metalness = cadLike ? style.metalness : THREE.MathUtils.clamp(Number(result.metalness || 0), 0, 0.6);
  result.side = cadLike ? THREE.DoubleSide : result.side;
  if (asset.opacity !== undefined) {
    result.opacity = asset.opacity;
    result.transparent = asset.opacity < 1;
    result.depthWrite = asset.opacity >= 0.96;
  }
  remember(result);
  return result;
}

function setOpacity(material, opacity) {
  material.opacity = opacity;
  material.transparent = opacity < 1;
  // A see-through surface writes no depth, so what lies behind it still draws.
  material.depthWrite = opacity >= 0.96;
}

// A copy of a material for one mesh, keeping the remembered base look.
function ownCopy(material) {
  const base = bases.get(material);
  const copy = material.clone();
  if (base) {
    bases.set(copy, {
      color: base.color.clone(), emissive: base.emissive ? base.emissive.clone() : null, emissiveIntensity: base.emissiveIntensity,
    });
  }
  return copy;
}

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

// The spec's per-target appearance: each entry restyles every mesh slot under its target through
// material.apply (reason opacity). A material the target shares with a mesh outside it is copied
// first, so the change stays on the target.
function applyAppearance(rr, entries) {
  const everyMesh = Object.values(rr.assets).flatMap(record => record.meshes || []);
  entries.forEach((entry, index) => {
    const roots = rr.resolve(entry.target);
    if (!roots.length) {
      rr.refuse('TARGET_NOT_FOUND', `appearance[${index}].target ${JSON.stringify(entry.target)} resolves to nothing in the loaded model. ${knownTargets(rr, entry.target)}`);
    }
    const state = {};
    if (entry.opacity !== undefined) state.opacity = entry.opacity;
    if (entry.color) state.color = entry.color;
    if (!Object.keys(state).length) return;
    const inside = new Set();
    // Collision geometry keeps its own look.
    roots.forEach(root => root.traverse(object => { if (object.isMesh && rr.parts.kind(object) === 'part') inside.add(object); }));
    const outside = new Set();
    everyMesh.forEach(mesh => {
      if (inside.has(mesh)) return;
      (Array.isArray(mesh.material) ? mesh.material : [mesh.material]).forEach(material => outside.add(material));
    });
    inside.forEach(mesh => {
      const slots = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
      slots.forEach((material, slot) => {
        if (!material) return;
        const own = outside.has(material) ? ownCopy(material) : material;
        rr.emit('material.apply', { mesh, slot, material: own, reason: 'opacity', state });
      });
      // A see-through volume casts no shadow.
      const now = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
      if (now.every(material => material && material.transparent && !material.depthWrite)) mesh.castShadow = false;
    });
  });
}

// Re-run material.apply on every mesh slot under a target so other mods can restyle each accent.
function accentTarget(rr, target, reason, state) {
  rr.resolve(target).forEach(root => root.traverse(object => {
    if (!object.isMesh) return;
    const slots = Array.isArray(object.material) ? object.material : [object.material];
    slots.forEach((material, slot) => rr.emit('material.apply', { mesh: object, slot, material, reason, state }));
  }));
}

// Any other asset (a URDF robot) keeps its own materials, under the asset's colour and opacity.
function ownMaterial(asset, source) {
  if (!source || (!asset.color && asset.opacity === undefined)) return source;
  const result = source.clone();
  if (asset.color && result.color) result.color.set(asset.color);
  if (asset.opacity !== undefined) setOpacity(result, asset.opacity);
  remember(result);
  return result;
}

// The material a mesh starts with, by the asset's kind. Every kind takes the asset's `color` and
// `opacity` when the spec sets them.
function initialMaterial(THREE, asset, material, style) {
  if (asset.kind === 'primitive') return primitiveMaterial(THREE, asset, style);
  if (asset.kind === 'glb') return meshMaterial(THREE, asset, material, style);
  return ownMaterial(asset, material);
}

// The part model reports a material's colour before any accent from here.
function publish(rr, material) {
  const base = material && bases.get(material);
  if (base) rr.parts.color(material, base.color);
  return material;
}

export function register(on) {
  on('material.apply', (rr, e, next) => {
    const material = next(e);
    const THREE = rr.THREE;
    if (e.reason === 'initial') return e.asset ? publish(rr, initialMaterial(THREE, e.asset, material, look(rr))) : material;
    if (!ACCENT_REASONS.has(e.reason) || !material) return material;
    const state = e.state || {};
    Object.entries(FLAGS).forEach(([key, flag]) => {
      if (!(key in state)) return;
      if (state[key]) material.userData[flag] = state[key];
      else delete material.userData[flag];
    });
    if (state.opacity !== undefined) setOpacity(material, state.opacity);
    if (state.color && material.color) {
      remember(material);
      bases.get(material).color.set(state.color);
    }
    updateAccent(THREE, material);
    return publish(rr, material);
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const entries = rr.mods.config();
    if (Array.isArray(entries) && entries.length) applyAppearance(rr, entries);
  });

  const accentHex = rr => `#${new rr.THREE.Color(look(rr).sceneAccent).getHexString()}`;

  on('state.set', { domain: 'hover', key: 'target' }, (rr, e, next) => {
    const result = next(e);
    if (result.value === e.previous) return result;
    if (e.previous) accentTarget(rr, e.previous, 'hover', { hover: null });
    if (result.value) accentTarget(rr, result.value, 'hover', { hover: accentHex(rr) });
    return result;
  });

  on('state.set', { domain: 'selection', key: 'target' }, (rr, e, next) => {
    const result = next(e);
    if (e.previous) accentTarget(rr, e.previous, 'select', { selected: null });
    if (result.value) accentTarget(rr, result.value, 'select', { selected: accentHex(rr) });
    return result;
  });
}
