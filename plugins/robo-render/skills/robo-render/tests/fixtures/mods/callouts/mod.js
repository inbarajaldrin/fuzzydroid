/*
 * Sample mod: replaces the built-in name tags with plain callouts pinned beside each target.
 * It answers label.create and labels.layout itself, so the built-in labels mod never runs.
 */
export function register(on) {
  const layers = new WeakMap();

  on('label.create', (rr, e) => {
    if (!e.targets.length) return null;
    let layer = layers.get(rr);
    if (!layer) {
      layer = document.createElement('div');
      layer.className = 'callouts';
      layer.style.cssText = 'position:absolute;inset:0;pointer-events:none;z-index:4;';
      e.mounts.overlay.append(layer);
      layers.set(rr, layer);
    }
    const element = document.createElement('div');
    element.className = 'callout';
    element.textContent = e.definition.text;
    element.style.cssText = 'position:absolute;padding:2px 6px;font:600 11px system-ui;background:var(--panel);color:var(--ink);border-radius:3px;';
    layer.append(element);
    return {
      element,
      size: () => ({ width: element.offsetWidth, height: element.offsetHeight }),
      place(placement) {
        element.hidden = !placement.visible;
        if (!placement.visible) return;
        element.style.left = `${placement.position[0]}px`;
        element.style.top = `${placement.position[1]}px`;
      },
      dispose() { element.remove(); },
    };
  });

  on('labels.layout', (rr, e) => e.labels.map(label => {
    const point = new rr.THREE.Box3().setFromObject(label.targets[0]).getCenter(new rr.THREE.Vector3()).project(e.camera);
    const visible = point.z > -1 && point.z < 1;
    const x = (point.x * 0.5 + 0.5) * e.viewport.width;
    const y = (-point.y * 0.5 + 0.5) * e.viewport.height;
    return { id: label.id, visible, anchor: [x, y], position: [x + 12, y - 12], side: 'right' };
  }));
}
