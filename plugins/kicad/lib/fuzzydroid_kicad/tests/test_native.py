import re
from types import SimpleNamespace

import pytest

from fuzzydroid_kicad.native import register
from fuzzydroid_kicad.registry import Registry


class Frame:
    def __init__(self, title, bar):
        self.title, self.bar = title, bar

    def GetTitle(self):
        return self.title

    def GetMenuBar(self):
        return self.bar


class Item:
    def __init__(self, label):
        self.label = label

    def GetItemLabelText(self):
        return self.label

    def GetSubMenu(self):
        return None

    def IsEnabled(self):
        return True


class Menu:
    def __init__(self, *labels):
        self.items = [Item(label) for label in labels]

    def GetMenuItems(self):
        return self.items


class MenuBar:
    def __init__(self, menus):
        self.menus = menus

    def GetMenuCount(self):
        return len(self.menus)

    def GetMenu(self, index):
        return self.menus[index][1]

    def GetMenuLabel(self, index):
        return self.menus[index][0]

    def GetMenuLabelText(self, index):
        return re.sub(r"&(.)", r"\1", self.menus[index][0])


class WindowsMenuBar(MenuBar):
    """wxMSW in KiCad 10: GetMenuLabelText returns '' for every top-level menu."""

    def GetMenuLabelText(self, index):
        return ""


class GtkMenuBar(MenuBar):
    """wxGTK in KiCad 10: GetMenuLabel returns '' for every top-level menu."""

    def GetMenuLabel(self, index):
        return ""


@pytest.mark.parametrize("bar_type", [MenuBar, WindowsMenuBar, GtkMenuBar])
def test_menu_paths_name_their_top_level_menu_on_every_toolkit(bar_type):
    bar = bar_type([("&View", Menu("3D Viewer")), ("Ro&ute", Menu("Single Track"))])
    frame = Frame("led — PCB Editor", bar)
    wx = SimpleNamespace(
        Frame=Frame,
        TopLevelWindow=Frame,
        GetTopLevelWindows=lambda: [frame],
        StripMenuCodes=lambda text: re.sub(r"&(.)", r"\1", text.split("\t")[0]),
    )
    registry = Registry()
    register(registry, SimpleNamespace(), wx)
    paths = [item["path"] for item in registry.dispatch("native.menus", {"window": frame.title})]
    assert paths == ["View > 3D Viewer", "Route > Single Track"]
