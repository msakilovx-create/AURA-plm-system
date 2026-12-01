"""Export named CAD occurrences as one self-contained GLB for Quest."""

import hashlib
import json
import struct
import sys
import runpy
from pathlib import Path

import numpy as np

BASIS = np.array(((1, 0, 0, 0), (0, 0, 1, 0), (0, -1, 0, 0), (0, 0, 0, 1)))
COLORS = (
    (.42, .59, .75), (.66, .76, .80), (.28, .55, .54), (.75, .52, .32),
    (.57, .47, .64), (.69, .66, .52), (.46, .51, .65), (.68, .46, .44),
)


class GeometryBudgetExceeded(Exception):
    pass


def placement_matrix(placement):
    if placement is None:
        return np.eye(4)
    mat = np.array(placement.toMatrix().A).reshape((4, 4))
    mat[:3, 3] *= .001
    return BASIS @ mat @ BASIS.T


def bodies(shape):
    pending = [shape]
    while pending:
        body = pending.pop()
        if body.ShapeType in {"Compound", "CompSolid"}:
            pending.extend(reversed(body.childShapes()))
        elif body.ShapeType in {"Solid", "Shell", "Face"}:
            yield body


class AssemblyGLB:
    def __init__(self, converter, tolerance, name):
        self.converter = converter
        self.tolerance = tolerance
        self.nodes = []
        self.meshes = []
        self.views = []
        self.accessors = []
        self.arrays = []
        self.geometry = {}
        self.byte_length = 0
        self.name = name
        self.occurrences = 0

    def accessor(self, values, kind, component, count, target, bounds=None):
        self.views.append({"buffer": 0, "byteOffset": self.byte_length,
                           "byteLength": values.nbytes, "target": target})
        item = {"bufferView": len(self.views) - 1, "componentType": component,
                "count": count, "type": kind}
        if bounds is not None:
            item["min"], item["max"] = bounds
        self.accessors.append(item)
        padding = -values.nbytes % 4
        self.arrays.append((values, padding))
        self.byte_length += values.nbytes + padding
        return len(self.accessors) - 1

    def shape_mesh(self, shape, identity):
        # Duplicate STEP occurrences can use the same GLB mesh. Hash the
        # actual local geometry so different configurations never alias.
        shape = shape.copy(True, False)
        shape.Placement = identity
        pieces = []
        vertices = 0
        for part in bodies(shape):
            points, faces = part.tessellate(self.tolerance)
            if not faces:
                continue
            if 24 * len(points) + 12 * len(faces) > self.converter["TARGET"]:
                raise GeometryBudgetExceeded()
            positions, normals, indices = self.converter["indexed_buffers"](points, faces)
            if pieces:
                indices = indices.astype("<u4", copy=False)
                indices += vertices
            pieces.append((positions, normals, indices))
            vertices += len(positions)
        if not pieces:
            return None
        if len(pieces) == 1:
            positions, normals, indices = pieces[0]
        else:
            positions, normals, indices = (np.concatenate(group) for group in zip(*pieces))
            if vertices <= 65535:
                indices = indices.astype("<u2")
        digest = hashlib.blake2b(digest_size=20)
        for array in (positions, normals, indices):
            digest.update(struct.pack("<Q", array.nbytes))
            digest.update(memoryview(array))
        key = digest.digest()
        if key in self.geometry:
            return self.geometry[key]

        size = sum(a.nbytes + (-a.nbytes % 4) for a in (positions, normals, indices))
        if self.byte_length + size > self.converter["TARGET"]:
            raise GeometryBudgetExceeded()
        bounds = positions.min(axis=0).tolist(), positions.max(axis=0).tolist()
        attributes = {
            "POSITION": self.accessor(positions, "VEC3", 5126, len(positions), 34962, bounds),
            "NORMAL": self.accessor(normals, "VEC3", 5126, len(normals), 34962),
        }
        indices_id = self.accessor(indices, "SCALAR", 5123 if indices.itemsize == 2 else 5125,
                                   indices.size, 34963)
        index = len(self.meshes)
        self.meshes.append({"primitives": [{"attributes": attributes, "indices": indices_id,
                                            "material": key[0] % len(COLORS)}]})
        self.geometry[key] = index
        return index

    def add_occurrence(self, obj, identity, trail=frozenset()):
        if getattr(obj, "TypeId", "") in {"App::Origin", "App::Plane", "App::Line", "Sketcher::SketchObject"}:
            return None
        linked = obj.getLinkedObject(False) if obj.TypeId in {"App::Link", "App::LinkElement"} else obj
        if linked is None:
            return None
        identity_key = (linked.Document.Name, linked.Name)
        if identity_key in trail:
            raise ValueError("Circular CAD component reference: " + obj.Label)

        placement = getattr(obj, "Placement", None)
        branch = [] if linked.TypeId == "PartDesign::Body" else getattr(linked, "Group", [])
        if branch and obj != linked and getattr(obj, "LinkTransform", False):
            placement = placement.multiply(linked.Placement)
        transform = placement_matrix(placement)
        index = len(self.nodes)
        node = {"name": str(obj.Label or obj.Name)}
        if not np.allclose(transform, np.eye(4), rtol=0, atol=1e-10):
            node["matrix"] = transform.T.flatten().tolist()
        self.nodes.append(node)
        if branch:
            children = []
            for child in branch:
                if not getattr(child, "Visibility", True):
                    continue
                child_index = self.add_occurrence(child, identity, trail | {identity_key})
                if child_index is not None:
                    children.append(child_index)
            if children:
                node["children"] = children
        else:
            shape = getattr(obj, "Shape", None)
            if shape is not None and not shape.isNull():
                mesh = self.shape_mesh(shape, identity)
                if mesh is not None:
                    node["mesh"] = mesh
                    self.occurrences += 1
                    if self.occurrences % 128 == 0:
                        print(f"CAD occurrences meshed: {self.occurrences}", flush=True)
        if "children" not in node and "mesh" not in node:
            self.nodes.pop()
            return None
        return index

    def write(self, output, roots):
        materials = [{"pbrMetallicRoughness": {
            "baseColorFactor": [*color, 1], "metallicFactor": .08, "roughnessFactor": .68}}
            for color in COLORS]
        data = {"asset": {"version": "2.0", "generator": "AURA PLM CAD bridge"},
                "scene": 0, "scenes": [{"name": self.name, "nodes": roots}],
                "nodes": self.nodes, "meshes": self.meshes, "materials": materials,
                "buffers": [{"byteLength": self.byte_length}],
                "bufferViews": self.views, "accessors": self.accessors}
        header = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        header += b" " * (-len(header) % 4)
        total = 28 + len(header) + self.byte_length
        if total > self.converter["LIMIT"]:
            raise GeometryBudgetExceeded()
        with output.open("wb") as file:
            file.write(struct.pack("<4sII", b"glTF", 2, total))
            file.write(struct.pack("<I4s", len(header), b"JSON"))
            file.write(header)
            file.write(struct.pack("<I4s", self.byte_length, b"BIN\0"))
            for array, padding in self.arrays:
                array.tofile(file)
                file.write(b"\0" * padding)


def main():
    import FreeCAD
    import Import

    converter_path, source, target = map(Path, sys.argv[1:])
    converter = runpy.run_path(str(converter_path))
    print("Reading CAD assembly hierarchy", flush=True)
    native = source.suffix.lower() == ".fcstd"
    doc = FreeCAD.openDocument(str(source)) if native else FreeCAD.newDocument("QuestAssembly")
    try:
        if not native:
            # A single document with one App::Part per assembly and a
            # distinct object per component occurrence.
            Import.insert(str(source), doc.Name, merge=False, useLinkGroup=False, mode=0)
        roots = [obj for obj in doc.RootObjects if getattr(obj, "Visibility", True)]
        if not roots:
            raise ValueError("CAD file contains no visible model.")
        large = source.stat().st_size >= 128 * 1024 * 1024 or len(doc.Objects) > 250
        tolerance = 2.5 if large else .2
        identity = FreeCAD.Placement()
        for _ in range(7):
            print(f"Tessellating CAD hierarchy at {tolerance:g} mm", flush=True)
            writer = AssemblyGLB(converter, tolerance, source.stem)
            try:
                scene_roots = [index for obj in roots if (index := writer.add_occurrence(obj, identity)) is not None]
                if not writer.meshes:
                    raise ValueError("CAD file contains no tessellatable geometry.")
                writer.write(target, scene_roots)
                print(f"GLB: {len(writer.nodes)} nodes, {writer.occurrences} part occurrences, "
                      f"{len(writer.meshes)} unique meshes", flush=True)
                return
            except GeometryBudgetExceeded:
                del writer
                tolerance *= 2
        raise ValueError("Assembly exceeds the Quest geometry budget. Choose a smaller subassembly.")
    finally:
        FreeCAD.closeDocument(doc.Name)


if __name__ == "__main__":
    main()
