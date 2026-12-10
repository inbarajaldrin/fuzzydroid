/*
 * Named visibility layers: every loaded asset joins its layer (an asset's capabilities.layers
 * offer its own groups: a URDF robot's visual and collision geometry), and the Layers panel
 * toggles them through state.set('layers', id). A hidden layer is one reason in the part model
 * (rr.parts.hide, key `layer:<id>`), so a component's eye and a layer never undo each other.
 * Owns the spec key `layers` (schema.json). The layers on offer are the spec's, plus "Visual
 * geometry" (shown) and "Collision geometry" (hidden) when a robot is loaded and the spec names
 * no layer of those ids. The panel shows only when there is a choice, two layers or more: a
 * scene of one layer has none, and the component tree's eyes show and hide its parts.
 * Reference: https://github.com/mrdoob/three.js
 */
const ROBOT_LAYERS = [
  { id: 'visual', label: 'Visual geometry', visible: true },
  { id: 'collision', label: 'Collision geometry', visible: false },
];

function declaredLayers(spec) {
  const listed = (Array.isArray(spec.layers) ? spec.layers : [])
    .map(layer => ({ id: layer.id, label: layer.label === undefined ? layer.id : layer.label, visible: layer.visible !== false }));
  if (spec.lens !== 'articulated') return listed;
  return [...listed, ...ROBOT_LAYERS.filter(layer => !listed.some(item => item.id === layer.id))];
}

export function register(on) {
  const registry = new WeakMap();
  const layersOf = rr => {
    if (!registry.has(rr)) registry.set(rr, new Map());
    return registry.get(rr);
  };
  const add = (rr, layer, object) => {
    const layers = layersOf(rr);
    if (!layers.has(layer)) layers.set(layer, []);
    layers.get(layer).push(object);
    const declared = declaredLayers(rr.spec).find(item => item.id === layer);
    if (declared) rr.parts.hide(object, `layer:${layer}`, !declared.visible);
  };

  on('asset.load', async (rr, e, next) => {
    const record = await next(e);
    const offered = record && record.capabilities && record.capabilities.layers;
    if (offered) Object.entries(offered).forEach(([layer, objects]) => objects.forEach(object => add(rr, layer, object)));
    // The whole asset also joins its own layer, unless that is one of the groups it offers.
    if (record && record.root && e.asset.layer && !(offered && e.asset.layer in offered)) add(rr, e.asset.layer, record.root);
    return record;
  });

  on('state.set', { domain: 'layers' }, (rr, e, next) => {
    const result = next(e);
    (layersOf(rr).get(e.key) || []).forEach(object => rr.parts.hide(object, `layer:${e.key}`, !result.value));
    return result;
  });

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    const layers = declaredLayers(rr.spec);
    if (layers.length < 2) return scene;
    rr.ui.mount('layers', {
      title: 'Layers', order: 30,
      model: { layers: layers.map(layer => ({ id: layer.id, label: layer.label, visible: layer.visible })) },
      actions: { setVisible: (id, visible) => rr.state.set('layers', id, Boolean(visible)) },
    });
    return scene;
  });

  on('ui.render', { slot: 'panel:layers' }, (rr, e, next) => {
    next(e);
    e.model.layers.forEach(layer => {
      const label = document.createElement('label');
      label.className = 'toggle-row';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.checked = layer.visible;
      input.dataset.layer = layer.id;
      input.addEventListener('change', () => e.actions.setVisible(layer.id, input.checked));
      label.append(input, document.createTextNode(layer.label));
      e.mount.append(label);
    });
    return { update() {} };
  });
}
