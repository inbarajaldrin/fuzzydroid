/*
 * robo-render browser core (mod API 1): a fixed run order, a middleware event bus, the pane-scoped
 * `rr` interface, named UI slots and theme tokens. Every visible behaviour lives in mods.
 * Reference: https://github.com/mrdoob/three.js
 */
(function (root) {
  'use strict';

  const API = 1;
  // Event name -> dispatch mode. Names and input/result shapes only grow within API 1.
  const EVENTS = Object.freeze({
    'pane.create': 'async', 'renderer.create': 'async', 'scene.build': 'async', 'asset.load': 'async',
    'scene.ready': 'async', 'material.apply': 'sync', 'label.create': 'sync', 'labels.layout': 'sync',
    'timeline.sample': 'sync', 'camera.set': 'sync', 'tick': 'sync', 'render': 'sync', 'pick': 'sync',
    'state.set': 'sync', 'ui.render': 'sync', 'ready': 'async', 'dispose': 'sync',
    'camera.create': 'sync', 'camera.replaced': 'sync', 'parts.change': 'sync', 'controls.create': 'sync',
  });
  const NULLABLE = new Set(['label.create', 'pick', 'ui.render']);
  const VOID = new Set(['scene.ready', 'tick', 'render', 'ready', 'dispose', 'camera.replaced', 'parts.change']);
  const CORE_PREFIXES = new Set(Object.keys(EVENTS).map(name => name.split('.')[0]));
  const MOD_EVENT_RE = /^[A-Za-z][A-Za-z0-9_-]*\.[A-Za-z][A-Za-z0-9_.-]*$/;

  const Vendor = root.RoboRenderVendor;
  const internals = new WeakMap();
  const THREE = Vendor && Vendor.THREE;

  // ---------------------------------------------------------------- diagnostics

  const diagnosticLog = [];

  function el(tag, className, text) {
    const result = document.createElement(tag);
    if (className) result.className = className;
    if (text !== undefined) result.textContent = String(text);
    return result;
  }

  // Where notices go. Each pane keeps its non-fatal ones (errors and warnings, the viewer's
  // included) as state status/notices, which a mod draws (the ui mod's status chip); a fatal
  // error, after which nothing renders, takes the viewport as a centred message.
  let noticeSink = null;

  function diagnostic(code, message, level, extra, scope, conversion) {
    const error = level === 'error';
    const entry = Object.freeze({ code: String(code), message: String(message), level: error ? 'error' : 'warning', ...(extra || {}) });
    diagnosticLog.push(entry);
    if (noticeSink) noticeSink(entry, scope || null, Boolean(conversion));
    return entry;
  }

  function showFatal(entry) {
    const host = document.getElementById('viewport') || document.getElementById('robo-render-root') || document.body;
    if (!host || host.querySelector('.viewer-fatal')) return;
    const box = el('div', 'viewer-fatal');
    box.setAttribute('role', 'alert');
    const card = el('div', 'viewer-fatal-card');
    card.append(
      el('p', 'viewer-fatal-title', 'This view could not be shown'),
      el('p', 'viewer-fatal-message', entry.message),
      el('p', 'viewer-fatal-code', entry.code),
    );
    box.append(card);
    host.append(box);
  }

  class Refusal extends Error {
    constructor(code, reason) {
      super(`${code}: ${reason}`);
      this.code = code;
      this.reason = reason;
    }
  }

  let statusSink = null;

  // The viewer's verdict: ready, or stopped by a fatal error (ready no longer once one stops it).
  // `verdictSettled` resolves at whichever comes first, so a page script or driver waits on it.
  let settleVerdict = null;
  const verdictSettled = new Promise(resolve => { settleVerdict = resolve; });

  function verdict() {
    const dataset = document.documentElement.dataset;
    const error = dataset.roboRenderError || null;
    return { ready: dataset.roboRenderReady === 'true' && !error, error, diagnostics: diagnosticLog.slice() };
  }

  function stopped() {
    return Boolean(document.documentElement.dataset.roboRenderError);
  }

  // Stops the viewer: the viewport shows what failed in its place, and nothing draws after it.
  function fail(code, reason, extra) {
    if (!stopped()) {
      showFatal(diagnostic(code, reason, 'error', extra));
      document.documentElement.dataset.roboRenderError = code;
      if (statusSink) statusSink(`${code} — viewer incomplete`);
      settleVerdict();
    }
    throw new Refusal(code, reason);
  }

  // A mod that breaks (a hook that throws or breaks the hook contract, a module that does not
  // register) stops the viewer, naming the mod, the event and what went wrong: what is left on
  // screen would not be what the spec and its mods describe.
  const modScripts = new Map();   // mod name -> the script the page loaded it from (assets/mods/<name>/<module>)

  function modFailed(mod, event, error) {
    const message = (error && error.message) || String(error);
    const script = modScripts.get(mod) || null;
    const at = script ? sourcePosition(error, script) : null;
    const where = !script ? '' : at ? ` (${script} line ${at.line}, column ${at.column})` : ` (${script})`;
    console.error(`[robo-render] ${mod} failed in ${event}`, error);
    fail('MOD_HOOK_FAILED', `${mod} failed in ${event}: ${message}${where}`, { mod, event, script, ...(at || {}) });
  }

  // Where in a mod's module an error was thrown: the first stack frame in its script. The packaged
  // script keeps the module's own line numbers (scripts/mods.py wrapped_source).
  function sourcePosition(error, script) {
    const stack = error && typeof error.stack === 'string' ? error.stack : '';
    const escaped = script.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const match = stack.match(new RegExp(`${escaped}:(\\d+):(\\d+)`));
    return match ? { line: Number(match[1]), column: Number(match[2]) } : null;
  }

  // What a mod's own callbacks throw outside any hook (a frame callback, an event listener, an
  // observer, a timer: `callback`; a promise of its that rejects unhandled: `promise`) never
  // reaches the bus, so the page's error events catch it. An error whose stack (or the script it
  // was thrown in) runs through a mod's script stops the viewer as that mod's failure; one through
  // robo-render's own scripts alone as VIEWER_RUNTIME_ERROR. A refusal has already stopped the
  // viewer and shows why. Errors from any other script are left alone. Returns whether it was
  // robo-render's.
  function uncaught(error, filename, kind) {
    if (error instanceof Refusal) return true;
    const trace = `${filename || ''}\n${error && typeof error.stack === 'string' ? error.stack : ''}`;
    let mod = null;
    let first = Infinity;
    modScripts.forEach((script, name) => {
      const at = trace.indexOf(script);
      if (at >= 0 && at < first) {
        first = at;
        mod = name;
      }
    });
    try {
      if (mod) modFailed(mod, kind, error);
      else if (/assets\/robo-render-[a-z]+(\.iife)?\.js/.test(trace)) {
        fail('VIEWER_RUNTIME_ERROR', `A ${kind} failed: ${(error && error.message) || String(error)}`);
      } else return false;
    } catch (refusal) {
      // the viewer has stopped and shows what failed
    }
    return true;
  }

  if (typeof root.addEventListener === 'function') {
    root.addEventListener('error', event => {
      if (uncaught(event.error, event.filename, 'callback')) event.preventDefault();
    });
    root.addEventListener('unhandledrejection', event => {
      if (uncaught(event.reason, '', 'promise')) event.preventDefault();
    });
  }

  // A WebGL context the browser takes away (a GPU reset, too many contexts) leaves its canvas
  // blank, so losing it stops the viewer, naming what drew there; a page being released loses
  // its contexts as it should (`released`).
  function watchContext(canvas, what, released) {
    canvas.addEventListener('webglcontextlost', () => {
      if (released()) return;
      try {
        fail('WEBGL_CONTEXT_LOST', `The browser took away the WebGL context of ${what}, so it can no longer draw. Reload the page.`);
      } catch (refusal) {
        // the viewer has stopped and shows why
      }
    });
  }

  // ---------------------------------------------------------------- small helpers

  function deepFreeze(value) {
    if (value && typeof value === 'object' && !Object.isFrozen(value)) {
      Object.freeze(value);
      Object.values(value).forEach(deepFreeze);
    }
    return value;
  }

  function cloneData(value) {
    return value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  }

  function seal(input) {
    return Object.freeze(Object.assign({}, input));
  }

  function setVector(target, value) {
    if (!value) return;
    if (value.isVector3) target.copy(value);
    else target.fromArray(value);
  }

  function setQuaternion(target, value) {
    if (!value) return;
    if (value.isQuaternion) target.copy(value);
    else target.fromArray(value);
  }

  function projectionOf(camera) {
    if (!camera) return null;
    if (camera.isOrthographicCamera) return 'orthographic';
    if (camera.isPerspectiveCamera) return 'perspective';
    return camera.type || 'custom';
  }

  // Fit a camera's projection to the pane's aspect: a perspective camera's aspect, or an
  // orthographic camera's horizontal extent (its vertical extent is kept, centred where it was).
  function fitAspect(camera, aspect) {
    if (camera.isOrthographicCamera) {
      const half = (camera.top - camera.bottom) / 2;
      const middle = (camera.left + camera.right) / 2;
      camera.left = middle - half * aspect;
      camera.right = middle + half * aspect;
    } else if (typeof camera.aspect === 'number') {
      camera.aspect = aspect;
    }
    if (typeof camera.updateProjectionMatrix === 'function') camera.updateProjectionMatrix();
  }

  // The orbit controls the core's controls.create default made. They keep two things private
  // that the core keeps in step (the vendored version is pinned): the up axis they orbit about,
  // and leftover damped motion. A controller a mod supplies handles both itself.
  const orbits = new WeakSet();

  // OrbitControls orbits about the up axis it saw at construction; keep it in step with the camera.
  function syncControlsUp(controls, camera) {
    if (orbits.has(controls) && controls._quat && controls._quatInverse) {
      controls._quat.setFromUnitVectors(camera.up, new THREE.Vector3(0, 1, 0));
      controls._quatInverse.copy(controls._quat).invert();
    }
  }

  // A camera.set lands exactly where it says: the orbit's leftover damped motion from an earlier
  // drag is dropped rather than carried on from the new view.
  function stopInertia(controls) {
    if (!orbits.has(controls)) return;
    if (controls._sphericalDelta) controls._sphericalDelta.set(0, 0, 0);
    if (controls._panOffset) controls._panOffset.set(0, 0, 0);
    if (typeof controls._scale === 'number') controls._scale = 1;
  }

  function meshSlots(mesh) {
    return Array.isArray(mesh.material) ? mesh.material.map((material, slot) => [material, slot]) : [[mesh.material, 0]];
  }

  function insertOrdered(host, node, order) {
    const after = [...host.children].find(child => child.dataset && Number(child.dataset.order) > order);
    host.insertBefore(node, after || null);
  }

  // A page opened with ?capture is in capture mode (the capture mod's): no interactive chrome.
  const CAPTURE = typeof location !== 'undefined' && new URLSearchParams(location.search).has('capture');

  // How eased UI moves run: a cubic ease-in-out, at once under prefers-reduced-motion or in capture mode.
  const MOTION = Object.freeze({
    ease: t => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2),
    get instant() {
      return CAPTURE || (typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches);
    },
  });

  // A mod's stylesheet, added to the page once under its id.
  function addStyle(id, text) {
    if (typeof document === 'undefined' || document.getElementById(id)) return;
    const style = document.createElement('style');
    style.id = id;
    style.textContent = String(text);
    document.head.append(style);
  }

  // The opening view: the spec's first camera preset, else null (a fit).
  function firstPreset(spec) {
    const views = spec.views;
    const presets = Array.isArray(views) ? views : (views && Array.isArray(views.presets) ? views.presets : []);
    return presets[0] || null;
  }

  // Input fields an event's emitter may leave out, filled in before any hook sees it.
  const INPUTS = {
    // A camera.set names an intent (a fit, a focus on a subject, a preset id) or a pose.
    'camera.set': (pane, input) => ({ camera: null, target: null, sourcePaneId: pane ? pane.id : null, subject: null, ...input }),
  };

  // ---------------------------------------------------------------- event bus

  class Bus {
    constructor() {
      this.hooks = new Map();
      this.sequence = 0;
    }

    add(mod, event, matcher, fn) {
      if (!this.hooks.has(event)) this.hooks.set(event, []);
      const list = this.hooks.get(event);
      list.push({ mod: mod.name, rank: mod.rank, sequence: this.sequence++, matcher, fn });
      // Higher in the stack runs first; within a mod, registration order.
      list.sort((a, b) => (b.rank - a.rank) || (a.sequence - b.sequence));
    }

    list(event) {
      return this.hooks.get(event) || [];
    }
  }

  function matches(matcher, e) {
    if (!matcher) return true;
    if (typeof matcher === 'function') return Boolean(matcher(e));
    return Object.keys(matcher).every(key => e[key] === matcher[key]);
  }

  // A hook's result: what it returned, else next()'s, else null for a nullable event; a result
  // event's hook that returned nothing without calling next() has failed.
  function settle(mod, event, result, state) {
    if (result !== undefined || VOID.has(event) || !EVENTS[event]) return result;
    if (state.done) return state.result;
    if (NULLABLE.has(event)) return null;
    return modFailed(mod, event, new Error('returned nothing without calling next()'));
  }

  // ---------------------------------------------------------------- viewer

  class Viewer {
    constructor(spec) {
      this.spec = spec;
      this.frozenSpec = deepFreeze(cloneData(spec));
      this.bus = new Bus();
      this.mods = [];
      this.modNames = new Set();
      this.panes = [];
      this.paneRRs = [];
      this.mounts = {};
      this.state = new Map();
      this.theme = makeTheme(null, () => document.documentElement);
      this.scoped = new WeakMap();
      this.base = this.makeBase(null);
      // Viewer-scope notices are every pane's; a pane's own are its alone.
      this.notices = [];
      noticeSink = (entry, pane, conversion) => {
        const item = Object.freeze({ ...entry, conversion });
        if (pane && pane.addNotice) pane.addNotice(item);
        else {
          this.notices.push(item);
          this.panes.forEach(each => each.publishNotices());
        }
      };
    }

    // -------------------------------------------- dispatch

    dispatch(event, base, input, fallback) {
      const hooks = this.bus.list(event);
      const e = seal(input);
      const mode = EVENTS[event];
      return mode === 'async'
        ? this.runAsync(event, base, e, hooks, 0, fallback)
        : this.runSync(event, base, e, hooks, 0, fallback);
    }

    runSync(event, base, e, hooks, index, fallback) {
      for (let i = index; i < hooks.length; i += 1) {
        if (!this.safeMatch(hooks[i], event, e)) continue;
        return this.callSync(event, base, e, hooks, i, fallback);
      }
      return fallback(base, e);
    }

    callSync(event, base, e, hooks, i, fallback) {
      const hook = hooks[i];
      const state = { used: false, done: false, result: undefined, error: null };
      const lower = input => this.runSync(event, base, input, hooks, i + 1, fallback);
      const next = input => {
        if (state.used) throw new Error(`${hook.mod}: next() may be called once per ${event}`);
        state.used = true;
        try {
          state.result = lower(input === undefined ? e : seal(input));
        } catch (error) {
          state.error = error;
          throw error;
        }
        state.done = true;
        return state.result;
      };
      let result;
      try {
        result = hook.fn(this.rrFor(base, hook.mod), e, next);
      } catch (error) {
        // What failed below this hook, or a refusal, has already stopped the viewer.
        if ((state.error && error === state.error) || error instanceof Refusal) throw error;
        modFailed(hook.mod, event, error);
      }
      if (result && typeof result.then === 'function') {
        result.then(null, () => {}); // the viewer stops for this hook either way
        modFailed(hook.mod, event, new Error('returned a promise; this event is synchronous'));
      }
      return settle(hook.mod, event, result, state);
    }

    async runAsync(event, base, e, hooks, index, fallback) {
      for (let i = index; i < hooks.length; i += 1) {
        if (!this.safeMatch(hooks[i], event, e)) continue;
        return this.callAsync(event, base, e, hooks, i, fallback);
      }
      return fallback(base, e);
    }

    async callAsync(event, base, e, hooks, i, fallback) {
      const hook = hooks[i];
      const state = { used: false, done: false, settled: false, result: undefined, error: null, promise: null };
      const lower = input => this.runAsync(event, base, input, hooks, i + 1, fallback);
      const next = input => {
        if (state.used) throw new Error(`${hook.mod}: next() may be called once per ${event}`);
        state.used = true;
        state.promise = lower(input === undefined ? e : seal(input)).then(
          value => { state.done = true; state.settled = true; state.result = value; return value; },
          error => { state.settled = true; state.error = error; throw error; },
        );
        return state.promise;
      };
      let result;
      try {
        result = await hook.fn(this.rrFor(base, hook.mod), e, next);
      } catch (error) {
        // What failed below this hook, or a refusal, has already stopped the viewer.
        if ((state.error && error === state.error) || error instanceof Refusal) throw error;
        if (state.promise) state.promise.catch(() => {}); // the viewer stops for this hook either way
        modFailed(hook.mod, event, error);
      }
      // A hook that started next() without awaiting it still waits for the rest of the chain.
      if (state.promise && !state.settled) await state.promise;
      return settle(hook.mod, event, result, state);
    }

    safeMatch(hook, event, e) {
      try {
        return matches(hook.matcher, e);
      } catch (error) {
        return modFailed(hook.mod, event, error);
      }
    }

    // Emit an event in a scope and apply the core's commit for it, exactly as the run order does.
    emit(pane, event, given) {
      const base = pane ? pane.base : this.base;
      const fallback = pane ? pane.defaults[event] : VIEWER_DEFAULTS[event];
      const input = INPUTS[event] ? INPUTS[event](pane, given) : given;
      const run = this.dispatch(event, base, input, fallback || (() => undefined));
      const commit = pane && COMMITS[event];
      if (!commit) return run;
      if (run && typeof run.then === 'function') return run.then(result => { commit(pane, input, result); return result; });
      commit(pane, input, run);
      return run;
    }

    // -------------------------------------------- rr

    makeBase(pane) {
      const viewer = this;
      const store = pane ? pane.state : this.state;
      const theme = pane ? pane.theme : this.theme;
      const base = {
        api: API,
        THREE,
        track: root.RoboRenderTrack,
        vendor: Vendor ? Object.freeze({ ...Vendor }) : null,
        get renderer() { return pane ? pane.renderer : null; },
        get scene() { return pane ? pane.scene : null; },
        get camera() { return pane ? pane.camera : null; },
        get controls() { return pane ? pane.controls : null; },
        get canvas() { return pane && pane.renderer ? pane.renderer.domElement : null; },
        spec: pane ? pane.frozenSpec : viewer.frozenSpec,
        get assets() { return pane ? pane.assetsView : Object.freeze({}); },
        parts: pane ? pane.parts.api : null,
        pane: pane ? Object.freeze({ id: pane.id, index: pane.index, title: pane.title }) : null,
      };
      internals.set(base, { pane, store, theme });
      return base;
    }

    rrFor(base, modName) {
      if (!this.scoped.has(base)) this.scoped.set(base, new Map());
      const cache = this.scoped.get(base);
      if (cache.has(modName)) return cache.get(modName);
      const viewer = this;
      const { pane, store, theme } = internals.get(base);
      const stateApi = Object.freeze({
        get: (domain, key) => (store.get(domain) || new Map()).get(key),
        set: (domain, key, value, source) => viewer.emit(pane, 'state.set', {
          domain, key, value, source: source || modName, previous: (store.get(domain) || new Map()).get(key),
        }),
      });
      const rr = Object.create(base, {
        mod: { value: modName, enumerable: true },
        state: { value: stateApi, enumerable: true },
        time: {
          enumerable: true,
          value: Object.freeze({
            get: () => stateApi.get('transport', 'time') || 0,
            set: time => stateApi.set('transport', 'time', time).value,
            get duration() { return stateApi.get('transport', 'duration') || 0; },
          }),
        },
        ui: {
          enumerable: true,
          value: Object.freeze({
            get slots() { return Object.freeze({ ...viewer.mounts, ...(pane ? pane.slots : {}) }); },
            theme: theme.api,
            mount: (key, options) => viewer.mountPanel(pane, key, options || {}),
            css: (id, text) => addStyle(id, text),
            capture: CAPTURE,
            motion: MOTION,
          }),
        },
        emit: {
          enumerable: true,
          value: (event, input) => {
            if (!EVENTS[event]) {
              if (!MOD_EVENT_RE.test(event) || event.split('.')[0] !== modName) {
                throw new Error(`${modName}: a mod emits core events or its own "${modName}.<event>" events, not ${event}`);
              }
            }
            return viewer.emit(pane, event, input || {});
          },
        },
        mods: {
          enumerable: true,
          value: Object.freeze({
            config: name => {
              const key = name || modName;
              const own = pane && pane.frozenSpec[key] !== undefined ? pane.frozenSpec[key] : viewer.frozenSpec[key];
              return own === undefined ? null : own;
            },
            list: () => viewer.mods.map(mod => mod.name),
            has: name => viewer.modNames.has(name),
            url: path => {
              // Only the files the manifest declares ship with the viewer (mod.json `files`).
              const relative = String(path).replace(/^\.?\/+/, '');
              const declared = (viewer.mods.find(mod => mod.name === modName) || {}).files || [];
              if (!declared.some(item => relative === item || relative.startsWith(`${item.replace(/\/+$/, '')}/`)) || relative.split('/').includes('..')) {
                throw new Error(`${modName}: rr.mods.url(${JSON.stringify(path)}) names a file the mod does not declare; list it (or its folder) in mod.json "files"`);
              }
              return `assets/mods/${modName}/${relative}`;
            },
          }),
        },
        diagnostic: {
          enumerable: true,
          value: (code, message, level) => diagnostic(code, message, level === 'error' ? 'error' : 'warning', { mod: modName }, pane),
        },
        refuse: { enumerable: true, value: (code, message) => fail(code, message) },
        resolve: { enumerable: true, value: target => (pane ? pane.resolve(target).slice() : []) },
        panes: { enumerable: true, get: () => viewer.paneRRs.map(other => viewer.rrFor(other, modName)) },
        renderNow: { enumerable: true, value: () => (pane ? [pane] : viewer.panes).forEach(item => item.renderNow()) },
      });
      Object.freeze(rr);
      cache.set(modName, rr);
      return rr;
    }

    // -------------------------------------------- mods

    registerMods() {
      const manifests = Array.isArray(this.spec.mods) ? this.spec.mods : [];
      manifests.forEach((manifest, rank) => {
        this.mods.push({ ...manifest, rank });
        this.modNames.add(manifest.name);
        if (manifest.script) modScripts.set(manifest.name, manifest.script);
      });
      for (const mod of this.mods) {
        if (!mod.script) continue;   // a style that is tokens alone
        const factory = definitions.get(mod.name);
        if (!factory) fail('MOD_MISSING', `Mod ${mod.name} is listed but its script ${mod.script} did not load.`, { mod: mod.name, script: mod.script });
        try {
          const register = factory();
          if (typeof register !== 'function') throw new Error('the module must export function register(on, rr)');
          if (Number(mod.api) !== API) throw new Error(`declares api ${mod.api}; this viewer speaks api ${API}`);
          register(this.makeOn(mod), this.rrFor(this.base, mod.name));
        } catch (error) {
          if (error instanceof Refusal) throw error;
          modFailed(mod.name, 'register', error);
        }
      }
    }

    makeOn(mod) {
      const viewer = this;
      return function on(event, matcher, hook) {
        if (hook === undefined && typeof matcher === 'function') {
          hook = matcher;
          matcher = null;
        }
        if (typeof event !== 'string' || typeof hook !== 'function') {
          throw new TypeError(`${mod.name}: on(event, matcher?, hook) needs an event name and a hook function`);
        }
        if (!EVENTS[event]) {
          const prefix = event.split('.')[0];
          const known = MOD_EVENT_RE.test(event) && (viewer.modNames.has(prefix) || !CORE_PREFIXES.has(prefix));
          if (!known) throw new Error(`${mod.name}: unknown event ${event}`);
        }
        if (matcher !== null && matcher !== undefined && typeof matcher !== 'object' && typeof matcher !== 'function') {
          throw new TypeError(`${mod.name}: a matcher is an object of fields or a predicate function`);
        }
        viewer.bus.add(mod, event, matcher || null, hook);
      };
    }

    // -------------------------------------------- UI

    mountPanel(pane, key, options) {
      const host = pane ? pane.slots.controls : this.mounts.controls;
      const panel = el('section', 'panel');
      panel.dataset.panel = key;
      const order = Number.isFinite(options.order) ? options.order : 500;
      panel.dataset.order = String(order);
      if (options.title) panel.append(el('h2', '', options.title));
      if (host) insertOrdered(host, panel, order);
      const handle = this.emit(pane, 'ui.render', {
        scope: pane ? 'pane' : 'viewer', slot: `panel:${key}`, key,
        model: options.model === undefined ? null : options.model,
        actions: options.actions || {}, mount: panel,
      });
      if (!handle) panel.remove();
      return Object.freeze({
        element: handle ? panel : null,
        handle: handle || null,
        update: model => { if (handle && typeof handle.update === 'function') handle.update(model); },
        remove: () => {
          if (handle && typeof handle.dispose === 'function') handle.dispose();
          panel.remove();
        },
      });
    }

    renderSlot(slot, mount, model, actions) {
      return this.emit(null, 'ui.render', { scope: 'viewer', slot, key: slot, model, actions: actions || {}, mount });
    }

    setStatus(text) {
      if (this.footer && typeof this.footer.update === 'function') this.footer.update({ status: text });
    }

    // -------------------------------------------- boot

    // A style's tokens as the build resolved them (its `extends` applied), by style name.
    styleTokens(name) {
      const entry = (Array.isArray(this.spec.mods) ? this.spec.mods : []).find(mod => mod.name === name && mod.style);
      if (!entry || !entry.tokens) fail('SPEC_INVALID', `The style ${name} has no tokens in the emitted spec; rebuild the viewer.`);
      return entry.tokens;
    }

    async boot(hooks) {
      // The page chrome takes the document style's interface tokens before any mod registers.
      this.theme.api.set(this.styleTokens(this.spec.style).ui);
      this.registerMods();
      document.documentElement.dataset.style = this.spec.style || '';
      const rootMount = document.getElementById('robo-render-root') || document.body;
      const layout = this.renderSlot('root', rootMount, { spec: this.frozenSpec }, {});
      if (!layout || !layout.mounts || !layout.mounts.viewport) {
        fail('UI_VIEWPORT_MISSING', 'The root layout returned no mounts.viewport, so the viewer has nowhere to draw.');
      }
      this.mounts = Object.freeze({ root: rootMount, ...layout.mounts });
      const spec = this.frozenSpec;
      if (this.mounts.header) this.renderSlot('header', this.mounts.header, { title: spec.title || '3D showing', description: spec.description || '', lens: spec.lens, style: spec.style });
      if (this.mounts.controls) this.renderSlot('controls', this.mounts.controls, { lens: spec.lens });
      this.renderSlot('viewport', this.mounts.viewport, { lens: spec.lens, panes: spec.lens === 'compare' ? spec.panels.length : 1 });
      if (this.mounts.footer) this.footer = this.renderSlot('footer', this.mounts.footer, { status: 'Initializing…' });
      statusSink = text => this.setStatus(text);
      if (location.protocol === 'file:' && /"kind":"glb"|<mesh\b/.test(JSON.stringify(this.spec))) {
        diagnostic('BROWSER_RESOURCE_BLOCKED', 'Model fetches are normally blocked under file://. Run “python3 -m http.server” in this directory and open the local HTTP URL.', 'warning');
      }
      const definitionsForPanes = this.spec.lens === 'compare'
        ? this.spec.panels.map(panel => ({ id: panel.id, title: panel.title, spec: panel.scene }))
        : [{ id: 'main', title: '', spec: this.spec }];
      for (const [index, item] of definitionsForPanes.entries()) {
        let controls = this.mounts.controls || null;
        if (this.spec.lens === 'compare' && controls) {
          const group = el('section', 'panel');
          group.dataset.panel = `pane-${item.id}`;
          group.dataset.order = String(100 + index);
          group.append(el('h2', '', item.title));
          insertOrdered(controls, group, 100 + index);
          controls = group;
        }
        const pane = new Pane(this, index, item, controls);
        this.panes.push(pane);
        this.paneRRs.push(pane.base);
        await pane.create();
      }
      await Promise.all(this.panes.map(pane => pane.load()));
      await this.emit(null, 'ready', { panes: this.panes.map(pane => Object.freeze({ id: pane.id, index: pane.index, title: pane.title })) });
      // The page script gets the viewer-scope rr (public API only) to build its page facade on.
      if (hooks && hooks.beforeReady) hooks.beforeReady(this.rrFor(this.base, 'page'));
      document.documentElement.dataset.roboRenderReady = 'true';
      settleVerdict();
      this.setStatus(`${this.spec.lens} lens · offline assets ready`);
      // A page put in the back/forward cache (`persisted`) comes back as it was left, so only a page
      // that is really unloading releases the viewer.
      root.addEventListener('pagehide', event => { if (!event.persisted) this.dispose('pagehide'); });
      return this;
    }

    dispose(reason) {
      if (this.disposed) return;
      this.disposed = true;
      this.panes.forEach(pane => this.emit(pane, 'dispose', { scope: 'pane', reason }));
      this.emit(null, 'dispose', { scope: 'viewer', reason });
    }
  }

  // ---------------------------------------------------------------- theme

  function makeTheme(parent, elementOf) {
    const tokens = {};
    const theme = {
      tokens,
      parent,
      apply() {
        const node = elementOf();
        if (!node) return;
        Object.entries(tokens).forEach(([name, value]) => {
          if (name.startsWith('--')) node.style.setProperty(name, String(value));
          else if (name === 'colorScheme') node.style.colorScheme = String(value);
        });
      },
    };
    theme.api = Object.freeze({
      set: values => { Object.assign(tokens, values || {}); theme.apply(); },
      get: name => (Object.prototype.hasOwnProperty.call(tokens, name) ? tokens[name] : (parent ? parent.api.get(name) : undefined)),
      all: () => ({ ...(parent ? parent.api.all() : {}), ...tokens }),
    });
    return theme;
  }

  // ---------------------------------------------------------------- part model

  // Below this opacity a part is see-through: framing, the name tags' visibility pass and the
  // component tree look through it.
  const SEE_THROUGH = 0.5;
  // Source axes in the viewer's Y-up frame, by the source's up axis.
  const SOURCE_AXES = {
    Y: { X: [1, 0, 0], Y: [0, 1, 0], Z: [0, 0, 1] },
    Z: { X: [1, 0, 0], Y: [0, 0, -1], Z: [0, 1, 0] },
    X: { X: [0, 1, 0], Y: [-1, 0, 0], Z: [0, 0, 1] },
  };
  const baseColors = new WeakMap();   // material -> its colour before any accent

  function materialsOf(mesh) {
    return Array.isArray(mesh.material) ? mesh.material : [mesh.material];
  }

  // Whether no material of an object draws (none, or every one invisible).
  function drawsNothing(object) {
    const material = object.material;
    if (!Array.isArray(material)) return !material || !material.visible;
    for (const item of material) if (item && item.visible) return false;
    return true;
  }

  // ---------------------------------------------------------------- depth roles

  // How a surface that sits on another one is drawn against it, so the two never tie in depth:
  // `below` always loses a tie (a floor, a ground), `on` always wins one over the surface it
  // decorates (a cap, a face wash, a feature line), `over` is drawn without depth, after
  // everything else (a handle, an axis triad). The bias is in depth, not in place: a polygon gets a
  // polygonOffset of ROLE_FACTOR depth slopes and ROLE_UNITS depth-buffer steps; a line or a point,
  // and a mesh drawn with a wireframe material (WebGL draws it as lines), which polygonOffset does
  // not reach, is drawn ROLE_PIXELS pixels' worth of view depth and ROLE_UNITS steps nearer or
  // farther. Both hold at every distance, zoom and projection.
  const DEPTH_ROLES = ['below', 'on', 'over'];
  const ROLE_FACTOR = 1;
  const ROLE_UNITS = 64;
  const ROLE_PIXELS = 1;
  const OVER_ORDER = 10000;   // `over` draws after every other surface (renderOrder)
  const roleApplied = new WeakMap();   // material -> the role the core gave it
  const linePulls = new WeakMap();     // line material -> its pull uniforms

  // A line material's vertex shader, ending in a shift of the clip-space depth toward the camera
  // (negative: away) by rrDepthPull.x pixels of view depth (along the eye ray for a perspective
  // camera, along the line of sight for an orthographic one) and rrDepthPull.y steps of a 24-bit
  // depth buffer.
  function pullShader(source) {
    const main = /void\s+main\s*\(\s*(void)?\s*\)\s*\{/;
    if (!main.test(source)) throw new Error('a depth role on a line needs a vertex shader with a main() function');
    return `${source.replace(main, 'void rrDepthMain() {')}
uniform vec2 rrDepthPull;
uniform float rrDepthHeight;
void main() {
  rrDepthMain();
  float s = 2.0 * rrDepthPull.x / (projectionMatrix[1][1] * rrDepthHeight);
  if (projectionMatrix[3][3] == 0.0) gl_Position.z += s / (1.0 - s) * projectionMatrix[3][2];
  else gl_Position.z += projectionMatrix[2][2] * s;
  gl_Position.z -= 2.0 * rrDepthPull.y * ${2 ** -24} * gl_Position.w;
}`;
  }

  function linePull(material) {
    let pull = linePulls.get(material);
    if (pull) return pull;
    pull = { pull: { value: new THREE.Vector2() }, height: { value: 1 }, viewport: new THREE.Vector4() };
    linePulls.set(material, pull);
    const compile = material.onBeforeCompile;
    const key = material.customProgramCacheKey;
    const before = material.onBeforeRender;
    material.onBeforeCompile = function (shader, renderer) {
      compile.call(this, shader, renderer);
      shader.uniforms.rrDepthPull = pull.pull;
      shader.uniforms.rrDepthHeight = pull.height;
      shader.vertexShader = pullShader(shader.vertexShader);
    };
    material.customProgramCacheKey = function () { return `${key.call(this)}|robo-render-depth-pull`; };
    material.onBeforeRender = function (renderer, ...rest) {
      pull.height.value = Math.max(renderer.getCurrentViewport(pull.viewport).w, 1);
      return before.call(this, renderer, ...rest);
    };
    material.needsUpdate = true;
    return pull;
  }

  // Give one material of `object` its role's depth state.
  function applyRole(object, material, role) {
    if (!material || roleApplied.get(material) === role) return;
    if (!roleApplied.has(material) && material.polygonOffset) {
      throw new Error(`${object.name || object.type}'s material sets polygonOffset itself; under a depth role the core sets it (references/mods.md, Depth roles)`);
    }
    if (role === 'over') {
      material.depthTest = false;
      material.depthWrite = false;
      material.transparent = true;
      material.polygonOffset = false;
      object.renderOrder = OVER_ORDER;
    } else {
      const sign = role === 'below' ? 1 : -1;
      if (object.isLine || object.isPoints || material.wireframe) {
        linePull(material).pull.value.set(-sign * ROLE_PIXELS, -sign * ROLE_UNITS);
      } else {
        material.polygonOffset = true;
        material.polygonOffsetFactor = sign * ROLE_FACTOR;
        material.polygonOffsetUnits = sign * ROLE_UNITS;
      }
    }
    roleApplied.set(material, role);
  }

  // What every object of a pane's scene is, and whether it is shown. Parts are the asset meshes;
  // an asset's capabilities.layers.collision groups are its colliders; stage dressing is what a
  // mod marks with dress(). Visibility combines every reason that hides an object (a layer, a
  // component's eye): it shows again once no reason hides it.
  class Parts {
    constructor(pane) {
      this.pane = pane;
      this.roots = new Map();   // asset root -> asset id
      this.colliders = new WeakSet();
      this.dressed = new WeakSet();
      this.listed = new Set();   // dressing and named objects, dropped once out of the scene
      this.names = new Map();
      this.pruneAt = 64;
      this.hidden = new WeakMap();
      this.bodies = new Map();
      this.roles = new WeakMap();       // object -> its declared depth role
      this.roleRoots = new Set();       // objects declared with a role, while they are in the scene
      this.api = Object.freeze({
        kind: object => this.kind(object),
        asset: object => this.asset(object),
        meshes: target => this.meshes(target),
        shown: object => this.shown(object),
        hide: (object, key, hidden) => this.hide(object, key, hidden),
        seeThrough: mesh => seeThrough(mesh),
        translucent: mesh => translucent(mesh),
        cut: object => this.cut(object),
        content: (roots, options) => this.content(roots, options),
        bounds: (roots, options) => this.bounds(roots, options),
        color: (item, base) => color(item, base),
        dress: (object, name) => this.dress(object, name),
        name: (object, name) => this.name(object, name),
        named: name => [...(this.names.get(name) || [])].filter(object => this.inScene(object)),
        dressing: () => [...this.listed].filter(object => this.dressed.has(object) && this.inScene(object)),
        body: mesh => this.bodies.get(mesh) || null,
        axes: () => this.axes(),
        depth: (object, role) => this.depth(object, role),
        depthOf: object => this.depthOf(object),
      });
    }

    // Declare how `object` and everything under it is drawn against the surface it sits on.
    depth(object, role) {
      if (!object || !object.isObject3D) throw new TypeError('rr.parts.depth(object, role) needs a three.js object');
      if (!DEPTH_ROLES.includes(role)) {
        throw new TypeError(`rr.parts.depth: the role is 'below', 'on' or 'over', not ${JSON.stringify(role)}`);
      }
      this.roles.set(object, role);
      this.roleRoots.add(object);
      this.applyRoles(object);
      return object;
    }

    // The depth role an object is drawn with: its own or its nearest declared ancestor's, else null.
    depthOf(object) {
      for (let node = object; node; node = node.parent) if (this.roles.has(node)) return this.roles.get(node);
      return null;
    }

    applyRoles(root) {
      root.traverse(node => {
        if (!node.material) return;
        const role = this.depthOf(node);
        if (role) materialsOf(node).forEach(material => applyRole(node, material, role));
      });
    }

    // Each tick, before the draw: a role holds for whatever materials and children its objects in
    // the scene carry now, whichever mod swapped or added them. An object taken out of every scene
    // is forgotten.
    holdRoles() {
      this.roleRoots.forEach(root => {
        if (this.inScene(root)) this.applyRoles(root);
        else if (!root.parent) this.roleRoots.delete(root);
      });
    }

    kind(object) {
      for (let node = object; node; node = node.parent) {
        if (this.dressed.has(node)) return 'dressing';
        if (this.colliders.has(node)) return 'collider';
        if (this.roots.has(node)) return 'part';
      }
      return null;
    }

    // The id of the asset an object belongs to, else null.
    asset(object) {
      for (let node = object; node; node = node.parent) if (this.roots.has(node)) return this.roots.get(node);
      return null;
    }

    // Part meshes under a target (an asset or `asset/node` id, or an object), every asset's without one.
    meshes(target) {
      const roots = target === undefined || target === null
        ? [...this.roots.keys()]
        : (typeof target === 'string' ? this.pane.resolve(target) : [target]);
      const out = new Set();
      roots.forEach(root => root.traverse(object => { if (object.isMesh && this.kind(object) === 'part') out.add(object); }));
      return [...out];
    }

    shown(object) {
      for (let node = object; node; node = node.parent) if (!node.visible) return false;
      return true;
    }

    // One reason's say in an object's visibility: hidden while any reason hides it, shown once the
    // last one lets go.
    hide(object, key, hidden) {
      if (!object || !object.isObject3D) return;
      const keys = this.hidden.get(object);
      if (hidden) {
        if (keys && keys.has(key)) return;
        if (keys) keys.add(key);
        else this.hidden.set(object, new Set([key]));
        if (!object.visible) return;
        object.visible = false;
      } else {
        if (!keys || !keys.delete(key) || keys.size) return;
        this.hidden.delete(object);
        if (object.visible) return;
        object.visible = true;
      }
      this.pane.emit('parts.change', { reason: 'visibility', objects: [object] });
    }

    // Every part mesh under the object lies wholly where its material's clipping planes cut away
    // (planes cut only while the renderer clips locally).
    cut(object) {
      const meshes = this.meshes(object);
      if (!meshes.length || !this.pane.renderer || !this.pane.renderer.localClippingEnabled) return false;
      const box = new THREE.Box3();
      const corner = new THREE.Vector3();
      return meshes.every(mesh => {
        const material = materialsOf(mesh)[0];
        const planes = material && material.clippingPlanes;
        if (!planes || !planes.length || !mesh.geometry) return false;
        if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
        box.copy(mesh.geometry.boundingBox).applyMatrix4(mesh.matrixWorld);
        const outside = plane => [0, 1, 2, 3, 4, 5, 6, 7].every(i => plane.distanceToPoint(corner.set(
          i & 1 ? box.max.x : box.min.x, i & 2 ? box.max.y : box.min.y, i & 4 ? box.max.z : box.min.z)) < 0);
        return material.clipIntersection ? planes.every(outside) : planes.some(outside);
      });
    }

    // The shown objects carrying geometry under `roots` (every asset's root without them), children
    // first: dressing and what hangs under it left out, and with `solid` see-through parts too.
    content(roots, { solid = false } = {}) {
      const out = [];
      const visit = (object, root) => {
        if (!object.visible || (object !== root && this.dressed.has(object))) return;
        if (solid && seeThrough(object)) return;
        object.children.forEach(child => visit(child, root));
        if (object.geometry) out.push(object);
      };
      (roots || [...this.roots.keys()]).forEach(root => { if (this.shown(root)) visit(root, root); });
      return out;
    }

    // The world box of that content; with `solid`, of the solid content unless everything is see-through.
    bounds(roots, { solid = false } = {}) {
      const bounds = new THREE.Box3();
      const box = new THREE.Box3();
      const add = list => list.forEach(object => {
        object.updateWorldMatrix(true, false);
        if (object.boundingBox !== undefined) {
          if (object.boundingBox === null) object.computeBoundingBox();
          box.copy(object.boundingBox);
        } else {
          if (object.geometry.boundingBox === null) object.geometry.computeBoundingBox();
          box.copy(object.geometry.boundingBox);
        }
        bounds.union(box.applyMatrix4(object.matrixWorld));
      });
      add(this.content(roots, { solid }));
      if (solid && bounds.isEmpty()) add(this.content(roots));
      return bounds;
    }

    dress(object, name) {
      if (!object || !object.isObject3D) return object;
      this.dressed.add(object);
      this.list(object);
      if (name) this.name(object, name);
      return object;
    }

    name(object, name) {
      if (!object || !object.isObject3D || !name) return object;
      if (!this.names.has(name)) this.names.set(name, new Set());
      this.names.get(name).add(object);
      this.list(object);
      return object;
    }

    // Keep listed objects findable; forget the ones a mod has taken out of the scene for good.
    list(object) {
      this.listed.add(object);
      if (this.listed.size < this.pruneAt) return;
      this.listed.forEach(item => {
        if (this.inScene(item)) return;
        this.listed.delete(item);
        this.names.forEach(set => set.delete(item));
      });
      this.pruneAt = Math.max(64, this.listed.size * 2);
    }

    inScene(object) {
      for (let node = object; node; node = node.parent) if (node === this.pane.scene) return true;
      return false;
    }

    axes() {
      const spec = this.pane.spec;
      const recorded = (spec.normalization && spec.normalization.assets) || {};
      const first = (spec.assets || []).map(asset => recorded[asset.id]).find(Boolean);
      const up = first && SOURCE_AXES[first.sourceUpAxis] ? first.sourceUpAxis : 'Y';
      return Object.freeze({ up, ...SOURCE_AXES[up] });
    }

    // A loaded asset joins the model: its root, its colliders and a body target for each part mesh
    // (a name the asset's targets already give that mesh alone, else `<asset>/<mesh name>#<n>`).
    commit(asset, record, targets) {
      this.roots.set(record.root, asset.id);
      if (asset.visible === false) this.hide(record.root, 'asset', true);
      const collision = record.capabilities && record.capabilities.layers && record.capabilities.layers.collision;
      (Array.isArray(collision) ? collision : []).forEach(object => this.colliders.add(object));
      const own = new Map();
      targets.forEach(([key, objects]) => {
        if (objects.length === 1 && objects[0].isMesh && !own.has(objects[0])) own.set(objects[0], key);
      });
      (record.meshes || []).forEach(mesh => {
        if (this.kind(mesh) !== 'part') return;
        let key = own.get(mesh);
        if (!key) {
          const base = `${asset.id}/${mesh.name || 'body'}`;
          let count = 1;
          do { count += 1; key = `${base}#${count}`; } while (this.pane.targets.has(key));
          this.pane.register(key, mesh);
        }
        this.bodies.set(mesh, key);
      });
    }
  }

  function seeThrough(mesh) {
    if (!mesh || !mesh.isMesh) return false;
    return materialsOf(mesh).every(material => material && material.transparent && material.opacity < SEE_THROUGH);
  }

  function translucent(mesh) {
    if (!mesh || !mesh.isMesh) return false;
    return materialsOf(mesh).every(material => material && material.transparent && !material.depthWrite);
  }

  // A material's (or a mesh's first material's) colour before any accent; with `base`, record it.
  function color(item, base) {
    const material = item && item.isMesh ? materialsOf(item)[0] : item;
    if (!material) return null;
    if (base !== undefined) {
      if (base && base.isColor) baseColors.set(material, base);
      else baseColors.delete(material);
      return base;
    }
    const known = baseColors.get(material) || material.color;
    return known && known.isColor ? known.clone() : null;
  }

  // ---------------------------------------------------------------- clip planes that fit what is drawn

  // A perspective camera's near plane sits this share in front of the nearest drawn point, its far
  // plane this share beyond the farthest; an orthographic slab is widened by DEPTH_PAD of its depth.
  const NEAR_SLACK = 0.98;
  const FAR_SLACK = 1.02;
  const DEPTH_PAD = 0.02;
  // ... and never nearer than this share of the orbit distance (the eye inside the content).
  const NEAR_FLOOR = 1e-3;
  const BOX_FACES = [[0, 1, 3, 2], [4, 5, 7, 6], [0, 1, 5, 4], [2, 3, 7, 6], [0, 2, 6, 4], [1, 3, 7, 5]];

  // The side planes of a camera's frustum in view space, [a, b, c, d] with a x + b y + c z + d >= 0
  // inside (rows of the projection matrix, which near and far leave unchanged); a perspective
  // camera's also keeps what is in front of the eye.
  // Written into `planes` (five [a, b, c, d] scratch rows); returns how many it holds.
  function frustumSides(camera, planes) {
    const e = camera.projectionMatrix.elements;
    for (let r = 0; r < 2; r += 1) {
      for (let s = 0; s < 2; s += 1) {
        const plane = planes[r * 2 + s];
        const sign = s ? -1 : 1;
        for (let k = 0; k < 4; k += 1) plane[k] = e[3 + 4 * k] + sign * e[r + 4 * k];
        const length = Math.hypot(plane[0], plane[1], plane[2]) || 1;
        for (let k = 0; k < 4; k += 1) plane[k] /= length;
      }
    }
    if (!camera.isPerspectiveCamera) return 4;
    planes[4][0] = 0;
    planes[4][1] = 0;
    planes[4][2] = -1;
    planes[4][3] = 0;
    return 5;
  }

  // Scratch polygons for clipDepths: a polygon of n points gains at most one point per plane.
  const CLIP_POINTS = 32;
  const clipIn = new Float64Array(CLIP_POINTS * 3);
  const clipOut = new Float64Array(CLIP_POINTS * 3);

  // Clip the polygon of `count` view-space points in clipIn (x, y, z each) to the first `sides`
  // planes; widen `range` by the view depths (-z) of what is left.
  function clipDepths(count, planes, sides, range) {
    let source = clipIn;
    let target = clipOut;
    let n = count;
    for (let p = 0; p < sides; p += 1) {
      if (!n) return;
      const plane = planes[p];
      const a = plane[0];
      const b = plane[1];
      const c = plane[2];
      const d = plane[3];
      let kept = 0;
      for (let i = 0; i < n; i += 1) {
        const q = ((i + 1) % n) * 3;
        const at = i * 3;
        const dp = a * source[at] + b * source[at + 1] + c * source[at + 2] + d;
        const dq = a * source[q] + b * source[q + 1] + c * source[q + 2] + d;
        if (dp >= 0) {
          target[kept * 3] = source[at];
          target[kept * 3 + 1] = source[at + 1];
          target[kept * 3 + 2] = source[at + 2];
          kept += 1;
        }
        if ((dp >= 0) !== (dq >= 0)) {
          const t = dp / (dp - dq);
          target[kept * 3] = source[at] + (source[q] - source[at]) * t;
          target[kept * 3 + 1] = source[at + 1] + (source[q + 1] - source[at + 1]) * t;
          target[kept * 3 + 2] = source[at + 2] + (source[q + 2] - source[at + 2]) * t;
          kept += 1;
        }
      }
      const swap = source;
      source = target;
      target = swap;
      n = kept;
    }
    for (let i = 0; i < n; i += 1) {
      range.near = Math.min(range.near, -source[i * 3 + 2]);
      range.far = Math.max(range.far, -source[i * 3 + 2]);
    }
  }

  // A mesh's triangles (a line segments object's segments) in an octree of tight boxes (a node
  // splits its primitives by their centres into the eight octants of its box until LEAF_PRIMITIVES
  // or fewer remain): what measures an object whose box holds the eye (a translucent volume around
  // the view and its feature lines, the eye among an assembly's parts), so only the nodes along the
  // eye are opened. Built on first need, cached per geometry and primitive size.
  const LEAF_PRIMITIVES = 32;
  const MAX_DEPTH = 10;
  const primitiveTrees = { 2: new WeakMap(), 3: new WeakMap() };
  function treeOf(geometry, size) {
    const cache = primitiveTrees[size];
    if (cache.has(geometry)) return cache.get(geometry);
    const position = geometry.attributes && geometry.attributes.position;
    const index = geometry.index;
    const count = position ? Math.floor((index ? index.count : position.count) / size) : 0;
    const stride = size * 3;
    const corners = new Float32Array(count * stride);
    for (let t = 0; t < count; t += 1) {
      for (let k = 0; k < size; k += 1) {
        const v = index ? index.getX(t * size + k) : t * size + k;
        corners[t * stride + k * 3] = position.getX(v);
        corners[t * stride + k * 3 + 1] = position.getY(v);
        corners[t * stride + k * 3 + 2] = position.getZ(v);
      }
    }
    const centre = (t, axis) => {
      let sum = 0;
      for (let k = 0; k < size; k += 1) sum += corners[t * stride + k * 3 + axis];
      return sum / size;
    };
    const build = (primitives, depth) => {
      const box = new THREE.Box3();
      const corner = new THREE.Vector3();
      primitives.forEach(t => {
        for (let k = 0; k < stride; k += 3) box.expandByPoint(corner.set(corners[t * stride + k], corners[t * stride + k + 1], corners[t * stride + k + 2]));
      });
      if (primitives.length <= LEAF_PRIMITIVES || depth >= MAX_DEPTH) return { box, primitives, kids: null };
      const middle = box.getCenter(new THREE.Vector3());
      const octants = Array.from({ length: 8 }, () => []);
      primitives.forEach(t => octants[(centre(t, 0) > middle.x ? 1 : 0) + (centre(t, 1) > middle.y ? 2 : 0) + (centre(t, 2) > middle.z ? 4 : 0)].push(t));
      const filled = octants.filter(list => list.length);
      if (filled.length === 1) return { box, primitives, kids: null };   // every centre in one octant: no split helps
      return { box, primitives: null, kids: filled.map(list => build(list, depth + 1)) };
    };
    const tree = count ? { size, corners, root: build(Array.from({ length: count }, (_, t) => t), 0) } : null;
    cache.set(geometry, tree);
    return tree;
  }

  // The view depths that what `camera` draws of `scene` reaches inside the frustum's sides: per
  // drawn object its bounding sphere where that lies clear of the eye and the sides, else its world
  // box clipped to them; a mesh or line segments whose box holds the eye, through its octree down
  // to the primitives around the eye. Null when nothing drawn is in view.
  // drawnDepths' scratch: every fit reuses these, so measuring allocates nothing per object.
  const fitScratch = {
    planes: Array.from({ length: 5 }, () => new Float64Array(4)),
    range: { near: Infinity, far: -Infinity },
    box: null, sphere: null, toView: null, local: null, eye: null, point: null,
    corners: new Float64Array(24),
  };

  function drawnDepths(scene, camera) {
    const s = fitScratch;
    if (!s.box) Object.assign(s, { box: new THREE.Box3(), sphere: new THREE.Sphere(), toView: new THREE.Matrix4(),
      local: new THREE.Matrix4(), eye: new THREE.Vector3(), point: new THREE.Vector3() });
    const { planes, box, sphere, toView, local, eye, point, corners } = s;
    const sides = frustumSides(camera, planes);
    const perspective = Boolean(camera.isPerspectiveCamera);
    const range = s.range;
    range.near = Infinity;
    range.far = -Infinity;
    // A point in the object's space, in view space, written into `out` at `at`.
    const view = (x, y, z, out, at) => {
      point.set(x, y, z).applyMatrix4(toView);
      out[at] = point.x;
      out[at + 1] = point.y;
      out[at + 2] = point.z;
    };
    // Widen the range by what of `part` (a box in the object's space) the view holds; false, and
    // nothing measured, when the eye is inside it (perspective): the box alone says nothing then.
    const measure = (part, eyeLocal) => {
      if (perspective && part.containsPoint(eyeLocal)) return false;
      part.getBoundingSphere(sphere).applyMatrix4(toView);
      const { x, y, z } = sphere.center;
      const r = sphere.radius;
      let clear = true;
      for (let p = 0; p < sides; p += 1) {
        const plane = planes[p];
        const distance = plane[0] * x + plane[1] * y + plane[2] * z + plane[3];
        if (distance < -r) return true;   // wholly outside the view
        if (distance < r) clear = false;
      }
      if (clear) {
        range.near = Math.min(range.near, -z - r);
        range.far = Math.max(range.far, -z + r);
        return true;
      }
      for (let i = 0; i < 8; i += 1) {
        view(i & 1 ? part.max.x : part.min.x, i & 2 ? part.max.y : part.min.y, i & 4 ? part.max.z : part.min.z, corners, i * 3);
      }
      for (const face of BOX_FACES) {
        for (let k = 0; k < 4; k += 1) {
          const at = face[k] * 3;
          clipIn[k * 3] = corners[at];
          clipIn[k * 3 + 1] = corners[at + 1];
          clipIn[k * 3 + 2] = corners[at + 2];
        }
        clipDepths(4, planes, sides, range);
      }
      return true;
    };
    const open = (tree, node, eyeLocal) => {
      if (measure(node.box, eyeLocal)) return;
      if (node.kids) {
        node.kids.forEach(kid => open(tree, kid, eyeLocal));
        return;
      }
      const c = tree.corners;
      const stride = tree.size * 3;
      for (const t of node.primitives) {
        for (let k = 0; k < tree.size; k += 1) {
          const at = t * stride + k * 3;
          view(c[at], c[at + 1], c[at + 2], clipIn, k * 3);
        }
        clipDepths(tree.size, planes, sides, range);
      }
    };
    // The scene's and camera's world matrices are current: FitWatch.changed brought them up to date.
    scene.traverseVisible(object => {
      if (!object.geometry || !(object.isMesh || object.isLine || object.isPoints)) return;
      if (drawsNothing(object)) return;
      const own = object.boundingBox !== undefined;   // instanced and skinned meshes keep their own box
      if (own) {
        if (object.boundingBox === null) object.computeBoundingBox();
        box.copy(object.boundingBox);
      } else {
        if (!object.geometry.boundingBox) object.geometry.computeBoundingBox();
        box.copy(object.geometry.boundingBox);
      }
      if (box.isEmpty()) return;
      toView.multiplyMatrices(camera.matrixWorldInverse, object.matrixWorld);
      const eyeLocal = eye.setFromMatrixPosition(camera.matrixWorld).applyMatrix4(local.copy(object.matrixWorld).invert());
      if (measure(box, eyeLocal)) return;
      // The eye is inside the box: a plain mesh or set of line segments opens its octree; anything
      // else may have something drawn right at the eye.
      const size = own ? 0 : object.isMesh ? 3 : object.isLineSegments ? 2 : 0;
      const tree = size ? treeOf(object.geometry, size) : null;
      if (tree) open(tree, tree.root, eyeLocal);
      else range.near = 0;
    });
    return range.far >= range.near ? { near: range.near, far: range.far } : null;
  }

  // What a fit of a pane camera's clip planes reads, as of the last fit: the camera (its world
  // matrix and its projection as the fit left it), the orbit target, and every drawn object's
  // world matrix, geometry and position data. A tick whose watch sees none of it change keeps the
  // planes it has; one that draws an object with a box of its own (instanced, skinned) always fits.
  class FitWatch {
    constructor() {
      this.camera = null;
      this.view = new Float64Array(35);
      this.objects = [];
      this.geometries = [];
      this.positions = [];
      this.versions = [];
      this.matrices = new Float64Array(0);
      this.count = 0;
    }

    // Whether anything the fit reads differs from the last record; records what it sees now.
    changed(scene, camera, target) {
      scene.updateMatrixWorld();
      camera.updateMatrixWorld();
      let changed = camera !== this.camera;
      this.camera = camera;
      const view = this.view;
      const write = (at, value) => {
        if (view[at] !== value) {
          view[at] = value;
          changed = true;
        }
      };
      const world = camera.matrixWorld.elements;
      const projection = camera.projectionMatrix.elements;
      for (let k = 0; k < 16; k += 1) write(k, world[k]);
      for (let k = 0; k < 16; k += 1) write(16 + k, projection[k]);
      write(32, target ? target.x : 0);
      write(33, target ? target.y : 0);
      write(34, target ? target.z : 0);
      let count = 0;
      let own = false;
      scene.traverseVisible(object => {
        if (!object.geometry || !(object.isMesh || object.isLine || object.isPoints)) return;
        if (drawsNothing(object)) return;
        if (object.boundingBox !== undefined) own = true;
        const position = (object.geometry.attributes && object.geometry.attributes.position) || null;
        const version = position ? position.version : -1;
        if (this.objects[count] !== object || this.geometries[count] !== object.geometry
          || this.positions[count] !== position || this.versions[count] !== version) {
          this.objects[count] = object;
          this.geometries[count] = object.geometry;
          this.positions[count] = position;
          this.versions[count] = version;
          changed = true;
        }
        if (this.matrices.length < (count + 1) * 16) {
          const grown = new Float64Array(Math.max(64, this.matrices.length * 2));
          grown.set(this.matrices);
          this.matrices = grown;
          changed = true;
        }
        const elements = object.matrixWorld.elements;
        const at = count * 16;
        for (let k = 0; k < 16; k += 1) {
          if (this.matrices[at + k] !== elements[k]) {
            this.matrices[at + k] = elements[k];
            changed = true;
          }
        }
        count += 1;
      });
      if (count !== this.count) changed = true;
      this.count = count;
      this.objects.length = count;
      this.geometries.length = count;
      this.positions.length = count;
      this.versions.length = count;
      return changed || own;
    }

    // The projection the fit left the camera with, so the next tick compares against it.
    fitted(camera) {
      const projection = camera.projectionMatrix.elements;
      for (let k = 0; k < 16; k += 1) this.view[16 + k] = projection[k];
    }
  }

  // ---------------------------------------------------------------- pane

  class Pane {
    constructor(viewer, index, item, controls) {
      this.viewer = viewer;
      this.index = index;
      this.id = item.id;
      this.title = item.title;
      this.spec = item.spec;
      this.frozenSpec = deepFreeze(cloneData(item.spec));
      this.notices = [];
      this.state = new Map([['status', new Map([['text', 'Loading geometry…'], ['notices', Object.freeze(viewer.notices.slice())]])]]);
      this.targets = new Map();
      this.parts = new Parts(this);
      this.assets = {};
      this.assetsView = Object.freeze({});
      this.labels = [];
      this.slots = { controls };
      this.theme = makeTheme(viewer.theme, () => this.host);
      this.base = viewer.makeBase(this);
      this.defaults = paneDefaults(this);
      this.clock = new THREE.Clock();
      this.disposed = false;
      this.appearance = null;   // meshes whose opacity changed, announced together (appearanceChanged)
    }

    emit(event, input) {
      return this.viewer.emit(this, event, input);
    }

    // -------------------------------------------- status and notices (state `status`)

    addNotice(item) {
      this.notices.push(item);
      this.publishNotices();
    }

    publishNotices() {
      this.viewer.rrFor(this.base, 'core').state.set('status', 'notices', Object.freeze([...this.viewer.notices, ...this.notices]));
    }

    setStatus(text) {
      this.viewer.rrFor(this.base, 'core').state.set('status', 'text', text);
    }

    resolve(target) {
      return this.targets.get(target) || [];
    }

    // A mesh whose opacity a material.apply changed. Every such change in one task is announced
    // as one parts.change (reason `appearance`) naming each mesh once: when the task's synchronous
    // work is done, or at the next draw if one comes first.
    appearanceChanged(mesh) {
      if (!this.appearance) {
        this.appearance = new Set();
        queueMicrotask(() => {
          try {
            this.flushAppearance();
          } catch (error) {
            // A refusal has already stopped the viewer and shows what failed; anything else stops it here.
            if (!(error instanceof Refusal)) {
              try {
                fail('VIEWER_RUNTIME_ERROR', `A parts.change failed: ${error.message || error}`);
              } catch (refusal) {
                // shown and recorded
              }
            }
          }
        });
      }
      this.appearance.add(mesh);
    }

    flushAppearance() {
      const meshes = this.appearance;
      if (!meshes) return;
      this.appearance = null;
      if (!this.disposed && !stopped()) this.emit('parts.change', { reason: 'appearance', objects: [...meshes] });
    }

    register(target, object) {
      if (!target || !object) return;
      if (!this.targets.has(target)) this.targets.set(target, []);
      const list = this.targets.get(target);
      if (!list.includes(object)) list.push(object);
    }

    // CSS-pixel size of the pane (fractional), the space labels and overlays are laid out in.
    viewport() {
      const bounds = this.host.getBoundingClientRect();
      return { width: bounds.width, height: bounds.height };
    }

    async create() {
      // The pane's style tokens, set before pane.create so every hook sees them.
      const tokens = this.viewer.styleTokens(this.frozenSpec.style);
      this.theme.api.set({ ...cloneData(tokens.scene), stage: cloneData(tokens.stage) });
      const context = await this.emit('pane.create', {
        id: this.id, spec: this.frozenSpec, title: this.title,
        mounts: { viewport: this.viewer.mounts.viewport, controls: this.slots.controls },
      });
      if (!context || !context.host) fail('VIEWER_RUNTIME_ERROR', `pane.create for ${this.id} returned no host element.`);
      this.host = context.host;
      this.slots ={ ...this.slots, pane: context.host, overlay: context.overlay || context.host, controls: context.controls === undefined ? this.slots.controls : context.controls };
      this.theme.apply();
      const canvas = document.createElement('canvas');
      this.renderer = await this.emit('renderer.create', {
        canvas, options: { antialias: true, alpha: true, powerPreference: 'high-performance' },
      });
      if (!this.renderer || !this.renderer.domElement) fail('VIEWER_RUNTIME_ERROR', 'renderer.create returned no renderer.');
      if (!this.renderer.domElement.parentNode) this.host.prepend(this.renderer.domElement);
      watchContext(this.renderer.domElement, `pane ${this.id}`, () => this.disposed);
      this.emit('camera.create', { projection: 'perspective', aspect: this.aspect(), reason: 'initial', previous: null });
      if (!this.camera) fail('VIEWER_RUNTIME_ERROR', 'camera.create returned no three.js camera.');
      this.emit('controls.create', { camera: this.camera, canvas: this.renderer.domElement });
      if (!this.controls) fail('VIEWER_RUNTIME_ERROR', 'controls.create returned no controller.');
      this.scene = await this.emit('scene.build', { scene: new THREE.Scene() });
      if (!this.scene || !this.scene.isScene) fail('VIEWER_RUNTIME_ERROR', 'scene.build returned no THREE.Scene.');
      this.resizeObserver = new ResizeObserver(() => this.resize());
      this.resizeObserver.observe(this.host);
      this.resize();
      this.animate = this.animate.bind(this);
      requestAnimationFrame(this.animate);
    }

    aspect() {
      return Math.max(this.host.clientWidth, 1) / Math.max(this.host.clientHeight, 1);
    }

    resize() {
      if (!this.renderer) return;
      const width = Math.max(this.host.clientWidth, 1);
      const height = Math.max(this.host.clientHeight, 1);
      this.renderer.setSize(width, height, false);
      fitAspect(this.camera, width / height);
    }

    // The camera a camera.create chain returned becomes the pane's: orbit controls, raycasts, the
    // render step and rr.camera all use it from now on. A replacement is announced once installed.
    installCamera(camera, e) {
      if (!camera || !camera.isCamera) fail('CAMERA_INVALID', `camera.create (${e && e.reason}) returned no three.js camera.`);
      const previous = this.camera || null;
      if (camera === previous) return;
      this.camera = camera;
      fitAspect(camera, this.aspect());
      if (this.controls) {
        this.controls.object = camera;
        syncControlsUp(this.controls, camera);
        this.controls.update();
      }
      if (!this.state.has('camera')) this.state.set('camera', new Map());
      this.state.get('camera').set('projection', projectionOf(camera));
      if (previous) this.emit('camera.replaced', { camera, previous, projection: projectionOf(camera) });
    }

    // The controller a controls.create chain returned becomes the pane's; one it replaces hands
    // over its orbit target and is released.
    installControls(controls) {
      if (!controls || !controls.target || typeof controls.update !== 'function') {
        fail('CONTROLS_INVALID', 'controls.create returned no controller (an object with a target and update()).');
      }
      const previous = this.controls || null;
      if (controls === previous) return;
      if (previous) {
        controls.target.copy(previous.target);
        if (typeof previous.dispose === 'function') previous.dispose();
      }
      this.controls = controls;
      controls.update();
    }

    async load() {
      for (const asset of this.spec.assets || []) {
        const record = await this.emit('asset.load', { asset });
        this.commitAsset(asset, record);
      }
      await this.emit('scene.ready', { assets: this.assetsView });
      // `labels` is the array of tags, or {show, items}.
      const labels = this.spec.labels;
      (Array.isArray(labels) ? labels : (labels && Array.isArray(labels.items) ? labels.items : [])).forEach((definition, index) => {
        this.emit('label.create', {
          id: `label-${index}`, definition, targets: this.resolve(definition.target).slice(),
          mounts: { overlay: this.slots.overlay, pane: this.host },
        });
      });
      this.resize();
      const preset = firstPreset(this.spec);
      this.emit('camera.set', preset ? { reason: 'preset', subject: preset.id, initial: true } : { reason: 'fit', initial: true });
      // The build's conversion notes are notices for whoever built the viewer: the chip counts them.
      (this.spec.diagnostics || []).forEach(item => diagnostic(item.code || 'WARNING', item.message || 'Conversion warning.', 'warning', undefined, this, true));
      this.setStatus('Ready');
    }

    commitAsset(asset, record) {
      if (!record || !record.root || !record.root.isObject3D) {
        fail('VIEWER_RUNTIME_ERROR', `asset.load for ${asset.id} returned no root object.`);
      }
      if (!record.root.parent) this.scene.add(record.root);
      this.register(asset.id, record.root);
      const targets = (record.targets instanceof Map ? [...record.targets.entries()] : Object.entries(record.targets || {}))
        .map(([key, value]) => [key, Array.isArray(value) ? value : [value]]);
      targets.forEach(([key, objects]) => objects.forEach(object => this.register(key, object)));
      let meshes = record.meshes;
      if (!Array.isArray(meshes)) {
        meshes = [];
        record.root.traverse(object => { if (object.isMesh) meshes.push(object); });
      }
      const stored = Object.freeze({
        id: asset.id, asset, root: record.root, meshes: Object.freeze(meshes.slice()),
        metadata: record.metadata || {}, capabilities: record.capabilities || {},
        dispose: typeof record.dispose === 'function' ? record.dispose : null,
      });
      this.assets[asset.id] = stored;
      this.assetsView = Object.freeze({ ...this.assets });
      this.parts.commit(asset, stored, targets);
      meshes.forEach(mesh => meshSlots(mesh).forEach(([material, slot]) => {
        this.emit('material.apply', {
          mesh, slot, material, asset,
          reason: this.parts.kind(mesh) === 'collider' ? 'collision' : 'initial',
          state: {},
        });
      }));
    }

    // The pane camera's near and far planes, fitted to where what it draws lies now, so depth
    // resolution near the content is as fine as the view allows (references/mods.md, Clip planes).
    fitDepth() {
      const camera = this.camera;
      if (!this.scene || !camera || !(camera.isPerspectiveCamera || camera.isOrthographicCamera)) return;
      if (!this.fitWatch) this.fitWatch = new FitWatch();
      if (!this.fitWatch.changed(this.scene, camera, this.controls && this.controls.target)) return;
      const range = drawnDepths(this.scene, camera);
      if (!range) return;
      if (camera.isPerspectiveCamera) {
        const orbit = this.controls ? camera.position.distanceTo(this.controls.target) : range.far;
        camera.near = Math.max(range.near * NEAR_SLACK, orbit * NEAR_FLOOR, 1e-9);
        camera.far = Math.max(range.far * FAR_SLACK, camera.near * 2);
      } else {
        const pad = Math.max((range.far - range.near) * DEPTH_PAD, 1e-9);
        camera.near = range.near - pad;
        camera.far = range.far + pad;
      }
      camera.updateProjectionMatrix();
      this.fitWatch.fitted(camera);
    }

    layoutLabels(viewport, time) {
      const labels = this.labels.map(label => Object.freeze({ ...label }));
      this.emit('labels.layout', { labels, camera: this.camera, viewport, time });
    }

    // One `tick` chain. The loop passes the clock's delta; renderNow draws the current state at
    // once with delta 0, so a caller that sets time can draw without waiting on the loop.
    // A tick that fails stops the viewer (a mod's failure already has); a draw asked for now
    // throws to its caller, and the loop draws no more.
    drawTick(delta, reason) {
      if (this.disposed || this.drawing || !this.renderer) return;
      if (stopped()) {
        if (reason === 'loop') return;
        throw new Refusal(document.documentElement.dataset.roboRenderError, 'The viewer has stopped.');
      }
      this.drawing = true;
      try {
        this.flushAppearance();
        this.emit('tick', { delta, time: this.clock.elapsedTime, viewport: this.viewport(), reason });
      } catch (error) {
        let refusal = error;
        if (!(error instanceof Refusal)) {
          try {
            fail('VIEWER_RUNTIME_ERROR', `A tick failed: ${error.message || error}`);
          } catch (thrown) {
            refusal = thrown;
          }
        }
        if (reason !== 'loop') throw refusal;
      } finally {
        this.drawing = false;
      }
    }

    renderNow() {
      this.drawTick(0, 'now');
    }

    animate() {
      if (this.disposed || stopped()) return;
      this.drawTick(this.clock.getDelta(), 'loop');
      requestAnimationFrame(this.animate);
    }
  }

  // ---------------------------------------------------------------- commits (applied after a chain, wherever it was emitted)

  const COMMITS = {
    'camera.create': (pane, e, result) => pane.installCamera(result, e),
    'controls.create': (pane, e, result) => pane.installControls(result),
    'material.apply': (pane, e, result) => {
      if (!result || !e.mesh) return;
      if (Array.isArray(e.mesh.material)) e.mesh.material[e.slot || 0] = result;
      else e.mesh.material = result;
      if (e.state && e.state.opacity !== undefined) pane.appearanceChanged(e.mesh);
    },
    'camera.set': (pane, e, result) => {
      if (!result) return;
      const { camera, target } = result;
      if (camera) {
        if (camera.projection && camera.projection !== projectionOf(pane.camera)) {
          pane.viewer.rrFor(pane.base, 'core').state.set('camera', 'projection', camera.projection, e.reason || 'camera.set');
        }
        setVector(pane.camera.position, camera.position);
        setQuaternion(pane.camera.quaternion, camera.quaternion);
        if (camera.up) {
          setVector(pane.camera.up, camera.up);
          if (pane.camera.up.lengthSq() < 1e-12) pane.camera.up.set(0, 1, 0);
          pane.camera.up.normalize();
          syncControlsUp(pane.controls, pane.camera);
        }
        if (camera.fov && typeof pane.camera.fov === 'number') pane.camera.fov = camera.fov;
        if (camera.zoom > 0 && typeof pane.camera.zoom === 'number') pane.camera.zoom = camera.zoom;
        if (pane.camera.isOrthographicCamera && Number.isFinite(camera.top) && Number.isFinite(camera.bottom) && camera.top > camera.bottom) {
          pane.camera.top = camera.top;
          pane.camera.bottom = camera.bottom;
          fitAspect(pane.camera, pane.aspect());
        }
        if (camera.near) pane.camera.near = camera.near;
        if (camera.far) pane.camera.far = camera.far;
        pane.camera.updateProjectionMatrix();
      }
      if (target) setVector(pane.controls.target, target);
      if (camera || target) {
        stopInertia(pane.controls);
        pane.controls.update();
        pane.fitDepth();   // the clip planes fit the new view at once, not only at the next tick
      }
    },
    'timeline.sample': (pane, e, result) => {
      if (!result) return;
      const poses = Object.entries(result.poses || {});
      poses.forEach(([target, pose]) => {
        pane.resolve(target).slice(0, 1).forEach(object => {
          setVector(object.position, pose.position);
          setQuaternion(object.quaternion, pose.quaternion);
          if (pose.scale) setVector(object.scale, pose.scale);
        });
      });
      Object.entries(result.joints || {}).forEach(([name, value]) => {
        pane.viewer.rrFor(pane.base, 'core').state.set('joints', name, value, 'timeline');
      });
      if (pane.scene) pane.scene.updateMatrixWorld(true);
      if (poses.length) pane.emit('parts.change', { reason: 'pose', objects: poses.flatMap(([target]) => pane.resolve(target).slice(0, 1)) });
    },
    'label.create': (pane, e, handle) => {
      if (handle) pane.labels.push({ id: e.id, definition: e.definition, targets: e.targets, handle });
    },
    'labels.layout': (pane, e, placements) => {
      if (!Array.isArray(placements)) return;
      const byId = new Map(pane.labels.map(label => [label.id, label]));
      placements.forEach(placement => {
        const label = placement && byId.get(placement.id);
        if (label && typeof label.handle.place === 'function') label.handle.place(placement);
      });
    },
  };

  // ---------------------------------------------------------------- core defaults (the bottom of every chain)

  function paneDefaults(pane) {
    return {
      'pane.create': (rr, e) => {
        const host = el('div', 'pane');
        e.mounts.viewport.append(host);
        if (e.title) host.append(el('div', 'pane-title', e.title));
        return { host, overlay: host, status: null, controls: e.mounts.controls };
      },
      'renderer.create': (rr, e) => {
        const renderer = new THREE.WebGLRenderer({ canvas: e.canvas, ...e.options });
        renderer.setPixelRatio(Math.min(root.devicePixelRatio || 1, 2));
        renderer.outputColorSpace = THREE.SRGBColorSpace;
        renderer.toneMapping = THREE.ACESFilmicToneMapping;
        renderer.toneMappingExposure = 1.0;
        renderer.shadowMap.enabled = true;
        renderer.shadowMap.type = THREE.PCFSoftShadowMap;
        return renderer;
      },
      'camera.create': (rr, e) => {
        const aspect = e.aspect > 0 ? e.aspect : pane.aspect();
        const previous = e.previous && e.previous.isCamera ? e.previous : null;
        let camera;
        if (e.projection === 'orthographic') {
          // A view 1 m high; a mod sizes it (the views mod: to a preset, a fit, or the view it replaces).
          const top = previous && previous.isOrthographicCamera ? previous.top : 0.5;
          const bottom = previous && previous.isOrthographicCamera ? previous.bottom : -0.5;
          camera = new THREE.OrthographicCamera(-0.5 * aspect, 0.5 * aspect, top, bottom, 0.001, 10000);
        } else {
          camera = new THREE.PerspectiveCamera(42, aspect, 0.001, 10000);
        }
        if (previous) {
          camera.position.copy(previous.position);
          camera.quaternion.copy(previous.quaternion);
          camera.up.copy(previous.up);
          camera.near = (previous.near > 0 || camera.isOrthographicCamera) ? previous.near : 0.001;
          camera.far = previous.far;
          camera.layers.mask = previous.layers.mask;
          camera.updateProjectionMatrix();
        } else {
          camera.position.set(1.1, 0.8, 1.1);
        }
        return camera;
      },
      'camera.replaced': () => undefined,
      'parts.change': () => undefined,
      'controls.create': (rr, e) => {
        const controls = new Vendor.OrbitControls(e.camera, e.canvas);
        orbits.add(controls);
        syncControlsUp(controls, e.camera);
        controls.enableDamping = true;
        controls.dampingFactor = 0.08;
        controls.screenSpacePanning = true;
        return controls;
      },
      'scene.build': (rr, e) => e.scene,
      'asset.load': (rr, e) => loadCoreAsset(pane, e.asset),
      'scene.ready': () => undefined,
      'material.apply': (rr, e) => e.material,
      'label.create': () => null,
      'labels.layout': () => [],
      'timeline.sample': (rr, e) => ({ time: e.time, poses: {}, joints: {}, frames: {} }),
      'camera.set': (rr, e) => ({ camera: e.camera, target: e.target }),
      'tick': (rr, e) => {
        pane.controls.update(e.delta);
        pane.parts.holdRoles();
        pane.fitDepth();
        const transport = pane.state.get('transport');
        pane.layoutLabels(e.viewport, Number(transport && transport.get('time')) || 0);
        pane.emit('render', { renderer: pane.renderer, scene: pane.scene, camera: pane.camera, viewport: e.viewport });
      },
      'render': (rr, e) => { e.renderer.render(e.scene, e.camera); },
      'pick': (rr, e) => {
        const candidates = (e.candidates || []).filter(object => pane.parts.shown(object));
        const hits = e.ray.intersectObjects(candidates, false);
        const hit = hits[0];
        return {
          hits,
          target: hit ? pane.parts.asset(hit.object) : null,
          face: hit ? { mesh: hit.object, triangle: hit.faceIndex } : null,
        };
      },
      'state.set': (rr, e) => {
        if (!pane.state.has(e.domain)) pane.state.set(e.domain, new Map());
        pane.state.get(e.domain).set(e.key, e.value);
        // State `visibility` (target -> shown) is the part model's own: each target is its own hide
        // reason, `visibility:<target>`, so opening one eye never undoes another.
        if (e.domain === 'visibility') pane.resolve(e.key).forEach(object => pane.parts.hide(object, `visibility:${e.key}`, e.value === false));
        return { value: e.value };
      },
      'ui.render': () => null,
      'ready': () => undefined,
      'dispose': () => {
        pane.disposed = true;
        if (pane.resizeObserver) pane.resizeObserver.disconnect();
        Object.values(pane.assets).forEach(record => { if (record.dispose) record.dispose(); });
        if (pane.controls) pane.controls.dispose();
        if (pane.renderer) pane.renderer.dispose();
      },
    };
  }

  const VIEWER_DEFAULTS = {
    'ui.render': (rr, e) => {
      if (e.slot !== 'root') return null;
      const viewport = el('section');
      viewport.id = 'viewport';
      viewport.setAttribute('aria-label', 'Interactive 3D viewport');
      viewport.style.cssText = 'position:fixed;inset:0;display:grid;';
      e.mount.append(viewport);
      return { mounts: { viewport } };
    },
    'ready': () => undefined,
    'dispose': () => undefined,
    'state.set': (rr, e) => {
      const { store } = internals.get(rr);
      if (!store.has(e.domain)) store.set(e.domain, new Map());
      store.get(e.domain).set(e.key, e.value);
      return { value: e.value };
    },
  };

  function applyPose(object, pose) {
    object.position.fromArray(pose.position || [0, 0, 0]);
    if (pose.euler) object.rotation.fromArray(pose.euler);
    else object.quaternion.fromArray(pose.quaternion || [0, 0, 0, 1]).normalize();
    object.scale.fromArray(pose.scale || [1, 1, 1]);
  }

  async function loadCoreAsset(pane, asset) {
    if (asset.kind === 'primitive') {
      const definition = asset.primitive;
      let geometry;
      if (definition.type === 'box') geometry = new THREE.BoxGeometry(...definition.size);
      else if (definition.type === 'sphere') geometry = new THREE.SphereGeometry(definition.radius, 48, 24);
      else if (definition.type === 'cylinder') geometry = new THREE.CylinderGeometry(definition.radius, definition.radius, definition.height, 48);
      else fail('SPEC_INVALID', `Unknown primitive type ${definition.type}.`);
      const mesh = new THREE.Mesh(geometry, new THREE.MeshStandardMaterial());
      mesh.name = asset.id;
      mesh.castShadow = true;
      mesh.receiveShadow = true;
      const group = new THREE.Group();
      group.name = asset.id;
      group.add(mesh);
      applyPose(group, asset.pose);
      group.visible = asset.visible;
      return { root: group, targets: {}, meshes: [mesh], metadata: { kind: 'primitive' }, capabilities: {} };
    }
    if (asset.kind === 'glb') {
      let gltf;
      try {
        gltf = await new Vendor.GLTFLoader().loadAsync(asset.uri);
      } catch (error) {
        const hint = location.protocol === 'file:' ? ' Serve this directory with python3 -m http.server.' : '';
        fail('BROWSER_RESOURCE_BLOCKED', `Could not load ${asset.uri}.${hint} ${error.message || error}`);
      }
      const group = new THREE.Group();
      group.name = asset.id;
      group.add(gltf.scene);
      applyPose(group, asset.pose);
      group.visible = asset.visible;
      const targets = new Map();
      const meshes = [];
      const json = (gltf.parser && gltf.parser.json) || {};
      // The name of the glTF mesh a node draws: a STEP body's name when its node carries only an
      // assembly occurrence id. Every node drawing that mesh answers to it.
      const meshName = object => {
        const association = gltf.parser && gltf.parser.associations && gltf.parser.associations.get(object);
        if (!association) return null;
        const node = association.nodes !== undefined && json.nodes ? json.nodes[association.nodes] : null;
        const index = node && node.mesh !== undefined ? node.mesh : null;
        const mesh = index !== null && json.meshes ? json.meshes[index] : null;
        return mesh && mesh.name ? mesh.name : null;
      };
      // The object that draws each GLB node, by the node's index in the file, and back.
      const nodes = new Map();
      const indices = new WeakMap();
      gltf.scene.traverse(object => {
        const association = gltf.parser && gltf.parser.associations && gltf.parser.associations.get(object);
        if (association && association.nodes !== undefined && !nodes.has(association.nodes)) {
          nodes.set(association.nodes, object);
          indices.set(object, association.nodes);
        }
        // GLTFLoader strips characters such as ':' from node names and keeps the source name in
        // userData.name; a target may use either, or either form of the node's mesh name.
        const drawn = meshName(object);
        const names = [object.name, object.userData && object.userData.name];
        if (drawn) names.push(drawn, THREE.PropertyBinding.sanitizeNodeName(drawn));
        new Set(names).forEach(name => {
          if (!name) return;
          const key = `${asset.id}/${name}`;
          if (!targets.has(key)) targets.set(key, []);
          targets.get(key).push(object);
        });
        if (object.isMesh) {
          meshes.push(object);
          object.castShadow = true;
          object.receiveShadow = true;
        }
      });
      return {
        root: group, targets, meshes, metadata: { kind: 'glb', ...(asset.metadata || {}) },
        capabilities: {
          gltf: Object.freeze({
            node: index => nodes.get(index) || null,
            index: object => (indices.has(object) ? indices.get(object) : null),
            // An accessor of the file, as its values in order (one per element, component by
            // component): a typed array of the accessor's component type.
            accessor: async index => {
              const attribute = await gltf.parser.getDependency('accessor', index);
              if (!attribute.isInterleavedBufferAttribute) return attribute.array.slice();
              const values = new attribute.array.constructor(attribute.count * attribute.itemSize);
              for (let i = 0; i < attribute.count; i += 1) {
                for (let k = 0; k < attribute.itemSize; k += 1) values[i * attribute.itemSize + k] = attribute.getComponent(i, k);
              }
              return values;
            },
          }),
        },
      };
    }
    return fail('SPEC_INVALID', `Unknown emitted asset kind ${asset.kind}; no loaded mod loads it.`);
  }

  // ---------------------------------------------------------------- public entry

  const definitions = new Map();
  let started = false;

  function boot(hooks) {
    if (started) throw new Error('RoboRender.boot runs once per page.');
    started = true;
    if (!Vendor) fail('VENDOR_BUNDLE_MISSING', 'The relative vendored JavaScript bundle could not be loaded.');
    let spec;
    try {
      spec = JSON.parse(document.getElementById('robo-render-spec').textContent);
    } catch (error) {
      fail('SPEC_INVALID', `Embedded scene data is invalid JSON: ${error.message}`);
    }
    const viewer = new Viewer(spec);
    return viewer.boot(hooks).catch(error => {
      if (!(error instanceof Refusal)) {
        try {
          fail('VIEWER_RUNTIME_ERROR', error.message || String(error));
        } catch (refusal) {
          // shown and recorded; the original error is rethrown below
        }
      }
      console.error(error);
      throw error;
    });
  }

  root.RoboRender = Object.freeze({
    api: API,
    events: Object.freeze(Object.keys(EVENTS)),
    define(name, factory) {
      if (typeof name !== 'string' || typeof factory !== 'function') throw new TypeError('RoboRender.define(name, factory)');
      definitions.set(name, factory);
    },
    boot,
    // Resolves once the viewer is ready or has stopped: {ready, error, diagnostics} as they stand.
    verdict: () => verdictSettled.then(verdict),
    diagnostics: () => diagnosticLog.slice(),
    diagnostic: (code, message, level) => diagnostic(code, message, level),
  });
}(typeof window !== 'undefined' ? window : globalThis));
