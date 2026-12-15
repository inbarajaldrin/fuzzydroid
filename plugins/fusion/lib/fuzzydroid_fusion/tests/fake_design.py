"""A small stand-in for the parts of Fusion's design API the fingerprint reads.

Collections expose `count` and `item(i)` like Fusion's. View state (camera,
visibility, selection, appearance) lives on the objects too, so tests can
change it and show the fingerprint ignores it.
"""
import itertools
from types import SimpleNamespace

_ids = itertools.count(1)


class Coll:
    def __init__(self, items=()):
        self.items = list(items)

    @property
    def count(self):
        return len(self.items)

    def item(self, i):
        return self.items[i]


def _p(x, y, z):
    return SimpleNamespace(x=x, y=y, z=z)


class Body:
    def __init__(self, name, volume, size=1.0):
        self.name = name
        self.volume = volume
        self.area = 6 * size * size
        self.boundingBox = SimpleNamespace(minPoint=_p(0, 0, 0), maxPoint=_p(size, size, size))
        self.faces = Coll([None] * 6)
        self.edges = Coll([None] * 12)
        self.isLightBulbOn = True
        self.appearance = "Steel - Satin"


class Matrix:
    def __init__(self, tx=0.0):
        self.tx = tx

    def asArray(self):
        return [1, 0, 0, self.tx, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]


class FakeDesign:
    designType = 1  # parametric

    def __init__(self):
        self.timeline = Coll()
        self.timeline.markerPosition = 0
        self.userParameters = Coll([SimpleNamespace(name="width", expression="20 mm", value=2.0)])
        body = Body("base", volume=8.0, size=2.0)
        self.root = SimpleNamespace(
            name="root", bRepBodies=Coll([body]),
            sketches=Coll([SimpleNamespace(name="Sketch1", sketchCurves=Coll([None] * 4),
                                           sketchDimensions=Coll([SimpleNamespace(
                                               parameter=SimpleNamespace(value=2.0), value=2.0)]))]),
            allOccurrences=Coll())
        self.allComponents = Coll([self.root])
        self.rootComponent = self.root
        self._add_feature("Sketch1", "adsk::fusion::Sketch")
        self._add_feature("Extrude1", "adsk::fusion::ExtrudeFeature")

    def _add_feature(self, name, kind):
        self.timeline.items.append(SimpleNamespace(name=name, entity=SimpleNamespace(objectType=kind),
                                                   healthState=0, isSuppressed=False))
        self.timeline.markerPosition = len(self.timeline.items)

    def add_body(self, name, volume):
        self._add_feature(f"Extrude{len(self.timeline.items)}", "adsk::fusion::ExtrudeFeature")
        self.root.bRepBodies.items.append(Body(name, volume))

    def set_parameter(self, name, expression, value):
        for p in self.userParameters.items:
            if p.name == name:
                p.expression, p.value = expression, value

    def hide_body(self, i=0):
        self.root.bRepBodies.items[i].isLightBulbOn = False

    def recolour_body(self, i=0):
        self.root.bRepBodies.items[i].appearance = "Paint - Enamel Glossy (Red)"


class FakeDoc:
    def __init__(self, name, design=None, modified=False, saved=True):
        self.name = name
        self.design = design
        self.isModified = modified
        self.isSaved = saved
        self.isActive = False  # the fake app sets it for its active document
        self.creationId = f"creation-{next(_ids):04d}"
        self.camera = SimpleNamespace(eye=(10, 10, 10))
        self.closed = False
        self.saves = []  # what save() and saveAs() were asked to do
        self.products = SimpleNamespace(
            itemByProductType=lambda t: design if t == "DesignProductType" else None)

    def pan(self):
        """A camera move: Fusion marks the document modified; the model is the same."""
        self.camera = SimpleNamespace(eye=(12, 9, 10))
        self.isModified = True

    def edit(self):
        self.isModified = True

    def close(self, save):
        assert save is False
        self.closed = True
        return True

    def save(self, description):
        """Like Fusion's: a new version of a saved document; one never saved needs saveAs."""
        if not self.isSaved:
            raise RuntimeError("the first save of a document needs saveAs")
        self.saves.append(("save", description))
        self.isModified = False
        return True

    def saveAs(self, name, folder, description, tag):
        """Like Fusion's: a document saved for the first time gets a new creationId."""
        self.saves.append(("saveAs", name, folder.name, description))
        if not self.isSaved:
            self.creationId = f"creation-{next(_ids):04d}"
        self.name = name or "Untitled"
        self.isSaved, self.isModified = True, False
        return True
