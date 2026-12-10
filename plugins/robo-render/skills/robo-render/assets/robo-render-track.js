/*
 * Deterministic sampling of per-asset pose tracks and named-joint tracks for robo-render.
 * Reference: https://github.com/mrdoob/three.js
 */
(function (root) {
  'use strict';

  const THREE = root.RoboRenderVendor && root.RoboRenderVendor.THREE;
  if (!THREE) throw new Error('RoboRenderTrack requires the vendored three.js bundle first.');

  function prepare(definition, object) {
    const basePosition = object.position.clone();
    const baseQuaternion = object.quaternion.clone().normalize();
    let position = basePosition.clone();
    let quaternion = baseQuaternion.clone();
    const keys = definition.keys.map(key => {
      if (key.position) position = new THREE.Vector3().fromArray(key.position);
      if (key.quaternion) quaternion = new THREE.Quaternion().fromArray(key.quaternion).normalize();
      return { t: key.t, position: position.clone(), quaternion: quaternion.clone() };
    });
    return {
      keys, basePosition, baseQuaternion,
      delay: definition.delay,
      easing: definition.easing,
      duration: definition.delay + keys[keys.length - 1].t,
    };
  }

  function easedFraction(value, easing) {
    const fraction = THREE.MathUtils.clamp(value, 0, 1);
    return easing === 'easeInOut' ? fraction * fraction * (3 - 2 * fraction) : fraction;
  }

  function sample(track, absoluteTime) {
    if (absoluteTime < track.delay) {
      return { position: track.basePosition.clone(), quaternion: track.baseQuaternion.clone() };
    }
    const localTime = absoluteTime - track.delay;
    const first = track.keys[0];
    let left = { t: 0, position: track.basePosition, quaternion: track.baseQuaternion };
    let right = first;
    if (localTime >= first.t) {
      left = first;
      right = first;
      for (let index = 1; index < track.keys.length; index += 1) {
        right = track.keys[index];
        if (localTime <= right.t) break;
        left = right;
      }
    }
    if (localTime >= track.keys[track.keys.length - 1].t) left = right = track.keys[track.keys.length - 1];
    const span = right.t - left.t;
    const fraction = span > 0 ? easedFraction((localTime - left.t) / span, track.easing) : 0;
    return {
      position: left.position.clone().lerp(right.position, fraction),
      quaternion: new THREE.Quaternion().slerpQuaternions(left.quaternion, right.quaternion, fraction).normalize(),
    };
  }

  // A named-joint track: `position` interpolates keyed values; `rate` moves a continuous joint at
  // a constant rate for `duration` seconds from `start` (default: the joint's value at load).
  function prepareJoint(definition, initialValue) {
    if (definition.mode === 'rate') {
      const start = definition.start === undefined ? Number(initialValue || 0) : definition.start;
      return {
        mode: 'rate', start, rate: definition.rate, delay: definition.delay,
        activeDuration: definition.duration, duration: definition.delay + definition.duration,
      };
    }
    return {
      mode: 'position', keys: definition.keys, delay: definition.delay, easing: definition.easing,
      duration: definition.delay + definition.keys[definition.keys.length - 1].t,
    };
  }

  function sampleJoint(track, absoluteTime) {
    if (track.mode === 'rate') {
      return track.start + track.rate * THREE.MathUtils.clamp(absoluteTime - track.delay, 0, track.activeDuration);
    }
    const localTime = absoluteTime - track.delay;
    const last = track.keys[track.keys.length - 1];
    if (localTime <= 0) return track.keys[0].value;
    if (localTime >= last.t) return last.value;
    let index = 1;
    while (track.keys[index].t < localTime) index += 1;
    const left = track.keys[index - 1];
    const right = track.keys[index];
    const fraction = easedFraction((localTime - left.t) / (right.t - left.t), track.easing);
    return left.value + (right.value - left.value) * fraction;
  }

  function frameDistance(radius, verticalFovRadians, aspect, padding) {
    const horizontalFov = 2 * Math.atan(Math.tan(verticalFovRadians / 2) * Math.max(aspect, 0.01));
    return radius / Math.sin(Math.min(verticalFovRadians, horizontalFov) / 2) * padding;
  }

  root.RoboRenderTrack = Object.freeze({ prepare, sample, prepareJoint, sampleJoint, easedFraction, frameDistance });
}(typeof window !== 'undefined' ? window : globalThis));
