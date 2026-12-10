"""STEP files for the STEP adapter's tests, written through OCP's XCAF writer.

`write_multibody_step` is the case face identity has to survive: an assembly of several bodies,
one drawn in two colours (two primitives), one instanced twice, one curved all over.

Reference: https://dev.opencascade.org/doc/overview/html/occt_user_guides__xde.html
"""

from __future__ import annotations

from pathlib import Path

# The housing's face that is painted red: its +Z face, in TopExp_Explorer order.
HOUSING_RED_FACE = 5
HOUSING_RED = (1.0, 0.0, 0.0)
HOUSING_GREY = (0.5, 0.5, 0.5)


def _ocp():
    from OCP import (BRepPrimAPI, IFSelect, Quantity, STEPCAFControl, STEPControl, TCollection, TDataStd,
                     TDocStd, TopAbs, TopExp, TopLoc, XCAFApp, XCAFDoc, gp)
    from OCP.Message import Message, Message_PrinterOStream

    # The writer's transfer statistics on stdout would bury the test runner's summary.
    Message.DefaultMessenger_s().RemovePrinters(Message_PrinterOStream.get_type_descriptor_s())
    return (BRepPrimAPI, IFSelect, Quantity, STEPCAFControl, STEPControl, TCollection, TDataStd, TDocStd,
            TopAbs, TopExp, TopLoc, XCAFApp, XCAFDoc, gp)


def _faces(TopExp, TopAbs, shape) -> list:
    explorer, faces = TopExp.TopExp_Explorer(shape, TopAbs.TopAbs_FACE), []
    while explorer.More():
        faces.append(explorer.Current())
        explorer.Next()
    return faces


def _write(document, path: Path) -> Path:
    _, IFSelect, _, STEPCAFControl, STEPControl, *_ = _ocp()
    writer = STEPCAFControl.STEPCAFControl_Writer()
    writer.SetColorMode(True)
    writer.SetNameMode(True)
    if not writer.Transfer(document, STEPControl.STEPControl_AsIs) or writer.Write(str(path)) != IFSelect.IFSelect_RetDone:
        raise RuntimeError(f"could not write {path}")
    return path


def _document():
    (_, _, _, _, _, TCollection, _, TDocStd, _, _, _, XCAFApp, XCAFDoc, _) = _ocp()
    document = TDocStd.TDocStd_Document(TCollection.TCollection_ExtendedString("BinXCAF"))
    XCAFApp.XCAFApp_Application.GetApplication_s().InitDocument(document)
    return (document, XCAFDoc.XCAFDoc_DocumentTool.ShapeTool_s(document.Main()),
            XCAFDoc.XCAFDoc_DocumentTool.ColorTool_s(document.Main()))


def _named(label, name: str):
    (_, _, _, _, _, TCollection, TDataStd, *_) = _ocp()
    TDataStd.TDataStd_Name.Set_s(label, TCollection.TCollection_ExtendedString(name))
    return label


def write_box_step(path: Path, extents_mm: tuple[float, float, float], name: str = "block") -> Path:
    """One box part, `extents_mm` along X, Y and Z, with a corner at the origin."""
    BRepPrimAPI = _ocp()[0]
    document, shapes, _ = _document()
    box = BRepPrimAPI.BRepPrimAPI_MakeBox(*extents_mm).Shape()
    _named(shapes.AddShape(box, False), name)
    return _write(document, path)


def write_multibody_step(path: Path) -> Path:
    """Assembly `rig`: a 40 x 30 x 20 mm `housing` (grey, its +Z face red), a `pin` cylinder
    (r 5, h 30) placed twice, and a `ball` sphere (r 8); every occurrence named."""
    (BRepPrimAPI, _, Quantity, _, _, _, _, _, TopAbs, TopExp, TopLoc, _, XCAFDoc, gp) = _ocp()
    document, shapes, colours = _document()

    def colour(rgb):
        return Quantity.Quantity_Color(*rgb, Quantity.Quantity_TOC_RGB)

    housing = BRepPrimAPI.BRepPrimAPI_MakeBox(40.0, 30.0, 20.0).Shape()
    pin = BRepPrimAPI.BRepPrimAPI_MakeCylinder(5.0, 30.0).Shape()
    ball = BRepPrimAPI.BRepPrimAPI_MakeSphere(8.0).Shape()
    housing_label = _named(shapes.AddShape(housing, False), "housing")
    colours.SetColor(housing_label, colour(HOUSING_GREY), XCAFDoc.XCAFDoc_ColorSurf)
    red = shapes.AddSubShape(housing_label, _faces(TopExp, TopAbs, housing)[HOUSING_RED_FACE])
    colours.SetColor(red, colour(HOUSING_RED), XCAFDoc.XCAFDoc_ColorSurf)
    pin_label = _named(shapes.AddShape(pin, False), "pin")
    ball_label = _named(shapes.AddShape(ball, False), "ball")

    rig = _named(shapes.NewShape(), "rig")

    def place(part, name: str, x: float, y: float, z: float) -> None:
        trsf = gp.gp_Trsf()
        trsf.SetTranslation(gp.gp_Vec(x, y, z))
        _named(shapes.AddComponent(rig, part, TopLoc.TopLoc_Location(trsf)), name)

    place(housing_label, "housing-1", 0, 0, 0)
    place(pin_label, "pin-left", 10, 15, 20)
    place(pin_label, "pin-right", 30, 15, 20)
    place(ball_label, "ball-1", 20, 15, 70)
    shapes.UpdateAssemblies()
    return _write(document, path)


def write_sphere_step(path: Path, radius_mm: float) -> Path:
    """One sphere part of `radius_mm`, centred on the origin."""
    BRepPrimAPI = _ocp()[0]
    document, shapes, _ = _document()
    _named(shapes.AddShape(BRepPrimAPI.BRepPrimAPI_MakeSphere(radius_mm).Shape(), False), "ball")
    return _write(document, path)


def write_two_solid_step(path: Path) -> Path:
    """Assembly `pair`: a part `twin` of two solids (a 10 mm cube at the origin, then a cylinder
    r 4, h 10 on the axis x 30, y 5), and a part `post` (a 4 mm cube 3 mm beyond the cylinder in +Y), each placed
    once as `twin-1` and `post-1`. The cylinder is the twin's second solid, so its faces are the
    part's faces 6, 7 and 8."""
    (BRepPrimAPI, _, _, _, _, _, _, _, _, _, TopLoc, _, _, gp) = _ocp()
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound

    document, shapes, _ = _document()
    compound, builder = TopoDS_Compound(), BRep_Builder()
    builder.MakeCompound(compound)
    builder.Add(compound, BRepPrimAPI.BRepPrimAPI_MakeBox(10.0, 10.0, 10.0).Shape())
    builder.Add(compound, BRepPrimAPI.BRepPrimAPI_MakeCylinder(
        gp.gp_Ax2(gp.gp_Pnt(30.0, 5.0, 0.0), gp.gp_Dir(0.0, 0.0, 1.0)), 4.0, 10.0).Shape())
    twin = _named(shapes.AddShape(compound, False), "twin")
    post = _named(shapes.AddShape(BRepPrimAPI.BRepPrimAPI_MakeBox(gp.gp_Pnt(28.0, 12.0, 3.0), 4.0, 4.0, 4.0).Shape(), False), "post")
    pair = _named(shapes.NewShape(), "pair")
    _named(shapes.AddComponent(pair, twin, TopLoc.TopLoc_Location()), "twin-1")
    _named(shapes.AddComponent(pair, post, TopLoc.TopLoc_Location()), "post-1")
    shapes.UpdateAssemblies()
    return _write(document, path)


def _surface_distance(record: dict, points):
    """How far each point lies from a TM_brep_faces analytic face (planes: also outside its extents)."""
    import numpy as np

    kind = record["type"]
    if kind == "plane":
        origin, normal, x_dir = (np.asarray(record[key]) for key in ("origin", "normal", "x_dir"))
        offset = points - origin
        u, v = offset @ x_dir, offset @ np.cross(normal, x_dir)
        (u0, u1), (v0, v1) = record["extent_x"], record["extent_y"]
        outside = np.maximum.reduce([u0 - u, u - u1, v0 - v, v - v1, np.zeros(len(points))])
        return np.maximum(np.abs(offset @ normal), outside)
    if kind == "sphere":
        return np.abs(np.linalg.norm(points - np.asarray(record["center"]), axis=1) - record["radius"])
    axis = np.asarray(record["axis"])
    base = np.asarray(record.get("origin") or record.get("apex") or record.get("center"))
    offset = points - base
    height = offset @ axis
    radial = np.linalg.norm(offset - np.outer(height, axis), axis=1)
    if kind == "cylinder":
        return np.abs(radial - record["radius"])
    if kind == "cone":
        return np.abs(radial * np.cos(record["semi_angle"]) - np.abs(height) * np.sin(record["semi_angle"]))
    if kind == "torus":
        major, minor = record["major_radius"], record["minor_radius"]
        # A spindle torus (minor > major) also passes its axis: its far sheet is the circle at -major.
        return np.minimum(np.abs(np.hypot(radial - major, height) - minor),
                          np.abs(np.hypot(radial + major, height) - minor))
    raise ValueError(f"unknown analytic face type {kind!r}")


def faces_off_their_surfaces(path: Path, tolerance: float = 1e-5) -> tuple[int, list[str]]:
    """Check every triangle of a GLB against the analytic face its TM_brep_faces names.

    Returns the number of triangles checked (those on an analytic face) and, for every face one
    of whose triangle corners lies more than `tolerance` metres off that face, a line naming it.
    """
    import numpy as np

    import glb

    parsed = glb.read(Path(path))
    checked, off = 0, []
    for mesh_index, mesh in enumerate(parsed.document["meshes"]):
        for primitive_index, primitive in enumerate(mesh["primitives"]):
            extension = primitive["extensions"]["TM_brep_faces"]
            points = np.asarray(glb.accessor(parsed, primitive["attributes"]["POSITION"]), float)
            triangles = np.asarray(glb.accessor(parsed, primitive["indices"])).reshape(-1, 3)
            faces = np.asarray(glb.accessor(parsed, extension["faceIndices"]))
            for face in np.unique(faces):
                record = extension["faces"][face]
                if record is None:
                    continue
                mine = faces == face
                checked += int(mine.sum())
                worst = float(_surface_distance(record, points[triangles[mine].reshape(-1)]).max())
                if worst > tolerance:
                    off.append(f"mesh {mesh_index} primitive {primitive_index} face {face} ({record['type']}): {worst:.3g} m")
    return checked, off
