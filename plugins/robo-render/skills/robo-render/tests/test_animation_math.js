#!/usr/bin/env node
/* Exercise the shipped track sampler against the exact vendored three.js build. */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.resolve(__dirname, '..');
global.window = global;
vm.runInThisContext(fs.readFileSync(path.join(root, 'assets/robo-render-vendor.iife.js'), 'utf8'));
vm.runInThisContext(fs.readFileSync(path.join(root, 'assets/robo-render-track.js'), 'utf8'));

const THREE = global.RoboRenderVendor.THREE;
const object = new THREE.Object3D();
object.position.set(1, 2, 3);
const track = global.RoboRenderTrack.prepare({
  delay: 0.5,
  easing: 'linear',
  keys: [
    {t: 0, position: [0, 0, 0]},
    {t: 1, quaternion: [0, 0, 1, 0]},
    {t: 2, position: [2, 0, 0]},
  ],
}, object);

function close(actual, expected, tolerance = 1e-10) {
  if (actual.length !== expected.length || actual.some((value, index) => Math.abs(value - expected[index]) > tolerance)) {
    throw new Error(`expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

close(global.RoboRenderTrack.sample(track, 0.25).position.toArray(), [1, 2, 3]);
close(global.RoboRenderTrack.sample(track, 1.0).position.toArray(), [0, 0, 0]);
close(global.RoboRenderTrack.sample(track, 2.0).position.toArray(), [1, 0, 0]);
const first = global.RoboRenderTrack.sample(track, 1.25);
global.RoboRenderTrack.sample(track, 2.5);
const repeated = global.RoboRenderTrack.sample(track, 1.25);
close(first.position.toArray(), repeated.position.toArray());
close(first.quaternion.toArray(), repeated.quaternion.toArray());
if (track.duration !== 2.5) throw new Error(`expected duration 2.5, got ${track.duration}`);
const smallDistance = global.RoboRenderTrack.frameDistance(0.045, Math.PI / 4, 16 / 9, 1.2);
const largeDistance = global.RoboRenderTrack.frameDistance(0.45, Math.PI / 4, 16 / 9, 1.2);
if (Math.abs(largeDistance / smallDistance - 10) > 1e-10) throw new Error('framing is not scale invariant');

const Track = global.RoboRenderTrack;
const position = Track.prepareJoint({mode: 'position', delay: 0.5, easing: 'linear', keys: [
  {t: 0, value: 0.2}, {t: 1, value: 1.2}, {t: 3, value: -0.8},
]}, 5);
close([Track.sampleJoint(position, 0), Track.sampleJoint(position, 0.5)], [0.2, 0.2]);
close([Track.sampleJoint(position, 1.0), Track.sampleJoint(position, 1.5)], [0.7, 1.2]);
close([Track.sampleJoint(position, 2.5), Track.sampleJoint(position, 9)], [0.2, -0.8]);
if (position.duration !== 3.5) throw new Error(`joint position duration ${position.duration}`);
const eased = Track.prepareJoint({mode: 'position', delay: 0, easing: 'easeInOut', keys: [{t: 0, value: 0}, {t: 1, value: 1}]}, 0);
close([Track.sampleJoint(eased, 0.25)], [0.15625]);
const rate = Track.prepareJoint({mode: 'rate', delay: 1, rate: 2 * Math.PI, duration: 2}, 0.5);
close([Track.sampleJoint(rate, 0), Track.sampleJoint(rate, 1.5), Track.sampleJoint(rate, 3), Track.sampleJoint(rate, 10)],
  [0.5, 0.5 + Math.PI, 0.5 + 4 * Math.PI, 0.5 + 4 * Math.PI]);
const started = Track.prepareJoint({mode: 'rate', delay: 0, rate: -1, duration: 1, start: 2}, 0.5);
close([Track.sampleJoint(started, 0.5)], [1.5]);
if (rate.duration !== 3) throw new Error(`joint rate duration ${rate.duration}`);
close([Track.sampleJoint(position, 2.1), Track.sampleJoint(position, 0.7), Track.sampleJoint(position, 2.1)],
  [Track.sampleJoint(position, 2.1), Track.sampleJoint(position, 0.7), Track.sampleJoint(position, 2.1)]);

console.log(JSON.stringify({animationMath: 'PASS', duration: track.duration, deterministic: true, smallPartRadiusMm: 45, framingScaleInvariant: true, jointTracks: 'PASS'}));
