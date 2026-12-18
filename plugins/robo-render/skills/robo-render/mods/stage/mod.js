/*
 * The stage a style asks for with the `stage` scene token (rr.ui.theme): the lights, the ground
 * and the canvas around the content, placed each time the views mod fits the stage (views.stage),
 * and the renderer's tone mapping. Every built-in style is this stage with its own values; a user
 * style gets it the same way, by setting the token. Without the token it does nothing.
 *
 * The token (references/mods.md, UI slots and theme tokens) names a light rig and turns on the
 * stage options it wants:
 *   lights      `fixed`: a hemisphere, a shadow-casting key and a fill placed around the content;
 *               `view`: a hemisphere, a key split into a shadow-casting share and an unshadowed
 *               copy aimed from just behind the camera, and a rim from the opposite side, aimed
 *               at each preset or fit and still while orbiting
 *   toneMapping `aces` (the core's) or `none`; `exposure`
 *   canvas      `light` or `dark`: a flat CAD canvas as the pane background; `none`
 *   grid        `lines`: a fixed grid of lines; `adaptive`: CAD layout lines spaced by the zoom; `none`
 *   axes        the two horizontal source axes as coloured lines through the origin
 *   shadow      `contact`: a shadow-catching ground under the content; `top-down`: a soft
 *               shadow cast straight down; `none`
 *   reflection  a faint mirror image of the content in the ground
 *   floor       a #rrggbb colour: a visible floor under the content, solid out to the horizon fade
 *               the grid uses (it follows the camera's distance, so the floor shows no edge at any
 *               zoom), beneath the grid, axes, shadow and reflection; `none`. An adaptive grid with a floor and no
 *               canvas draws in the light or dark canvas's ink by the floor's brightness
 *   groundAt    the CAD ground's height: `lowest` point of the content, or `origin`
 *
 * Shadow maps fit the content: each shadow camera spans the content's bounding sphere, and its
 * depth and normal biases are a fixed share of one shadow-map texel at that span, so a part of any
 * size gets the same shadow and no self-shadow banding (acne) on its faces.
 *
 * Every grid and ground lies at the content's foot (the CAD ground at its lowest point or the
 * origin, the contact ground at its lowest point, the fixed grid and its contact ground a little
 * under it) and declares the depth role `below` (rr.parts.depth), so the content standing on it
 * wins every depth tie at every distance. The floor, the top-down shadow and the reflection show
 * only while the camera is above the ground, fading as it crosses (ABOVE_FADE); the grid and the
 * axes stay from below.
 *
 * The fixed grid and the contact ground are stage dressing named `grid` and `ground`; the CAD
 * ground (floor, adaptive grid, axes, top-down shadow, reflection) is one shader on one transparent plane,
 * stage dressing named `ground`, so it composites the same way straight to the canvas and through
 * a post effect. Its shadow is a top-down silhouette of the assets (an orthographic pass with a
 * flat material, blurred twice), independent of the lights and of the view, so it is drawn again
 * only when what casts it changes. Its reflection renders the assets
 * from the camera mirrored in the ground (an oblique near plane clips what is under it) into a
 * half-size target with a depth texture; the ground reads the reflected point's height from that
 * depth and fades the reflection with it. Both passes draw only asset roots, into their own
 * targets, and put the renderer's target back, so the render chain of the mods below runs
 * unchanged. Perspective and orthographic cameras alike: the grid level follows metres per pixel at
 * the target, the horizon fade the distance a perspective camera would need to show the same view,
 * and the mirror camera is of the pane camera's own kind.
 *
 * Reference: https://github.com/mrdoob/three.js
 * Reference: https://github.com/mrdoob/three.js/blob/r185/examples/jsm/objects/Reflector.js
 * Reference: https://github.com/mrdoob/three.js/blob/r185/examples/webgl_shadow_contact.html
 */

// ---------------------------------------------------------------- the token

const RIG_FIELDS = {
  fixed: ['hemiSky', 'hemiGround', 'hemi', 'keyColor', 'key', 'fillColor', 'fill'],
  view: ['hemiSky', 'hemiGround', 'hemi', 'key', 'keyShadowShare', 'rim', 'shadowMapSize'],
};
const CHOICES = {
  toneMapping: ['aces', 'none'],
  canvas: ['light', 'dark', 'none'],
  grid: ['lines', 'adaptive', 'none'],
  shadow: ['contact', 'top-down', 'none'],
  groundAt: ['lowest', 'origin'],
};
const NEEDS = {
  'grid:lines': ['gridColor', 'gridColor2', 'gridOpacity'],
  'shadow:contact': ['shadowColor', 'shadowOpacity'],
};
const FLAGS = ['axes', 'reflection'];

// The token's canvas, or null for none.
function canvasOf(token) {
  return token.canvas && token.canvas !== 'none' ? token.canvas : null;
}

// The token's floor colour, or null for none.
function floorOf(token) {
  return token.floor && token.floor !== 'none' ? token.floor : null;
}

// The ink an adaptive grid draws in: the canvas's, else the light or dark canvas's by the floor's
// brightness (relative luminance of its sRGB channels).
function inkOf(token) {
  if (canvasOf(token)) return CANVASES[canvasOf(token)];
  const floor = floorOf(token);
  if (!floor) return CANVASES.light;
  const [r, g, b] = [1, 3, 5].map(i => parseInt(floor.slice(i, i + 2), 16) / 255);
  return CANVASES[0.2126 * r + 0.7152 * g + 0.0722 * b >= 0.5 ? 'light' : 'dark'];
}

// The style's stage token, checked once per pane: a token that cannot be built stops the viewer
// with a message naming the field and what it takes.
function readToken(rr) {
  const token = rr.ui.theme.get('stage');
  if (token === undefined || token === null) return null;
  const wrong = message => { throw new Error(`the style's stage token ${message} (references/mods.md, UI slots and theme tokens)`); };
  if (typeof token !== 'object') wrong('must be an object');
  if (!RIG_FIELDS[token.lights]) wrong(`needs lights 'fixed' or 'view', not ${JSON.stringify(token.lights)}`);
  const need = fields => fields.forEach(field => {
    if (token[field] === undefined) wrong(`needs ${field} for ${JSON.stringify(token.lights)} lights and its options`);
  });
  need(RIG_FIELDS[token.lights]);
  Object.entries(CHOICES).forEach(([field, values]) => {
    if (token[field] !== undefined && !values.includes(token[field])) {
      wrong(`sets ${field} ${JSON.stringify(token[field])}; it takes ${values.map(value => `'${value}'`).join(' or ')}`);
    }
  });
  Object.entries(NEEDS).forEach(([choice, fields]) => {
    const [field, value] = choice.split(':');
    if (token[field] === value) need(fields);
  });
  FLAGS.forEach(field => {
    if (token[field] !== undefined && typeof token[field] !== 'boolean') wrong(`sets ${field} ${JSON.stringify(token[field])}; it takes true or false`);
  });
  if (token.floor !== undefined && token.floor !== 'none' && !(typeof token.floor === 'string' && /^#[0-9a-fA-F]{6}$/.test(token.floor))) {
    wrong(`sets floor ${JSON.stringify(token.floor)}; it takes a colour as #rrggbb or 'none'`);
  }
  if (token.grid === 'adaptive' && !canvasOf(token) && !floorOf(token)) {
    wrong("sets grid 'adaptive' without a canvas or a floor; the adaptive grid's ink is theirs, so set canvas 'light' or 'dark', or a floor colour");
  }
  return token;
}

// ---------------------------------------------------------------- shadows that fit the content

const SHADOW_SPAN = 1.15;          // the shadow camera's half-width, in content radii
const SHADOW_DEPTH = 1.6;          // its depth either side of the content centre, in content radii
const NORMAL_BIAS_TEXELS = 1;      // offset along the surface normal, in shadow-map texels per texel of filter radius
const DEPTH_BIAS_TEXELS = 0.1;     // depth offset toward the light, in shadow-map texels

// Fit a directional light's shadow camera around the content it lights from `distance` away. A
// soft (PCF) shadow compares texels up to its radius away, so a lit face must clear the map that
// far: the normal offset grows with the filter radius.
function fitShadow(light, radius, distance) {
  const camera = light.shadow.camera;
  camera.left = camera.bottom = -radius * SHADOW_SPAN;
  camera.right = camera.top = radius * SHADOW_SPAN;
  camera.near = Math.max(distance - radius * SHADOW_DEPTH, radius * 0.01);
  camera.far = distance + radius * SHADOW_DEPTH;
  camera.updateProjectionMatrix();
  const texel = (2 * radius * SHADOW_SPAN) / light.shadow.mapSize.x;
  light.shadow.normalBias = texel * NORMAL_BIAS_TEXELS * Math.max(1, light.shadow.radius);
  light.shadow.bias = -(texel * DEPTH_BIAS_TEXELS) / (camera.far - camera.near);
}

// ---------------------------------------------------------------- light rigs

const FIXED_MAP_SIZE = 1024;
const FIXED_KEY = [1.8, 3.2, 2.4];      // key position from the centre, in content radii
const FIXED_FILL = [-2.4, 1.4, -1.8];

class FixedRig {
  constructor(THREE, scene, token) {
    this.THREE = THREE;
    scene.add(new THREE.HemisphereLight(token.hemiSky, token.hemiGround, token.hemi));
    this.key = new THREE.DirectionalLight(token.keyColor, token.key);
    this.key.castShadow = true;
    this.key.shadow.mapSize.set(FIXED_MAP_SIZE, FIXED_MAP_SIZE);
    this.fill = new THREE.DirectionalLight(token.fillColor, token.fill);
    scene.add(this.key, this.key.target, this.fill, this.fill.target);
  }

  // The floor the fixed grid and the contact ground sit on, a little under the content, and how far they reach.
  floor(e) {
    return { y: e.bounds.min.y - e.radius * 0.025, centre: null, scale: e.radius * 8.2 };
  }

  place(e) {
    const { center, radius } = e;
    const THREE = this.THREE;
    const offset = new THREE.Vector3(...FIXED_KEY).multiplyScalar(radius);
    this.key.position.copy(center).add(offset);
    this.key.target.position.copy(center);
    this.fill.position.copy(center).add(new THREE.Vector3(...FIXED_FILL).multiplyScalar(radius));
    this.fill.target.position.copy(center);
    fitShadow(this.key, radius, offset.length());
  }

  aim() {}
}

// Light travel directions relative to the view: degrees about +Y from the camera's horizontal
// line of sight, and degrees below the horizon.
const VIEW_KEY = { azimuth: -1.5, elevation: 50.8 };
const VIEW_RIM = { azimuth: 183.3, elevation: 19.0 };
const VIEW_DISTANCE = 4;           // lights sit this many content radii from the centre
const VIEW_SHADOW_RADIUS = 4;

function travel(THREE, forward, { azimuth, elevation }) {
  const horizontal = forward.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), THREE.MathUtils.degToRad(azimuth));
  const down = THREE.MathUtils.degToRad(elevation);
  return new THREE.Vector3(horizontal.x * Math.cos(down), -Math.sin(down), horizontal.z * Math.cos(down)).normalize();
}

class ViewRig {
  constructor(THREE, scene, token) {
    this.THREE = THREE;
    const shadowed = light => {
      light.castShadow = true;
      light.shadow.mapSize.set(token.shadowMapSize, token.shadowMapSize);
      light.shadow.radius = VIEW_SHADOW_RADIUS;
      return light;
    };
    const hemi = new THREE.HemisphereLight(token.hemiSky, token.hemiGround, token.hemi);
    this.keyShadow = shadowed(new THREE.DirectionalLight(0xffffff, token.key * token.keyShadowShare));
    this.keyFill = new THREE.DirectionalLight(0xffffff, token.key * (1 - token.keyShadowShare));
    this.rim = shadowed(new THREE.DirectionalLight(0xffffff, token.rim));
    // keyShadow is added before rim, so it is directional shadow 0 in the shader (the contact
    // ground catches it alone).
    scene.add(hemi, this.keyShadow, this.keyShadow.target, this.keyFill, this.keyFill.target, this.rim, this.rim.target);
    this.center = new THREE.Vector3();
    this.radius = 1;
    this.forward = new THREE.Vector3(-1, 0, -1).normalize();
    this.aim();
  }

  // The contact ground sits at the content's lowest point.
  floor(e) {
    return { y: e.bounds.min.y, centre: e.center, scale: e.radius * 12 };
  }

  place(e) {
    this.center.copy(e.center);
    this.radius = e.radius;
    this.aim();
  }

  // Every light at the stage centre minus its travel direction, its shadow fitted.
  aim(forward) {
    const THREE = this.THREE;
    if (forward && forward.lengthSq() > 1e-12) this.forward.copy(forward.normalize());
    const distance = this.radius * VIEW_DISTANCE;
    const put = (light, direction) => {
      light.position.copy(this.center).addScaledVector(direction, -distance);
      light.target.position.copy(this.center);
      light.target.updateMatrixWorld();
      if (light.castShadow) fitShadow(light, this.radius, distance);
    };
    const key = travel(THREE, this.forward, VIEW_KEY);
    put(this.keyShadow, key);
    put(this.keyFill, key);
    put(this.rim, travel(THREE, this.forward, VIEW_RIM));
  }
}

const RIGS = { fixed: FixedRig, view: ViewRig };

// ---------------------------------------------------------------- the contact ground and the fixed grid

function contactGround(THREE, token) {
  const ground = new THREE.Mesh(
    new THREE.PlaneGeometry(1, 1),
    new THREE.ShadowMaterial({ color: token.shadowColor, transparent: true, opacity: token.shadowOpacity, depthWrite: false }),
  );
  // The ground catches the key's shadow only. Parts receive the view rig's rim shadow too, but on
  // the bare ground the low rim would lay long flat slabs toward the camera (a ShadowMaterial
  // cannot weight a shadow by its light's share).
  ground.material.onBeforeCompile = shader => {
    shader.fragmentShader = shader.fragmentShader
      .replace('getShadowMask()', 'stageKeyShadowMask()')
      .replace('void main() {', `float stageKeyShadowMask() {
  #if defined( USE_SHADOWMAP ) && NUM_DIR_LIGHT_SHADOWS > 0
    DirectionalLightShadow key = directionalLightShadows[ 0 ];
    return getShadow( directionalShadowMap[ 0 ], key.shadowMapSize, key.shadowIntensity, key.shadowBias, key.shadowRadius, vDirectionalShadowCoord[ 0 ] );
  #else
    return 1.0;
  #endif
}
void main() {`);
  };
  ground.material.customProgramCacheKey = () => 'stage-key-shadow-ground';
  ground.rotation.x = -Math.PI / 2;
  ground.receiveShadow = true;
  ground.renderOrder = -1;   // blended first, under the grid and everything else
  return ground;
}

// The fixed grid writes no depth: it lies on the contact ground, which it is drawn over (renderOrder).
function linesGrid(THREE, token) {
  const grid = new THREE.GridHelper(1, 40, token.gridColor, token.gridColor2);
  grid.material.transparent = true;
  grid.material.opacity = token.gridOpacity;
  grid.material.depthWrite = false;
  return grid;
}

// ---------------------------------------------------------------- the CAD ground

// Canvas colours, and line ink and levels, measured on a CAD application's own canvas at 1:1 pixels.
const CANVASES = {
  light: { stage: '#ffffff', line: '#000000', minor: 0.06, major: 0.16 },
  dark: { stage: '#2e3440', line: '#ffffff', minor: 0.131, major: 0.313 },
};
const AXIS_ALPHA = 0.33;
const AXIS_COLORS = { X: '#ff0000', Y: '#00ff00', Z: '#0000ff' };
const TOP_SHADOW_ALPHA = 0.2;      // the top-down shadow keeps 80 % of what is under it
const TOP_SHADOW_SIGMA = 0.0075;   // blur, as a share of the content radius
const TOP_SHADOW_SPAN = 2.6;       // shadow map side, in content radii
const TOP_SHADOW_RESOLUTION = 1024;
const REFLECTION_STRENGTH = 0.042;
const REFLECTION_FALLOFF = 0.2;    // height (in content radii) over which the reflection fades to 1/e
const GRID_BASE = 0.01;            // metres; every level is GRID_BASE * 5^k
const GRID_RATIO = 5;
const GRID_PIXELS = 42;            // CSS px between minor lines when a level is fully shown
const LINE_WIDTH = 1;              // CSS px
// The floor, the top-down shadow and the reflection show only from above the ground: they fade in
// as the camera rises through this height over the ground, in orbit distances (the sine of its
// elevation over the orbit target; an orthographic view's, of its line of sight).
const ABOVE_FADE = 0.05;
const FADE_NEAR = 2;               // horizon fade, in camera distances from the orbit target
const FADE_FAR = 6;
// An orthographic view fades as a perspective view of this vertical field (degrees) showing the same height would.
const FADE_EQUIVALENT_FOV = 42;

// Which source axis (rr.parts.axes) lies along internal X and along internal Z, for the two ground lines.
function groundAxes(rr) {
  const axes = rr.parts.axes();
  const along = index => ['X', 'Y', 'Z'].find(name => Math.abs(axes[name][index]) > 0.5);
  return { x: along(0), z: along(2) };
}

const VERTEX = /* glsl */ `
varying vec3 vWorld;
varying vec4 vMirror;
uniform mat4 uMirrorMatrix;
void main() {
  vec4 world = modelMatrix * vec4(position, 1.0);
  vWorld = world.xyz;
  vMirror = uMirrorMatrix * world;
  gl_Position = projectionMatrix * viewMatrix * world;
}`;

const FRAGMENT = /* glsl */ `
varying vec3 vWorld;
varying vec4 vMirror;
uniform vec3 uLine;
uniform float uMinor;
uniform float uMajor;
uniform float uSpacing;
uniform float uBlend;
uniform float uWidth;
uniform vec2 uCentre;
uniform vec2 uFade;
uniform float uGrid;
uniform float uAxes;
uniform vec3 uAxisX;
uniform vec3 uAxisZ;
uniform float uAxisAlpha;
uniform float uShadow;
uniform sampler2D uShadowMap;
uniform vec3 uShadowFrame;
uniform float uShadowAlpha;
uniform float uMirror;
uniform sampler2D uMirrorMap;
uniform sampler2D uMirrorDepth;
uniform mat4 uMirrorProjectionInverse;
uniform mat4 uMirrorCameraWorld;
uniform float uMirrorStrength;
uniform float uMirrorFalloff;
uniform float uGroundY;
uniform float uAbove;
uniform float uFloor;
uniform vec3 uFloorColor;

// Coverage of the line through coordinate 0 (mod 1), width w device px, antialiased.
float lineAt(float coordinate, float w) {
  float perPixel = max(length(vec2(dFdx(coordinate), dFdy(coordinate))), 1e-7);
  float d = abs(fract(coordinate - 0.5) - 0.5) / perPixel;
  return clamp(0.5 * w + 0.5 - d, 0.0, 1.0);
}

// Coverage of the line where v = 0.
float axisAt(float v, float w) {
  float perPixel = max(length(vec2(dFdx(v), dFdy(v))), 1e-9);
  return clamp(0.5 * w + 0.5 - abs(v) / perPixel, 0.0, 1.0);
}

// Lines of one level, faded where their cells shrink below a few pixels.
float level(vec2 p, float spacing, float w) {
  vec2 c = p / spacing;
  vec2 cell = spacing / max(vec2(length(vec2(dFdx(p.x), dFdy(p.x))), length(vec2(dFdx(p.y), dFdy(p.y)))), vec2(1e-7));
  vec2 keep = smoothstep(3.0, 10.0, cell);
  return max(lineAt(c.x, w) * keep.x, lineAt(c.y, w) * keep.y);
}

void over(inout vec4 acc, vec3 colour, float alpha) {
  acc.rgb = colour * alpha + acc.rgb * (1.0 - alpha);
  acc.a = alpha + acc.a * (1.0 - alpha);
}

void main() {
  vec2 p = vWorld.xz;
  float horizon = 1.0 - smoothstep(uFade.x, uFade.y, length(p - uCentre));
  vec4 acc = vec4(0.0);
  if (uFloor > 0.5) over(acc, uFloorColor, horizon * uAbove);

  if (uMirror > 0.5 && uAbove > 0.0 && vMirror.w > 0.0) {
    vec2 uv = vMirror.xy / vMirror.w;
    if (uv.x > 0.0 && uv.x < 1.0 && uv.y > 0.0 && uv.y < 1.0) {
      vec4 seen = texture2D(uMirrorMap, uv);
      float depth = texture2D(uMirrorDepth, uv).r;
      vec4 view = uMirrorProjectionInverse * vec4(uv * 2.0 - 1.0, depth * 2.0 - 1.0, 1.0);
      vec3 point = (uMirrorCameraWorld * vec4(view.xyz / view.w, 1.0)).xyz;
      float height = max(point.y - uGroundY, 0.0);
      float fade = exp(-height / uMirrorFalloff);
      if (seen.a > 0.0) over(acc, seen.rgb / seen.a, seen.a * uMirrorStrength * fade * horizon * uAbove);
    }
  }

  float axisX = uAxes * axisAt(vWorld.z, uWidth);
  float axisZ = uAxes * axisAt(vWorld.x, uWidth);
  if (uGrid > 0.5) {
    float l0 = level(p, uSpacing, uWidth);
    float l1 = level(p, uSpacing * 5.0, uWidth);
    float l2 = level(p, uSpacing * 25.0, uWidth);
    float a = max(max(l0 * uMinor * (1.0 - uBlend), l1 * mix(uMajor, uMinor, uBlend)), l2 * uMajor);
    a *= (1.0 - max(axisX, axisZ)) * horizon;
    over(acc, uLine, a);
  }
  if (uAxes > 0.5) {
    over(acc, uAxisX, axisX * uAxisAlpha * horizon);
    over(acc, uAxisZ, axisZ * uAxisAlpha * horizon);
  }
  if (uShadow > 0.5) {
    vec2 uv = vec2((p.x - uShadowFrame.x) / uShadowFrame.z + 0.5, (uShadowFrame.y - p.y) / uShadowFrame.z + 0.5);
    if (uv.x > 0.0 && uv.x < 1.0 && uv.y > 0.0 && uv.y < 1.0) over(acc, vec3(0.0), texture2D(uShadowMap, uv).r * uShadowAlpha * uAbove);
  }
  if (acc.a <= 0.0) discard;
  gl_FragColor = vec4(acc.rgb / acc.a, acc.a);
  #include <colorspace_fragment>
}`;

const BLUR = /* glsl */ `
varying vec2 vUv;
uniform sampler2D uMap;
uniform vec2 uStep;
uniform float uSigma;
void main() {
  float sum = 0.0;
  float total = 0.0;
  for (int i = -12; i <= 12; i++) {
    float w = exp(-0.5 * float(i * i) / (uSigma * uSigma));
    sum += texture2D(uMap, vUv + uStep * float(i)).r * w;
    total += w;
  }
  gl_FragColor = vec4(sum / total, 0.0, 0.0, 1.0);
}`;

// Whether the token asks for the CAD ground at all.
function wantsCadGround(token) {
  return Boolean(floorOf(token)) || token.grid === 'adaptive' || token.axes === true || token.shadow === 'top-down' || token.reflection === true;
}

class CadGround {
  constructor(rr, token) {
    const THREE = rr.THREE;
    this.THREE = THREE;
    this.at = token.groundAt || 'lowest';
    const ink = inkOf(token);   // the ink only the adaptive grid draws in
    const axes = groundAxes(rr);
    this.uniforms = {
      uLine: { value: new THREE.Color(ink.line) },
      uMinor: { value: ink.minor },
      uMajor: { value: ink.major },
      uSpacing: { value: 0.05 },
      uBlend: { value: 0 },
      uWidth: { value: LINE_WIDTH },
      uCentre: { value: new THREE.Vector2() },
      uFade: { value: new THREE.Vector2(1e3, 3e3) },
      uGrid: { value: token.grid === 'adaptive' ? 1 : 0 },
      uAxes: { value: token.axes ? 1 : 0 },
      uAxisX: { value: new THREE.Color(AXIS_COLORS[axes.x]) },
      uAxisZ: { value: new THREE.Color(AXIS_COLORS[axes.z]) },
      uAxisAlpha: { value: AXIS_ALPHA },
      uShadow: { value: 0 },
      uShadowMap: { value: null },
      uShadowFrame: { value: new THREE.Vector3(0, 0, 1) },
      uShadowAlpha: { value: TOP_SHADOW_ALPHA },
      uMirror: { value: 0 },
      uMirrorMap: { value: null },
      uMirrorDepth: { value: null },
      uMirrorMatrix: { value: new THREE.Matrix4() },
      uMirrorProjectionInverse: { value: new THREE.Matrix4() },
      uMirrorCameraWorld: { value: new THREE.Matrix4() },
      uMirrorStrength: { value: REFLECTION_STRENGTH },
      uMirrorFalloff: { value: 1 },
      uGroundY: { value: 0 },
      uAbove: { value: 1 },
      uFloor: { value: floorOf(token) ? 1 : 0 },
      uFloorColor: { value: new THREE.Color(floorOf(token) || '#000000') },
    };
    const material = new THREE.ShaderMaterial({
      name: 'stage-ground', uniforms: this.uniforms, vertexShader: VERTEX, fragmentShader: FRAGMENT,
      transparent: true, depthWrite: false, side: THREE.DoubleSide, toneMapped: false,
    });
    this.mesh = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), material);
    this.mesh.name = 'stage-ground';
    this.mesh.rotation.x = -Math.PI / 2;
    this.mesh.renderOrder = -1;   // blended first, under everything else drawn transparent
    this.mesh.frustumCulled = false;
    this.centre = new THREE.Vector3();
    this.radius = 1;
    this.y = 0;
    this.staged = false;
    if (token.shadow === 'top-down') this.buildShadow();
    if (token.reflection) this.buildMirror();
  }

  buildShadow() {
    const THREE = this.THREE;
    const target = () => new THREE.WebGLRenderTarget(TOP_SHADOW_RESOLUTION, TOP_SHADOW_RESOLUTION, { depthBuffer: true });
    this.shadow = {
      mask: target(), blur: target(),
      camera: new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1),
      material: new THREE.MeshBasicMaterial({ color: 0xffffff, side: THREE.DoubleSide }),
    };
    this.shadow.camera.up.set(0, 0, -1);
    this.quad = {
      scene: new THREE.Scene(),
      camera: new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1),
      material: new THREE.ShaderMaterial({
        uniforms: { uMap: { value: null }, uStep: { value: new THREE.Vector2() }, uSigma: { value: 1 } },
        vertexShader: 'varying vec2 vUv; void main() { vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }',
        fragmentShader: BLUR, depthTest: false, depthWrite: false,
      }),
    };
    this.quad.scene.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), this.quad.material));
    this.uniforms.uShadow.value = 1;
    this.uniforms.uShadowMap.value = this.shadow.mask.texture;
  }

  buildMirror() {
    const THREE = this.THREE;
    this.mirror = {
      target: null,
      camera: new THREE.PerspectiveCamera(),
      orthographic: null,     // made the first time the pane's camera is orthographic
      plane: new THREE.Plane(),
      clip: new THREE.Vector4(),
      q: new THREE.Vector4(),
      bias: new THREE.Matrix4().set(0.5, 0, 0, 0.5, 0, 0.5, 0, 0.5, 0, 0, 0.5, 0.5, 0, 0, 0, 1),
    };
    this.uniforms.uMirror.value = 1;
  }

  // A half-size target with a depth texture, replaced when the drawing buffer's size changes.
  mirrorTarget(width, height) {
    const THREE = this.THREE;
    const m = this.mirror;
    if (m.target && m.target.width === width && m.target.height === height) return m.target;
    if (m.target) m.target.dispose();
    m.target = new THREE.WebGLRenderTarget(width, height, { depthTexture: new THREE.DepthTexture(width, height) });
    this.uniforms.uMirrorMap.value = m.target.texture;
    this.uniforms.uMirrorDepth.value = m.target.depthTexture;
    return m.target;
  }

  // The content's bounds fix the ground height and the shadow's frame.
  stage(bounds) {
    const THREE = this.THREE;
    if (bounds.isEmpty()) return;
    const sphere = bounds.getBoundingSphere(new THREE.Sphere());
    this.centre.copy(sphere.center);
    this.radius = Math.max(sphere.radius, 1e-6);
    this.top = bounds.max.y;
    this.y = this.at === 'origin' ? 0 : bounds.min.y;
    this.mesh.position.y = this.y;
    this.uniforms.uGroundY.value = this.y;
    this.uniforms.uMirrorFalloff.value = this.radius * REFLECTION_FALLOFF;
    this.staged = true;
  }

  // Each tick: grid level from the zoom, plane size and horizon fade from the orbit distance, and
  // how far above the ground the camera is.
  follow(camera, target, viewport, pixelRatio) {
    const THREE = this.THREE;
    const height = Math.max(viewport.height, 1);
    const orthographic = Boolean(camera.isOrthographicCamera);
    camera.updateMatrixWorld();
    const eye = new THREE.Vector3().setFromMatrixPosition(camera.matrixWorld);
    const above = orthographic
      ? -camera.getWorldDirection(new THREE.Vector3()).y
      : (eye.y - this.y) / Math.max(eye.distanceTo(target), 1e-9);
    this.uniforms.uAbove.value = THREE.MathUtils.smoothstep(above, 0, ABOVE_FADE);
    const viewHeight = orthographic ? (camera.top - camera.bottom) / (camera.zoom || 1) : 0;
    // An orthographic camera's place along its line of sight changes nothing on screen: its
    // "distance" is the one a perspective camera would need to show the same height.
    const distance = orthographic
      ? Math.max(viewHeight / (2 * Math.tan(THREE.MathUtils.degToRad(FADE_EQUIVALENT_FOV) / 2)), 1e-6)
      : Math.max(camera.position.distanceTo(target), 1e-6);
    const perPixel = orthographic
      ? viewHeight / height
      : 2 * distance * Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2) / height;
    const levelValue = Math.log(perPixel * GRID_PIXELS / GRID_BASE) / Math.log(GRID_RATIO);
    const k = Math.floor(levelValue);
    this.uniforms.uSpacing.value = GRID_BASE * GRID_RATIO ** k;
    this.uniforms.uBlend.value = levelValue - k;
    this.uniforms.uWidth.value = LINE_WIDTH * pixelRatio;
    const reach = Math.max(distance, this.radius * 2);
    this.uniforms.uFade.value.set(reach * FADE_NEAR, reach * FADE_FAR);
    this.uniforms.uCentre.value.set(target.x, target.z);
    this.mesh.position.x = target.x;
    this.mesh.position.z = target.z;
    this.mesh.scale.setScalar(reach * FADE_FAR * 2.2);
    this.mesh.updateMatrixWorld();
  }

  // Draw only the asset roots (and the lights), with everything else at the top level hidden.
  isolated(scene, roots, draw) {
    const hidden = [];
    scene.children.forEach(child => {
      if (child.visible && !child.isLight && !roots.has(child)) {
        child.visible = false;
        hidden.push(child);
      }
    });
    const background = scene.background;
    const override = scene.overrideMaterial;
    scene.background = null;
    try {
      draw();
    } finally {
      scene.background = background;
      scene.overrideMaterial = override;
      hidden.forEach(child => { child.visible = true; });
    }
  }

  // Everything the top-down shadow's draw reads, as numbers: the shadow's frame, the renderer's
  // global clip planes, and, for each object the isolated draw reaches, its visibility, layers,
  // world matrix, geometry and the pose a skin or morph gives it. Materials stay out: the draw
  // overrides them, and only whether each is visible decides what it draws.
  shadowInputs(renderer, scene, roots) {
    const values = [this.centre.x, this.centre.y, this.centre.z, this.radius, this.top === undefined ? NaN : this.top, this.y];
    (renderer.clippingPlanes || []).forEach(plane => values.push(plane.normal.x, plane.normal.y, plane.normal.z, plane.constant));
    scene.updateMatrixWorld();
    const add = object => {
      if (!object.visible) return;
      values.push(object.id, object.layers.mask);
      if (object.isMesh || object.isLine || object.isPoints || object.isSprite) {
        values.push(...object.matrixWorld.elements);
        const geometry = object.geometry;
        if (geometry) {
          values.push(geometry.id, geometry.drawRange.start, geometry.drawRange.count);
          if (geometry.index) values.push(geometry.index.version);
          if (geometry.attributes.position) values.push(geometry.attributes.position.version);
        }
        [].concat(object.material).forEach(item => values.push(item && item.visible ? 1 : 0));
        if (object.morphTargetInfluences) values.push(...object.morphTargetInfluences);
        if (object.isInstancedMesh) values.push(object.count, object.instanceMatrix.version);
        if (object.isSkinnedMesh && object.skeleton) object.skeleton.bones.forEach(bone => values.push(...bone.matrixWorld.elements));
      }
      object.children.forEach(add);
    };
    scene.children.forEach(child => { if (child.isLight || roots.has(child)) add(child); });
    return values;
  }

  // The silhouette and its blur depend on the content alone, never on the view: they are drawn
  // again only when something they read has changed since the last draw.
  drawShadow(renderer, scene, roots) {
    const inputs = this.shadowInputs(renderer, scene, roots);
    const drawn = this.shadow.inputs;
    if (drawn && drawn.length === inputs.length && drawn.every((value, index) => Object.is(value, inputs[index]))) return;
    this.shadow.inputs = null;
    const { mask, blur, camera, material } = this.shadow;
    const half = this.radius * TOP_SHADOW_SPAN / 2;
    const top = Math.max(this.top === undefined ? this.y + this.radius : this.top, this.y) + this.radius * 0.01;
    camera.left = -half;
    camera.right = half;
    camera.top = half;
    camera.bottom = -half;
    camera.near = 0;
    camera.far = Math.max(top - this.y, 1e-6);
    camera.position.set(this.centre.x, top, this.centre.z);
    camera.lookAt(this.centre.x, this.y, this.centre.z);
    camera.updateProjectionMatrix();
    camera.updateMatrixWorld();
    this.uniforms.uShadowFrame.value.set(this.centre.x, this.centre.z, half * 2);
    this.isolated(scene, roots, () => {
      scene.overrideMaterial = material;
      renderer.setRenderTarget(mask);
      renderer.clear(true, true, false);
      renderer.render(scene, camera);
    });
    const sigma = Math.min(TOP_SHADOW_SIGMA * this.radius / (half * 2 / TOP_SHADOW_RESOLUTION), 4);
    const pass = (source, destination, x, y) => {
      this.quad.material.uniforms.uMap.value = source.texture;
      this.quad.material.uniforms.uStep.value.set(x / TOP_SHADOW_RESOLUTION, y / TOP_SHADOW_RESOLUTION);
      this.quad.material.uniforms.uSigma.value = Math.max(sigma, 0.5);
      renderer.setRenderTarget(destination);
      renderer.render(this.quad.scene, this.quad.camera);
    };
    pass(mask, blur, 1, 0);
    pass(blur, mask, 0, 1);
    this.shadow.inputs = inputs;
  }

  // Reflector's virtual camera: the eye mirrored in the ground, an oblique near plane on the ground.
  drawMirror(renderer, scene, camera, roots) {
    const THREE = this.THREE;
    const m = this.mirror;
    const size = renderer.getDrawingBufferSize(new THREE.Vector2());
    const width = Math.max(1, Math.round(size.x / 2));
    const height = Math.max(1, Math.round(size.y / 2));
    const target = this.mirrorTarget(width, height);
    const normal = new THREE.Vector3(0, 1, 0);
    // The draw that follows updates the camera's matrices; this pass runs before it, so update now
    // (a camera set since the last tick would otherwise be mirrored from its old place).
    camera.updateMatrixWorld();
    const orthographic = Boolean(camera.isOrthographicCamera);
    const point = new THREE.Vector3(camera.position.x, this.y, camera.position.z);
    const eye = new THREE.Vector3().setFromMatrixPosition(camera.matrixWorld);
    const rotation = new THREE.Matrix4().extractRotation(camera.matrixWorld);
    const forward = new THREE.Vector3(0, 0, -1).applyMatrix4(rotation);
    // Seen from below, or (orthographic: parallel rays) looking level or up, there is no reflection.
    if (orthographic ? forward.y >= -1e-6 : eye.y <= this.y) {
      this.uniforms.uMirror.value = 0;
      return;
    }
    this.uniforms.uMirror.value = 1;
    const reflect = v => v.sub(point).reflect(normal).add(point);
    const look = forward.clone().add(eye);
    if (orthographic && !m.orthographic) m.orthographic = new THREE.OrthographicCamera();
    const virtual = orthographic ? m.orthographic : m.camera;
    virtual.position.copy(reflect(eye.clone()));
    virtual.up.set(0, 1, 0).applyMatrix4(rotation).reflect(normal);
    virtual.lookAt(reflect(look));
    virtual.near = camera.near;
    virtual.far = camera.far;
    virtual.updateMatrixWorld();
    virtual.projectionMatrix.copy(camera.projectionMatrix);
    m.plane.setFromNormalAndCoplanarPoint(normal, point).applyMatrix4(virtual.matrixWorldInverse);
    m.clip.set(m.plane.normal.x, m.plane.normal.y, m.plane.normal.z, m.plane.constant);
    const e = virtual.projectionMatrix.elements;
    if (orthographic) {
      // The general oblique near plane: q is the far corner of the clip-space cube toward the
      // plane, taken back to view space; the third row becomes the scaled plane less the fourth.
      m.q.set(Math.sign(m.clip.x), Math.sign(m.clip.y), 1, 1).applyMatrix4(new THREE.Matrix4().copy(virtual.projectionMatrix).invert());
      const row = new THREE.Vector4(e[3], e[7], e[11], e[15]);
      m.clip.multiplyScalar(2 * row.dot(m.q) / m.clip.dot(m.q));
      e[2] = m.clip.x - e[3];
      e[6] = m.clip.y - e[7];
      e[10] = m.clip.z - e[11];
      e[14] = m.clip.w - e[15];
    } else {
      m.q.set((Math.sign(m.clip.x) + e[8]) / e[0], (Math.sign(m.clip.y) + e[9]) / e[5], -1, (1 + e[10]) / e[14]);
      m.clip.multiplyScalar(2 / m.clip.dot(m.q));
      e[2] = m.clip.x;
      e[6] = m.clip.y;
      e[10] = m.clip.z + 1;
      e[14] = m.clip.w;
    }
    virtual.projectionMatrixInverse.copy(virtual.projectionMatrix).invert();
    this.uniforms.uMirrorMatrix.value.copy(m.bias).multiply(virtual.projectionMatrix).multiply(virtual.matrixWorldInverse);
    this.uniforms.uMirrorProjectionInverse.value.copy(virtual.projectionMatrixInverse);
    this.uniforms.uMirrorCameraWorld.value.copy(virtual.matrixWorld);
    this.isolated(scene, roots, () => {
      renderer.setRenderTarget(target);
      renderer.clear(true, true, false);
      renderer.render(scene, virtual);
    });
  }

  draw(renderer, scene, camera, roots) {
    if (!this.staged || (!this.shadow && !this.mirror) || this.uniforms.uAbove.value <= 0) return;
    const previousTarget = renderer.getRenderTarget();
    const clearColor = renderer.getClearColor(new this.THREE.Color());
    const clearAlpha = renderer.getClearAlpha();
    const shadows = renderer.shadowMap.autoUpdate;
    const xr = renderer.xr.enabled;
    // These passes reuse the lights' shadow maps rather than redraw them, once the maps exist (a
    // material drawn before its light's map is made draws nothing, as in a capture's first frame).
    let made = true;
    scene.traverse(object => { if (object.isLight && object.castShadow && !object.shadow.map) made = false; });
    renderer.shadowMap.autoUpdate = made ? false : shadows;
    renderer.xr.enabled = false;
    renderer.setClearColor(0x000000, 0);
    try {
      if (this.shadow) this.drawShadow(renderer, scene, roots);
      if (this.mirror) this.drawMirror(renderer, scene, camera, roots);
    } finally {
      renderer.setRenderTarget(previousTarget);
      renderer.setClearColor(clearColor, clearAlpha);
      renderer.shadowMap.autoUpdate = shadows;
      renderer.xr.enabled = xr;
    }
  }

  dispose() {
    this.mesh.geometry.dispose();
    this.mesh.material.dispose();
    if (this.shadow) {
      this.shadow.mask.dispose();
      this.shadow.blur.dispose();
      this.shadow.material.dispose();
      this.quad.material.dispose();
    }
    if (this.mirror && this.mirror.target) this.mirror.target.dispose();
  }
}

// ---------------------------------------------------------------- hooks

function toVector(THREE, value) {
  if (!value) return null;
  return value.isVector3 ? value.clone() : new THREE.Vector3().fromArray(value);
}

export function register(on) {
  const stages = new WeakMap();

  on('renderer.create', async (rr, e, next) => {
    const renderer = await next(e);
    const token = readToken(rr);
    if (!token) return renderer;
    const THREE = rr.THREE;
    if (token.toneMapping === 'none') {
      renderer.toneMapping = THREE.NoToneMapping;
      renderer.toneMappingExposure = 1;
    }
    if (token.exposure !== undefined) renderer.toneMappingExposure = token.exposure;
    // three r185 maps PCFSoftShadowMap to PCFShadowMap, which is the one that honours shadow.radius.
    if (token.lights === 'view') renderer.shadowMap.type = THREE.PCFShadowMap;
    return renderer;
  });

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    const token = readToken(rr);
    if (!token) return scene;
    const THREE = rr.THREE;
    const stage = { token, rig: new RIGS[token.lights](THREE, scene, token) };
    // The grids and grounds lie at the content's foot: each loses every depth tie with it.
    if (token.grid === 'lines') {
      stage.grid = rr.parts.depth(rr.parts.dress(linesGrid(THREE, token), 'grid'), 'below');
      scene.add(stage.grid);
    }
    if (token.shadow === 'contact') {
      stage.ground = rr.parts.depth(rr.parts.dress(contactGround(THREE, token), 'ground'), 'below');
      scene.add(stage.ground);
    }
    if (wantsCadGround(token)) {
      stage.cad = new CadGround(rr, token);
      rr.parts.depth(rr.parts.dress(stage.cad.mesh, 'ground'), 'below');
      scene.add(stage.cad.mesh);
    }
    if (canvasOf(token)) rr.ui.theme.set({ '--stage': CANVASES[canvasOf(token)].stage });
    stages.set(rr, stage);
    return scene;
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const stage = stages.get(rr);
    if (!stage) return;
    // A canvas is the pane background whatever a style above set at scene.build.
    if (canvasOf(stage.token)) rr.scene.background = null;
    if (stage.cad && !stage.cad.staged) {
      rr.scene.updateMatrixWorld(true);
      stage.cad.stage(rr.parts.bounds());
    }
  });

  // The views mod emits views.stage with the content bounds whenever it fits the stage.
  on('views.stage', (rr, e, next) => {
    const result = next(e);
    const stage = stages.get(rr);
    if (!stage) return result;
    stage.rig.place(e);
    const floor = stage.rig.floor(e);
    if (stage.grid) {
      stage.grid.position.y = floor.y;
      stage.grid.scale.setScalar(floor.scale);
    }
    if (stage.ground) {
      if (floor.centre) stage.ground.position.set(floor.centre.x, floor.y, floor.centre.z);
      else stage.ground.position.y = floor.y;
      stage.ground.scale.setScalar(floor.scale);
    }
    if (stage.cad) stage.cad.stage(e.bounds);
    return result;
  });

  // View lights are aimed from the chosen view (a preset or a fit) and then stay put while orbiting.
  on('camera.set', (rr, e, next) => {
    const result = next(e);
    const stage = stages.get(rr);
    if (!stage || !(stage.rig instanceof ViewRig) || !result || (e.reason !== 'preset' && e.reason !== 'fit')) return result;
    const THREE = rr.THREE;
    const position = toVector(THREE, result.camera && result.camera.position);
    const target = toVector(THREE, result.target) || stage.rig.center.clone();
    if (!position) return result;
    stage.rig.aim(target.sub(position).setY(0));
    return result;
  });

  on('render', (rr, e, next) => {
    const stage = stages.get(rr);
    const cad = stage && stage.cad;
    if (!cad) return next(e);
    const flat = Boolean(rr.state.get('render', 'flat'));
    cad.mesh.visible = !flat;
    if (!flat && cad.staged) {
      const target = rr.controls ? rr.controls.target : cad.centre;
      cad.follow(e.camera, target, e.viewport, e.renderer.getPixelRatio());
      const roots = new Set(Object.values(rr.assets).map(record => record.root));
      cad.draw(e.renderer, e.scene, e.camera, roots);
    }
    return next(e);
  });

  on('dispose', (rr, e, next) => {
    const stage = stages.get(rr);
    if (stage && stage.cad) stage.cad.dispose();
    stages.delete(rr);
    return next(e);
  });
}
