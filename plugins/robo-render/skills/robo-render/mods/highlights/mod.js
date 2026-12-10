/*
 * The spec's `highlights` (schema.json): tint (and optionally fade) each target once every asset
 * exists. Highlights that carry a `note` are listed in the Highlights panel, a legend whose rows
 * focus their target.
 * Reference: https://github.com/mrdoob/three.js
 */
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

export function register(on) {
  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const highlights = Array.isArray(rr.spec.highlights) ? rr.spec.highlights : [];
    highlights.forEach((highlight, index) => {
      const targets = rr.resolve(highlight.target);
      if (!targets.length) {
        rr.refuse('TARGET_NOT_FOUND', `highlights[${index}].target ${JSON.stringify(highlight.target)} resolves to nothing in the loaded model. ${knownTargets(rr, highlight.target)}`);
      }
      const state = { highlight: highlight.color };
      if (highlight.opacity !== undefined) state.opacity = highlight.opacity;
      targets.forEach(root => root.traverse(object => {
        if (!object.isMesh) return;
        const slots = Array.isArray(object.material) ? object.material : [object.material];
        slots.forEach((material, slot) => rr.emit('material.apply', { mesh: object, slot, material, reason: 'highlight', state }));
      }));
    });
    const notes = highlights.filter(highlight => highlight.note && rr.resolve(highlight.target).length);
    if (!notes.length) return;
    rr.ui.mount('highlights', {
      title: 'Highlights', order: 15,
      model: { items: notes.map(highlight => ({ target: highlight.target, color: highlight.color, note: highlight.note })) },
      actions: {
        focus: target => rr.emit('camera.set', { reason: 'focus', subject: target }),
      },
    });
  });

  on('ui.render', { slot: 'panel:highlights' }, (rr, e, next) => {
    next(e);
    const list = document.createElement('div');
    list.className = 'part-list';
    e.model.items.forEach(item => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'part-button';
      row.title = item.target;
      const swatch = document.createElement('span');
      swatch.className = 'part-swatch';
      swatch.style.background = item.color;
      const note = document.createElement('span');
      note.className = 'part-name';
      note.textContent = item.note;
      row.append(swatch, note);
      row.addEventListener('click', () => e.actions.focus(item.target));
      list.append(row);
    });
    e.mount.append(list);
    return { update() {} };
  });
}
