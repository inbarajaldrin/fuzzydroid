/*
 * Asset pose tracks (the spec's `animations`), named URDF joint tracks (`jointAnimations`), and
 * the transport: play, pause, scrub, loop, speed. Playback state lives in state domain
 * `transport` (`time`, `duration`, `playing`, `loop`, `speed`, `enabled`); the Animation panel
 * only renders it, so a layout mod can replace the panel without touching playback. Setting
 * `transport`/`time` clamps it to the duration and runs timeline.sample (reason `playback` from the
 * render loop's ticks, else `seek`). Joint values leave timeline.sample in `joints`.
 * Reference: https://github.com/mrdoob/three.js
 */
function transport(rr) {
  const get = key => rr.state.get('transport', key);
  return { time: get('time') || 0, duration: get('duration') || 0, playing: Boolean(get('playing')), loop: get('loop') !== false, speed: get('speed') || 1 };
}

function articulation(rr) {
  const record = Object.values(rr.assets).find(item => item.capabilities && item.capabilities.articulation);
  return record ? record.capabilities.articulation : null;
}

function hasMotion(spec) {
  return (spec.animations || []).length > 0 || (spec.jointAnimations || []).length > 0
    || (spec.frameOverlays || []).some(overlay => overlay.frames.some(frame => frame.samples.length > 1));
}

export function register(on) {
  const panes = new WeakMap();

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    if (!hasMotion(rr.spec)) return scene;
    rr.state.set('transport', 'enabled', true);
    const panel = rr.ui.mount('animation', {
      title: 'Animation', order: 20, model: transport(rr),
      actions: {
        toggle: () => {
          const now = transport(rr);
          if (!now.duration) return;
          if (!now.playing && now.time >= now.duration) rr.time.set(0);
          rr.state.set('transport', 'playing', !now.playing);
        },
        seek: time => rr.time.set(Number(time)),
        setLoop: value => rr.state.set('transport', 'loop', Boolean(value)),
        setSpeed: value => rr.state.set('transport', 'speed', Number(value)),
      },
    });
    panes.set(rr, { panel, tracks: [], joints: [] });
    return scene;
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const entry = panes.get(rr);
    if (!entry) return;
    let duration = rr.time.duration;
    entry.tracks = (rr.spec.animations || []).map(definition => {
      const object = rr.resolve(definition.target)[0];
      if (!object) rr.refuse('TARGET_NOT_FOUND', `Animation target ${definition.target} does not exist.`);
      const prepared = rr.track.prepare(definition, object);
      duration = Math.max(duration, prepared.duration);
      return { target: definition.target, object, ...prepared };
    });
    const robot = articulation(rr);
    entry.joints = (rr.spec.jointAnimations || []).map(definition => {
      const joint = robot && robot.joint(definition.joint);
      if (!joint) rr.refuse('JOINT_TARGET_NOT_FOUND', `Joint animation target ${definition.joint} does not exist.`);
      if (joint.type === 'fixed' || joint.mimic) {
        rr.refuse('JOINT_ANIMATION_UNSUPPORTED', `Joint ${definition.joint} is fixed or follows another joint and cannot own a track.`);
      }
      const prepared = rr.track.prepareJoint(definition, joint.value);
      duration = Math.max(duration, prepared.duration);
      return { name: definition.joint, ...prepared };
    });
    rr.state.set('transport', 'duration', duration);
    rr.time.set(0);
  });

  on('timeline.sample', (rr, e, next) => {
    const result = next(e);
    const entry = panes.get(rr);
    if (!entry || (!entry.tracks.length && !entry.joints.length)) return result;
    const poses = { ...result.poses };
    entry.tracks.forEach(track => { poses[track.target] = rr.track.sample(track, e.time); });
    const joints = { ...result.joints };
    entry.joints.forEach(track => { joints[track.name] = rr.track.sampleJoint(track, e.time); });
    return { ...result, poses, joints };
  });

  on('tick', (rr, e, next) => {
    const entry = panes.get(rr);
    const now = entry && transport(rr);
    if (now && now.playing && now.duration > 0) {
      let time = now.time + e.delta * now.speed;
      if (time >= now.duration) {
        if (now.loop) time %= now.duration;
        else {
          time = now.duration;
          rr.state.set('transport', 'playing', false);
        }
      }
      rr.state.set('transport', 'time', time, 'playback');
    }
    return next(e);
  });

  on('state.set', { domain: 'transport' }, (rr, e, next) => {
    const result = next(e);
    const entry = panes.get(rr);
    if (entry) entry.panel.update(transport(rr));
    return result;
  });

  // The timeline: a time is clamped to the duration and sampled.
  on('state.set', { domain: 'transport', key: 'time' }, (rr, e, next) => {
    const time = rr.THREE.MathUtils.clamp(Number(e.value) || 0, 0, rr.time.duration);
    const result = next(time === e.value ? e : { ...e, value: time });
    rr.emit('timeline.sample', { time: result.value, reason: e.source === 'playback' ? 'playback' : 'seek' });
    return result;
  });

  // Camera fitting frames every pose the tracks visit, not just the current one.
  on('views.bounds', (rr, e, next) => {
    const result = next(e);
    const entry = panes.get(rr);
    if (!entry) return result;
    entry.tracks.forEach(track => {
      const savedPosition = track.object.position.clone();
      const savedQuaternion = track.object.quaternion.clone();
      const poses = [{ position: track.basePosition, quaternion: track.baseQuaternion }, ...track.keys];
      poses.forEach(pose => {
        track.object.position.copy(pose.position);
        track.object.quaternion.copy(pose.quaternion);
        track.object.updateWorldMatrix(true, true);
        e.add(track.object);
      });
      track.object.position.copy(savedPosition);
      track.object.quaternion.copy(savedQuaternion);
    });
    const robot = entry.joints.length && articulation(rr);
    if (robot) {
      // Sample the joint tracks across the timeline and frame every pose the robot passes through.
      const saved = entry.joints.map(track => [track.name, robot.joint(track.name).value]);
      const root = Object.values(rr.assets).find(item => item.capabilities && item.capabilities.articulation).root;
      const duration = Math.max(...entry.joints.map(track => track.duration));
      const times = new Set();
      for (let step = 0; step <= 24; step += 1) times.add(duration * step / 24);
      entry.joints.forEach(track => (track.keys || []).forEach(key => times.add(track.delay + key.t)));
      for (const time of times) {
        entry.joints.forEach(track => robot.robot.setJointValue(track.name, rr.track.sampleJoint(track, time)));
        root.updateWorldMatrix(true, true);
        e.add(root);
      }
      saved.forEach(([name, value]) => robot.robot.setJointValue(name, value));
      root.updateWorldMatrix(true, true);
    }
    return result;
  });

  on('ui.render', { slot: 'panel:animation' }, (rr, e, next) => {
    next(e);
    const element = (tag, className, text) => {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (text !== undefined) node.textContent = text;
      return node;
    };
    e.mount.classList.add('animation-controls');
    const bar = element('div', 'transport');
    const play = element('button', 'play-button', 'Play');
    play.type = 'button';
    const readout = element('output', 'time-readout', '0.00 / 0.00 s');
    bar.append(play, readout);
    const scrubber = element('input', 'timeline');
    scrubber.type = 'range';
    scrubber.min = '0';
    scrubber.max = '0.001';
    scrubber.step = '0.001';
    scrubber.value = '0';
    const options = element('div', 'playback-options');
    const loopLabel = element('label', 'toggle-row compact');
    const loop = element('input');
    loop.type = 'checkbox';
    loop.checked = true;
    loopLabel.append(loop, document.createTextNode('Loop'));
    const speedLabel = element('label', 'speed-control');
    speedLabel.append(document.createTextNode('Speed'));
    const speed = element('select');
    for (const value of [0.25, 0.5, 1, 2]) {
      const option = element('option', '', `${value}×`);
      option.value = String(value);
      option.selected = value === 1;
      speed.append(option);
    }
    speedLabel.append(speed);
    options.append(loopLabel, speedLabel);
    e.mount.append(bar, scrubber, options);
    play.addEventListener('click', () => e.actions.toggle());
    scrubber.addEventListener('input', () => e.actions.seek(Number(scrubber.value)));
    loop.addEventListener('change', () => e.actions.setLoop(loop.checked));
    speed.addEventListener('change', () => e.actions.setSpeed(Number(speed.value)));
    const update = model => {
      scrubber.max = String(Math.max(model.duration, 0.001));
      play.disabled = model.duration <= 0;
      play.textContent = model.playing ? 'Pause' : 'Play';
      play.setAttribute('aria-pressed', String(model.playing));
      scrubber.value = String(model.time);
      readout.textContent = `${model.time.toFixed(2)} / ${model.duration.toFixed(2)} s`;
      loop.checked = model.loop;
    };
    return { update };
  });
}
