/*
 * Capture mode, for scripts/capture.py. A page opened with `?capture` is the viewport alone (pane
 * titles stay, pane status goes), playback is paused, and the loop's ticks draw nothing: the
 * capture driver picks a camera preset, sets a time and draws each frame on demand through the
 * page facade (window.__roboRender: view, info, frame; references/mods.md). Each pane's state
 * capture/active is true, so the driver can tell the page entered capture mode. Without `?capture`
 * this mod does nothing.
 * Owns the spec key `capture` (schema.json): defaults the capture CLI reads.
 * Reference: https://github.com/mrdoob/three.js
 */
export function register(on, rr) {
  if (!rr.ui.capture) return;

  on('ui.render', { slot: 'root' }, (rr, e) => {
    const viewport = document.createElement('section');
    viewport.id = 'viewport';
    viewport.setAttribute('aria-label', '3D viewport');
    viewport.style.cssText = 'position:fixed;inset:0;display:grid;';
    e.mount.append(viewport);
    return { mounts: { viewport }, dispose: () => viewport.remove() };
  });

  on('pane.create', async (rr, e, next) => {
    const context = await next(e);
    if (context && context.status) context.status.hidden = true;
    return context;
  });

  // Loop ticks draw nothing; the driver draws each frame with renderNow, at the timeline's time.
  on('tick', (rr, e, next) => (e.reason === 'now' ? next({ ...e, time: rr.time.get() }) : undefined));

  on('ready', async (rr, e, next) => {
    await next(e);
    rr.panes.forEach(pane => {
      if (pane.state.get('transport', 'playing')) pane.state.set('transport', 'playing', false);
      pane.state.set('capture', 'active', true);
    });
  });
}
