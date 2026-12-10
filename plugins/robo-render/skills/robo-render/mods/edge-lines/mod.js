/*
 * Feature-edge lines on parts: an EdgesGeometry child under each part mesh, so the lines follow
 * every pose, layer and visibility change of their mesh, and its clipping planes (a section cut
 * clips the lines with the part). The lines declare the depth role `on` their mesh, so they never
 * tie with the faces they lie on. Robots are never outlined: a URDF asset (or anything with an
 * articulation capability) is skipped even when the config names it.
 * Reference: https://github.com/mrdoob/three.js/blob/r185/src/geometries/EdgesGeometry.js
 */
const NAME = 'edge-lines';
const DEFAULTS = { angle: 30, color: '#11191d', opacity: 0.5 };

function isRobot(record) {
  return record.asset.kind === 'urdf' || Boolean(record.capabilities && record.capabilities.articulation);
}

export function register(on) {
  on('scene.ready', async (rr, e, next) => {
    await next(e);
    const THREE = rr.THREE;
    const config = { ...DEFAULTS, ...(rr.mods.config(NAME) || {}) };
    const targets = config.targets ? new Set(config.targets) : null;
    const exclude = new Set(config.exclude || []);
    const template = new THREE.LineBasicMaterial({
      color: new THREE.Color(config.color), transparent: config.opacity < 1, opacity: config.opacity, depthWrite: false,
    });
    // One EdgesGeometry per source geometry: every copy of a part (500 of one screw) shares it.
    const edgesOf = new Map();
    const edges = geometry => {
      if (!edgesOf.has(geometry)) edgesOf.set(geometry, new THREE.EdgesGeometry(geometry, config.angle));
      return edgesOf.get(geometry);
    };
    Object.values(rr.assets).forEach(record => {
      if (exclude.has(record.id) || (targets && !targets.has(record.id))) return;
      if (isRobot(record)) {
        if (targets) rr.diagnostic('EDGE_LINES_ROBOT', `edge-lines never outlines robot links; ${record.id} is left plain.`);
        return;
      }
      const meshes = [];
      record.root.traverse(object => { if (object.isMesh) meshes.push(object); });
      meshes.forEach(mesh => {
        if (!mesh.geometry || mesh.isSkinnedMesh || rr.parts.kind(mesh) !== 'part') return;
        const lines = new THREE.LineSegments(edges(mesh.geometry), template.clone());
        // Clip like the mesh's current material, whichever mod set its planes and whenever.
        lines.onBeforeRender = () => {
          const own = Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
          lines.material.clippingPlanes = (own && own.clippingPlanes) || null;
          lines.material.clipIntersection = Boolean(own && own.clipIntersection);
        };
        lines.name = `${mesh.name || record.id}:edges`;
        lines.raycast = () => {};
        mesh.add(lines);
        // A line lies on its mesh's faces: `on` them, it wins every depth tie, at concave edges too.
        rr.parts.depth(rr.parts.dress(lines, 'edge-lines'), 'on');
      });
    });
  });
}
