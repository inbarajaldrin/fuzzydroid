/*
 * Navigation cube: a small labelled cube in a corner of each pane, drawn by its own renderer on
 * its own canvas, so the pane's canvas never holds it. It turns with the pane's camera. Hovering
 * lights the face, edge or corner under the pointer (state viewcube/hover); a click turns the
 * camera to look from there (a face: an orthogonal view; an edge: 45 degrees between two faces;
 * a corner: an isometric view); dragging the cube orbits the camera. Hovering the cube also shows
 * a home glyph off its top-left corner, clear of every axis letter in every orientation (back to
 * the home view: the view set as home, else the `home` preset, else the first preset, else a fit
 * from the pane's opening direction and up) and a menu glyph off its bottom-right corner:
 * Go home, Perspective, Orthographic (state camera/projection, which keeps the view direction and
 * the apparent size), Set current view as home, Reset home, and Fit. In an orthogonal view,
 * while the pointer is over the cube and no move is under way, two curved arrows round the cube's
 * top-right corner turn the view 90 degrees about the line of sight, and four triangles off the
 * cube's edges, pointing at it, step to the face beside the one in view on that side of the screen:
 * the view rolls a quarter turn over that edge, so the face it left lies on the opposite side and
 * the opposite triangle steps back. The cube (flat light faces, bold names, the region looked from
 * tinted), its controls, the axis triad and its soft shadow on the ground take their shape, size,
 * placement and colours from Fusion's own cube in every view, the glyphs by the page's colour
 * scheme; the cube fades to half away from the pointer. Each control is a focusable button that
 * shows only its glyph. Its letters are drawn in the Inter typeface the viewer bundles, once it
 * has loaded, so they measure the same on every machine.
 * Every move is a camera.set with reason 'viewcube' (Fit is a camera.set fit), eased over a short
 * tween (immediate under prefers-reduced-motion and in capture mode), so compare-view sync and
 * every camera.set hook see it. Face clicks in an orthographic pane give true orthographic views
 * (a top or bottom view sits only a micro-radian off the pole).
 *
 * Faces are named in the model's source convention. In the Y-up internal frame TOP is +Y, FRONT is
 * +Z and RIGHT is +X for a Z-up source (FRONT looks from -Y) and for a Y-up source alike; the axis
 * triad at the cube's (-X, -Y, -Z) source corner names the source axes (X red, Y green, Z blue).
 * A page opened with ?capture (scripts/capture.py) hides the cube unless config.capture is true.
 * Reference: https://github.com/mrdoob/three.js
 */
const NAME = 'viewcube';
const DEFAULTS = { corner: 'top-right', size: 130, labels: true, home: null, capture: false };
const TWEEN_MS = 350;
const BAND = 0.1785;        // width of the edge and corner bands, as a share of the cube's side (Fusion's)
const LABEL = { cap: 0.413, front: 1.425 };   // face names: capital height and FRONT's width, half-faces
const LABEL_LIFT = 0.002;   // a face name's sheet stands this far off its face
const FONT = 'Inter';       // the typeface the viewer bundles (assets/robo-render-font.js): same letters everywhere
const FONT_WEIGHTS = [500, 700];   // the triad letters' weight and the face names'
const HALF_VIEW = 1.32;     // half the cube camera's view at the face nearest it in a face view
const DISTANCE = 5;         // the cube camera's distance from the cube's centre: Fusion's cube is drawn in perspective
const POLE = 1e-3;          // a top or bottom view sits this far off the pole, so orbiting stays upright
const POLE_ORTHOGRAPHIC = 1e-6; // ... and this far in an orthographic pane, where any tilt would show
const DRAG_PX = 3;
// The cube's colours, Fusion's on a light and a dark page alike: faces, names, edges, the region
// the camera looks from, and the hovered region with its outline.
const LOOK = {
  face: '#e3e3e3', ink: '#4a525c', edges: '#aaaaaa', current: '#bdc4cf', hover: '#b5d6f2', hoverEdge: '#2b7bcb',
};
// The axis triad as Fusion's cube draws it, in cube sides: from the cube's (-X, -Y, -Z) source
// corner, rods `length` long and `radius` thick running `gap` off the cube's edges, each letter's
// ink `cap` tall on a sprite `letter` across, centred `beyond` past its rod's end, in pure colours.
const TRIAD = { length: 1.2, radius: 0.011, gap: 0.035, letter: 0.36, cap: 0.2, beyond: 0.124 };
const AXIS_COLORS = { X: '#ff0000', Y: '#00ff00', Z: '#0000ff' };
// The cube's shadow on the ground, in cube sides: a square `square` across blurred by `blur`,
// black at `strength`, on a plane `plane` across `ground` below the cube's centre.
const SHADOW = { ground: -0.62, plane: 2.4, square: 1.0, blur: 0.14, strength: 0.7 };
// Face name, outward normal and the direction its text reads upright (internal frame).
const FACES = [
  ['TOP', [0, 1, 0], [0, 0, -1]], ['BOTTOM', [0, -1, 0], [0, 0, -1]],
  ['FRONT', [0, 0, 1], [0, 1, 0]], ['BACK', [0, 0, -1], [0, 1, 0]],
  ['RIGHT', [1, 0, 0], [0, 1, 0]], ['LEFT', [-1, 0, 0], [0, 1, 0]],
];

const PROJECTIONS = [['perspective', 'Perspective'], ['orthographic', 'Orthographic']];
// The cube's controls are drawn as Fusion's own ViewCube draws them, measured off the live app, in
// half-faces: a face view draws the cube's face from -1 to 1 across and up about its centre, and
// a half-face here is size / (4 * HALF_VIEW) px. Every glyph is filled light and outlined dark
// (OUTLINE), so it reads on a light and a dark page alike.
const OUTLINE = 1 / 46;
// A step triangle: its base edge `base` out from the centre, its apex, pointing at the cube, at
// `apex`, its sides at 45 degrees; its button `hit` along the edge and across it.
const STEP = { base: 1.461, apex: 1.237, hit: [0.76, 0.45] };
const STEPS = [['up', 'Step to the face above'], ['down', 'Step to the face below'],
  ['left', 'Step to the face on the left'], ['right', 'Step to the face on the right']];
// The roll arrows on a grid of `cell`-half-face cells (y down) whose corner sits at `origin`. The
// clockwise arrow runs down the cube's right side: a band between radii `inner` and `outer` about
// `centre`, from a tail cut along x + y = `cut` to a straight neck at the band's foot that ends at
// y = `neck`, then a head `barb` wider than the neck on each side, square for `flat`, its tip at
// y = `tip`. The counter-clockwise arrow, over the cube's top, is its mirror image across
// x + y = `mirror`. Each one's button is `hit` cells, along the arrow and across it.
const ROLL = {
  origin: [-0.22, 2.4532], cell: 0.02106, centre: [60.75, 73.25], inner: 40.75, outer: 52.75,
  cut: 139.5, neck: 77, barb: 6, flat: 2, tip: 91, mirror: 129, hit: [51.2, 38.4],
};
// Home, off the cube's top-left corner: a house about x = `x`, its roof from `apex` down to the
// eaves at `eaves`, `eave` either side, over a body `body` either side down to `bottom`, with a
// dark door `door` either side up to `doorTop`.
const HOME = { x: -1.728, apex: 2.13, eaves: 1.783, eave: 0.337, body: 0.261, bottom: 1.5, door: 0.0696, doorTop: 1.761 };
// Fusion's home touches its Z letter in the isometric view. Ours sits this far further up and left
// (half-faces): the least move that keeps every triad letter clear of it in every orientation
// the cube can turn to, rolls included.
const HOME_CLEAR = [-0.212, 0.212];
// The menu, off the bottom-right corner: about x = `x`, a bar `barHalf` either side between
// `barTop` and `barBottom`, over a triangle `half` either side at `top`, its tip at `tip`.
const MENU = { x: 1.815, barTop: -1.565, barBottom: -1.663, barHalf: 0.239, top: -1.717, half: 0.217, tip: -1.946 };
const GLYPH_PAD = 0.1;      // a home or menu button reaches this far past its glyph
// The colours of Fusion's cube, by the page's colour scheme (light-dark(): light page, dark page).
// On a light page the glyphs are white with a mid-grey outline and door; on a dark page light with
// a near-black one. Under the pointer they fill light blue with a blue outline. Away from the
// pointer the cube itself fades to half, as Fusion's does.
const STYLE = `
.rr-viewcube [data-reveal] { opacity:0; transition:opacity .15s ease; }
.rr-viewcube:hover [data-reveal], .rr-viewcube:focus-within [data-reveal], .rr-viewcube[data-menu-open] [data-reveal] { opacity:1; }
.rr-viewcube canvas { opacity:.5; transition:opacity .15s ease; }
.rr-viewcube:hover canvas, .rr-viewcube:focus-within canvas, .rr-viewcube[data-menu-open] canvas { opacity:1; }
.rr-viewcube [role=menu] button:hover, .rr-viewcube [role=menu] button:focus-visible { background:var(--accent-soft, #e8eef7); outline:none; }
.rr-viewcube [role=separator] { height:1px; margin:4px 2px; background:var(--line, #c9ced4); }
.rr-viewcube [role=menu] button[hidden] { display:none !important; }
.rr-viewcube [data-drawn] { outline:none; }
.rr-viewcube [data-drawn] svg { position:absolute; overflow:visible; pointer-events:none; }
.rr-viewcube [data-action=home] path { fill:light-dark(#ffffff, #e7e9ed); stroke:light-dark(#757575, #15181e); }
.rr-viewcube [data-action=home] path[data-part=door] { fill:light-dark(#767676, #15181e); stroke:none; }
.rr-viewcube [data-action=menu] path { fill:light-dark(#ffffff, #ebedf1); stroke:light-dark(#757575, #20252d); }
.rr-viewcube [data-roll] path { fill:light-dark(#ffffff, #f0f2f6); stroke:light-dark(#757575, #1b1e25); }
.rr-viewcube [data-step] path { fill:#e3e3e3; stroke:light-dark(#707070, #3f434c); }
.rr-viewcube [data-step]:hover path, .rr-viewcube [data-step]:focus-visible path { fill:#b5d6f2; stroke:#0061bf; }
.rr-viewcube [data-glyph]:hover path, .rr-viewcube [data-glyph]:focus-visible path { fill:#bbd8f3; stroke:#0563c1; }
.rr-viewcube [data-glyph]:hover path[data-part=door], .rr-viewcube [data-glyph]:focus-visible path[data-part=door] { fill:#0563c1; stroke:none; }
@media (prefers-reduced-motion: reduce) { .rr-viewcube [data-reveal], .rr-viewcube canvas { transition:none; } }
`;

// Drawing in the cube's box (px from its top-left) for a cube `size` px across: a point in
// half-faces, and a length.
function faceToBox(size) {
  const scale = size / (4 * HALF_VIEW);
  return { point: ([x, y]) => [size / 2 + x * scale, size / 2 - y * scale], length: units => units * scale };
}

const pathOf = (points, toBox) => `M${points.map(point => toBox.point(point).map(value => value.toFixed(3)).join(' ')).join('L')}Z`;

// A step triangle pointing at the cube from the screen's `side`: {points, parts}.
function stepOutline(side) {
  const [dx, dy] = { up: [0, 1], down: [0, -1], left: [-1, 0], right: [1, 0] }[side];
  const at = (along, across) => [dx * along - dy * across, dy * along + dx * across];
  const half = STEP.base - STEP.apex;
  const points = [at(STEP.base, -half), at(STEP.base, half), at(STEP.apex, 0)];
  return { points, parts: [{ path: toBox => pathOf(points, toBox) }] };
}

// A roll arrow, `clockwise` the one down the right side: {points, parts}.
function rollOutline(clockwise) {
  const { centre: [cx, cy], inner, outer, cut, neck, barb, flat, tip, mirror, cell } = ROLL;
  // Where a circle about the centre meets the tail's cut, on the band's upper side.
  const onCut = radius => {
    const angle = Math.acos((cut - cx - cy) / (radius * Math.SQRT2)) - Math.PI / 4;
    return [cx + radius * Math.cos(angle), cy - radius * Math.sin(angle)];
  };
  const mid = cx + (inner + outer) / 2;
  const half = (outer - inner) / 2;
  let grid = [onCut(outer), ['arc', outer, 1], [cx + outer, cy], [mid + half, neck], [mid + half + barb, neck],
    [mid + half + barb, neck + flat], [mid, tip], [mid - half - barb, neck + flat], [mid - half - barb, neck],
    [mid - half, neck], [cx + inner, cy], ['arc', inner, 0], onCut(inner)];
  if (!clockwise) grid = grid.map(item => (item[0] === 'arc' ? ['arc', item[1], 1 - item[2]] : [mirror - item[1], mirror - item[0]]));
  const face = ([x, y]) => [ROLL.origin[0] + x * cell, ROLL.origin[1] - y * cell];
  const points = grid.filter(item => item[0] !== 'arc').map(face);
  const path = toBox => {
    let d = '';
    let arc = null;
    grid.forEach((item, index) => {
      if (item[0] === 'arc') { arc = item; return; }
      const [x, y] = toBox.point(face(item)).map(value => value.toFixed(3));
      const radius = arc && toBox.length(arc[1] * cell).toFixed(3);
      if (!index) d += `M${x} ${y}`;
      else if (arc) d += `A${radius} ${radius} 0 0 ${arc[2]} ${x} ${y}`;
      else d += `L${x} ${y}`;
      arc = null;
    });
    return `${d}Z`;
  };
  return { points, parts: [{ path }] };
}

// The home glyph: the house, then its door.
function homeOutline() {
  const { eave, body, door } = HOME;
  const x = HOME.x + HOME_CLEAR[0];
  const [apex, eaves, bottom, doorTop] = [HOME.apex, HOME.eaves, HOME.bottom, HOME.doorTop].map(y => y + HOME_CLEAR[1]);
  const points = [[x, apex], [x + eave, eaves], [x + body, eaves], [x + body, bottom], [x - body, bottom],
    [x - body, eaves], [x - eave, eaves]];
  const doorway = [[x - door, bottom], [x - door, doorTop], [x + door, doorTop], [x + door, bottom]];
  return { points, parts: [{ path: toBox => pathOf(points, toBox) }, { path: toBox => pathOf(doorway, toBox), part: 'door' }] };
}

// The menu glyph: a bar over a triangle pointing down, one path.
function menuOutline() {
  const { x, barTop, barBottom, barHalf, top, half, tip } = MENU;
  const bar = [[x - barHalf, barTop], [x + barHalf, barTop], [x + barHalf, barBottom], [x - barHalf, barBottom]];
  const triangle = [[x - half, top], [x + half, top], [x, tip]];
  return { points: [...bar, ...triangle], parts: [{ path: toBox => `${pathOf(bar, toBox)}${pathOf(triangle, toBox)}` }] };
}

// A control drawn on the cube's box: a button over its hit area (`hit` half-faces across and up,
// centred on the outline's box; by default the box and GLYPH_PAD round it) holding an SVG laid
// over the whole cube box. Only the glyph shows: the button keeps its focus and its page hooks.
function drawnButton(title, outline, size, hit = null) {
  const toBox = faceToBox(size);
  const xs = outline.points.map(([x]) => x);
  const ys = outline.points.map(([, y]) => y);
  const [centreX, centreY] = toBox.point([(Math.min(...xs) + Math.max(...xs)) / 2, (Math.min(...ys) + Math.max(...ys)) / 2]);
  const across = hit || [Math.max(...xs) - Math.min(...xs) + 2 * GLYPH_PAD, Math.max(...ys) - Math.min(...ys) + 2 * GLYPH_PAD];
  const [width, height] = across.map(toBox.length);
  const left = centreX - width / 2;
  const top = centreY - height / 2;
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', `0 0 ${size} ${size}`);
  svg.style.cssText = `left:${-left}px;top:${-top}px;width:${size}px;height:${size}px;`;
  outline.parts.forEach(({ path, part }) => {
    const shape = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    shape.setAttribute('d', path(toBox));
    shape.setAttribute('stroke-width', toBox.length(OUTLINE).toFixed(3));
    if (part) shape.dataset.part = part;
    svg.append(shape);
  });
  const button = document.createElement('button');
  button.type = 'button';
  button.title = title;
  button.setAttribute('aria-label', title);
  button.dataset.drawn = '';
  button.style.cssText = `position:absolute;box-sizing:border-box;left:${left}px;top:${top}px;width:${width}px;height:${height}px;`
    + 'padding:0;border:0;background:none;cursor:pointer;display:block;';
  button.append(svg);
  return button;
}


function projectionOf(camera) {
  return camera && camera.isOrthographicCamera ? 'orthographic' : 'perspective';
}

function settings(rr) {
  return { ...DEFAULTS, ...(rr.mods.config(NAME) || {}) };
}

// The 26 regions of the cube's surface: every direction with components in {-1, 0, 1}.
function regions() {
  const out = [];
  for (let x = -1; x <= 1; x += 1) for (let y = -1; y <= 1; y += 1) for (let z = -1; z <= 1; z += 1) {
    if (x || y || z) out.push([x, y, z]);
  }
  return out;
}

function regionName([x, y, z]) {
  return [y > 0 ? 'top' : y < 0 ? 'bottom' : '', z > 0 ? 'front' : z < 0 ? 'back' : '', x > 0 ? 'right' : x < 0 ? 'left' : '']
    .filter(Boolean).join('-');
}

// Where to start a left-aligned, baseline-alphabetic text so its ink box centres on the origin.
function inkCentred(metrics) {
  return [(metrics.actualBoundingBoxLeft - metrics.actualBoundingBoxRight) / 2,
    (metrics.actualBoundingBoxAscent - metrics.actualBoundingBoxDescent) / 2];
}

function canvasTexture(THREE, width, height, paint) {
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  paint(canvas.getContext('2d'), width, height);
  const texture = new THREE.CanvasTexture(canvas);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

class ViewCube {
  constructor(rr, look) {
    const THREE = rr.THREE;
    this.rr = rr;
    this.THREE = THREE;
    this.look = look;
    this.shown = !rr.ui.capture || look.capture;
    // The pane's opening camera, read at scene.ready before the opening view is applied (a fit keeps
    // its direction and up): Home's direction and up when no preset names one, so Home is always
    // upright whatever the view was rolled to since.
    const offset = rr.camera.position.clone().sub(rr.controls.target);
    this.opening = { direction: offset.normalize(), up: rr.camera.up.clone() };
    this.dirty = true;
    this.hover = null;
    this.tween = null;
    this.lastQuaternion = new THREE.Quaternion(NaN, NaN, NaN, NaN);
    this.buildDom();
    this.buildScene();
  }

  // -------------------------------------------- page

  buildDom() {
    this.rr.ui.css('rr-viewcube-style', STYLE);
    const { size, corner } = this.look;
    const box = document.createElement('div');
    box.className = 'rr-viewcube';
    const [vertical, horizontal] = corner.split('-');
    // Clear of the pane's title and status chips.
    box.style.cssText = `position:absolute;${vertical}:${vertical === 'top' ? 44 : 12}px;${horizontal}:12px;`
      + `width:${size}px;height:${size}px;z-index:4;user-select:none;`;
    if (!this.shown) box.style.display = 'none';
    const canvas = document.createElement('canvas');
    canvas.style.cssText = `width:${size}px;height:${size}px;display:block;touch-action:none;cursor:pointer;`;
    canvas.dataset.roboRenderViewcube = this.rr.pane.id;
    // Home off the cube's top-left corner and the menu off its bottom-right one, both shown on
    // hover; in a face view, the roll arrows round the top-right corner and the step triangles
    // off the face's edges, shown on hover too.
    const home = drawnButton('Home view', homeOutline(), size);
    const menuButton = drawnButton('View options', menuOutline(), size);
    menuButton.setAttribute('aria-haspopup', 'menu');
    menuButton.setAttribute('aria-expanded', 'false');
    const rollHit = ROLL.hit.map(cells => cells * ROLL.cell);
    const left = drawnButton('Turn the view 90 degrees counter-clockwise', rollOutline(false), size, rollHit);
    const right = drawnButton('Turn the view 90 degrees clockwise', rollOutline(true), size, [rollHit[1], rollHit[0]]);
    left.dataset.roll = 'counter-clockwise';
    right.dataset.roll = 'clockwise';
    const steps = STEPS.map(([side, title]) => {
      const hit = side === 'up' || side === 'down' ? STEP.hit : [STEP.hit[1], STEP.hit[0]];
      const button = drawnButton(title, stepOutline(side), size, hit);
      button.dataset.action = `step-${side}`;
      button.dataset.step = side;
      button.addEventListener('click', () => this.stepTo(side));
      return button;
    });
    [left, right, ...steps].forEach(button => { button.style.display = 'none'; });
    [home, menuButton, left, right].forEach(button => { button.dataset.glyph = ''; });
    [home, menuButton, left, right, ...steps].forEach(button => { button.dataset.reveal = ''; });
    [home, left, right, menuButton, ...steps].forEach(button => { button.dataset.roboRenderViewcube = this.rr.pane.id; });
    home.dataset.action = 'home';
    left.dataset.action = 'turn-left';
    right.dataset.action = 'turn-right';
    menuButton.dataset.action = 'menu';
    const menu = this.buildMenu(vertical);
    box.append(canvas, ...steps, left, right, home, menuButton, menu);
    this.box = box;
    this.canvas = canvas;
    this.menu = menu;
    this.buttons = { home, left, right, menu: menuButton };
    this.faceButtons = [left, right, ...steps];
    home.addEventListener('click', () => this.home());
    left.addEventListener('click', () => this.turn(1));
    right.addEventListener('click', () => this.turn(-1));
    menuButton.addEventListener('click', event => {
      event.stopPropagation();
      this.showMenu(menu.hidden);
    });
    this.closeMenu = event => { if (!menu.contains(event.target) && !menuButton.contains(event.target)) this.showMenu(false); };
    this.escape = event => { if (event.key === 'Escape' && !menu.hidden) this.showMenu(false); };
    document.addEventListener('pointerdown', this.closeMenu, true);
    document.addEventListener('keydown', this.escape);
  }

  // The cube's menu, under the cube (over it in a bottom corner): home, projection, home setting, fit.
  buildMenu(vertical) {
    const menu = document.createElement('div');
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', 'View options');
    menu.hidden = true;
    menu.dataset.roboRenderViewcube = this.rr.pane.id;
    const edge = vertical === 'bottom' ? 'bottom' : 'top';
    menu.style.cssText = `position:absolute;${edge}:calc(100% + 4px);right:0;min-width:200px;padding:4px;z-index:5;white-space:nowrap;`
      + 'border:1px solid var(--line, #c9ced4);border-radius:8px;background:var(--panel, #fff);'
      + 'box-shadow:0 6px 18px rgba(20, 28, 38, 0.18);font:13px system-ui, -apple-system, "Segoe UI", Helvetica, Arial, sans-serif;';
    const item = (action, text, run, role = 'menuitem') => {
      const button = document.createElement('button');
      button.type = 'button';
      button.setAttribute('role', role);
      button.dataset.action = action;
      button.style.cssText = 'display:flex;align-items:center;gap:6px;width:100%;padding:5px 8px;border:0;border-radius:5px;'
        + 'background:transparent;color:var(--ink, #1f2933);text-align:left;cursor:pointer;font:inherit;';
      const tick = document.createElement('span');
      tick.style.cssText = 'width:12px;display:inline-block;';
      button.append(tick, document.createTextNode(text));
      button.addEventListener('click', event => {
        event.stopPropagation();
        this.showMenu(false);
        run();
      });
      menu.append(button);
      return { item: button, tick };
    };
    const separator = () => {
      const line = document.createElement('div');
      line.setAttribute('role', 'separator');
      menu.append(line);
    };
    item('menu-home', 'Go home', () => this.home());
    separator();
    this.items = PROJECTIONS.map(([value, text]) => {
      const entry = item(`projection-${value}`, text, () => this.setProjection(value), 'menuitemradio');
      entry.item.dataset.projection = value;
      return { ...entry, value };
    });
    separator();
    item('set-home', 'Set current view as home', () => this.setHome());
    this.resetHome = item('reset-home', 'Reset home', () => this.setHome(null)).item;
    this.resetHome.hidden = true;
    item('menu-fit', 'Fit', () => this.rr.emit('camera.set', { reason: 'fit' }));
    return menu;
  }

  showMenu(open) {
    this.menu.hidden = !open;
    this.buttons.menu.setAttribute('aria-expanded', String(Boolean(open)));
    this.box.toggleAttribute('data-menu-open', Boolean(open));
    if (open) this.syncProjection();
  }

  // The menu's projection items follow the pane's camera, however it changed.
  syncProjection() {
    const current = projectionOf(this.rr.camera);
    if (current === this.shownProjection && this.menu.hidden) return;
    this.shownProjection = current;
    this.box.dataset.projection = current;
    this.items.forEach(({ item, tick, value }) => {
      item.setAttribute('aria-checked', String(value === current));
      tick.textContent = value === current ? '\u2713' : '';
    });
  }

  setProjection(value) {
    this.tween = null;
    this.rr.state.set('camera', 'projection', value);
    this.dirty = true;
    this.syncProjection();
  }

  // The current view becomes home; null goes back to the preset (or fit) home.
  setHome(view = this.snapshot()) {
    this.homeView = view;
    this.resetHome.hidden = !view;
  }

  snapshot() {
    const camera = this.rr.camera;
    const view = { ...this.current(), projection: projectionOf(camera) };
    if (camera.isOrthographicCamera) view.orthographic = { top: camera.top, bottom: camera.bottom, zoom: camera.zoom };
    return view;
  }

  // -------------------------------------------- cube scene

  // Face names as Fusion's cube draws them: bold dark grey capitals LABEL.cap half-faces tall,
  // narrowed so FRONT's ink is LABEL.front half-faces wide, each name's ink centred on its face.
  // A painter for a face's square canvas.
  labelFont() {
    return (ctx, w, h, label) => {
      const half = w / 2;
      ctx.font = `700 100px ${FONT}`;
      const size = (100 * LABEL.cap * half) / ctx.measureText('F').actualBoundingBoxAscent;
      ctx.font = `700 ${size}px ${FONT}`;
      const front = ctx.measureText('FRONT');
      const narrow = (LABEL.front * half) / (front.actualBoundingBoxLeft + front.actualBoundingBoxRight);
      ctx.fillStyle = LOOK.ink;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'alphabetic';
      ctx.translate(w / 2, h / 2 + (LABEL.cap * half) / 2);
      ctx.scale(narrow, 1);
      ctx.fillText(label, inkCentred(ctx.measureText(label))[0], 0);   // the capitals sit on the face's middle
    };
  }

  buildScene() {
    const THREE = this.THREE;
    const scene = new THREE.Scene();
    // In perspective, as Fusion's cube: what lies behind the face in view draws smaller, so in a
    // face view the triad's far rods sit behind the face and only their ends show.
    const camera = new THREE.PerspectiveCamera(2 * Math.atan(HALF_VIEW / (DISTANCE - 0.5)) * 180 / Math.PI, 1, 0.1, 20);
    scene.add(camera);
    // Fusion's cube is unlit: every face the same light grey, its edges thin grey lines.
    const cube = new THREE.Group();
    const labels = this.look.labels ? this.labelFont() : null;
    FACES.forEach(([label, normal, up]) => {
      const n = new THREE.Vector3(...normal);
      const u = new THREE.Vector3(...up);
      const turn = new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(new THREE.Vector3().crossVectors(u, n), u, n));
      const face = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({ color: LOOK.face }));
      face.quaternion.copy(turn);
      face.position.copy(n).multiplyScalar(0.5);
      face.name = label;
      cube.add(face);
      if (!labels) return;
      // The face's name on its own sheet a hair off the face, drawn after the region highlights,
      // so a highlight tints the face round the name and never the name itself.
      const sheet = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({
        map: canvasTexture(THREE, 256, 256, (ctx, w, h) => labels(ctx, w, h, label)), transparent: true, depthWrite: false,
      }));
      sheet.quaternion.copy(turn);
      sheet.position.copy(n).multiplyScalar(0.5 + LABEL_LIFT);
      sheet.renderOrder = 3;
      cube.add(sheet);
    });
    this.edges = new THREE.LineSegments(new THREE.EdgesGeometry(new THREE.BoxGeometry(1, 1, 1)), new THREE.LineBasicMaterial({ color: LOOK.edges }));
    cube.add(this.edges);
    scene.add(cube);
    // Hit and highlight regions: 26 boxes tiling the cube's surface. The region the camera looks
    // from is tinted (Fusion's darker square, edge band or corner); the hovered one lights blue
    // with its outline.
    this.proxies = regions().map(direction => {
      const size = direction.map(c => (c ? BAND : 1 - 2 * BAND));
      const centre = direction.map(c => c * (0.5 - BAND / 2));
      const material = new THREE.MeshBasicMaterial({ color: LOOK.hover, transparent: true, opacity: 0, depthWrite: false });
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(...size), material);
      mesh.position.set(...centre);
      mesh.userData.direction = direction;
      mesh.userData.region = regionName(direction);
      mesh.renderOrder = 2;   // over the faces, under their names
      this.rr.parts.depth(mesh, 'on');   // a region's light lies on the cube's faces and wins every tie with them
      const outline = new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry), new THREE.LineBasicMaterial({ color: LOOK.hoverEdge }));
      outline.visible = false;
      outline.renderOrder = 2;
      this.rr.parts.depth(outline, 'on');
      mesh.add(outline);
      mesh.userData.outline = outline;
      scene.add(mesh);
      return mesh;
    });
    this.buildTriad(scene);
    // The soft shadow on the ground under the cube, as Fusion's cube has it: a blurred dark square
    // on a ground plane just under the cube. Seen in perspective it is a soft patch round the
    // bottom corner from above at a slant, a faint halo straight from above, and a band under the
    // bottom edge in a face view.
    const shadow = new THREE.Mesh(
      new THREE.PlaneGeometry(SHADOW.plane, SHADOW.plane),
      new THREE.MeshBasicMaterial({
        transparent: true, depthWrite: false,
        map: canvasTexture(THREE, 256, 256, (ctx, w) => {
          const px = w / SHADOW.plane;
          ctx.filter = `blur(${SHADOW.blur * px}px)`;
          ctx.fillStyle = `rgba(0, 0, 0, ${SHADOW.strength})`;
          ctx.fillRect(w / 2 - (SHADOW.square / 2) * px, w / 2 - (SHADOW.square / 2) * px, SHADOW.square * px, SHADOW.square * px);
        }),
      }),
    );
    shadow.rotation.x = -Math.PI / 2;
    shadow.position.set(0, SHADOW.ground, 0);
    shadow.renderOrder = -1;
    scene.add(shadow);
    this.scene = scene;
    this.camera = camera;
    this.shadow = shadow;
    this.raycaster = new THREE.Raycaster();
  }

  buildTriad(scene) {
    const THREE = this.THREE;
    const source = this.rr.parts.axes();
    const axes = ['X', 'Y', 'Z'].map(name => [name, source[name]]);
    const corner = new THREE.Vector3();
    axes.forEach(([, axis]) => corner.addScaledVector(new THREE.Vector3(...axis), -0.5));
    const outward = corner.clone().normalize();
    axes.forEach(([name, axis]) => {
      const direction = new THREE.Vector3(...axis);
      const side = outward.clone().sub(direction.clone().multiplyScalar(outward.dot(direction))).normalize();
      const start = corner.clone().addScaledVector(side, TRIAD.gap);
      const rod = new THREE.Mesh(
        new THREE.CylinderGeometry(TRIAD.radius, TRIAD.radius, TRIAD.length, 10),
        new THREE.MeshBasicMaterial({ color: AXIS_COLORS[name] }),
      );
      rod.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), direction);
      rod.position.copy(start).addScaledVector(direction, TRIAD.length / 2);
      const letter = new THREE.Sprite(new THREE.SpriteMaterial({
        map: canvasTexture(THREE, 64, 64, (ctx, w, h) => {
          // The letter's ink TRIAD.cap tall and centred on the sprite.
          ctx.font = `500 100px ${FONT}`;
          const tall = ctx.measureText(name);
          ctx.font = `500 ${(100 * (TRIAD.cap / TRIAD.letter) * h) / (tall.actualBoundingBoxAscent + tall.actualBoundingBoxDescent)}px ${FONT}`;
          ctx.fillStyle = AXIS_COLORS[name];
          ctx.textAlign = 'left';
          ctx.textBaseline = 'alphabetic';
          const [dx, dy] = inkCentred(ctx.measureText(name));
          ctx.fillText(name, w / 2 + dx, h / 2 + dy);
        }),
        sizeAttenuation: false,   // one size near or far, as Fusion's letters
      }));
      // Without size attenuation a sprite's scale is its size one unit from the camera: the letter
      // is as tall as `letter` at the face nearest the camera.
      letter.scale.setScalar(TRIAD.letter / (DISTANCE - 0.5));
      letter.position.copy(start).addScaledVector(direction, TRIAD.length + TRIAD.beyond);
      letter.renderOrder = 3;
      scene.add(rod, letter);
    });
  }

  attach(host) {
    const THREE = this.THREE;
    host.append(this.box);
    if (!this.shown) return;
    this.renderer = new THREE.WebGLRenderer({ canvas: this.canvas, antialias: true, alpha: true });
    // A context the browser takes away leaves the cube blank: the viewer stops, naming it.
    this.canvas.addEventListener('webglcontextlost', () => {
      if (this.disposed) return;
      this.rr.refuse('WEBGL_CONTEXT_LOST', `The browser took away the WebGL context of the view cube of pane ${this.rr.pane.id}, so it can no longer draw. Reload the page.`);
    });
    this.renderer.setPixelRatio(Math.min((typeof devicePixelRatio === 'number' && devicePixelRatio) || 1, 2));
    this.renderer.setSize(this.look.size, this.look.size, false);
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.setClearColor(0x000000, 0);
    this.listen();
  }

  // -------------------------------------------- drawing

  draw() {
    if (!this.shown || !this.renderer) return;
    this.syncProjection();
    const main = this.rr.camera;
    if (!this.dirty && main.quaternion.equals(this.lastQuaternion)) return;
    this.lastQuaternion.copy(main.quaternion);
    this.dirty = false;
    this.camera.quaternion.copy(main.quaternion);
    this.camera.position.set(0, 0, DISTANCE).applyQuaternion(main.quaternion);
    this.camera.updateMatrixWorld();
    const view = new this.THREE.Vector3(0, 0, -1).applyQuaternion(main.quaternion);
    // From below the ground the shadow would lie between the camera and the cube.
    this.shadow.visible = this.camera.position.y > SHADOW.ground + 1e-3;
    this.paintRegions(view.clone().negate());
    this.renderer.render(this.scene, this.camera);
    this.updateFaceButtons(view.negate());
  }

  // The hovered region lights blue with its outline; the region the camera looks from is tinted.
  paintRegions(from) {
    const THREE = this.THREE;
    this.proxies.forEach(proxy => {
      const current = new THREE.Vector3(...proxy.userData.direction).normalize().dot(from) > 0.9999;
      const lit = proxy === this.hover;
      proxy.material.color.set(lit ? LOOK.hover : LOOK.current);
      proxy.material.opacity = lit || current ? 1 : 0;
      proxy.userData.outline.visible = lit;
    });
  }

  // The roll arrows and the step triangles show only in an orthogonal view, and not while a move
  // is under way.
  updateFaceButtons(direction) {
    const aligned = [direction.x, direction.y, direction.z].some(value => Math.abs(value) > 0.99999 - POLE * POLE);
    const shown = aligned && !this.tween;
    this.faceButtons.forEach(button => { button.style.display = shown ? 'block' : 'none'; });
  }

  // -------------------------------------------- pointer

  regionAt(event) {
    const bounds = this.canvas.getBoundingClientRect();
    const pointer = new this.THREE.Vector2(
      ((event.clientX - bounds.left) / bounds.width) * 2 - 1,
      -((event.clientY - bounds.top) / bounds.height) * 2 + 1,
    );
    this.raycaster.setFromCamera(pointer, this.camera);
    const hit = this.raycaster.intersectObjects(this.proxies, false)[0];
    return hit ? hit.object : null;
  }

  setHover(proxy) {
    if (proxy === this.hover) return;
    this.hover = proxy;
    this.dirty = true;
    this.rr.state.set(NAME, 'hover', proxy ? proxy.userData.region : null);
    this.draw();
  }

  listen() {
    const canvas = this.canvas;
    let press = null;
    canvas.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      event.preventDefault();
      press = { x: event.clientX, y: event.clientY, lastX: event.clientX, lastY: event.clientY, dragging: false };
      try {
        canvas.setPointerCapture(event.pointerId);
      } catch (error) {
        // a synthetic pointer: the drag still follows events on the canvas
      }
    });
    canvas.addEventListener('pointermove', event => {
      if (!press) {
        this.setHover(this.regionAt(event));
        return;
      }
      if (!press.dragging && Math.hypot(event.clientX - press.x, event.clientY - press.y) > DRAG_PX) {
        press.dragging = true;
        this.setHover(null);
        canvas.style.cursor = 'grabbing';
      }
      if (press.dragging) {
        this.orbit(event.clientX - press.lastX, event.clientY - press.lastY);
        press.lastX = event.clientX;
        press.lastY = event.clientY;
      }
    });
    const end = event => {
      if (!press) return;
      const wasDrag = press.dragging;
      press = null;
      canvas.style.cursor = 'pointer';
      if (event.type === 'pointercancel' || wasDrag) return;
      const proxy = this.regionAt(event);
      if (proxy) this.lookFrom(proxy.userData.direction);
    };
    canvas.addEventListener('pointerup', end);
    canvas.addEventListener('pointercancel', end);
    canvas.addEventListener('pointerleave', () => { if (!press) this.setHover(null); });
  }

  // -------------------------------------------- camera moves

  current() {
    const camera = this.rr.camera;
    const target = this.rr.controls.target.clone();
    const offset = camera.position.clone().sub(target);
    return {
      target, distance: Math.max(offset.length(), 1e-9), direction: offset.normalize(),
      up: camera.up.clone(), fov: camera.fov, near: camera.near, far: camera.far,
    };
  }

  emit(pose) {
    const position = pose.target.clone().addScaledVector(pose.direction, pose.distance);
    const camera = { position: position.toArray(), up: pose.up.toArray() };
    if (pose.fov) camera.fov = pose.fov;
    if (pose.near) camera.near = pose.near;
    if (pose.far) camera.far = pose.far;
    if (pose.orthographic && this.rr.camera.isOrthographicCamera) Object.assign(camera, pose.orthographic);
    this.rr.emit('camera.set', { camera, target: pose.target.toArray(), reason: NAME });
  }

  // Ease from the current view to `end` over the tween, one camera.set per frame, and finish on
  // `final`: the same picture as `end`, posed the way the view is kept (a pole view's world up).
  moveTo(end, final = end) {
    const start = this.current();
    if (this.rr.ui.motion.instant) {
      this.tween = null;
      this.emit(final);
      return;
    }
    this.tween = { start, end, final, began: performance.now() };
  }

  step(now) {
    const tween = this.tween;
    if (!tween) return;
    const THREE = this.THREE;
    const t = Math.min((now - tween.began) / TWEEN_MS, 1);
    const k = this.rr.ui.motion.ease(t);
    const { start, end } = tween;
    const turn = (from, to) => from.clone().applyQuaternion(
      new THREE.Quaternion().slerp(new THREE.Quaternion().setFromUnitVectors(from, to), k));
    const lerp = (a, b) => a + (b - a) * k;
    if (t >= 1) this.tween = null;
    this.emit(t >= 1 ? tween.final : {
      target: start.target.clone().lerp(end.target, k),
      distance: lerp(start.distance, end.distance),
      direction: turn(start.direction, end.direction),
      up: turn(start.up, end.up),
      fov: lerp(start.fov, end.fov),
      near: Math.min(start.near, end.near),
      far: Math.max(start.far, end.far),
    });
  }

  // A region's view: from its direction, world up kept; a top or bottom view sits a hair toward
  // FRONT so that the screen's up is BACK and orbiting from it stays upright.
  lookFrom(direction) {
    const THREE = this.THREE;
    const now = this.current();
    const d = new THREE.Vector3(...direction).normalize();
    const pole = this.rr.camera.isOrthographicCamera ? POLE_ORTHOGRAPHIC : POLE;
    if (Math.abs(d.y) > 0.999) d.set(0, Math.sign(d.y), Math.sign(d.y) * pole).normalize();
    this.moveTo({ ...now, direction: d, up: new THREE.Vector3(0, 1, 0) });
  }

  // Turn an orthogonal view 90 degrees about the line of sight; sense +1 counter-clockwise on screen.
  turn(sense) {
    const THREE = this.THREE;
    const now = this.current();
    if (Math.abs(now.direction.y) > 0.999) {
      // Looking along the up axis: move the off-pole hair round the pole instead of rolling.
      const angle = -sense * Math.sign(now.direction.y) * Math.PI / 2;
      this.moveTo({ ...now, direction: now.direction.clone().applyAxisAngle(new THREE.Vector3(0, 1, 0), angle) });
      return;
    }
    const forward = now.direction.clone().negate();
    const right = new THREE.Vector3().crossVectors(forward, now.up).normalize();
    this.moveTo({ ...now, up: sense > 0 ? right : right.negate() });
  }

  // Step a face view to the face beside it on the screen's `side`: roll a quarter turn about the
  // screen axis along that edge, so the face in view ends on the opposite side and stepping back
  // returns to it. The faces come from the view being headed for (a move under way included),
  // snapped to the cube's axes. A top or bottom view ends on world up, a hair off the pole on the
  // side that keeps the rolled screen up, as a face click leaves it.
  stepTo(side) {
    const THREE = this.THREE;
    const heading = this.tween ? this.tween.final : this.current();
    const snap = vector => {
      const values = vector.toArray();
      const axis = values.reduce((best, value, index) => (Math.abs(value) > Math.abs(values[best]) ? index : best), 0);
      return new THREE.Vector3().setComponent(axis, Math.sign(values[axis]));
    };
    const forward = heading.direction.clone().negate();
    const right = new THREE.Vector3().crossVectors(forward, heading.up).normalize();
    const screenUp = new THREE.Vector3().crossVectors(right, forward);
    const [face, up, across] = [snap(heading.direction), snap(screenUp), snap(right)];
    const [direction, rolledUp] = {
      up: [up, face.clone().negate()], down: [up.clone().negate(), face], left: [across.clone().negate(), up], right: [across, up],
    }[side];
    const rolled = { ...heading, direction, up: rolledUp };
    if (Math.abs(direction.y) < 0.5) {
      this.moveTo(rolled);
      return;
    }
    const pole = this.rr.camera.isOrthographicCamera ? POLE_ORTHOGRAPHIC : POLE;
    const offPole = direction.clone().addScaledVector(rolledUp, -Math.sign(direction.y) * pole).normalize();
    this.moveTo(rolled, { ...heading, direction: offPole, up: new THREE.Vector3(0, 1, 0) });
  }

  // Drag: turn about the camera's up axis (horizontal motion) and its right axis (vertical).
  orbit(dx, dy) {
    const THREE = this.THREE;
    this.tween = null;
    const now = this.current();
    const perPixel = Math.PI / this.look.size;
    const up = now.up.clone().normalize();
    const direction = now.direction.clone().applyAxisAngle(up, -dx * perPixel);
    const right = new THREE.Vector3().crossVectors(up, direction).normalize();
    const tilted = direction.clone().applyAxisAngle(right, dy * perPixel);
    const polar = tilted.angleTo(up);
    if (right.lengthSq() > 1e-12 && polar > 0.01 && polar < Math.PI - 0.01) direction.copy(tilted);
    this.emit({ ...now, direction });
  }

  home() {
    const rr = this.rr;
    if (this.homeView) {
      const view = this.homeView;
      if (projectionOf(rr.camera) !== view.projection) this.setProjection(view.projection);
      this.moveTo({ ...view, target: view.target.clone(), direction: view.direction.clone(), up: view.up.clone() });
      return;
    }
    const presets = rr.state.get('camera', 'presets') || [];
    let preset = presets[0];
    if (this.look.home) {
      preset = presets.find(item => item.id === this.look.home);
      if (!preset) rr.diagnostic('VIEWCUBE_HOME_UNKNOWN', `viewcube.home names no camera preset ${JSON.stringify(this.look.home)}; home is the first preset.`);
      preset = preset || presets[0];
    }
    const start = this.current();
    // The views mod knows what a preset or a fit means: let it place the camera, read the result,
    // then ease there from where the camera was. A fit keeps the camera's direction and up, so with
    // no preset the camera first turns to the opening view's direction and up and the fit frames that.
    if (!preset) this.emit({ ...start, direction: this.opening.direction.clone(), up: this.opening.up.clone() });
    rr.emit('camera.set', preset ? { reason: 'preset', subject: preset.id } : { reason: 'fit' });
    const end = this.current();
    if (rr.ui.motion.instant) return;
    this.emit(start);
    this.moveTo(end);
  }

  dispose() {
    this.disposed = true;
    this.tween = null;
    document.removeEventListener('pointerdown', this.closeMenu, true);
    document.removeEventListener('keydown', this.escape);
    if (this.renderer) this.renderer.dispose();
    this.box.remove();
  }
}

// The cube draws its letters into canvases once, so it waits for the bundled typeface to load (the
// viewer's assets/robo-render-font.js adds it to document.fonts) and refuses to draw them in a
// stand-in, which would measure differently on every machine.
async function fontReady() {
  const faces = (await Promise.all(FONT_WEIGHTS.map(weight => document.fonts.load(`${weight} 16px ${FONT}`)))).flat();
  if (!faces.length || !FONT_WEIGHTS.every(weight => document.fonts.check(`${weight} 16px ${FONT}`))) {
    throw new Error(`viewcube: the bundled typeface ${FONT} is not loaded; the viewer's assets/robo-render-font.js adds it. `
      + 'Rebuild the viewer with scripts/build_viewer.py.');
  }
}

export function register(on) {
  const cubes = new WeakMap();

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const host = rr.ui.slots.pane || rr.ui.slots.overlay;
    if (!host || !rr.camera || !rr.controls) return;
    await fontReady();
    const cube = new ViewCube(rr, settings(rr));
    cube.attach(host);
    cubes.set(rr, cube);
  });

  on('tick', (rr, e, next) => {
    const cube = cubes.get(rr);
    if (cube) cube.step(typeof performance !== 'undefined' ? performance.now() : Date.now());
    const result = next(e);
    if (cube) cube.draw();
    return result;
  });

  on('dispose', (rr, e, next) => {
    const cube = cubes.get(rr);
    if (cube) {
      cube.dispose();
      cubes.delete(rr);
    }
    return next(e);
  });
}
