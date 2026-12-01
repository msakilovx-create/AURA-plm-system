"""FreeCAD loader installed as Mod/AuraPLM/InitGui.py."""

import runpy
from pathlib import Path

import FreeCAD as App
from PySide import QtCore


def start_aura_connector():
    macro = Path(App.getUserAppDataDir()) / "Mod" / "AuraPLM" / "AURA-FreeCAD.FCMacro"
    runpy.run_path(str(macro))


QtCore.QTimer.singleShot(0, start_aura_connector)
