/*
 * The component tree: per asset, its real hierarchy as a browser panel (`panel:tree`).
 * A glTF (and so a converted STEP) asset lists its named nodes: assembly components, bodies, and
 * the mesh name where a node carries only an occurrence id; unnamed wrappers are skipped and a
 * row with one child and no geometry of its own merges with that child. A URDF asset lists its
 * links nested by their parent joint, each with that joint's type. Every row is a target: its
 * node name when that name is unique to it, else `<asset>/<name>#<n>`, added to the asset's
 * targets so rr.resolve, selection, hover and focus all reach it.
 * A row's eye goes through state.set('visibility', target, shown) and hides the component and
 * everything under it in the part model (rr.parts), so fits and picks leave it out; a click selects
 * (state selection), a hover hovers both ways (a 3D hover lights and reveals its row), a
 * double-click focuses. A 3D pick on a part lands on the deepest row that holds it; a body target
 * (rr.parts.body) lights the deepest row holding that mesh. Rows the part model calls see-through
 * or cut away are dimmed, and every row follows parts.change. Rows are drawn only where the list
 * is scrolled to, so assemblies of thousands of nodes stay quick. Every row keeps its whole text:
 * the rows are as wide as the widest shown row and the list scrolls sideways, with each row's eye
 * held on the list's visible right edge.
 * A name that repeats its enclosing component's shows only the part that differs, and a link
 * namespace nearly every link shares is left off; the full name is the row's tooltip.
 * Owns the spec key `tree` (schema.json): `expand` (levels open at first; without it a tree of up
 * to 60 rows opens whole, a larger one its top level) and `showMeshes` (list the meshes inside
 * each component too).
 * Reference: https://github.com/mrdoob/three.js
 */
const ROW_PX = 24;
const OVERSCAN = 8;
const FILTER_AT = 30;
const INDENT_PX = 10;
const OPEN_ALL = 60;   // a tree of at most this many rows opens whole unless `expand` says otherwise

const STYLE = `
.rr-tree { position:relative; }
.rr-tree-filter { width:100%; margin:0 0 6px; padding:4px 8px; border:1px solid var(--line); border-radius:6px; background:var(--panel-raised); color:var(--ink); font-size:11px; }
.rr-tree-filter:focus { outline:none; border-color:var(--accent); }
.rr-tree-scroll { position:relative; max-height:min(52vh,460px); overflow:auto; border:1px solid var(--line); border-radius:6px; background:var(--panel-raised); scrollbar-color:var(--line-strong) transparent; }
.rr-tree-rows { position:relative; min-width:100%; }
.rr-tree-row { --rr-tree-row-bg:transparent; position:absolute; left:0; right:0; height:${ROW_PX}px; display:flex; align-items:center; gap:5px; background:var(--rr-tree-row-bg); cursor:pointer; color:var(--ink); font-size:11px; white-space:nowrap; user-select:none; }
.rr-tree-row:hover, .rr-tree-row.hover { --rr-tree-row-bg:var(--accent-soft); }
.rr-tree-row.active { --rr-tree-row-bg:color-mix(in srgb, var(--accent) 16%, var(--panel-raised)); box-shadow:inset 3px 0 var(--accent); color:var(--accent); }
.rr-tree-row.dim .rr-tree-text { opacity:.45; }
.rr-tree-row.hidden .rr-tree-text, .rr-tree-row.hidden .part-swatch { opacity:.35; }
.rr-tree-twisty { flex:none; width:16px; height:16px; padding:0; border:0; background:none; color:var(--muted); cursor:pointer; }
.rr-tree-twisty svg { width:10px; height:10px; display:block; margin:auto; transition:transform .12s ease; }
.rr-tree-twisty[aria-expanded="true"] svg { transform:rotate(90deg); }
.rr-tree-twisty:empty { cursor:default; }
.rr-tree-row .part-swatch { flex:none; }
.rr-tree-text { flex:1 0 auto; display:flex; align-items:baseline; gap:6px; }
.rr-tree-label { font:11px ui-monospace,SFMono-Regular,Menlo,monospace; }
.rr-tree-detail { color:var(--muted); font-size:10px; }
/* The eye stays on the list's visible right edge however far the list is scrolled sideways, over the row's own background. */
.rr-tree-eye { flex:none; position:sticky; right:0; width:24px; height:${ROW_PX}px; padding:0; border:0; background:linear-gradient(var(--rr-tree-row-bg), var(--rr-tree-row-bg)) var(--panel-raised); color:var(--muted); cursor:pointer; }
.rr-tree-eye svg { width:14px; height:14px; display:block; margin:auto; opacity:.55; }
.rr-tree-row:hover .rr-tree-eye svg, .rr-tree-eye[aria-pressed="false"] svg { opacity:1; }
.rr-tree-eye:hover { color:var(--accent); }
.rr-tree-empty { padding:6px 8px; color:var(--muted); font-size:11px; }
`;


function within(object, ancestor) {
  for (let node = object; node; node = node.parent) if (node === ancestor) return true;
  return false;
}

// An occurrence id rather than a part name (NAUO12, 7, =>[0:1:1:3]): the mesh name says more.
function idLike(name) {
  return /^[A-Za-z_]{0,8}[-_:#]?\d+$/.test(name) || /^[=>[\]\d:.\s-]+$/.test(name);
}

// Not a component: what the part model calls stage dressing or a collider; lines, points, lights.
function skipped(rr, object) {
  const kind = rr.parts.kind(object);
  return kind === 'dressing' || kind === 'collider'
    || object.isLine || object.isPoints || object.isLight || object.isCamera || object.isSprite;
}

function targetsOf(record) {
  const entries = record.targets instanceof Map ? [...record.targets.entries()] : Object.entries(record.targets || {});
  return entries.map(([key, value]) => [key, Array.isArray(value) ? value : [value]]);
}

// ---------------------------------------------------------------- model

class Builder {
  constructor(rr, asset, record, config) {
    this.rr = rr;
    this.asset = asset;
    this.record = record;
    this.config = config;
    this.prefix = `${asset.id}/`;
    this.targets = new Map(targetsOf(record));
    this.names = new Map();
    this.targets.forEach((objects, key) => {
      if (!key.startsWith(this.prefix)) return;
      const name = key.slice(this.prefix.length);
      objects.forEach(object => {
        if (!this.names.has(object)) this.names.set(object, new Set());
        this.names.get(object).add(name);
      });
    });
    this.added = new Map();
    this.used = new Set();
  }

  node(fields) {
    return { label: '', detail: '', title: '', children: [], parent: null, depth: 0, expanded: false, ...fields };
  }

  // The row's target: its own name when every object under that name lies inside the row,
  // else a name made unique with an occurrence number.
  keyFor(object, name) {
    const base = `${this.prefix}${name || 'node'}`;
    const holders = this.targets.get(base);
    if (name && holders && !this.used.has(base) && holders.every(item => within(item, object))) {
      this.used.add(base);
      return base;
    }
    let count = 2;
    while (this.used.has(`${base}#${count}`) || this.targets.has(`${base}#${count}`)) count += 1;
    const key = `${base}#${count}`;
    this.used.add(key);
    this.added.set(key, [object]);
    return key;
  }

  asAsset(color) {
    const root = this.node({ key: this.asset.id, kind: 'asset', label: this.asset.id, object: this.record.root, color, assetId: this.asset.id });
    this.used.add(this.asset.id);
    const articulation = this.record.capabilities && this.record.capabilities.articulation;
    if (articulation && articulation.robot) root.children = this.links(articulation.robot);
    else if (!(this.record.metadata && this.record.metadata.kind === 'primitive')) {
      root.children = this.rowsUnder(this.record.root, false);
      // An asset whose content is one component reads as that component.
      while (root.children.length === 1 && !root.children[0].ownGeometry) {
        const only = root.children[0];
        if (only.label !== root.label) root.detail = root.detail || only.label;
        root.merged = [...(root.merged || []), only.object, ...(only.merged || [])];
        root.children = only.children;
      }
    }
    return root;
  }

  // ---- glTF hierarchy

  named(object) {
    const raw = object.userData.name || (object.isMesh ? '' : object.name);
    return Boolean(raw) && !/^robo-render-/.test(raw);
  }

  rowsUnder(object, underNamed) {
    const rows = [];
    object.children.forEach(child => {
      if (skipped(this.rr, child)) return;
      if (this.named(child)) rows.push(this.componentRow(child));
      else if (child.isMesh && !child.children.length) {
        // A mesh no node names: listed when it is all there is to name, or when asked for.
        if (child.name && (this.config.showMeshes || !underNamed)) rows.push(this.meshRow(child));
      } else rows.push(...this.rowsUnder(child, underNamed));
    });
    return rows;
  }

  label(object) {
    const raw = object.userData.name || object.name;
    const others = [...(this.names.get(object) || [])].filter(name => name !== object.name && name !== object.userData.name);
    const mesh = others.sort((a, b) => b.length - a.length)[0] || '';
    if (mesh && idLike(raw)) return { label: mesh, detail: raw };
    if (mesh && !raw.startsWith(mesh) && !mesh.startsWith(raw)) return { label: raw, detail: mesh };
    return { label: raw, detail: '' };
  }

  // A name that repeats its enclosing component's (an exporter writing `assembly_leg:1` under
  // `assembly`) shows the part that differs; the full name stays the row's tooltip and target.
  shorten(label, object) {
    for (let parent = object.parent; parent && parent !== this.record.root; parent = parent.parent) {
      if (!this.named(parent)) continue;
      const outer = parent.userData.name || parent.name;
      const rest = label.startsWith(outer) ? label.slice(outer.length) : '';
      return /^[-_.: ]./.test(rest) ? rest.slice(1) : label;
    }
    return label;
  }

  componentRow(object) {
    const raw = object.userData.name || object.name;
    const named = this.label(object);
    const label = this.shorten(named.label, object);
    const detail = named.detail;
    const row = this.node({ key: this.keyFor(object, raw), kind: 'part', label, detail, title: raw, object, assetId: this.asset.id });
    row.ownGeometry = Boolean(object.isMesh) || object.children.some(child => child.isMesh && !this.named(child) && !skipped(this.rr, child));
    row.children = this.rowsUnder(object, true);
    // One child and no geometry of its own: one row (the outer one, so it hides and frames all).
    while (row.children.length === 1 && !row.ownGeometry) {
      const only = row.children[0];
      if (only.label !== row.label) row.detail = row.detail || only.label;
      row.merged = [...(row.merged || []), only.object, ...(only.merged || [])];
      row.ownGeometry = only.ownGeometry;
      row.children = only.children;
    }
    return row;
  }

  meshRow(object) {
    return this.node({
      key: this.keyFor(object, object.name), kind: 'mesh', label: object.name, title: object.name, object,
      assetId: this.asset.id, ownGeometry: true,
    });
  }

  // ---- URDF kinematic tree

  links(robot) {
    // A namespace nearly every link name starts with (a robot instance's `ur_0_`) is left off the
    // labels: the longest separator-ended prefix shared by at least 80 % of the links.
    const names = Object.keys(robot.links || {});
    const shared = new Map();
    names.forEach(name => {
      const separators = /[-_.:/]/g;
      let match;
      while ((match = separators.exec(name)) && match.index < name.length - 1) {
        const prefix = name.slice(0, match.index + 1);
        shared.set(prefix, (shared.get(prefix) || 0) + 1);
      }
    });
    const common = [...shared.entries()].filter(([, used]) => used >= Math.max(2, 0.8 * names.length))
      .map(([prefix]) => prefix).sort((a, b) => b.length - a.length)[0] || '';
    const short = name => (common && name.startsWith(common) && name.length > common.length ? name.slice(common.length) : name);
    const linkRow = (link, joint) => {
      const name = link.urdfName || link.name;
      const row = this.node({
        key: `${this.prefix}${name}`, kind: 'link', label: short(name), object: link, assetId: this.asset.id,
        detail: joint ? joint.jointType || '' : '', ownGeometry: true,
        title: joint ? `${name} · ${joint.urdfName || joint.name} (${joint.jointType})` : name,
      });
      this.used.add(row.key);
      link.children.forEach(child => {
        if (!child.isURDFJoint) return;
        child.children.forEach(next => { if (next.isURDFLink) row.children.push(linkRow(next, child)); });
      });
      return row;
    };
    if (robot.isURDFLink) return [linkRow(robot, null)];
    const rows = [];
    robot.traverse(object => { if (object.isURDFLink && !(object.parent && object.parent.isURDFJoint)) rows.push(linkRow(object, null)); });
    return rows;
  }
}

function count(rows) {
  return rows.reduce((sum, row) => sum + 1 + count(row.children), 0);
}

// Depth, parent links, open state; every row with one child opens with its parent.
function finish(rows, parent, depth, expand, visit) {
  rows.forEach(row => {
    row.parent = parent;
    row.depth = depth;
    row.expanded = depth < expand || (row.children.length === 1 && (!parent || parent.expanded));
    visit(row);
    finish(row.children, row, depth + 1, expand, visit);
  });
}

// ---------------------------------------------------------------- the per-pane tree

class Tree {
  constructor(rr) {
    this.rr = rr;
    this.roots = [];
    this.byKey = new Map();
    this.byObject = new Map();
    this.config = { showMeshes: false, ...(rr.mods.config() || {}) };
    this.panel = null;
    this.time = 0;
  }

  add(asset, record) {
    const started = performance.now();
    const builder = new Builder(this.rr, asset, record, this.config);
    const root = builder.asAsset(null);
    // Without `expand`, a small tree opens whole and a large one shows its top level.
    const expand = Number.isInteger(this.config.expand) ? this.config.expand : (count([root]) <= OPEN_ALL ? Infinity : 1);
    finish([root], null, 0, expand, row => {
      this.byKey.set(row.key, row);
      [row.object, ...(row.merged || [])].forEach(object => { if (!this.byObject.has(object)) this.byObject.set(object, row); });
    });
    this.roots.push(root);
    this.time += performance.now() - started;
    return builder.added;
  }

  // The deepest row holding an object (a hit mesh, a resolved target).
  rowOf(object) {
    for (let node = object; node; node = node.parent) {
      const row = this.byObject.get(node);
      if (row) return row;
    }
    return null;
  }

  rowFor(target) {
    if (!target) return null;
    if (this.byKey.has(target)) return this.byKey.get(target);
    const objects = this.rr.resolve(target);
    return objects.length ? this.rowOf(objects[0]) : null;
  }

  // The row's part meshes: a link's own (never the links below it), any other row's whole subtree.
  meshesOf(row) {
    if (!row.meshes) row.meshes = this.rr.parts.meshes(row.kind === 'link' ? row.key : row.object);
    return row.meshes;
  }

  // What a row shows: its own eye, whether it is shown at all, and why it may be dimmed.
  status(key) {
    const row = this.byKey.get(key);
    if (!row) return null;
    const parts = this.rr.parts;
    const meshes = this.meshesOf(row);
    return {
      visible: this.rr.state.get('visibility', key) !== false,
      shown: parts.shown(row.object),
      seeThrough: meshes.length > 0 && meshes.every(mesh => parts.seeThrough(mesh)),
      cut: meshes.length > 0 && meshes.every(mesh => parts.cut(mesh)),
    };
  }

  model() {
    // An asset row's swatch is its first part's base colour (rr.parts.color), once materials are set.
    this.roots.forEach(root => {
      const mesh = this.rr.parts.meshes(root.assetId)[0];
      const color = mesh && this.rr.parts.color(mesh);
      root.color = color ? `#${color.getHexString()}` : null;
    });
    const plain = row => ({
      key: row.key, kind: row.kind, label: row.label, detail: row.detail, title: row.title, color: row.color || null,
      expanded: row.expanded, children: row.children.map(plain),
    });
    return {
      roots: this.roots.map(plain),
      selection: this.rr.state.get('selection', 'target') || null,
      hover: this.rr.state.get('hover', 'target') || null,
      status: key => this.status(key),
      rowFor: target => { const row = this.rowFor(target); return row ? row.key : null; },
    };
  }

  mount() {
    const rr = this.rr;
    const started = performance.now();
    this.panel = rr.ui.mount('tree', {
      title: 'Components', order: 10, model: this.model(),
      actions: {
        hover: key => rr.state.set('hover', 'target', key || null),
        select: key => rr.state.set('selection', 'target', key || null),
        focus: key => rr.emit('camera.set', { reason: 'focus', subject: key }),
        setVisible: (key, shown) => rr.state.set('visibility', key, Boolean(shown)),
      },
    });
    this.time += performance.now() - started;
    if (this.panel.element) this.panel.element.dataset.buildMs = this.time.toFixed(2);
  }

  update(change) {
    if (this.panel) this.panel.update(change);
  }
}

// ---------------------------------------------------------------- the panel's default view

// A canvas font string for an element's computed font.
// A row's text: its label, and its detail when it has one.
function rowText(row) {
  const text = document.createElement('span');
  text.className = 'rr-tree-text';
  const label = document.createElement('span');
  label.className = 'rr-tree-label';
  label.textContent = row.label;
  text.append(label);
  if (row.detail) {
    const detail = document.createElement('span');
    detail.className = 'rr-tree-detail';
    detail.textContent = row.detail;
    text.append(detail);
  }
  return text;
}

// Every level steps in the same, however deep the chain: the list scrolls sideways instead.
function indent(depth) {
  return 4 + depth * INDENT_PX;
}

function svgChevron() {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 10 10');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.5');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', 'M3.5 2l3 3-3 3');
  svg.append(path);
  return svg;
}

function svgEye(open) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('viewBox', '0 0 16 16');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.4');
  const path = (d) => { const p = document.createElementNS(ns, 'path'); p.setAttribute('d', d); svg.append(p); };
  path('M1.5 8s2.4-4.5 6.5-4.5S14.5 8 14.5 8s-2.4 4.5-6.5 4.5S1.5 8 1.5 8z');
  if (open) {
    const c = document.createElementNS(ns, 'circle');
    c.setAttribute('cx', '8'); c.setAttribute('cy', '8'); c.setAttribute('r', '2');
    svg.append(c);
  } else path('M2.5 13.5l11-11');
  return svg;
}

class TreeView {
  constructor(e) {
    this.model = e.model;
    this.actions = e.actions;
    this.rows = new Map();
    this.parents = new Map();
    const index = (rows, parent) => rows.forEach(row => { this.rows.set(row.key, row); this.parents.set(row.key, parent); index(row.children, row); });
    index(this.model.roots, null);
    this.selection = this.model.selection;
    this.hover = this.model.hover;
    this.query = '';
    this.root = document.createElement('div');
    this.root.className = 'rr-tree';
    this.root.setAttribute('role', 'tree');
    if (this.rows.size > FILTER_AT) {
      this.filter = document.createElement('input');
      this.filter.type = 'search';
      this.filter.className = 'rr-tree-filter';
      this.filter.placeholder = `Filter ${this.rows.size} components`;
      this.filter.setAttribute('aria-label', 'Filter components');
      this.filter.addEventListener('input', () => { this.query = this.filter.value.trim().toLowerCase(); this.layout(); });
      this.root.append(this.filter);
    }
    this.scroller = document.createElement('div');
    this.scroller.className = 'rr-tree-scroll';
    this.canvas = document.createElement('div');
    this.canvas.className = 'rr-tree-rows';
    this.scroller.append(this.canvas);
    this.root.append(this.scroller);
    this.scroller.addEventListener('scroll', () => this.draw());
    this.wire();
    e.mount.append(this.root);
    // The rows' width needs the list laid out and its fonts in: measure again when either changes.
    this.textWidths = new Map();
    this.refit = () => { this.textWidths.clear(); this.fit(); };
    this.resized = new ResizeObserver(() => this.fit());
    this.resized.observe(this.scroller);
    document.fonts.addEventListener('loadingdone', this.refit);
    this.layout();
  }

  dispose() {
    this.resized.disconnect();
    document.fonts.removeEventListener('loadingdone', this.refit);
    this.root.remove();
  }

  // The rows' width: the widest shown row's natural width, so long or deep rows keep their whole
  // text and the list scrolls sideways. Each row's text is measured by the page's own layout, in
  // the row's own classes, so the width is what the browser draws whatever font it resolves (a 2D
  // canvas resolves a CSS font list such as ui-monospace differently from the page). Unmeasured
  // texts are laid out together out of sight and read in one pass; what a row adds around its text
  // (twisty, swatch, gaps, eye) is measured once per row shape on one row drawn out of sight.
  fit() {
    if (!this.scroller.getClientRects().length) return;   // not laid out: the resize observer calls again
    this.measureTexts(this.flat.map(item => item.row));
    const shapeOf = row => `${row.color ? 'swatch' : ''}/${row.detail ? 'detail' : ''}`;
    const shapes = new Map();
    this.flat.forEach(item => { if (!shapes.has(shapeOf(item.row))) shapes.set(shapeOf(item.row), item); });
    const chrome = new Map();
    shapes.forEach((item, shape) => {
      const probe = this.rowElement(item, 0);
      probe.removeAttribute('role');
      probe.style.cssText += 'visibility:hidden;right:auto;width:max-content;';
      this.canvas.append(probe);
      chrome.set(shape, probe.getBoundingClientRect().width - this.textWidth(item.row) - indent(item.depth));
      probe.remove();
    });
    let widest = 0;
    this.flat.forEach(item => {
      widest = Math.max(widest, indent(item.depth) + this.textWidth(item.row) + chrome.get(shapeOf(item.row)));
    });
    this.canvas.style.width = `${Math.ceil(widest)}px`;
  }

  // Lay out every row text not yet measured, out of sight inside the list, and read them at once.
  measureTexts(rows) {
    const pending = rows.filter(row => !this.textWidths.has(row.key));
    if (!pending.length) return;
    const shelf = document.createElement('div');
    // A column that does not stretch its items, so each text keeps its own natural width.
    shelf.style.cssText = 'position:absolute;left:0;top:0;visibility:hidden;display:flex;flex-direction:column;'
      + 'align-items:flex-start;width:max-content;pointer-events:none;';
    const texts = pending.map(row => {
      const text = rowText(row);
      text.style.flex = 'none';
      shelf.append(text);
      return text;
    });
    this.canvas.append(shelf);
    texts.forEach((text, i) => this.textWidths.set(pending[i].key, text.getBoundingClientRect().width));
    shelf.remove();
  }

  textWidth(row) {
    this.measureTexts([row]);
    return this.textWidths.get(row.key);
  }

  wire() {
    const keyOf = event => {
      const row = event.target.closest && event.target.closest('.rr-tree-row');
      return row ? row.dataset.target : null;
    };
    this.canvas.addEventListener('click', event => {
      const key = keyOf(event);
      if (!key) return;
      if (event.target.closest('.rr-tree-twisty')) { this.toggle(key); return; }
      if (event.target.closest('.rr-tree-eye')) {
        const status = this.model.status(key);
        this.actions.setVisible(key, !(status && status.visible));
        return;
      }
      this.actions.select(key);
    });
    this.canvas.addEventListener('dblclick', event => {
      const key = keyOf(event);
      if (key && !event.target.closest('.rr-tree-twisty, .rr-tree-eye')) this.actions.focus(key);
    });
    this.canvas.addEventListener('pointerover', event => {
      const key = keyOf(event);
      if (key && key !== this.pointed) { this.pointed = key; this.actions.hover(key); }
    });
    this.canvas.addEventListener('pointerleave', () => {
      if (this.pointed) { this.pointed = null; this.actions.hover(null); }
    });
  }

  toggle(key) {
    const row = this.rows.get(key);
    if (!row || !row.children.length) return;
    row.expanded = !row.expanded;
    this.layout();
  }

  // The rows on show, in order: open branches, or under a filter every match and its ancestors.
  layout() {
    const flat = [];
    if (this.query) {
      const keep = new Set();
      this.rows.forEach(row => {
        if (!`${row.label} ${row.detail} ${row.title}`.toLowerCase().includes(this.query)) return;
        for (let item = row; item && !keep.has(item.key); item = this.parents.get(item.key)) keep.add(item.key);
      });
      const walk = (rows, depth) => rows.forEach(row => {
        if (!keep.has(row.key)) return;
        flat.push({ row, depth });
        walk(row.children, depth + 1);
      });
      walk(this.model.roots, 0);
    } else {
      const walk = (rows, depth) => rows.forEach(row => {
        flat.push({ row, depth });
        if (row.expanded) walk(row.children, depth + 1);
      });
      walk(this.model.roots, 0);
    }
    this.flat = flat;
    this.position = new Map(flat.map((item, index) => [item.row.key, index]));
    this.canvas.style.height = `${flat.length * ROW_PX}px`;
    this.fit();
    this.drawn = null;
    this.draw();
  }

  draw() {
    const height = this.scroller.clientHeight || 12 * ROW_PX;
    const first = Math.max(0, Math.floor(this.scroller.scrollTop / ROW_PX) - OVERSCAN);
    const last = Math.min(this.flat.length, Math.ceil((this.scroller.scrollTop + height) / ROW_PX) + OVERSCAN);
    if (this.drawn && this.drawn[0] === first && this.drawn[1] === last) return;
    this.drawn = [first, last];
    const nodes = [];
    for (let index = first; index < last; index += 1) nodes.push(this.rowElement(this.flat[index], index));
    if (!this.flat.length) {
      const empty = document.createElement('div');
      empty.className = 'rr-tree-empty';
      empty.textContent = this.query ? 'No component matches.' : 'No components.';
      nodes.push(empty);
      this.canvas.style.height = 'auto';
    }
    this.canvas.replaceChildren(...nodes);
  }

  rowElement({ row, depth }, index) {
    const element = document.createElement('div');
    element.className = 'rr-tree-row';
    element.dataset.target = row.key;
    element.dataset.kind = row.kind;
    element.setAttribute('role', 'treeitem');
    element.setAttribute('aria-level', String(depth + 1));
    element.style.top = `${index * ROW_PX}px`;
    element.style.paddingLeft = `${indent(depth)}px`;
    if (row.title) element.title = row.title;
    const twisty = document.createElement('button');
    twisty.type = 'button';
    twisty.className = 'rr-tree-twisty';
    twisty.tabIndex = -1;
    if (row.children.length) {
      const open = row.expanded || Boolean(this.query);
      twisty.append(svgChevron());
      twisty.setAttribute('aria-label', open ? 'Collapse' : 'Expand');
      twisty.setAttribute('aria-expanded', String(open));
      element.setAttribute('aria-expanded', String(open));
    }
    element.append(twisty);
    if (row.color) {
      const swatch = document.createElement('span');
      swatch.className = 'part-swatch';
      swatch.style.background = row.color;
      element.append(swatch);
    }
    const text = rowText(row);
    const eye = document.createElement('button');
    eye.type = 'button';
    eye.className = 'rr-tree-eye';
    element.append(text, eye);
    this.paint(element, row.key, eye);
    return element;
  }

  paint(element, key, eye = element.querySelector('.rr-tree-eye')) {
    const status = this.model.status(key) || { visible: true, shown: true, seeThrough: false, cut: false };
    element.classList.toggle('active', key === this.selection);
    element.classList.toggle('hover', key === this.hoverRow);
    element.classList.toggle('hidden', !status.shown);
    element.classList.toggle('dim', status.seeThrough || status.cut);
    element.dataset.state = [status.seeThrough && 'see-through', status.cut && 'cut', !status.shown && 'hidden'].filter(Boolean).join(' ');
    element.setAttribute('aria-selected', String(key === this.selection));
    element.toggleAttribute('data-hover', key === this.hoverRow);
    eye.setAttribute('aria-pressed', String(status.visible));
    eye.setAttribute('aria-label', status.visible ? 'Hide' : 'Show');
    eye.replaceChildren(svgEye(status.visible));
  }

  repaint() {
    this.canvas.querySelectorAll('.rr-tree-row').forEach(element => this.paint(element, element.dataset.target));
  }

  // Open every ancestor of a row and scroll the list (never the page) to it.
  reveal(key, open) {
    if (!this.rows.has(key)) return;
    if (open && !this.query) {
      let changed = false;
      for (let parent = this.parents.get(key); parent; parent = this.parents.get(parent.key)) {
        if (!parent.expanded) { parent.expanded = true; changed = true; }
      }
      if (changed) this.layout();
    }
    const index = this.position.get(key);
    if (index === undefined) return;
    const top = index * ROW_PX;
    const height = this.scroller.clientHeight;
    if (top < this.scroller.scrollTop) this.scroller.scrollTop = top;
    else if (top + ROW_PX > this.scroller.scrollTop + height) this.scroller.scrollTop = top + ROW_PX - height;
    this.draw();
  }

  // The row standing for a target in the list as it is: itself, else its nearest shown ancestor.
  shownRow(key) {
    for (let row = this.rows.get(key); row; row = this.parents.get(row.key)) if (this.position.has(row.key)) return row.key;
    return null;
  }

  update(change) {
    if ('selection' in change) {
      this.selection = change.selection ? this.model.rowFor(change.selection) : null;
      if (this.selection) this.reveal(this.selection, true);
    }
    if ('hover' in change) {
      const key = change.hover ? this.model.rowFor(change.hover) : null;
      this.hoverRow = key ? this.shownRow(key) : null;
      if (this.hoverRow && change.source !== 'tree') this.reveal(this.hoverRow, false);
    }
    this.repaint();
  }
}

// ---------------------------------------------------------------- hooks

export function register(on, rr) {
  rr.ui.css('rr-tree-style', STYLE);
  const trees = new WeakMap();
  const treeOf = rr => {
    if (!trees.has(rr)) trees.set(rr, new Tree(rr));
    return trees.get(rr);
  };
  const pending = new WeakSet();
  const repaintSoon = rr => {
    if (pending.has(rr)) return;
    pending.add(rr);
    requestAnimationFrame(() => { pending.delete(rr); treeOf(rr).update({}); });
  };

  on('asset.load', async (rr, e, next) => {
    const record = await next(e);
    if (!record || !record.root) return record;
    const added = treeOf(rr).add(e.asset, record);
    if (!added.size) return record;
    const targets = new Map(targetsOf(record));
    added.forEach((objects, key) => targets.set(key, objects));
    return { ...record, targets };
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    treeOf(rr).mount();
  });

  // A 3D pick on a part lands on the deepest row that holds it. A pick the selection mod made a
  // body target under the bodies filter names no asset, and passes through.
  on('pick', (rr, e, next) => {
    const result = next(e);
    if (!result || typeof result.target !== 'string' || !rr.assets[result.target]) return result;
    const hit = (result.face && result.face.mesh) || (result.hits && result.hits[0] && result.hits[0].object);
    const row = hit ? treeOf(rr).rowOf(hit) : null;
    return row && row.assetId === result.target ? { ...result, target: row.key } : result;
  });

  on('state.set', e => (e.domain === 'hover' || e.domain === 'selection') && e.key === 'target', (rr, e, next) => {
    const result = next(e);
    treeOf(rr).update({ [e.domain]: result.value, source: e.source });
    return result;
  });

  // A row's eye: the core hides what the target resolves to. A link row's target is the link's
  // own geometry, so its eye also hides the link, and with it the links below.
  on('state.set', { domain: 'visibility' }, (rr, e, next) => {
    const result = next(e);
    const row = treeOf(rr).byKey.get(e.key);
    if (row && row.kind === 'link') rr.parts.hide(row.object, `visibility:${e.key}`, result.value === false);
    treeOf(rr).update({});
    return result;
  });

  // Whatever shows, hides, moves, fades or cuts parts can change how a row reads.
  on('parts.change', (rr, e, next) => {
    const result = next(e);
    repaintSoon(rr);
    return result;
  });

  on('ui.render', { slot: 'panel:tree' }, (rr, e, next) => {
    next(e);
    const view = new TreeView(e);
    return { update: change => view.update(change || {}), dispose: () => view.dispose() };
  });
}
