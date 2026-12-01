"""FreeCAD assembly snapshot. Called on its GUI thread."""


ASSEMBLY_TYPE = "Assembly::AssemblyObject"
GROUP_TYPES = {ASSEMBLY_TYPE, "App::Part", "App::DocumentObjectGroup"}


def _is_link(obj):
    return obj.TypeId in {"App::Link", "App::LinkPython", "Assembly::AssemblyLink"}


def _identity(obj):
    return (obj.Document.FileName or obj.Document.Name) + "::" + obj.Name


def _is_component(obj):
    if obj.TypeId.startswith(("Assembly::Joint", "Sketcher::", "PartDesign::Feature")):
        return False
    if obj.TypeId in GROUP_TYPES or _is_link(obj):
        return True
    if obj.TypeId in {"PartDesign::Body", "App::LinkGroup"}:
        return True
    return obj.TypeId.startswith("Part::") and hasattr(obj, "Shape")


def _node(occurrence, source_doc, seen):
    target = occurrence
    if _is_link(occurrence):
        target = occurrence.getLinkedObject()
        if target is None or target == occurrence:
            raise RuntimeError("Broken FreeCAD link: " + occurrence.Label)
    identity = _identity(target)
    if identity in seen:
        raise RuntimeError("Circular FreeCAD component link: " + occurrence.Label)
    children = []
    if target.TypeId in GROUP_TYPES or target.TypeId == "App::LinkGroup":
        for obj in getattr(target, "Group", ()):
            if _is_component(obj):
                children.append(_node(obj, source_doc, seen | {identity}))
    return {
        "name": target.Label,
        "instanceName": occurrence.Label,
        "componentId": identity,
        "file": target.Document.FileName if target.Document != source_doc else "",
        "kind": "assembly" if children or target.TypeId == ASSEMBLY_TYPE else "part",
        "qty": max(1, int(getattr(occurrence, "ElementCount", 0) or 1)),
        "children": children,
    }


def read_active(document):
    if document is None:
        raise RuntimeError("Open a FreeCAD assembly first.")
    roots = [obj for obj in document.RootObjects if _is_component(obj)]
    if not roots:
        raise RuntimeError("The active FreeCAD document has no parts or links.")
    # The native Assembly object is the BOM root. Document-level construction
    # objects and source bodies outside it are not assembly occurrences.
    assemblies = [obj for obj in roots if obj.TypeId == ASSEMBLY_TYPE]
    if assemblies:
        roots = assemblies
    if len(roots) == 1:
        node = _node(roots[0], document, set())
        node["file"] = document.FileName
        return node
    return {
        "name": document.Label, "file": document.FileName, "kind": "assembly",
        "children": [_node(obj, document, set()) for obj in roots],
    }
