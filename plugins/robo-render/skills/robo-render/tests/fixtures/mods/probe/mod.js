/*
 * Contract-test mod (top of the stack): rewrites input, records order, scope and mod events.
 */
export function register(on, rr) {
  const log = window.__contract || (window.__contract = {});
  log.registerScope = rr.pane;
  log.panes = [];
  log.config = {};

  // Ordering: this mod is listed later, so it runs first.
  on('probe-low.order', (rr, e, next) => {
    e.trace.push('probe');
    return next(e);
  });

  // Rewrite input: move the initial preset camera.
  on('camera.set', { reason: 'preset' }, (rr, e, next) => (
    e.initial ? next({ ...e, camera: { ...e.camera, position: [0.9, 0.7, 0.9] } }) : next(e)
  ));

  // Every camera.set, in order: [pane, reason].
  on('camera.set', (rr, e, next) => {
    (log.cameraEvents || (log.cameraEvents = [])).push([rr.pane.id, e.reason]);
    return next(e);
  });

  on('clip.change', (rr, e, next) => {
    log.clip = log.clip || {};
    log.clip[rr.pane.id] = { normal: e.normal, offset: e.offset };
    return next(e);
  });

  on('scene.ready', async (rr, e, next) => {
    await next(e);
    log.panes.push({ id: rr.pane.id, index: rr.pane.index, title: rr.spec.title, scene: rr.scene.uuid, assets: Object.keys(rr.assets) });
    log.config[rr.pane.id] = rr.mods.config('clip');
    rr.state.set('probe', 'mark', rr.pane.id);
  });

  on('ready', async (rr, e, next) => {
    await next(e);
    log.readyPanes = e.panes.map(pane => pane.id);
    log.marks = rr.panes.map(pane => pane.state.get('probe', 'mark'));
    log.viewerMark = rr.state.get('probe', 'mark') === undefined;
    log.distinctScenes = rr.panes[0].scene !== rr.panes[1].scene;
    log.distinctRenderers = rr.panes[0].renderer !== rr.panes[1].renderer;
    try {
      rr.extra = 1;
      log.frozen = false;
    } catch (error) {
      log.frozen = true;
    }
    try {
      // Built at runtime so the build's static check lets it through; the core must refuse it.
      rr.emit(['section', 'change'].join('.'), {});
      log.foreignEmit = 'allowed';
    } catch (error) {
      log.foreignEmit = 'refused';
    }
    log.mods = rr.mods.list();
    log.exposure = rr.panes.map(pane => pane.renderer.toneMappingExposure);
    log.cameraPositions = rr.panes.map(pane => pane.camera.position.toArray());
    log.lights = rr.panes.map(pane => pane.scene.children.filter(child => child.isLight).length);
  });
}
