/*
 * The page chrome: root layout (header, control column, viewport, footer), the header and footer
 * slots, and each pane's status chip.
 * The chip is the `status` of the pane.create result. It shows state status/text (the pane's own
 * status: loading, ready) followed by a count of state status/notices (the pane's warnings and
 * non-fatal errors, the viewer's included): "Ready · 1 error · 2 warnings", red while any error
 * stands. A click (or Enter) opens a dismissible list of them, errors first, each its message over
 * its code. Nothing is drawn over the model.
 * Reference: https://github.com/mrdoob/three.js
 */
function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

function plural(count, word) {
  return `${count} ${word}${count === 1 ? '' : 's'}`;
}

// Errors before warnings.
function ordered(notices) {
  return [...notices.filter(item => item.level === 'error'), ...notices.filter(item => item.level !== 'error')];
}

// The chip text after the pane's own status: errors before warnings, and warnings that all came
// from the build named as conversion warnings.
function summary(notices) {
  const errors = notices.filter(item => item.level === 'error').length;
  const warnings = notices.length - errors;
  const parts = [];
  if (errors) parts.push(plural(errors, 'error'));
  if (warnings) {
    const conversion = !errors && notices.every(item => item.conversion);
    parts.push(plural(warnings, conversion ? 'conversion warning' : 'warning'));
  }
  return parts.join(' · ');
}

// One pane's status chip and its list of notices.
class Chip {
  constructor(rr, node, overlay) {
    this.rr = rr;
    this.node = node;
    this.overlay = overlay;
    this.list = null;
    const toggle = () => {
      if (this.list) this.close();
      else if (this.notices().length) this.open();
    };
    node.addEventListener('click', toggle);
    node.addEventListener('keydown', event => {
      if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toggle(); }
    });
    this.refresh();
  }

  notices() {
    return ordered(this.rr.state.get('status', 'notices') || []);
  }

  refresh() {
    const node = this.node;
    const notices = this.notices();
    const text = this.rr.state.get('status', 'text') || '';
    const counted = summary(notices);
    node.textContent = counted ? `${text} · ${counted}` : text;
    const level = notices.some(item => item.level === 'error') ? 'error' : (notices.length ? 'warning' : '');
    if (level) node.dataset.level = level;
    else delete node.dataset.level;
    if (notices.length) {
      node.setAttribute('role', 'button');
      node.tabIndex = 0;
      node.setAttribute('aria-expanded', String(Boolean(this.list)));
      node.title = 'Show details';
    }
    if (this.list) this.draw();
  }

  open() {
    const list = element('div', 'pane-notices');
    list.setAttribute('role', 'dialog');
    list.setAttribute('aria-label', 'Viewer notes');
    this.list = list;
    this.keys = event => { if (event.key === 'Escape') this.close(); };
    this.outside = event => {
      if (!list.contains(event.target) && !this.node.contains(event.target)) this.close();
    };
    document.addEventListener('keydown', this.keys);
    document.addEventListener('pointerdown', this.outside, true);
    this.draw();
    this.overlay.append(list);
    this.node.setAttribute('aria-expanded', 'true');
  }

  draw() {
    const list = this.list;
    const notices = this.notices();
    list.replaceChildren();
    const head = element('div', 'pane-notices-head');
    const close = element('button', 'pane-notices-close', '×');
    close.type = 'button';
    close.setAttribute('aria-label', 'Close');
    close.addEventListener('click', () => this.close());
    head.append(element('span', '', summary(notices)), close);
    const items = element('ul');
    notices.forEach(entry => {
      const item = element('li', `notice ${entry.level}`);
      item.append(element('p', 'notice-message', entry.message), element('p', 'notice-code', entry.code));
      items.append(item);
    });
    list.append(head, items);
  }

  close() {
    if (!this.list) return;
    this.list.remove();
    this.list = null;
    document.removeEventListener('keydown', this.keys);
    document.removeEventListener('pointerdown', this.outside, true);
    this.node.setAttribute('aria-expanded', 'false');
  }
}

export function register(on) {
  const chips = new WeakMap();

  on('ui.render', { slot: 'root' }, (rr, e) => {
    const shell = element('div');
    shell.id = 'shell';
    const header = element('header');
    const workspace = element('main');
    workspace.id = 'workspace';
    const controls = element('aside');
    controls.id = 'controls';
    controls.setAttribute('aria-label', 'Viewer controls');
    const viewport = element('section');
    viewport.id = 'viewport';
    viewport.setAttribute('aria-label', 'Interactive 3D viewport');
    workspace.append(controls, viewport);
    const footer = element('footer');
    shell.append(header, workspace, footer);
    e.mount.append(shell);
    return { mounts: { header, controls, viewport, footer }, dispose: () => shell.remove() };
  });

  on('ui.render', { slot: 'header' }, (rr, e) => {
    const text = element('div');
    const title = element('h1', '', e.model.title);
    title.id = 'title';
    const subtitle = element('p', '', e.model.description);
    subtitle.id = 'subtitle';
    text.append(element('p', 'eyebrow', 'Interactive 3D showing'), title, subtitle);
    const badge = element('span', '', e.model.lens);
    badge.id = 'lens-badge';
    e.mount.append(text, badge);
    return { update(model) { title.textContent = model.title; subtitle.textContent = model.description; badge.textContent = model.lens; } };
  });

  on('ui.render', { slot: 'footer' }, (rr, e) => {
    const status = element('span', '', e.model.status);
    status.id = 'footer-status';
    e.mount.append(element('span', '', 'Drag to orbit · scroll to zoom · right-drag to pan'), status);
    return { update(model) { status.textContent = model.status; } };
  });

  on('ui.render', { slot: 'viewport' }, (rr, e, next) => {
    next(e);
    if (e.model.lens === 'compare') e.mount.classList.add('compare');
    return {};
  });

  // The pane's status chip, unless a mod below gave the pane one already.
  on('pane.create', async (rr, e, next) => {
    const context = await next(e);
    if (!context || !context.host || context.status) return context;
    const status = element('div', 'pane-status');
    context.host.append(status);
    chips.set(rr, new Chip(rr, status, context.overlay || context.host));
    return { ...context, status };
  });

  on('state.set', { domain: 'status' }, (rr, e, next) => {
    const result = next(e);
    const chip = rr.pane && chips.get(rr);
    if (chip) chip.refresh();
    return result;
  });
}
