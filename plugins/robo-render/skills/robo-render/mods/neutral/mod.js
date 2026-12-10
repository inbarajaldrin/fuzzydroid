/*
 * neutral style: a neutral backdrop with a light floor that reaches the horizon, a zoom-adaptive
 * grid and a soft top-down shadow on it, untone-mapped sRGB output, the stage's view lights (a
 * dome plus a split key and a rim aimed from the chosen view), and matte parts with no metalness.
 * Active in each pane whose spec says "style": "neutral" (the default).
 * Its tokens are in mod.json; this module applies the spec's `neutral` key (schema.json) over them
 * (backdrop, the key's shadow share, the shadow map size, the ground), makes the backdrop the
 * scene's background, and keeps every part matte.
 * Reference: https://github.com/mrdoob/three.js
 */
const NAME = 'neutral';

const BACKDROPS = { grey: 'rgb(207,207,207)', white: '#ffffff' };
const METALNESS = 0;
const MATTE_ROUGHNESS = 0.85;

function settings(rr) {
  const config = rr.mods.config(NAME) || {};
  const backdrop = config.backdrop || 'grey';
  return {
    backdrop: BACKDROPS[backdrop] || backdrop,
    matte: new Set(config.matte || []),
    keyShadowShare: config.keyShadowShare,
    shadowMapSize: config.shadowMapSize,
    ground: config.ground !== false,
  };
}

export function register(on, rr) {
  const mine = scope => scope.spec.style === NAME;
  if (mine(rr)) rr.ui.theme.set({ '--stage': settings(rr).backdrop });

  // The style's tokens are set before pane.create; the spec's config adjusts them here.
  on('pane.create', async (rr, e, next) => {
    if (mine(rr)) {
      const look = settings(rr);
      const stage = { ...rr.ui.theme.get('stage') };
      if (look.keyShadowShare !== undefined) stage.keyShadowShare = look.keyShadowShare;
      if (look.shadowMapSize !== undefined) stage.shadowMapSize = look.shadowMapSize;
      if (!look.ground) Object.assign(stage, { floor: 'none', grid: 'none', shadow: 'none' });
      rr.ui.theme.set({ '--stage': look.backdrop, stage });
    }
    return next(e);
  });

  // The backdrop is the scene's own background too, so the canvas holds it.
  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    if (mine(rr)) scene.background = new rr.THREE.Color(settings(rr).backdrop);
    return scene;
  });

  on('material.apply', { reason: 'initial' }, (rr, e, next) => {
    const material = next(e);
    if (!mine(rr) || !material) return material;
    if ('metalness' in material) material.metalness = METALNESS;
    if (e.asset && settings(rr).matte.has(e.asset.id) && 'roughness' in material) material.roughness = MATTE_ROUGHNESS;
    return material;
  });
}
