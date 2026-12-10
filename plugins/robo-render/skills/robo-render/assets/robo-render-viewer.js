/*
 * Boots the robo-render core after every mod script has defined itself, and publishes the page
 * facade, window.__roboRender, that page scripts, tests and the capture driver (scripts/capture.py)
 * drive. The facade is built on the public mod API alone: the viewer-scope `rr` the core hands
 * over at ready, and every pane's through it (references/mods.md, Page facade).
 * Reference: https://github.com/mrdoob/three.js
 */
(function () {
  'use strict';

  const core = window.RoboRender;
  if (!core) {
    document.documentElement.dataset.roboRenderError = 'CORE_MISSING';
    throw new Error('CORE_MISSING: assets/robo-render-core.js did not load.');
  }

  const PROBE_WIDTH = 64;

  function nextPaint() {
    return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  }

  function webglInfo(renderer) {
    const gl = renderer && renderer.getContext();
    if (!gl) return { vendor: null, renderer: null, version: null };
    const debug = gl.getExtension('WEBGL_debug_renderer_info');
    return {
      vendor: debug ? gl.getParameter(debug.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
      renderer: debug ? gl.getParameter(debug.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
      version: gl.getParameter(gl.VERSION),
    };
  }

  // Distinct colours and luminance spread of a small copy of the canvas, read in the same task as
  // the draw (the drawing buffer is not preserved past it). One colour means nothing was drawn.
  function canvasStats(canvas, probe) {
    const width = PROBE_WIDTH;
    const height = Math.max(1, Math.round(PROBE_WIDTH * canvas.height / Math.max(canvas.width, 1)));
    probe.width = width;
    probe.height = height;
    const context = probe.getContext('2d', { willReadFrequently: true });
    context.clearRect(0, 0, width, height);
    context.drawImage(canvas, 0, 0, width, height);
    const data = context.getImageData(0, 0, width, height).data;
    const colours = new Set();
    let sum = 0;
    let squares = 0;
    for (let index = 0; index < data.length; index += 4) {
      colours.add(((data[index] << 24) | (data[index + 1] << 16) | (data[index + 2] << 8) | data[index + 3]) >>> 0);
      const luma = (0.2126 * data[index] + 0.7152 * data[index + 1] + 0.0722 * data[index + 2]) * data[index + 3] / 255;
      sum += luma;
      squares += luma * luma;
    }
    const count = data.length / 4;
    const mean = sum / count;
    return { colours: colours.size, lumaStd: Math.sqrt(Math.max(squares / count - mean * mean, 0)) };
  }

  // A three.js matrix as 16 numbers, row by row.
  function rowMajor(matrix) {
    const e = matrix.elements;
    return [0, 1, 2, 3].flatMap(row => [e[row], e[row + 4], e[row + 8], e[row + 12]]);
  }

  // The camera that drew the pane's last frame, and where the pane's canvas sits in the viewport
  // (CSS pixels): enough to project a world point to the pixel it was drawn at.
  function cameraRecord(pane, viewport) {
    const camera = pane.camera;
    if (!camera) return null;
    const bounds = pane.canvas.getBoundingClientRect();
    return {
      type: camera.type, view: rowMajor(camera.matrixWorldInverse), projection: rowMajor(camera.projectionMatrix),
      rect: [bounds.x - viewport.x, bounds.y - viewport.y, bounds.width, bounds.height],
    };
  }

  // Resolves while the viewer stands; rejects with the fatal error's code and message once it has stopped.
  async function standing() {
    const verdict = await core.verdict();
    if (verdict.ready) return;
    const fatal = verdict.diagnostics.filter(item => item.code === verdict.error).pop();
    throw new Error(`${verdict.error}: ${fatal ? fatal.message : 'the viewer has stopped'}`);
  }

  function facade(rr) {
    const panes = rr.panes;
    const at = index => {
      const pane = panes[index === undefined || index === null ? 0 : index];
      if (!pane) throw new Error(`No pane ${index} in this viewer.`);
      return pane;
    };
    const animated = pane => Boolean(pane.state.get('transport', 'enabled'));
    const presets = pane => (pane.state.get('camera', 'presets') || []).map(preset => preset.id);
    const probe = document.createElement('canvas');
    window.__roboRender = Object.freeze({
      api: core.api,
      lens: rr.spec.lens,
      mods: Object.freeze(rr.mods.list()),
      panes: Object.freeze(panes.map(pane => pane.pane)),
      assets: pane => Object.keys(at(pane).assets),
      // Pane state (the first pane's unless `pane` names another), through the state.set chain.
      state: Object.freeze({
        get: (domain, key, pane) => at(pane).state.get(domain, key),
        set: (domain, key, value, pane) => at(pane).state.set(domain, key, value).value,
      }),
      // The timeline: every animated pane's, or one pane's.
      time: Object.freeze({
        get: pane => at(pane).time.get(),
        duration: pane => (pane === undefined ? Math.max(0, ...panes.map(item => (animated(item) ? item.time.duration : 0)))
          : (animated(at(pane)) ? at(pane).time.duration : 0)),
        set: (time, pane) => (pane === undefined ? panes : [at(pane)]).map(item => (animated(item) ? item.time.set(Number(time) || 0) : null)),
      }),
      // A camera preset by id, in every pane that has it; the ids of those panes.
      view: id => {
        const holders = panes.filter(pane => presets(pane).includes(id));
        if (!holders.length) throw new Error(`No camera preset ${JSON.stringify(id)} in this viewer.`);
        holders.forEach(pane => pane.emit('camera.set', { reason: 'preset', subject: id }));
        return holders.map(pane => pane.pane.id);
      },
      renderNow: pane => (pane === undefined ? rr.renderNow() : at(pane).renderNow()),
      diagnostics: () => core.diagnostics(),
      // {ready, error, diagnostics} as they stand: ready false, with the error's code, once a
      // fatal error (a refusal, a mod that failed) has stopped the viewer.
      verdict: () => core.verdict(),
      // The page as a capture driver sees it: pixel ratio, viewport rect, WebGL renderer, duration,
      // the spec's `capture` defaults, and per pane its canvas, presets and projection.
      info: () => {
        const viewport = rr.ui.slots.viewport.getBoundingClientRect();
        return {
          dpr: window.devicePixelRatio || 1,
          viewport: [viewport.x, viewport.y, viewport.width, viewport.height],
          webgl: webglInfo(panes[0] && panes[0].renderer),
          duration: Math.max(0, ...panes.map(pane => (animated(pane) ? pane.time.duration : 0))),
          config: rr.mods.config('capture'),
          panes: panes.map(pane => {
            const bounds = pane.canvas.getBoundingClientRect();
            return {
              id: pane.pane.id, animated: animated(pane), canvas: [pane.canvas.width, pane.canvas.height],
              css: [bounds.width, bounds.height], views: presets(pane),
              projection: pane.state.get('camera', 'projection') || null,
            };
          }),
        };
      },
      // Every animated pane at `time`, drawn now and painted: the times set, each canvas's
      // colour statistics and the camera that drew it.
      // Rejects, naming the error, when the viewer has stopped before or while drawing it.
      frame: async time => {
        await standing();
        const times = panes.map(pane => (animated(pane) ? pane.time.set(Number(time) || 0) : null));
        rr.renderNow();
        const stats = panes.map(pane => canvasStats(pane.canvas, probe));
        const viewport = rr.ui.slots.viewport.getBoundingClientRect();
        const cameras = panes.map(pane => cameraRecord(pane, viewport));
        await nextPaint();
        await standing();
        return { times, stats, cameras };
      },
    });
  }

  core.boot({ beforeReady: facade }).catch(() => {});
}());
