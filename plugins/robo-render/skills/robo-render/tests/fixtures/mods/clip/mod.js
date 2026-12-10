/*
 * Sample mod: a bare clip plane read from the spec's "clip": {"normal": [x, y, z], "offset": d}.
 * Every part material is clipped, a Clip panel moves the plane, and each move is announced as
 * clip.change so other mods can follow it. (The built-in section mod is the full version: caps,
 * a drag handle, face and part selection.)
 * Reference: https://github.com/mrdoob/three.js
 */
export function register(on) {
  const planes = new WeakMap();

  on('renderer.create', async (rr, e, next) => {
    const renderer = await next(e);
    if (rr.mods.config()) renderer.localClippingEnabled = true;
    return renderer;
  });

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    const config = rr.mods.config();
    if (!config) return scene;
    const plane = new rr.THREE.Plane(new rr.THREE.Vector3().fromArray(config.normal).normalize(), config.offset || 0);
    planes.set(rr, plane);
    rr.ui.mount('clip', {
      title: 'Clip', order: 36, model: { offset: plane.constant },
      actions: {
        move: offset => {
          plane.constant = offset;
          rr.emit('clip.change', { normal: plane.normal.toArray(), offset });
        },
      },
    });
    return scene;
  });

  on('material.apply', { reason: 'initial' }, (rr, e, next) => {
    const material = next(e);
    const plane = planes.get(rr);
    if (plane && material) {
      material.clippingPlanes = [plane];
      material.clipShadows = true;
    }
    return material;
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const plane = planes.get(rr);
    if (plane) rr.emit('clip.change', { normal: plane.normal.toArray(), offset: plane.constant });
  });

  on('ui.render', { slot: 'panel:clip' }, (rr, e, next) => {
    next(e);
    const input = document.createElement('input');
    input.type = 'range';
    input.min = '-0.5';
    input.max = '0.5';
    input.step = '0.001';
    input.value = String(e.model.offset);
    input.addEventListener('input', () => e.actions.move(Number(input.value)));
    e.mount.append(input);
    return { update(model) { input.value = String(model.offset); } };
  });
}
