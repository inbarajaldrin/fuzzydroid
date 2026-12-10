/*
 * URDF robots: load the articulated asset with urdf-loader, keep each mesh's own material unless
 * the URDF names one, show collision geometry as a wireframe drawn on (depth role `on`) the
 * visual surface it coincides with, and drive joints through
 * state.set('joints', name) from the Joints panel or a timeline. The panel's Reset returns every
 * slider joint to the start pose (the spec's `jointValues`, else zero) through the same
 * state.set('joints') path, eased over a short tween (at once under prefers-reduced-motion and in
 * capture mode); moving a slider stops it. A link target resolves to the link's own visual and
 * collision groups, never to the links below it.
 * Reference: https://github.com/gkjohnson/urdf-loaders
 */
const SLIDER_TYPES = ['continuous', 'revolute', 'prismatic'];
const RESET_MS = 450;

// urdf-loader parses every link's visuals first and its collisions second, independent of their
// interleaving in the XML, so per-path material authority follows that order.
function appearanceQueues(xml) {
  const documentNode = new DOMParser().parseFromString(xml, 'text/xml');
  const queues = new Map();
  const containers = [];
  documentNode.querySelectorAll('link').forEach(link => {
    ['visual', 'collision'].forEach(kind => {
      containers.push(...[...link.children].filter(child => child.nodeName.toLowerCase() === kind));
    });
  });
  containers.forEach(container => {
    const children = [...container.children];
    const geometry = children.find(child => child.nodeName.toLowerCase() === 'geometry');
    const mesh = geometry && [...geometry.children].find(child => child.nodeName.toLowerCase() === 'mesh');
    const path = mesh && mesh.getAttribute('filename');
    if (!path) return;
    if (!queues.has(path)) queues.set(path, []);
    queues.get(path).push({ explicitUrdfMaterial: children.some(child => child.nodeName.toLowerCase() === 'material') });
  });
  return queues;
}

function applyUrdfMaterial(THREE, mesh, material) {
  const sources = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
  const materials = sources.map(() => (material && material.clone ? material.clone() : new THREE.MeshStandardMaterial({ color: 0xffffff })));
  mesh.material = Array.isArray(mesh.material) ? materials : materials[0];
}

function applyPose(object, pose) {
  object.position.fromArray(pose.position || [0, 0, 0]);
  if (pose.euler) object.rotation.fromArray(pose.euler);
  else object.quaternion.fromArray(pose.quaternion || [0, 0, 0, 1]).normalize();
  object.scale.fromArray(pose.scale || [1, 1, 1]);
}

// A joint value as the panel shows it: three decimals, and never a negative zero.
function readout(value) {
  const text = value.toFixed(3);
  return Number(text) === 0 ? (0).toFixed(3) : text;
}

export function register(on) {
  const robots = new WeakMap();

  on('asset.load', e => e.asset.kind === 'urdf', async (rr, e) => {
    const THREE = rr.THREE;
    const { GLTFLoader, URDFLoader } = rr.vendor;
    const asset = e.asset;
    const manager = new THREE.LoadingManager();
    const loader = new URDFLoader(manager);
    loader.parseVisual = true;
    loader.parseCollision = true;
    const pending = [];
    const meshes = [];
    const failed = [];
    const queues = appearanceQueues(asset.urdf);
    loader.loadMeshCb = (path, loadingManager, material, done) => {
      const binding = (queues.get(path) || []).shift();
      pending.push(new Promise(resolve => {
        if (!/\.glb(?:$|\?)/i.test(path)) {
          const error = new Error(`Rewritten URDF mesh is not GLB: ${path}`);
          done(null, error);
          rr.diagnostic('FORMAT_UNSUPPORTED', error.message, 'error');
          resolve();
          return;
        }
        new GLTFLoader(loadingManager).load(path, gltf => {
          gltf.scene.traverse(object => {
            if (!object.isMesh) return;
            meshes.push(object);
            object.castShadow = true;
            object.receiveShadow = true;
            if (binding && binding.explicitUrdfMaterial) applyUrdfMaterial(THREE, object, material);
          });
          done(gltf.scene);
          resolve();
        }, undefined, error => {
          done(null, error);
          failed.push(`${path}: ${error.message || error}`);
          resolve();
        });
      }));
    };
    let robot;
    try {
      robot = loader.parse(asset.urdf, '');
    } catch (error) {
      rr.refuse('URDF_INVALID', `Browser URDF parse failed: ${error.message || error}`);
    }
    await Promise.all(pending);
    if (failed.length) {
      const hint = location.protocol === 'file:' ? ' Serve this directory with python3 -m http.server.' : '';
      rr.refuse('BROWSER_RESOURCE_BLOCKED', `Could not load ${failed.length} of ${pending.length} URDF meshes (${failed[0]}).${hint}`);
    }
    // urdf-loader builds <box>, <cylinder> and <sphere> geometry itself, outside loadMeshCb:
    // those meshes join the asset like GLB-backed ones, so material.apply and the rest reach them.
    const known = new Set(meshes);
    robot.traverse(object => {
      if (!object.isMesh || known.has(object)) return;
      meshes.push(object);
      object.castShadow = true;
      object.receiveShadow = true;
    });
    const wrapper = new THREE.Group();
    wrapper.name = asset.id;
    applyPose(wrapper, asset.pose);
    const normalized = new THREE.Group();
    normalized.applyMatrix4(new THREE.Matrix4().set(...asset.normalization.rootMatrix));
    normalized.add(robot);
    wrapper.add(normalized);
    wrapper.visible = asset.visible;
    const targets = {};
    Object.entries(robot.links || {}).forEach(([name, link]) => {
      const own = [
        ...link.children.filter(child => child.isURDFVisual),
        ...link.children.filter(child => child.isURDFCollider),
      ];
      if (!own.length) {
        // A link without geometry still anchors labels and focus at its frame.
        const anchor = new THREE.Object3D();
        anchor.name = `${name}-anchor`;
        link.add(anchor);
        own.push(anchor);
      }
      targets[`${asset.id}/${name}`] = own;
    });
    // The collision groups are the asset's colliders in the part model.
    const layers = { visual: [], collision: [] };
    robot.traverse(object => {
      if (object.isURDFVisual) layers.visual.push(object);
      if (object.isURDFCollider) layers.collision.push(object);
    });
    // Collision geometry is commonly the visual mesh simplified, so much of it lies on the visual
    // surface: its wireframe wins those depth ties rather than flickering through them. It is an
    // overlay on the robot, not a second body, so it casts and receives no shadow.
    layers.collision.forEach(collider => {
      rr.parts.depth(collider, 'on');
      collider.traverse(object => {
        if (!object.isMesh) return;
        object.castShadow = false;
        object.receiveShadow = false;
      });
    });
    robot.setJointValues(rr.spec.jointValues || {});
    robots.set(rr, { robot, outputs: new Map() });
    mountJoints(rr, robot);
    return {
      root: wrapper, targets, meshes, metadata: { kind: 'urdf', ...(asset.metadata || {}) },
      capabilities: {
        layers,
        articulation: {
          robot,
          joints: () => Object.keys(robot.joints || {}),
          // {name, type, value, mimic} for a joint of this robot, or null.
          joint: name => {
            const joint = (robot.joints || {})[name];
            return joint ? { name, type: joint.jointType, value: Number(joint.jointValue[0] || 0), mimic: Boolean(joint.mimicJoint) } : null;
          },
          setJointValue: (name, value) => rr.state.set('joints', name, value),
        },
      },
    };
  });

  function mountJoints(rr, robot) {
    const joints = Object.entries(robot.joints || {}).filter(([, joint]) => joint.jointType !== 'fixed' && !joint.mimicJoint);
    const model = joints.map(([name, joint]) => {
      if (!SLIDER_TYPES.includes(joint.jointType)) {
        const note = `${name}: ${joint.jointType} joint uses the upstream FK API but has no scalar slider.`;
        rr.diagnostic('JOINT_UI_UNSUPPORTED', note);
        return { name, note };
      }
      const value = Number(joint.jointValue[0] || 0);
      const continuous = joint.jointType === 'continuous';
      // The build checked the limits (finite, lower at or below upper); equal limits lock the joint.
      let minimum = continuous ? -Math.PI : Number(joint.limit.lower);
      let maximum = continuous ? Math.PI : Number(joint.limit.upper);
      const locked = !continuous && minimum === maximum;
      // A continuous joint has no limits: its slider spans at least one turn and always its value.
      if (continuous) {
        minimum = Math.min(minimum, value);
        maximum = Math.max(maximum, value);
      }
      return {
        name, minimum, maximum, value, continuous, locked,
        title: `${joint.jointType} · axis ${joint.axis.toArray().map(value => value.toFixed(3)).join(', ')}`,
      };
    });
    const entry = robots.get(rr);
    const start = rr.spec.jointValues || {};
    entry.start = new Map(model.filter(joint => !joint.note).map(joint => {
      const value = Number(start[joint.name]);
      return [joint.name, Number.isFinite(value) ? value : 0];
    }));
    const panel = rr.ui.mount('joints', {
      title: 'Joints', order: 70, model: { joints: model },
      actions: {
        set: (name, value) => {
          entry.reset = null;
          rr.state.set('joints', name, Number(value));
        },
        reset: () => startReset(rr, entry),
      },
    });
    entry.panel = panel;
  }

  // Back to the start pose: every slider joint at once, eased unless motion is reduced or captured.
  function startReset(rr, entry) {
    const from = new Map([...entry.start.keys()].map(name => [name, Number(entry.robot.joints[name].jointValue[0] || 0)]));
    if (rr.ui.motion.instant) {
      entry.reset = null;
      entry.start.forEach((value, name) => rr.state.set('joints', name, value));
      return;
    }
    entry.reset = { from, began: performance.now() };
  }

  function stepReset(rr, entry, now) {
    const reset = entry.reset;
    const t = Math.min((now - reset.began) / RESET_MS, 1);
    const k = rr.ui.motion.ease(t);
    if (t >= 1) entry.reset = null;
    entry.start.forEach((value, name) => {
      const from = reset.from.get(name);
      rr.state.set('joints', name, t >= 1 ? value : from + (value - from) * k);
    });
  }

  on('tick', (rr, e, next) => {
    const entry = robots.get(rr);
    if (entry && entry.reset) stepReset(rr, entry, performance.now());
    return next(e);
  });

  on('state.set', { domain: 'joints' }, (rr, e, next) => {
    const result = next(e);
    const entry = robots.get(rr);
    if (!entry) return result;
    entry.robot.setJointValue(e.key, Number(result.value));
    const joint = entry.robot.joints[e.key];
    if (entry.panel && joint) entry.panel.update({ name: e.key, value: Number(joint.jointValue[0]) });
    rr.emit('parts.change', { reason: 'pose' });
    return result;
  });

  on('material.apply', { reason: 'collision' }, (rr, e) => new rr.THREE.MeshStandardMaterial({
    color: 0xf97316, wireframe: true, transparent: true, opacity: 0.7,
  }));

  on('ui.render', { slot: 'panel:joints' }, (rr, e, next) => {
    next(e);
    const outputs = new Map();
    if (e.model.joints.some(joint => !joint.note)) {
      const row = document.createElement('div');
      row.className = 'button-row';
      const reset = document.createElement('button');
      reset.type = 'button';
      reset.dataset.action = 'reset-joints';
      reset.textContent = 'Reset';
      reset.title = 'Return every joint to the start pose';
      reset.addEventListener('click', () => e.actions.reset());
      row.append(reset);
      e.mount.append(row);
    }
    if (!e.model.joints.length) {
      const empty = document.createElement('p');
      empty.className = 'empty';
      empty.textContent = 'No independently controllable joints.';
      e.mount.append(empty);
    }
    e.model.joints.forEach(joint => {
      if (joint.note) {
        const warning = document.createElement('p');
        warning.className = 'empty';
        warning.textContent = joint.note;
        e.mount.append(warning);
        return;
      }
      const row = document.createElement('div');
      row.className = 'joint';
      const label = document.createElement('label');
      label.textContent = joint.name;
      label.title = joint.title;
      const output = document.createElement('output');
      const input = document.createElement('input');
      input.type = 'range';
      input.min = String(joint.minimum);
      input.max = String(joint.maximum);
      input.step = joint.continuous || joint.locked ? 'any' : String((joint.maximum - joint.minimum) / 600);
      input.value = String(joint.value);
      if (joint.locked) {
        input.disabled = true;
        input.title = 'Locked: the URDF gives this joint equal lower and upper limits.';
      }
      output.textContent = readout(Number(input.value));
      input.addEventListener('input', () => e.actions.set(joint.name, Number(input.value)));
      row.append(label, output, input);
      e.mount.append(row);
      outputs.set(joint.name, { output, input, continuous: joint.continuous });
    });
    return {
      update(change) {
        const entry = outputs.get(change.name);
        if (!entry) return;
        entry.output.textContent = readout(change.value);
        if (entry.continuous && change.value < Number(entry.input.min)) entry.input.min = String(change.value);
        if (entry.continuous && change.value > Number(entry.input.max)) entry.input.max = String(change.value);
        if (Number(entry.input.value) !== change.value) entry.input.value = String(change.value);
      },
    };
  });
}
