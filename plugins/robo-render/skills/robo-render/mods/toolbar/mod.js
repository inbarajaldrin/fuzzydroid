/*
 * The navigation toolbar: a compact bar of icon buttons at the bottom centre of each pane, as on a
 * CAD application's canvas. Fit (camera.set fit), Zoom to selection (camera.set focus on the
 * selection), a Views menu of the camera presets (state camera/presets; camera.set preset; absent
 * without presets), and the selection filter: what a click selects, Components, Bodies or Faces (state
 * selection/filter; the ones state selection/filters offers are enabled), and a Labels
 * button that shows or hides the name tags (state labels/shown; present when the spec has tags
 * and the labels mod is loaded). It renders through ui.render slot `toolbar` (pane scope) into an element over the
 * pane, so a layout mod can draw it its own way, move its mount elsewhere, or return null to drop
 * it. A page opened with ?capture never shows it.
 * Reference: https://github.com/mrdoob/three.js
 */
const SVG = 'http://www.w3.org/2000/svg';
const ICONS = {
  fit: 'M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5M9 9h6v6H9z',
  focus: 'M16.5 10.5a6 6 0 1 1-12 0 6 6 0 0 1 12 0zM15 15l5 5M10.5 8v5M8 10.5h5',
  views: 'M3.5 8.5h3.2l1.6-2.5h7.4l1.6 2.5h3.2V19h-17zM15.5 13.2a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0z',
  chevron: 'M8 14l4-4 4 4',
  labels: 'M3.5 12.2V4.5a1 1 0 0 1 1-1h7.7l8.3 8.3a1.4 1.4 0 0 1 0 2l-6.7 6.7a1.4 1.4 0 0 1-2 0zM8 8h.01',
  components: 'M12 3.5 19.5 7.5 12 11.5 4.5 7.5zM4.5 12 12 16l7.5-4M4.5 16.5 12 20.5l7.5-4',
  bodies: 'M12 3.5 19.5 7.5v9L12 20.5l-7.5-4v-9zM4.5 7.5 12 11.5l7.5-4M12 11.5v9',
  faces: 'M12 3.5 19.5 7.5v9L12 20.5l-7.5-4v-9zM4.5 7.5 12 11.5l7.5-4M12 11.5v9M5.5 9.2l5.5 3v6.5',
};
const FILTERS = [
  ['components', 'Components', 'A click selects the whole component'],
  ['bodies', 'Bodies', 'A click selects one body (a single mesh)'],
  ['faces', 'Faces', 'A click selects one analytic face'],
];
const NO_FACES = 'Faces need face identity (a STEP part or a model carrying B-rep faces)';

const STYLE = `
.rr-toolbar { position:absolute; left:50%; bottom:14px; transform:translateX(-50%); z-index:5; display:flex; align-items:center; gap:2px;
  padding:4px; border:1px solid var(--line); border-radius:10px; background:color-mix(in srgb, var(--panel) 90%, transparent);
  backdrop-filter:blur(10px); box-shadow:0 4px 16px rgba(0,0,0,.14); font-size:12px; color:var(--ink); user-select:none; }
.rr-toolbar:empty { display:none; }
.rr-toolbar-button { appearance:none; display:inline-flex; align-items:center; gap:5px; height:30px; min-width:30px; padding:0 7px; border:1px solid transparent;
  border-radius:7px; background:transparent; color:var(--ink); cursor:pointer; font:inherit; white-space:nowrap; }
.rr-toolbar-button:hover:not(:disabled), .rr-toolbar-button:focus-visible, .rr-toolbar-button[aria-expanded=true] { background:var(--accent-soft); color:var(--accent); outline:none; }
.rr-toolbar-button[aria-pressed=true] { background:var(--accent-soft); border-color:color-mix(in srgb, var(--accent) 40%, transparent); color:var(--accent); }
.rr-toolbar-button:disabled { opacity:.4; cursor:default; }
.rr-toolbar-button svg { width:18px; height:18px; flex:none; }
.rr-toolbar-button .rr-toolbar-caret { width:12px; height:12px; opacity:.7; }
.rr-toolbar-sep { width:1px; height:20px; margin:0 3px; background:var(--line); }
.rr-toolbar-menu { position:absolute; bottom:calc(100% + 6px); min-width:170px; max-height:min(320px, 60vh); overflow:auto; padding:4px;
  border:1px solid var(--line); border-radius:8px; background:var(--panel-raised); box-shadow:var(--shadow, 0 6px 18px rgba(0,0,0,.18)); }
.rr-toolbar-menu-title { padding:4px 8px 3px; color:var(--muted); font-size:10px; font-weight:750; letter-spacing:.08em; text-transform:uppercase; }
.rr-toolbar-menu button { appearance:none; display:flex; align-items:center; gap:6px; width:100%; padding:5px 8px; border:0; border-radius:5px;
  background:transparent; color:var(--ink); text-align:left; cursor:pointer; font:inherit; }
.rr-toolbar-menu button:hover:not(:disabled), .rr-toolbar-menu button:focus-visible { background:var(--accent-soft); outline:none; }
.rr-toolbar-menu button:disabled { color:var(--muted); cursor:not-allowed; }
.rr-toolbar-menu .rr-toolbar-tick { width:12px; flex:none; color:var(--accent); }
`;


function icon(path, className) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.8');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  if (className) svg.setAttribute('class', className);
  const shape = document.createElementNS(SVG, 'path');
  shape.setAttribute('d', path);
  svg.append(shape);
  return svg;
}

function tagsOf(spec) {
  const labels = spec.labels;
  if (Array.isArray(labels)) return labels;
  return labels && Array.isArray(labels.items) ? labels.items : [];
}

// ---------------------------------------------------------------- the default view

class ToolbarView {
  constructor(e) {
    this.model = { ...e.model };
    this.actions = e.actions;
    this.root = e.mount;
    this.root.classList.add('rr-toolbar');
    this.root.setAttribute('role', 'toolbar');
    this.root.setAttribute('aria-label', 'Navigation');
    this.open = null;
    this.closeOnOutside = event => {
      if (this.open && !this.open.menu.contains(event.target) && !this.open.button.contains(event.target)) this.close();
    };
    this.closeOnEscape = event => { if (event.key === 'Escape' && this.open) this.close(); };
    document.addEventListener('pointerdown', this.closeOnOutside, true);
    document.addEventListener('keydown', this.closeOnEscape);
    this.draw();
  }

  button(action, title, path, run, text) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'rr-toolbar-button';
    button.dataset.action = action;
    button.title = title;
    button.setAttribute('aria-label', title);
    button.append(icon(path));
    if (text) {
      const label = document.createElement('span');
      label.textContent = text;
      button.append(label);
    }
    button.addEventListener('click', event => { event.stopPropagation(); run(button); });
    return button;
  }

  // A button that opens a menu above the bar; `fill(menu)` adds the items each time it opens.
  menuButton(action, title, path, text, fill) {
    const holder = document.createElement('div');
    holder.style.position = 'relative';
    const menu = document.createElement('div');
    menu.className = 'rr-toolbar-menu';
    menu.setAttribute('role', 'menu');
    menu.dataset.menu = action;
    menu.hidden = true;
    const button = this.button(action, title, path, () => {
      if (this.open && this.open.menu === menu) { this.close(); return; }
      this.close();
      fill(menu);
      menu.hidden = false;
      button.setAttribute('aria-expanded', 'true');
      this.open = { menu, button };
    }, text);
    button.setAttribute('aria-haspopup', 'menu');
    button.setAttribute('aria-expanded', 'false');
    button.append(icon(ICONS.chevron, 'rr-toolbar-caret'));
    holder.append(button, menu);
    return holder;
  }

  menuItem(menu, { text, title, checked, disabled, data, run, role }) {
    const item = document.createElement('button');
    item.type = 'button';
    item.setAttribute('role', role || 'menuitem');
    if (role === 'menuitemradio') item.setAttribute('aria-checked', String(Boolean(checked)));
    Object.entries(data || {}).forEach(([key, value]) => { item.dataset[key] = value; });
    if (title) item.title = title;
    item.disabled = Boolean(disabled);
    const tick = document.createElement('span');
    tick.className = 'rr-toolbar-tick';
    tick.textContent = checked ? '✓' : '';
    item.append(tick, document.createTextNode(text));
    item.addEventListener('click', event => {
      event.stopPropagation();
      this.close();
      run();
    });
    menu.append(item);
    return item;
  }

  close() {
    if (!this.open) return;
    this.open.menu.hidden = true;
    this.open.button.setAttribute('aria-expanded', 'false');
    this.open = null;
  }

  separator() {
    const line = document.createElement('span');
    line.className = 'rr-toolbar-sep';
    line.setAttribute('role', 'separator');
    return line;
  }

  draw() {
    this.close();
    const model = this.model;
    const groups = [];
    const view = [];
    view.push(this.button('fit', 'Fit: frame everything', ICONS.fit, () => this.actions.fit()));
    const focus = this.button('focus', 'Zoom to selection', ICONS.focus, () => this.actions.focus());
    focus.disabled = !model.focus || !model.focus.enabled;
    if (focus.disabled) focus.title = 'Zoom to selection (select a part first)';
    view.push(focus);
    if (model.views && model.views.length) {
      view.push(this.menuButton('views', 'Named views', ICONS.views, 'Views', menu => {
        menu.replaceChildren();
        model.views.forEach(item => this.menuItem(menu, { text: item.label, data: { preset: item.id }, run: () => this.actions.view(item.id) }));
      }));
    }
    groups.push(view);
    if (model.filter) {
      const current = FILTERS.find(([value]) => value === model.filter.value) || FILTERS[0];
      groups.push([this.menuButton('filter', `Selection filter: ${current[2].toLowerCase()}`, ICONS[current[0]], current[1], menu => {
        menu.replaceChildren();
        const title = document.createElement('div');
        title.className = 'rr-toolbar-menu-title';
        title.textContent = 'Select';
        menu.append(title);
        model.filter.options.forEach(option => this.menuItem(menu, {
          text: option.label, title: option.title, checked: option.value === model.filter.value, disabled: !option.enabled,
          data: { filter: option.value }, role: 'menuitemradio', run: () => this.actions.filter(option.value),
        }));
      })]);
    }
    if (model.labels) {
      const shown = Boolean(model.labels.shown);
      const labels = this.button('labels', shown ? 'Hide name tags' : 'Show name tags', ICONS.labels, () => this.actions.labels(!shown));
      labels.setAttribute('aria-pressed', String(shown));
      groups.push([labels]);
    }
    const nodes = [];
    groups.filter(group => group.length).forEach((group, index) => {
      if (index) nodes.push(this.separator());
      nodes.push(...group);
    });
    this.root.replaceChildren(...nodes);
  }

  update(change) {
    this.model = { ...this.model, ...(change || {}) };
    this.draw();
  }

  dispose() {
    document.removeEventListener('pointerdown', this.closeOnOutside, true);
    document.removeEventListener('keydown', this.closeOnEscape);
    this.root.remove();
  }
}

// ---------------------------------------------------------------- hooks

export function register(on, rr) {
  rr.ui.css('rr-toolbar-style', STYLE);
  const bars = new WeakMap();

  const selected = rr => rr.state.get('selection', 'target') || null;
  // The filters on offer are state selection/filters (the selection mod's).
  const filterModel = rr => {
    const offered = rr.state.get('selection', 'filters') || ['components', 'bodies'];
    return {
      value: rr.state.get('selection', 'filter') || 'components',
      options: FILTERS.map(([value, label, title]) => {
        const enabled = offered.includes(value);
        return { value, label, enabled, title: !enabled && value === 'faces' ? NO_FACES : title };
      }),
    };
  };

  function model(rr) {
    return {
      focus: { enabled: Boolean(selected(rr)) },
      views: (rr.state.get('camera', 'presets') || []).map(preset => ({ id: preset.id, label: preset.label })),
      filter: filterModel(rr),
      labels: rr.mods.has('labels') && tagsOf(rr.spec).length ? { shown: Boolean(rr.state.get('labels', 'shown')) } : null,
    };
  }

  function actions(rr) {
    const view = intent => rr.emit('camera.set', intent);
    return {
      fit: () => view({ reason: 'fit' }),
      focus: () => { const target = selected(rr); if (target) view({ reason: 'focus', subject: target }); },
      view: id => view({ reason: 'preset', subject: id }),
      filter: value => rr.state.set('selection', 'filter', value),
      labels: shown => rr.state.set('labels', 'shown', Boolean(shown)),
    };
  }

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const host = rr.ui.slots.pane || rr.ui.slots.overlay;
    if (rr.ui.capture || !host) return;
    const mount = document.createElement('div');
    mount.dataset.roboRenderToolbar = rr.pane.id;
    host.append(mount);
    const handle = rr.emit('ui.render', { scope: 'pane', slot: 'toolbar', key: 'toolbar', model: model(rr), actions: actions(rr), mount });
    if (!handle) { mount.remove(); return; }
    bars.set(rr, handle);
  });

  const refresh = (rr, change) => {
    const handle = bars.get(rr);
    if (handle && typeof handle.update === 'function') handle.update(change);
  };

  on('state.set', { domain: 'selection', key: 'target' }, (rr, e, next) => {
    const result = next(e);
    refresh(rr, { focus: { enabled: Boolean(result.value) } });
    return result;
  });

  on('state.set', e => e.domain === 'selection' && (e.key === 'filter' || e.key === 'filters'), (rr, e, next) => {
    const result = next(e);
    refresh(rr, { filter: filterModel(rr) });
    return result;
  });

  on('state.set', { domain: 'labels', key: 'shown' }, (rr, e, next) => {
    const result = next(e);
    if (rr.mods.has('labels') && tagsOf(rr.spec).length) refresh(rr, { labels: { shown: Boolean(result.value) } });
    return result;
  });

  on('ui.render', { slot: 'toolbar' }, (rr, e, next) => {
    next(e);
    const view = new ToolbarView(e);
    return { update: change => view.update(change), dispose: () => view.dispose() };
  });

  on('dispose', (rr, e, next) => {
    const handle = bars.get(rr);
    if (handle && typeof handle.dispose === 'function') handle.dispose();
    bars.delete(rr);
    return next(e);
  });
}
