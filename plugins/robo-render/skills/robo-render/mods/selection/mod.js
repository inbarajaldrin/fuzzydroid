/*
 * Selection: the one place picks become hover and selection state. Pointer input on the canvas
 * becomes `pick` events (hover and click; a hover at most once per animation frame, at the
 * pointer's latest position, and none while a button is held), and this mod turns each result
 * into state:
 *   hover/target, hover/face          what lies under the pointer
 *   selection/target, selection/face  what is selected: a component, a body or a B-rep face,
 *                                     never a face and a part together
 *   selection/filter                  what a pick lands on: components, bodies or faces
 *   selection/filters                 the filters on offer (faces only where an asset's record
 *                                     carries capabilities.brep)
 * Selection works as in a CAD application: a click selects what it lands on; a click on the
 * selection again, on empty space, or Escape (outside a text field) clears it, and so does
 * state.set('selection', 'target', null), which clears a face too. A hover or selection whose parts
 * stop showing is cleared. Under the bodies filter a pick lands on the hit mesh's body target
 * (rr.parts.body); under the faces filter on the face a face provider names in the pick's `face`
 * (`name` and `index`, as the faces mod answers; its `mesh`, the drawn mesh, gives the face state's
 * `body`), and a hover lights faces rather than parts.
 * The faces lens opens on faces where there is face identity, every other lens on components.
 * The component tree (rows), the faces mod (face identity, overlays), the inspect mod (its card), the
 * appearance mod (tints) and the toolbar (the filter menu) follow this state.
 * Reference: https://github.com/mrdoob/three.js
 */
const FILTERS = ['components', 'bodies', 'faces'];

function faceIdentity(rr) {
  return Object.values(rr.assets).some(record => {
    const brep = record.capabilities && record.capabilities.brep;
    return Boolean(brep && brep.meshes && brep.meshes.length);
  });
}

function offered(rr) {
  return faceIdentity(rr) ? FILTERS.slice() : FILTERS.filter(value => value !== 'faces');
}

function typing(element) {
  if (!element || !element.tagName) return false;
  if (element.isContentEditable) return true;
  if (element.tagName === 'TEXTAREA' || element.tagName === 'SELECT') return true;
  return element.tagName === 'INPUT' && !['checkbox', 'radio', 'range', 'button', 'submit', 'reset', 'color'].includes(element.type);
}

function sameFace(a, b) {
  return Boolean(a && b && a.mesh === b.mesh && a.index === b.index && (a.body || null) === (b.body || null));
}

// The face state a pick names: {mesh, index} from its face's `name` and `index`, and `body`, the
// body target of the drawn mesh it lies on (which occurrence, where a part is drawn more than
// once), when the face names that mesh; else null.
function faceOf(rr, result) {
  const face = result && result.face;
  if (!face || face.name === undefined || face.name === null || !Number.isInteger(face.index)) return null;
  const body = face.mesh && face.mesh.isMesh ? rr.parts.body(face.mesh) : null;
  return body ? { mesh: face.name, index: face.index, body } : { mesh: face.name, index: face.index };
}

export function register(on) {
  // While this mod clears the part selection for a face it selects, the face stays.
  let choosingFace = false;

  // What a pick may land on: the shown part meshes of every asset, kept until an asset loads or
  // a part shows or hides.
  const candidates = new WeakMap();
  const candidatesOf = rr => {
    if (!candidates.has(rr)) {
      candidates.set(rr, Object.values(rr.assets).flatMap(record => record.meshes || []).filter(mesh => rr.parts.shown(mesh)));
    }
    return candidates.get(rr);
  };
  on('asset.load', async (rr, e, next) => {
    const record = await next(e);
    candidates.delete(rr);
    return record;
  });

  const set = (rr, domain, key, value, source) => {
    const current = rr.state.get(domain, key);
    const same = key === 'face' ? (sameFace(current, value) || (!current && !value)) : (current || null) === (value || null);
    if (!same) rr.state.set(domain, key, value, source);
  };

  // A hover: under the faces filter the face under the pointer, never a part; else the target.
  const hover = (rr, result) => {
    if (rr.state.get('selection', 'filter') === 'faces') {
      set(rr, 'hover', 'face', faceOf(rr, result));
      set(rr, 'hover', 'target', null);
    } else {
      set(rr, 'hover', 'target', (result && result.target) || null);
    }
  };

  // A click: a result whose target is undefined leaves the selection alone; a click on the
  // selection again, or on nothing, clears it.
  const select = (rr, result) => {
    if (result && result.target === undefined) return;
    if (rr.state.get('selection', 'filter') === 'faces') {
      const face = faceOf(rr, result);
      if (!face || sameFace(face, rr.state.get('selection', 'face'))) rr.state.set('selection', 'target', null);
      else rr.state.set('selection', 'face', face, 'pick');
      return;
    }
    const target = (result && result.target) || null;
    const current = rr.state.get('selection', 'target') || null;
    rr.state.set('selection', 'target', target && target === current ? null : target);
  };

  on('scene.build', async (rr, e, next) => {
    const scene = await next(e);
    const THREE = rr.THREE;
    const canvas = rr.canvas;
    const pick = (event, intent) => {
      const bounds = canvas.getBoundingClientRect();
      const pointer = new THREE.Vector2(
        ((event.clientX - bounds.left) / bounds.width) * 2 - 1,
        -((event.clientY - bounds.top) / bounds.height) * 2 + 1,
      );
      const ray = new THREE.Raycaster();
      ray.setFromCamera(pointer, rr.camera);
      return rr.emit('pick', { intent, pointer: [pointer.x, pointer.y], ray, candidates: candidatesOf(rr) });
    };
    // A hover picks at most once per animation frame, at the latest pointer position, and not
    // while a button is held (an orbit or pan drag).
    let start = null;
    let pending = null;
    const hoverAt = () => {
      const event = pending;
      pending = null;
      if (!event || !canvas.isConnected) return;
      const result = pick(event, 'hover');
      hover(rr, result);
      canvas.style.cursor = result && result.hits && result.hits.length ? 'pointer' : 'grab';
    };
    canvas.addEventListener('pointerdown', event => { start = [event.clientX, event.clientY]; });
    canvas.addEventListener('pointermove', event => {
      if (start && Math.hypot(event.clientX - start[0], event.clientY - start[1]) > 4) start = null;
      if (event.buttons) {
        pending = null;
        return;
      }
      if (!pending) requestAnimationFrame(hoverAt);
      pending = event;
    });
    canvas.addEventListener('pointerleave', () => {
      pending = null;
      set(rr, 'hover', 'target', null);
      set(rr, 'hover', 'face', null);
    });
    canvas.addEventListener('pointerup', event => {
      if (!start || Math.hypot(event.clientX - start[0], event.clientY - start[1]) > 4) return;
      start = null;
      select(rr, pick(event, 'click'));
    });
    document.addEventListener('keydown', event => {
      if (event.key !== 'Escape' || event.defaultPrevented || typing(event.target) || !canvas.isConnected) return;
      if (rr.state.get('selection', 'target') || rr.state.get('selection', 'face')) {
        rr.state.set('selection', 'target', null, 'escape');
      }
    });
    return scene;
  });

  // The filters on offer, then the opening filter: faces in the faces lens (with face identity),
  // else components.
  on('scene.ready', async (rr, e, next) => {
    await next(e);
    rr.state.set('selection', 'filters', offered(rr));
    if (!rr.state.get('selection', 'filter')) {
      rr.state.set('selection', 'filter', rr.spec.lens === 'faces' && faceIdentity(rr) ? 'faces' : 'components');
    }
  });

  // Under the bodies filter a pick on a part lands on the hit mesh's body.
  on('pick', (rr, e, next) => {
    const result = next(e);
    if (!result || rr.state.get('selection', 'filter') !== 'bodies' || typeof result.target !== 'string' || !rr.assets[result.target]) {
      return result;
    }
    const hit = (result.face && result.face.mesh) || (result.hits && result.hits[0] && result.hits[0].object);
    const body = hit ? rr.parts.body(hit) : null;
    return body ? { ...result, target: body } : result;
  });

  // A filter not on offer is components; a new filter drops the hover, and leaving faces the face.
  on('state.set', { domain: 'selection', key: 'filter' }, (rr, e, next) => {
    const value = offered(rr).includes(e.value) ? e.value : 'components';
    const result = next(value === e.value ? e : { ...e, value });
    if (result.value !== e.previous) {
      set(rr, 'hover', 'target', null);
      set(rr, 'hover', 'face', null);
    }
    if (result.value !== 'faces') set(rr, 'selection', 'face', null, e.source);
    return result;
  });

  // A face and a part are never selected together: a face clears the part selection, and any
  // change to the part selection (null included) clears the face.
  on('state.set', { domain: 'selection', key: 'face' }, (rr, e, next) => {
    const result = next(e);
    if (result.value && rr.state.get('selection', 'target')) {
      choosingFace = true;
      try {
        rr.state.set('selection', 'target', null, e.source);
      } finally {
        choosingFace = false;
      }
    }
    return result;
  });

  on('state.set', { domain: 'selection', key: 'target' }, (rr, e, next) => {
    const result = next(e);
    if (!choosingFace && rr.state.get('selection', 'face')) rr.state.set('selection', 'face', null, e.source);
    return result;
  });

  // A hover or selection whose parts are no longer shown is cleared.
  on('parts.change', { reason: 'visibility' }, (rr, e, next) => {
    const result = next(e);
    candidates.delete(rr);
    ['hover', 'selection'].forEach(domain => {
      const current = rr.state.get(domain, 'target');
      const objects = current ? rr.resolve(current) : [];
      if (objects.length && objects.every(object => !rr.parts.shown(object))) rr.state.set(domain, 'target', null);
    });
    return result;
  });
}
