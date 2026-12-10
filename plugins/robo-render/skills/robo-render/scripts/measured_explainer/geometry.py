#!/usr/bin/env python3
"""Exact-solid queries and drawing meshes for the measured explainer.

The explainer's authority comes from querying the SAME solids the records were produced from,
not a re-derived approximation. So this module keeps two strictly separate jobs:

  * EXACT queries (distance, free play, overlap volume) run on the B-rep through the project's
    own kernel. These produce the numbers.
  * TESSELLATION produces triangles for drawing ONLY. A tessellated mesh must never be measured;
    its deflection is a drawing choice and would quietly become a measurement error.

The measurement PRODUCERS at the end (`exact_distance`, `exact_overlap`, `exact_section`, and
`mesh_section`, which says plainly that its basis is a mesh) each return a `Measured`: the value
and a measurement for the fact sheet, with witnesses, outlines or an overlap region placed in the
viewer's normalized world through a `Frame` (references/measurements.md).

Backends are pluggable because the point is to reuse whatever reader the project already trusts.
`SolidBackend` is everything the queries and producers ask of a kernel, in the solids' own
coordinates; `OCPBackend` implements it on pythonocc/OCP (cadquery-ocp), which is what
CAD-adjacent Python projects usually already have. A query that cannot stand behind its answer
refuses with `GEOMETRY_REFUSED`; a missing kernel or trimesh is `DEPENDENCY_MISSING`.

Reference: references/measured-explainer.md.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

import numpy as np

import measurements as _contract
from errors import refuse
from glb import mesh_glb

from .factsheet import Measured, Measurement

STAGE = "explainer-geometry"


def _refuse(reason: str, remedy: str = "") -> None:
    refuse("GEOMETRY_REFUSED", STAGE, reason, remedy)


@dataclass(frozen=True)
class Closest:
    """The closest pair between two shapes: the distance, a witness point on each, and for each
    the index of the face (within its own shape, in explorer order) the witness lies inside, or
    None on an edge or vertex."""

    distance: float
    points: tuple[tuple[float, float, float], tuple[float, float, float]]
    faces: tuple[int | None, int | None]


@dataclass(frozen=True)
class Part:
    """One part occurrence of a STEP file: its node name in the converted asset and its shape."""

    node: str | None
    shape: Any


@runtime_checkable
class SolidBackend(Protocol):
    """What the explainer asks of a solid kernel. Coordinates and lengths are the solids' own."""

    @property
    def precision(self) -> float:
        """The kernel's confusion tolerance: what an exact query resolves to."""
        ...

    def load(self, path: str | Path) -> Any: ...
    def solids(self, shape: Any) -> list: ...
    def translated(self, solid: Any, delta: Sequence[float]) -> Any: ...
    def min_distance(self, a: Any, b: Any) -> tuple[float, tuple, tuple]: ...
    def closest(self, a: Any, b: Any) -> Closest: ...
    def common(self, a: Any, b: Any) -> Any: ...
    def volume(self, shape: Any) -> float: ...
    def common_volume(self, a: Any, b: Any) -> float: ...

    def section(self, shape: Any, origin: Sequence[float], normal: Sequence[float],
                deflection: float) -> list[tuple[np.ndarray, float]]:
        """The cut of `shape` by a plane, one (points, exact length) per edge: a straight edge's two
        ends, a curved edge sampled at `deflection` with every sample on the curve."""
        ...

    def surface(self, shape: Any, face: int) -> dict[str, Any] | None:
        """Face `face`'s analytic support surface, in the fields of a measurement signature
        (references/measurements.md), or None for a free-form face."""
        ...

    def fingerprint(self, shape: Any) -> str:
        """A digest of the shape's vertices and face kinds, for a solid that names no source file."""
        ...

    def tessellate(self, solid: Any, deflection: float) -> tuple[np.ndarray, np.ndarray]: ...


# --------------------------------------------------------------------------- OCP / pythonocc
class OCPBackend:
    """Open CASCADE via the OCP bindings (cadquery-ocp) or pythonocc's OCC.Core.

    `reader` lets you hand in the project's OWN loader -- e.g. a function that applies the
    project's unit handling and digest checks -- so the explainer measures exactly what the
    published records were built from. Without one, a plain STEP read is used.
    """

    def __init__(self, reader: Callable[[str | Path], Any] | None = None) -> None:
        try:
            from OCP.BRepExtrema import BRepExtrema_DistShapeShape          # noqa: F401
            from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform         # noqa: F401
            from OCP.gp import gp_Trsf, gp_Vec                              # noqa: F401
            self._ns = "OCP"
        except ImportError:  # pragma: no cover - depends on the host env
            try:
                from OCC.Core.BRepExtrema import BRepExtrema_DistShapeShape  # noqa: F401
                self._ns = "OCC.Core"
            except ImportError:
                refuse("DEPENDENCY_MISSING", STAGE, "No Open CASCADE binding is importable.",
                       "Install cadquery-ocp (OCP) or pythonocc-core, or pass a SolidBackend of your own. "
                       "Do not fall back to measuring a tessellated mesh.")
        self._reader = reader

    def _imp(self, mod: str, name: str):
        return getattr(__import__(f"{self._ns}.{mod}", fromlist=[name]), name)

    def _static(self, mod: str, cls: str, name: str):
        """A static method, under either binding's spelling (`Face_s` in OCP 7, `Face` in OCP 8)."""
        klass = self._imp(mod, cls)
        found = getattr(klass, f"{name}_s", None) or getattr(klass, name, None)
        if found is None:
            refuse("DEPENDENCY_VERSION", STAGE, f"{cls}.{name} is missing from this Open CASCADE binding.",
                   "Use cadquery-ocp 7.7 or newer, or pythonocc-core.")
        return found

    def _explore(self, shape, kind: str, cast: str) -> list:
        Explorer = self._imp("TopExp", "TopExp_Explorer")
        to = self._static("TopoDS", "TopoDS", cast)
        exp, out = Explorer(shape, self._imp("TopAbs", kind)), []
        while exp.More():
            out.append(to(exp.Current()))
            exp.Next()
        return out

    def _surface_type(self, face) -> str:
        kind = self._imp("BRepAdaptor", "BRepAdaptor_Surface")(face).GetType()
        return str(kind).rsplit(".", 1)[-1]

    @property
    def precision(self) -> float:
        return float(self._static("Precision", "Precision", "Confusion")())

    def load(self, path: str | Path):
        if self._reader is not None:
            r = self._reader(path)
            return getattr(r, "shape", r)
        STEPControl_Reader = self._imp("STEPControl", "STEPControl_Reader")
        IFSelect_RetDone = self._imp("IFSelect", "IFSelect_RetDone")
        rd = STEPControl_Reader()
        if rd.ReadFile(str(path)) != IFSelect_RetDone:
            _refuse(f"STEP read failed: {Path(path).name}", "check the path and that the file is a valid STEP part")
        rd.TransferRoots()
        return rd.OneShape()

    def solids(self, shape) -> list:
        """The solids of a shape in explorer order. A part may hold several solids, and a solid's
        own face order is not its part's: to measure faces the viewer binds, take the shapes from
        `parts`."""
        return self._explore(shape, "TopAbs_SOLID", "Solid")

    def parts(self, path: str | Path) -> list[Part]:
        """A STEP file's parts as robo-render converts it: one per part occurrence, in the order of
        the converted asset's occurrence nodes and named as they are, each placed in the file's
        frame and length unit (millimetres by default). A part's shape holds all its solids, so a
        face's index within it is the part-wide number the asset's TM_brep_faces carries."""
        try:
            Document = self._imp("TDocStd", "TDocStd_Document")
            Text = self._imp("TCollection", "TCollection_ExtendedString")
            Reader = self._imp("STEPCAFControl", "STEPCAFControl_Reader")
            Explorer = self._imp("XCAFPrs", "XCAFPrs_DocumentExplorer")
            flags = self._imp("XCAFPrs", "XCAFPrs_DocumentExplorerFlags_None")
            Name = self._imp("TDataStd", "TDataStd_Name")
            done = self._imp("IFSelect", "IFSelect_RetDone")
        except (ImportError, AttributeError):
            refuse("DEPENDENCY_VERSION", STAGE, "This Open CASCADE binding lacks the XCAF STEP reader that numbers a part's faces.",
                   "Use cadquery-ocp 7.7 or newer.")
        document = Document(Text("BinXCAF"))
        self._static("XCAFApp", "XCAFApp_Application", "GetApplication")().InitDocument(document)
        reader = Reader()
        reader.SetNameMode(True)
        if reader.ReadFile(str(path)) != done or not reader.Transfer(document):
            _refuse(f"STEP read failed: {Path(path).name}", "check the path and that the file is a valid STEP file")
        get_shape = self._static("XCAFDoc", "XCAFDoc_ShapeTool", "GetShape")
        name_id = self._static("TDataStd", "TDataStd_Name", "GetID")()

        def name(label) -> str | None:
            attribute = Name()
            if label.IsNull() or not label.FindAttribute(name_id, attribute):
                return None
            return attribute.Get().ToExtString() or None

        found = []
        explorer = Explorer(document, flags)
        while explorer.More():
            occurrence = explorer.Current()
            if not occurrence.IsAssembly:
                shape = get_shape(occurrence.RefLabel).Moved(occurrence.Location)
                found.append(Part(name(occurrence.Label) or name(occurrence.RefLabel), shape))
            explorer.Next()
        return found

    def translated(self, solid, delta):
        gp_Trsf = self._imp("gp", "gp_Trsf"); gp_Vec = self._imp("gp", "gp_Vec")
        BRepBuilderAPI_Transform = self._imp("BRepBuilderAPI", "BRepBuilderAPI_Transform")
        t = gp_Trsf(); t.SetTranslation(gp_Vec(*map(float, delta)))
        return BRepBuilderAPI_Transform(solid, t, True).Shape()

    def min_distance(self, a, b):
        E = self._imp("BRepExtrema", "BRepExtrema_DistShapeShape")
        e = E(a, b); e.Perform()
        p1, p2 = e.PointOnShape1(1), e.PointOnShape2(1)
        return e.Value(), (p1.X(), p1.Y(), p1.Z()), (p2.X(), p2.Y(), p2.Z())

    def closest(self, a, b) -> Closest:
        E = self._imp("BRepExtrema", "BRepExtrema_DistShapeShape")(a, b)
        if not E.IsDone() or E.NbSolution() < 1:
            _refuse("BRepExtrema found no distance between the two solids", "check both shapes loaded as non-empty solids")
        in_face = self._imp("BRepExtrema", "BRepExtrema_IsInFace")
        to_face = self._static("TopoDS", "TopoDS", "Face")
        faces = []
        for shape, kind, support in ((a, E.SupportTypeShape1(1), E.SupportOnShape1),
                                     (b, E.SupportTypeShape2(1), E.SupportOnShape2)):
            index = None
            if kind == in_face:
                face = to_face(support(1))
                index = next((i for i, f in enumerate(self._explore(shape, "TopAbs_FACE", "Face")) if f.IsSame(face)), None)
            faces.append(index)
        p, q = E.PointOnShape1(1), E.PointOnShape2(1)
        return Closest(float(E.Value()), ((p.X(), p.Y(), p.Z()), (q.X(), q.Y(), q.Z())), (faces[0], faces[1]))

    def common(self, a, b):
        """The intersection solid of two shapes (empty when they do not overlap)."""
        Common = self._imp("BRepAlgoAPI", "BRepAlgoAPI_Common")
        op = Common(a, b)
        if not op.IsDone():
            _refuse("the Boolean common of the two solids failed", "check both are closed solids; heal them before measuring")
        return op.Shape()

    def volume(self, shape) -> float:
        GProp = self._imp("GProp", "GProp_GProps")
        props = GProp()
        self._static("BRepGProp", "BRepGProp", "VolumeProperties")(shape, props)
        return props.Mass()

    def common_volume(self, a, b):
        return self.volume(self.common(a, b))

    def section(self, shape, origin, normal, deflection):
        gp_Pnt, gp_Dir, gp_Pln = (self._imp("gp", name) for name in ("gp_Pnt", "gp_Dir", "gp_Pln"))
        op = self._imp("BRepAlgoAPI", "BRepAlgoAPI_Section")(
            shape, gp_Pln(gp_Pnt(*map(float, origin)), gp_Dir(*map(float, normal))), False)
        op.Approximation(True)
        op.Build()
        if not op.IsDone():
            _refuse("the B-rep section failed", "check the solid is valid")
        Curve = self._imp("BRepAdaptor", "BRepAdaptor_Curve")
        Sampler = self._imp("GCPnts", "GCPnts_QuasiUniformDeflection")
        length_of = self._static("GCPnts", "GCPnts_AbscissaPoint", "Length")
        edges = []
        for edge in self._explore(op.Shape(), "TopAbs_EDGE", "Edge"):
            curve = Curve(edge)
            first, last = curve.FirstParameter(), curve.LastParameter()
            if str(curve.GetType()).rsplit(".", 1)[-1] == "GeomAbs_Line":
                points = [_xyz(curve.Value(first)), _xyz(curve.Value(last))]
            else:
                sampler = Sampler(curve, deflection, first, last)
                if not sampler.IsDone():
                    _refuse("a curved section edge could not be sampled", "loosen the deflection")
                points = [_xyz(sampler.Value(i)) for i in range(1, sampler.NbPoints() + 1)]
            edges.append((np.asarray(points, float), float(length_of(curve))))
        return edges

    def surface(self, shape, face):
        face = self._explore(shape, "TopAbs_FACE", "Face")[face]
        surface = self._imp("BRepAdaptor", "BRepAdaptor_Surface")(face)
        kind = self._surface_type(face)
        direction = lambda d: [d.X(), d.Y(), d.Z()]  # noqa: E731
        if kind == "GeomAbs_Plane":
            plane = surface.Plane()
            return {"type": "plane", "origin": _xyz(plane.Location()), "normal": direction(plane.Axis().Direction())}
        if kind == "GeomAbs_Cylinder":
            c = surface.Cylinder()
            return {"type": "cylinder", "origin": _xyz(c.Axis().Location()), "axis": direction(c.Axis().Direction()),
                    "radius": c.Radius()}
        if kind == "GeomAbs_Cone":
            c = surface.Cone()
            return {"type": "cone", "apex": _xyz(c.Apex()), "axis": direction(c.Axis().Direction()), "semiAngle": c.SemiAngle()}
        if kind == "GeomAbs_Sphere":
            s = surface.Sphere()
            return {"type": "sphere", "center": _xyz(s.Location()), "radius": s.Radius()}
        if kind == "GeomAbs_Torus":
            t = surface.Torus()
            return {"type": "torus", "center": _xyz(t.Location()), "axis": direction(t.Axis().Direction()),
                    "majorRadius": t.MajorRadius(), "minorRadius": t.MinorRadius()}
        return None

    def fingerprint(self, shape) -> str:
        pnt = self._static("BRep", "BRep_Tool", "Pnt")
        vertices = [[round(c, 9) + 0.0 for c in (p.X(), p.Y(), p.Z())]
                    for p in (pnt(v) for v in self._explore(shape, "TopAbs_VERTEX", "Vertex"))]
        kinds = [self._surface_type(f) for f in self._explore(shape, "TopAbs_FACE", "Face")]
        return _contract.combined_digest([json.dumps(vertices), json.dumps(kinds)])

    def tessellate(self, solid, deflection: float):
        """Triangles for DRAWING ONLY. Never measure these."""
        Mesh = self._imp("BRepMesh", "BRepMesh_IncrementalMesh")
        TopExp_Explorer = self._imp("TopExp", "TopExp_Explorer")
        TopAbs_FACE = self._imp("TopAbs", "TopAbs_FACE")
        to_face = self._static("TopoDS", "TopoDS", "Face")
        triangulation = self._static("BRep", "BRep_Tool", "Triangulation")
        TopLoc_Location = self._imp("TopLoc", "TopLoc_Location")
        REVERSED = self._imp("TopAbs", "TopAbs_REVERSED")

        Mesh(solid, deflection, False, 0.35, True)
        verts: list[tuple] = []
        tris: list[tuple] = []
        exp = TopExp_Explorer(solid, TopAbs_FACE)
        while exp.More():
            face = to_face(exp.Current())
            loc = TopLoc_Location()
            tri = triangulation(face, loc)
            if tri is not None:
                trsf = loc.Transformation()
                base = len(verts)
                for i in range(1, tri.NbNodes() + 1):
                    p = tri.Node(i).Transformed(trsf)
                    verts.append((p.X(), p.Y(), p.Z()))
                reversed_face = face.Orientation() == REVERSED
                for i in range(1, tri.NbTriangles() + 1):
                    a, b, c = tri.Triangle(i).Get()
                    if reversed_face:
                        a, c = c, a
                    tris.append((base + a - 1, base + b - 1, base + c - 1))
            exp.Next()
        return np.asarray(verts, float), np.asarray(tris, np.int64)


def _xyz(p) -> list[float]:
    return [p.X(), p.Y(), p.Z()]


# --------------------------------------------------------------------------- exact queries
@dataclass
class FreePlay:
    """How far a part may travel along one direction before it touches something.

    `monotonic` is the honest part. Quoting a first-contact distance implicitly claims that once
    the parts touch they stay touching. Real assemblies break that: a part clears one feature,
    fouls a second, clears again. When that happens `monotonic` is False and `distance` is only
    the first of several transitions -- report the direction as unresolved rather than quoting
    it. `trustworthy()` is the one predicate a caller should gate on.

    `distance is None` means no contact was found within the search limit AT THE SAMPLING
    RESOLUTION. That is not a proof of no contact; a feature narrower than the sample spacing
    can be stepped over.
    """

    direction: tuple[float, float, float]
    distance: float | None
    monotonic: bool
    tolerance: float

    def trustworthy(self) -> bool:
        return self.distance is not None and self.monotonic


def free_play(backend: SolidBackend, fixed, mover, direction: Sequence[float], *,
              limit: float, tolerance: float = 5e-8, samples: int = 24) -> FreePlay:
    """First contact along `direction`, found by SAMPLING then bisecting.

    Sampling first is not belt-and-braces, it is required. The obvious implementation --
    "is it clear at the far end? then there is no contact" -- is itself a monotonicity
    assumption, and it fails silently in the worst direction: a part that fouls a feature
    mid-travel and clears again beyond it gets reported as having NO contact at all.

    So: walk the ray, bracket the FIRST sample that collides, bisect inside that bracket, then
    look past it. Anything clear beyond first contact means the profile is not monotonic and the
    distance should be reported as unresolved rather than quoted.

    `limit` bounds the search and `samples` sets the resolution of the walk; a feature narrower
    than limit/samples can still be stepped over, so choose samples with the geometry in mind.
    Only `translated` and `min_distance` of the backend are used.
    """
    d = np.asarray(direction, float)
    n = np.linalg.norm(d)
    if n == 0:
        _refuse("free_play direction is the zero vector", "pass a nonzero direction")
    d = d / n

    def clear(t: float) -> bool:
        return backend.min_distance(fixed, backend.translated(mover, d * t))[0] > 0

    ts = np.linspace(0.0, limit, samples + 1)
    states = [clear(float(t)) for t in ts]

    if not states[0]:
        return FreePlay(tuple(d), 0.0, True, tolerance)   # already touching at rest

    first = next((i for i, ok in enumerate(states) if not ok), None)
    if first is None:
        # nothing found at this resolution. NOT proof of no contact -- say so by refusing to
        # claim monotonicity for a ray we only sampled.
        return FreePlay(tuple(d), None, True, tolerance)

    lo, hi = float(ts[first - 1]), float(ts[first])
    while hi - lo > tolerance:
        mid = 0.5 * (lo + hi)
        if clear(mid):
            lo = mid
        else:
            hi = mid

    monotonic = not any(states[first:])
    return FreePlay(tuple(d), lo, monotonic, tolerance)


def free_play_sweep(backend: SolidBackend, fixed, mover, *, plane: str = "xz",
                    step_deg: float = 10.0, limit: float, tolerance: float = 5e-8
                    ) -> list[FreePlay]:
    """Free play all the way round a plane. Use it to CHECK an analytic constraint model.

    The model is what you draw; the sweep is what tells you the model is right. Expect a few
    directions to come back non-monotonic on real geometry -- that is information, not noise,
    and the page should say how many rather than hiding them.
    """
    axes = {"xy": (0, 1), "xz": (0, 2), "yz": (1, 2)}
    if plane not in axes:
        _refuse(f"unknown plane {plane!r}", "use one of xy, xz, yz")
    i, j = axes[plane]
    out = []
    for deg in np.arange(0.0, 360.0, step_deg):
        a = np.radians(deg)
        v = [0.0, 0.0, 0.0]
        v[i], v[j] = float(np.cos(a)), float(np.sin(a))
        out.append(free_play(backend, fixed, mover, v, limit=limit, tolerance=tolerance))
    return out


# --------------------------------------------------------------------------- drawing meshes
@dataclass
class Placed:
    """A tessellated part at a world pose. Drawing data only."""
    key: str
    verts: np.ndarray
    tris: np.ndarray
    colour_role: str = "fixed"

    def moved(self, delta: Sequence[float]) -> "Placed":
        return Placed(self.key, self.verts + np.asarray(delta, float), self.tris,
                      self.colour_role)


def tessellate_at(backend: SolidBackend, solid, *, key: str, deflection: float,
                  offset: Sequence[float] = (0, 0, 0), colour_role: str = "fixed") -> Placed:
    v, t = backend.tessellate(solid, deflection)
    if len(t) == 0:
        _refuse(f"{key}: tessellation produced no triangles", "check the solid loaded correctly, or loosen the deflection")
    return Placed(key, v + np.asarray(offset, float), t, colour_role)


def _plane_normal(normal: Sequence[float]) -> np.ndarray:
    """A cut plane's normal, made unit; the one check every cut makes."""
    n = np.asarray(normal, float)
    length = float(np.linalg.norm(n)) if n.shape == (3,) else 0.0
    if n.shape != (3,) or not np.isfinite(length) or length == 0:
        _refuse("section normal must be a finite, nonzero 3-vector", "pass the cut plane's normal, e.g. (0, 1, 0)")
    return n / length


def _basis(n: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    first, second = sorted(sorted(range(3), key=lambda k: (abs(n[k]), k))[:2])
    axes = np.eye(3)
    u = axes[first] - np.dot(axes[first], n) * n
    u /= np.linalg.norm(u)
    v = axes[second] - np.dot(axes[second], n) * n - np.dot(axes[second], u) * u
    v /= np.linalg.norm(v)
    return u, v


def section_basis(normal: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    """The in-plane axes (u, v) that `section` reports coordinates along.

    Built from the two world axes least aligned with the normal, in x, y, z order, made
    orthonormal inside the plane. For an axis-aligned normal they are the two remaining world
    axes, so a cut normal to y reads as (x, z), normal to z as (x, y), normal to x as (y, z).
    """
    return _basis(_plane_normal(normal))


def _join(lines: Sequence[Any], tolerance: float) -> list[np.ndarray]:
    """Join polylines that share endpoints (within `tolerance`) into the longest runs; a closed
    run repeats its first point at the end. A cut segment is a two-point polyline."""
    key = lambda p: tuple(np.round(np.asarray(p, float) / tolerance).astype(np.int64))  # noqa: E731
    ends: dict[tuple, list[tuple[int, bool]]] = {}
    for index, line in enumerate(lines):
        ends.setdefault(key(line[0]), []).append((index, True))
        ends.setdefault(key(line[-1]), []).append((index, False))
    used = [False] * len(lines)
    out = []
    for index, line in enumerate(lines):
        if used[index]:
            continue
        used[index] = True
        run = deque(np.asarray(line, float))
        for forward in (True, False):
            while True:
                here = run[-1] if forward else run[0]
                hit = next(((j, start) for j, start in ends.get(key(here), []) if not used[j]), None)
                if hit is None:
                    break
                j, start = hit
                used[j] = True
                piece = np.asarray(lines[j], float)
                piece = piece if start == forward else piece[::-1]
                if forward:
                    run.extend(piece[1:])
                else:
                    run.extendleft(piece[:-1][::-1])
        chain = np.asarray(run)
        if len(chain) > 2 and key(chain[0]) == key(chain[-1]):
            chain[-1] = chain[0]
        out.append(chain)
    return out


def _mesh_cut(placed: Placed, origin: Sequence[float], n: np.ndarray) -> tuple[np.ndarray, list[np.ndarray]]:
    """The cut of a drawing mesh by the plane through `origin` with unit normal `n`: its segments
    and their joined loops (in the mesh's coordinates)."""
    try:
        from trimesh import Trimesh
        from trimesh.intersections import mesh_plane
    except ImportError:
        refuse("DEPENDENCY_MISSING", STAGE, "trimesh is required for planar sections.", "pip install trimesh")
    m = Trimesh(vertices=placed.verts, faces=placed.tris, process=False)
    segments = np.asarray(mesh_plane(m, plane_normal=n, plane_origin=list(origin)))
    if len(segments) == 0:
        return segments, []
    scale = float(np.ptp(placed.verts, axis=0).max()) or 1.0
    return segments, _join(list(segments), scale * 1e-9)


def section(placed: Placed, *, origin: Sequence[float], normal: Sequence[float]
            ) -> list[np.ndarray]:
    """Planar section of the drawing MESH, as 2-D loops in the cut plane. Basis: mesh.

    This is a true cut of the tessellation, not a hand-drawn schematic -- so it shows the real
    internal features (a bore appears as a genuine void). It is drawing-accurate, bounded by the
    tessellation deflection; do not dimension anything off it that you have not also measured.
    `exact_section` cuts the B-rep itself; `mesh_section` records this cut as a measurement
    labelled with its mesh basis.

    Each loop is an (N, 2) array of coordinates along `section_basis(normal)`, measured from the
    world origin; a closed loop repeats its first point at the end. Any normal works, tilted ones
    included. Needs trimesh, but not scipy.
    """
    n = _plane_normal(normal)
    u, v = _basis(n)
    _, loops = _mesh_cut(placed, origin, n)
    return [np.column_stack([loop @ u, loop @ v]) for loop in loops]


# --------------------------------------------------------------------------- measurement producers
# Each producer runs ONE query and returns a `Measured`: the value in SI units and a measurement
# whose drawing sits in the viewer's normalized world. `FactSheet.record` turns it into a fact and
# its measurement together. Values stay physical (source units times the unit scale); a pose's
# uniform scale changes the drawing only.

@dataclass(frozen=True)
class Frame:
    """How the solids' coordinates map into the viewer's world: the asset's source units and up
    axis, as the scene spec declares them, and its pose. All subjects of one measurement share it.

    For a STEP read through OCP the units are the reader's (millimetres by default); the viewer
    converts the same file to metres, and identity resolution checks the two agree.
    """

    units: str = "m"
    up_axis: str = "Y"
    pose: dict | None = None

    @property
    def matrix(self) -> np.ndarray:
        return np.asarray(_contract.frame_matrix(self.units, self.up_axis, self.pose), float)

    @property
    def unit_m(self) -> float:
        """Metres per source unit (`validity.unitScales`)."""
        return _contract.unit_factor("length", self.units)

    @property
    def placement(self) -> list[float]:
        """Where the solids' frame sits in the world, independent of units (`validity.placements`)."""
        return _contract.placement(self.up_axis, self.pose)

    def world(self, points: Any) -> np.ndarray:
        m = self.matrix
        return np.atleast_2d(np.asarray(points, float)) @ m[:3, :3].T + m[:3, 3]

    def direction(self, vector: Any) -> list[float]:
        d = self.matrix[:3, :3] @ np.asarray(vector, float)
        return (d / np.linalg.norm(d)).tolist()

    def length(self, value: float) -> float:
        """A source length as drawn in the world."""
        return float(value) * _contract.linear_scale(self.matrix.tolist(), what="The measurement frame")

    def signature(self, surface: dict[str, Any]) -> dict[str, Any]:
        """A face's analytic surface (source coordinates) as a measurement signature in the world."""
        out: dict[str, Any] = {"type": surface["type"]}
        for key, value in surface.items():
            if key in ("origin", "apex", "center"):
                out[key] = self.world(value)[0].tolist()
            elif key in ("normal", "axis"):
                out[key] = self.direction(value)
            elif key in ("radius", "majorRadius", "minorRadius"):
                out[key] = self.length(value)
            elif key == "semiAngle":
                out[key] = value
        return out


@dataclass(frozen=True)
class Subject:
    """What a measured solid IS in the viewer: an asset id of the scene spec and, for a GLB or STEP
    asset, optionally one occurrence (`node`, a GLB node name) and GLB `mesh`/`primitive`
    indices. Pass each part's whole shape with its subject (`OCPBackend.parts`), so a face's index
    within it is the index the converted asset carries. `source` names the file the solid was read from; only
    its digest is recorded. `faces=False` measures the part as a whole: the producers then record
    no face for it, so the subject binds to its occurrence (an asset without face identity, such
    as a mesh, needs this; the build refuses a face it cannot bind).
    """

    asset: str
    node: str | None = None
    mesh: int | None = None
    primitive: int | None = None
    source: str | Path | None = None
    faces: bool = True

    def reference(self) -> dict[str, Any]:
        out: dict[str, Any] = {"asset": self.asset}
        for key in ("node", "mesh", "primitive"):
            if getattr(self, key) is not None:
                out[key] = getattr(self, key)
        return out


def _exact(backend: Any) -> SolidBackend:
    if not isinstance(backend, SolidBackend):
        _refuse("exact measurements need a SolidBackend (closest, common, volume, section, surface, fingerprint)",
                "pass geometry.OCPBackend(); a mesh basis is mesh_section's job")
    return backend


def _reference(backend: SolidBackend, shape, subject: Subject) -> dict[str, Any]:
    """The subject's reference with its geometry digest: the source file's when the subject names
    one, else the backend's fingerprint of the solid."""
    digest = (_contract.digest_bytes(Path(subject.source).read_bytes()) if subject.source is not None
              else backend.fingerprint(shape))
    return {**subject.reference(), "geometryDigest": digest}


def _validity(subjects: list[dict[str, Any]], frame: Frame) -> dict[str, Any]:
    return {"geometryDigest": _contract.combined_digest([s["geometryDigest"] for s in subjects]),
            "placements": [frame.placement for _ in subjects],
            "unitScales": [frame.unit_m for _ in subjects]}


def _brep_quality(backend: SolidBackend, frame: Frame, method: str) -> dict[str, Any]:
    return {"basis": "brep", "method": method, "toleranceM": backend.precision * frame.unit_m,
            "assertion": "measured"}


def exact_distance(backend: SolidBackend, a, b, *, frame: Frame, subjects: Sequence[Subject],
                   drawing: str = "dimension") -> Measured:
    """Minimum distance between two solids on the B-rep, with its witness points.

    Where the closest point lies inside a face, that face's index within its solid and its
    analytic signature join the subject, so the viewer can bind the dimension to the faces it
    spans. A closest point on an edge or vertex binds to the occurrence only.
    """
    backend = _exact(backend)
    if len(subjects) != 2:
        _refuse("a minimum distance has exactly two subjects", "pass (Subject, Subject)")
    closest = backend.closest(a, b)
    refs = []
    for shape, subject, face in zip((a, b), subjects, closest.faces):
        ref = _reference(backend, shape, subject)
        if face is not None and subject.faces:
            ref["face"] = face
            surface = backend.surface(shape, face)
            if surface is not None:
                ref["signature"] = frame.signature(surface)
        refs.append(ref)
    measurement = Measurement(
        id="", fact="", operation="minimum-distance",
        quality=_brep_quality(backend, frame, "OCP BRepExtrema_DistShapeShape"),
        subjects=refs, validity=_validity(refs, frame),
        drawing={"kind": drawing, "frame": "normalized-world", "witnesses": frame.world(closest.points).tolist()})
    return Measured(closest.distance * frame.unit_m, "length", measurement)


def exact_overlap(backend: SolidBackend, a, b, *, frame: Frame, subjects: Sequence[Subject],
                  deflection: float, rgba: Sequence[float] = (0.86, 0.16, 0.26, 0.6)) -> Measured:
    """Interference volume of two solids on the B-rep; the intersection solid itself becomes the
    drawing, tessellated at `deflection` (source units) into a GLB in the normalized world."""
    backend = _exact(backend)
    common = backend.common(a, b)
    volume = backend.volume(common)
    if volume <= backend.precision ** 3:
        _refuse("the two solids do not overlap", "measure the gap with exact_distance instead")
    verts, tris = backend.tessellate(common, deflection)
    if len(tris) == 0:
        _refuse("the overlap solid produced no triangles", "loosen the deflection")
    refs = [_reference(backend, shape, subject) for shape, subject in zip((a, b), subjects)]
    measurement = Measurement(
        id="", fact="", operation="common-volume",
        quality=_brep_quality(backend, frame, "OCP BRepAlgoAPI_Common, BRepGProp volume"),
        subjects=refs, validity=_validity(refs, frame),
        drawing={"kind": "overlap-region", "frame": "normalized-world", "deflectionM": deflection * frame.unit_m},
        resource=mesh_glb(frame.world(verts), tris, rgba=rgba, name="overlap"))
    return Measured(volume * frame.unit_m ** 3, "volume", measurement)


def exact_section(backend: SolidBackend, shape, *, origin: Sequence[float], normal: Sequence[float],
                  frame: Frame, subject: Subject, deflection: float) -> Measured:
    """A planar section of the B-rep: the cut's outline as polylines in the normalized world.

    Straight section edges are exact (their two ends); curved ones are sampled at `deflection`
    (source units), recorded as the drawing's deflection. The value is the outline's exact
    length.
    """
    backend = _exact(backend)
    n = _plane_normal(normal)
    edges = backend.section(shape, origin, n, deflection)
    if not edges:
        _refuse("the plane does not cut the solid", "move the plane through the part")
    lines = [points for points, _ in edges]
    size = float(np.ptp(np.vstack(lines), axis=0).max()) or 1.0
    ref = _reference(backend, shape, subject)
    measurement = Measurement(
        id="", fact="", operation="section",
        quality=_brep_quality(backend, frame, "OCP BRepAlgoAPI_Section"),
        subjects=[ref], validity=_validity([ref], frame),
        drawing={"kind": "section-polyline", "frame": "normalized-world",
                 "polylines": [frame.world(line).tolist() for line in _join(lines, size * 1e-9)],
                 "plane": {"origin": frame.world(origin)[0].tolist(), "normal": frame.direction(n)},
                 "deflectionM": deflection * frame.unit_m})
    return Measured(sum(length for _, length in edges) * frame.unit_m, "length", measurement)


def mesh_section(placed: Placed, *, origin: Sequence[float], normal: Sequence[float], frame: Frame,
                 subject: Subject, deflection: float) -> Measured:
    """`section` recorded as a measurement whose basis says what it is: a cut of a tessellation.

    `deflection` is the tessellation's (source units); it becomes both the drawing's deflection
    and the tolerance, since no point of a mesh cut is better than the mesh. The value is the
    outline's length on the mesh.
    """
    n = _plane_normal(normal)
    segments, loops = _mesh_cut(placed, origin, n)
    if not loops:
        _refuse("the plane does not cut the mesh", "move the plane through the part")
    digest = _contract.combined_digest([_contract.digest_bytes(np.round(placed.verts, 9).tobytes()),
                                        _contract.digest_bytes(np.asarray(placed.tris, np.int64).tobytes())])
    ref = {**subject.reference(), "geometryDigest": digest}
    measurement = Measurement(
        id="", fact="", operation="section",
        quality={"basis": "mesh", "method": "trimesh mesh_plane on the drawing tessellation",
                 "toleranceM": deflection * frame.unit_m, "assertion": "measured"},
        subjects=[ref], validity=_validity([ref], frame),
        drawing={"kind": "section-polyline", "frame": "normalized-world",
                 "polylines": [frame.world(loop).tolist() for loop in loops],
                 "plane": {"origin": frame.world(origin)[0].tolist(), "normal": frame.direction(n)},
                 "deflectionM": deflection * frame.unit_m})
    total = float(np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1).sum())
    return Measured(total * frame.unit_m, "length", measurement)


