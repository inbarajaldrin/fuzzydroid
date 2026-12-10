/*
 * The spec's `frameOverlays`: X/Y/Z axis triads per source frame, sampled on the shared
 * timeline, with a Frame sources panel for visibility and focus.
 * Reference: https://github.com/mrdoob/three.js
 */
function axis(THREE, which, color, length, width) {
  const mesh = new THREE.Mesh(
    new THREE.CylinderGeometry(width / 2, width / 2, length, 16),
    new THREE.MeshBasicMaterial({ color }),
  );
  if (which === 'x') {
    mesh.rotation.z = -Math.PI / 2;
    mesh.position.x = length / 2;
  } else if (which === 'y') mesh.position.y = length / 2;
  else {
    mesh.rotation.x = Math.PI / 2;
    mesh.position.z = length / 2;
  }
  return mesh;
}

export function register(on) {
  const panes = new WeakMap();
  const recordsOf = rr => (panes.get(rr) || { records: [], tracks: [] });

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    const overlays = rr.spec.frameOverlays || [];
    if (!overlays.length) return scene;
    rr.ui.mount('frames', {
      title: 'Frame sources', order: 60,
      model: {
        overlays: overlays.map(overlay => ({
          id: overlay.id, label: overlay.label, visible: overlay.visible,
          note: `${overlay.authority.kind} · ${overlay.samplingClock} · ${overlay.authority.reference}`,
          frames: overlay.frames.map(frame => ({ id: frame.id, label: frame.label, title: frame.parent ? `${frame.parent} → ${frame.id}` : frame.id })),
        })),
      },
      actions: {
        setVisible: (id, visible) => rr.state.set('frames', id, Boolean(visible)),
        focus: (overlayId, frameId) => {
          const record = recordsOf(rr).records.find(item => item.overlay.id === overlayId && item.definition.id === frameId);
          if (!record) return;
          // A focus on the frame's origin from the same direction, no closer than four axis lengths so
          // the whole triad stays in view: the current distance as a focus intent, a nearer view as an
          // explicit pose backed off to that distance.
          const position = record.group.getWorldPosition(new rr.THREE.Vector3());
          const subject = `${overlayId}/${frameId}`;
          const nearest = record.overlay.axisLength * 4;
          const offset = rr.camera.position.clone().sub(rr.controls.target);
          if (offset.length() >= nearest) {
            rr.emit('camera.set', { reason: 'focus', target: position.toArray(), subject });
          } else {
            const eye = position.clone().addScaledVector(offset.normalize(), nearest);
            rr.emit('camera.set', { reason: 'focus', camera: { position: eye.toArray() }, target: position.toArray(), subject });
          }
        },
      },
    });
    return scene;
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const overlays = rr.spec.frameOverlays || [];
    if (!overlays.length) return;
    const THREE = rr.THREE;
    const entry = { records: [], tracks: [] };
    overlays.forEach(overlay => overlay.frames.forEach(definition => {
      const group = new THREE.Group();
      group.name = `frame.${overlay.id}.${definition.id}`;
      group.visible = overlay.visible;
      group.add(
        axis(THREE, 'x', 0xef4444, overlay.axisLength, overlay.lineWidth),
        axis(THREE, 'y', 0x22c55e, overlay.axisLength, overlay.lineWidth),
        axis(THREE, 'z', 0x3b82f6, overlay.axisLength, overlay.lineWidth),
      );
      rr.scene.add(group);
      rr.parts.depth(rr.parts.dress(group, 'frame-overlay'), 'over');   // a triad shows through the parts it sits in
      entry.records.push({ overlay, definition, group });
    }));
    entry.records.forEach(record => {
      const first = record.definition.samples[0];
      record.group.position.fromArray(first.position);
      record.group.quaternion.fromArray(first.quaternion).normalize();
      if (record.definition.samples.length < 2) return;
      const definition = {
        target: record.definition.id, delay: 0, easing: 'linear',
        keys: record.definition.samples.map(sample => ({ t: sample.t, position: sample.position, quaternion: sample.quaternion })),
      };
      entry.tracks.push({ id: `${record.overlay.id}/${record.definition.id}`, object: record.group, ...rr.track.prepare(definition, record.group) });
    });
    panes.set(rr, entry);
    const longest = entry.tracks.reduce((value, track) => Math.max(value, track.duration), 0);
    if (longest > rr.time.duration) rr.state.set('transport', 'duration', longest);
  });

  // These groups belong to this mod, so it commits their sampled poses itself.
  on('timeline.sample', (rr, e, next) => {
    const result = next(e);
    const { tracks } = recordsOf(rr);
    if (!tracks.length) return result;
    const frames = { ...result.frames };
    tracks.forEach(track => {
      const pose = rr.track.sample(track, e.time);
      track.object.position.copy(pose.position);
      track.object.quaternion.copy(pose.quaternion);
      frames[track.id] = pose;
    });
    return { ...result, frames };
  });

  on('state.set', { domain: 'frames' }, (rr, e, next) => {
    const result = next(e);
    recordsOf(rr).records.filter(record => record.overlay.id === e.key)
      .forEach(record => { record.group.visible = Boolean(result.value); });
    return result;
  });

  on('ui.render', { slot: 'panel:frames' }, (rr, e, next) => {
    next(e);
    e.model.overlays.forEach(overlay => {
      const label = document.createElement('label');
      label.className = 'toggle-row';
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.checked = overlay.visible;
      input.addEventListener('change', () => e.actions.setVisible(overlay.id, input.checked));
      label.append(input, document.createTextNode(overlay.label));
      const note = document.createElement('p');
      note.className = 'empty';
      note.textContent = overlay.note;
      const buttons = document.createElement('div');
      buttons.className = 'button-row';
      overlay.frames.forEach(frame => {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = frame.label;
        button.title = frame.title;
        button.addEventListener('click', () => e.actions.focus(overlay.id, frame.id));
        buttons.append(button);
      });
      e.mount.append(label, note, buttons);
    });
    return { update() {} };
  });
}
