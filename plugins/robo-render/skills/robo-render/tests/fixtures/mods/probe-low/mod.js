/*
 * Contract-test mod (sits low in the stack): adjusts a result, owns an event, records order.
 */
export function register(on) {
  const log = window.__contract || (window.__contract = {});

  on('renderer.create', async (rr, e, next) => {
    const renderer = await next(e);
    renderer.toneMappingExposure = 0.77;
    return renderer;
  });

  on('probe-low.order', (rr, e, next) => {
    e.trace.push('probe-low');
    return next(e);
  });

  on('ready', async (rr, e, next) => {
    await next(e);
    const trace = [];
    rr.emit('probe-low.order', { trace });
    log.order = trace;
  });
}
