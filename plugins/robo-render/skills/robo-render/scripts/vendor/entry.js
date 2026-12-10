/*
 * Bundle entry for pinned upstream code.
 * Reference: https://github.com/mrdoob/three.js
 * Reference: https://github.com/gkjohnson/urdf-loaders
 */
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { EffectComposer } from 'three/examples/jsm/postprocessing/EffectComposer.js';
import { RenderPass } from 'three/examples/jsm/postprocessing/RenderPass.js';
import { SSAOPass } from 'three/examples/jsm/postprocessing/SSAOPass.js';
import { OutputPass } from 'three/examples/jsm/postprocessing/OutputPass.js';
import URDFLoader from 'urdf-loader/src/URDFLoader.js';

globalThis.RoboRenderVendor = Object.freeze({
  THREE, OrbitControls, GLTFLoader, URDFLoader, EffectComposer, RenderPass, SSAOPass, OutputPass,
});
