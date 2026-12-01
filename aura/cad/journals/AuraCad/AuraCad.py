"""Fusion add-in for importing the open design into AURA PLM."""

from threading import Event, Thread

import adsk.core
import adsk.fusion

try:
    from .aura_bridge import pending, respond
except ImportError:
    from aura_bridge import pending, respond


EVENT_ID = "AURA_PLM_Active_Assembly"
_app = _event = _handler = _worker = None
_stop = Event()


def _node(component, occurrences, properties, occurrence=None):
    children = []
    for i in range(occurrences.count):
        item = occurrences.item(i)
        if item.component is None:
            raise RuntimeError("Fusion could not resolve a component occurrence: " + item.name)
        children.append(_node(item.component, item.childOccurrences, properties, item))
    result = {
        "name": component.name,
        "designation": component.partNumber,
        "componentId": component.id,
        "kind": "assembly" if children else "part",
        "children": children,
    }
    if occurrence is not None:
        result["instanceName"] = occurrence.name
        result["suppressed"] = bool(getattr(occurrence, "isSuppressed", False))
        row = getattr(occurrence, "configurationRow", None)
        if row is not None:
            result["configuration"] = row.name
        data_file = getattr(occurrence, "configuredDataFile", None)
        if data_file is not None:
            result["componentId"] = data_file.id + ":" + component.id
    if not children and not result.get("suppressed"):
        key = (result["componentId"], result.get("configuration", ""))
        if key not in properties:
            values = {}
            try:
                physical = component.physicalProperties
                if physical:
                    values["mass"] = physical.mass
                    values["volume"] = physical.volume / 1_000_000
                    values["density"] = values["mass"] / values["volume"] if values["volume"] else 0
            except RuntimeError:
                pass
            try:
                if component.material:
                    values["material"] = component.material.name
            except (AttributeError, RuntimeError):
                pass
            properties[key] = values
        result.update(properties[key])
    return result


def _read_active():
    design = adsk.fusion.Design.cast(_app.activeProduct)
    if design is None:
        raise RuntimeError("Open an assembly in Fusion's Design workspace.")
    root = design.rootComponent
    result = _node(root, root.occurrences, {})
    data_file = _app.activeDocument.dataFile
    if data_file:
        result["notes"] = "Fusion DataFile: " + data_file.id
    return result


class RequestHandler(adsk.core.CustomEventHandler):
    def notify(self, args):
        respond("fusion", _read_active)


def _watch():
    while not _stop.wait(.45):
        if next(pending("fusion"), None):
            _app.fireCustomEvent(EVENT_ID)


def run(context):
    global _app, _event, _handler, _worker
    _app = adsk.core.Application.get()
    _event = _app.registerCustomEvent(EVENT_ID)
    _handler = RequestHandler()
    _event.add(_handler)
    _stop.clear()
    _worker = Thread(target=_watch, daemon=True)
    _worker.start()


def stop(context):
    _stop.set()
    if _worker:
        _worker.join(timeout=2)
    if _event:
        _event.remove(_handler)
        _app.unregisterCustomEvent(EVENT_ID)
