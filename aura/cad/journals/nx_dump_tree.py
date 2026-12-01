# NXOpen journal. AURA PLM подставляет OUT_DIR и запускает через run_journal.
# Берёт ОТОБРАЖАЕМУЮ сборку (не work part), всё дерево, массу, материал, вид спереди.

from __future__ import print_function

import json
import os
import struct
import traceback

import NXOpen
import NXOpen.UF

OUT_DIR = r"__OUT_DIR__"
LIVE = False


def log(msg):
    try:
        path = os.path.join(OUT_DIR, "dump.log")
        with open(path, "a") as f:
            f.write(str(msg) + "\n")
    except Exception:
        pass


def ensure_dir(path):
    try:
        os.makedirs(path)
    except Exception:
        pass


def clean_name(raw):
    s = str(raw or "").strip()
    if not s:
        return ""
    s = s.replace("/", "\\")
    if "\\" in s:
        s = s.split("\\")[-1]
    if "^" in s:
        s = s.split("^")[0]
    if s.lower().endswith(".prt"):
        s = s[:-4]
    if s.endswith(")") and "(" in s:
        i = s.rfind("(")
        inner = s[i + 1 : -1]
        if inner.isdigit():
            s = s[:i]
    if s.endswith(">") and "<" in s:
        i = s.rfind("<")
        inner = s[i + 1 : -1]
        if inner.isdigit():
            s = s[:i]
    return s.strip()


def attr_string(obj, titles):
    for title in titles:
        try:
            val = obj.GetStringUserAttribute(title, -1)
            if val:
                return str(val).strip()
        except Exception:
            pass
    try:
        infos = obj.GetUserAttributes()
    except Exception:
        infos = []
    wanted = {t.lower() for t in titles}
    for info in infos or []:
        try:
            title = str(getattr(info, "Title", "") or "")
            if title.lower() not in wanted:
                continue
            val = str(getattr(info, "StringValue", "") or getattr(info, "Value", "") or "").strip()
            if val:
                return val
        except Exception:
            continue
    return ""


def part_of_component(comp):
    try:
        proto = comp.Prototype
    except Exception:
        proto = None
    if proto is None:
        return None
    try:
        if isinstance(proto, NXOpen.Part):
            return proto
    except Exception:
        pass
    try:
        return proto.OwningPart
    except Exception:
        return None


def part_file(part):
    if part is None:
        return ""
    for attr in ("FullPath", "FullName"):
        try:
            val = str(getattr(part, attr, "") or "").strip()
            if val and os.path.exists(val):
                return val
        except Exception:
            pass
    try:
        uf = NXOpen.UF.UFSession.GetUFSession()
        name = uf.Part.AskPartName(part.Tag)
        if name and os.path.exists(name):
            return name
    except Exception:
        pass
    try:
        leaf = str(part.Leaf or "")
        if leaf:
            return leaf
    except Exception:
        pass
    return ""


def part_leaf(part, fallback=""):
    try:
        leaf = str(part.Leaf or "").strip()
        if leaf:
            return clean_name(leaf)
    except Exception:
        pass
    return clean_name(fallback)


def read_material(part):
    if part is None:
        return ""
    names = (
        "Material",
        "MATERIAL",
        "Материал",
        "DB_MATERIAL",
        "UGII_MATERIAL",
        "UGLMATERIAL",
        "Materials",
    )
    got = attr_string(part, names)
    if got:
        return got
    try:
        mats = part.MaterialManager.PhysicalMaterials.GetAssignedMaterials()
        if mats:
            name = str(getattr(mats[0], "Name", "") or getattr(mats[0], "NameObject", "") or "")
            if name:
                return name.strip()
    except Exception:
        pass
    try:
        for body in part.Bodies:
            try:
                mat = body.GetMaterialName()
                if mat:
                    return str(mat).strip()
            except Exception:
                try:
                    mat = body.Material
                    if mat:
                        return str(mat).strip()
                except Exception:
                    continue
    except Exception:
        pass
    return ""


def read_meta(part):
    designation = attr_string(
        part,
        (
            "DB_PART_NO",
            "DB_PART_NUMBER",
            "PartNumber",
            "Part Number",
            "Обозначение",
            "Title",
            "DB_PART_NAME",
            "DB_PART_DESC",
        ),
    )
    revision = attr_string(part, ("Revision", "DB_PART_REV", "Rev", "Ревизия"))
    title = attr_string(part, ("DB_PART_NAME", "DB_PART_DESC", "Title", "Наименование", "Description"))
    drawn = attr_string(part, ("DrawnBy", "DB_DRAWN_BY", "Разработал", "Author"))
    checked = attr_string(part, ("CheckedBy", "DB_CHECKED_BY", "Проверил"))
    return {
        "designation": designation,
        "revision": revision,
        "title": title,
        "drawnBy": drawn,
        "checkedBy": checked,
        "material": read_material(part),
    }


def weight_of_part(uf, part, recurse):
    info = {"mass": 0.0, "volume": 0.0, "density": 0.0, "massUnit": "кг"}
    if part is None:
        return info
    try:
        props = uf.Weight.EstabPartProps1(part.Tag, 0.99, bool(recurse), 0)
        if isinstance(props, (tuple, list)):
            props = props[0]
        mass = float(getattr(props, "Mass", 0) or 0)
        volume = float(getattr(props, "Volume", 0) or 0)
        density = float(getattr(props, "Density", 0) or 0)
        if mass:
            info["mass"] = mass
            info["volume"] = volume
            info["density"] = density
            return info
    except Exception as exc:
        log("weight part: " + str(exc))
    try:
        bodies = []
        for body in part.Bodies:
            try:
                if body.IsSolidBody:
                    bodies.append(body.Tag)
            except Exception:
                bodies.append(body.Tag)
        if not bodies:
            return info
        acc = [0.99] + [0.0] * 10
        mass_props = [0.0] * 47
        uf.Modl.AskMassProps3d(bodies, len(bodies), 1, 4, 0.0, 1, acc, mass_props)
        info["mass"] = float(mass_props[2] or 0)
        info["volume"] = float(mass_props[1] or 0)
        info["density"] = float(mass_props[46] or 0) if len(mass_props) > 46 else 0.0
    except Exception as exc:
        log("mass props: " + str(exc))
    return info


def weight_of_comp(uf, comp, recurse):
    info = {"mass": 0.0, "volume": 0.0, "density": 0.0, "massUnit": "кг"}
    try:
        props = uf.Weight.EstabCompProps1(comp.Tag, 0.99, bool(recurse), 0)
        if isinstance(props, (tuple, list)):
            props = props[0]
        mass = float(getattr(props, "Mass", 0) or 0)
        if mass:
            info["mass"] = mass
            info["volume"] = float(getattr(props, "Volume", 0) or 0)
            info["density"] = float(getattr(props, "Density", 0) or 0)
            return info
    except Exception as exc:
        log("weight comp: " + str(exc))
    return weight_of_part(uf, part_of_component(comp), recurse)


def children_of(comp):
    try:
        kids = comp.GetChildren()
        return list(kids or [])
    except Exception as exc:
        raise RuntimeError("Не удалось прочитать дочерние компоненты NX: " + str(exc))


def node_from_part(part, name, uf, kind, children):
    meta = read_meta(part)
    w = weight_of_part(uf, part, kind == "assembly")
    leaf = part_leaf(part, name)
    title = meta.get("title") or leaf
    designation = meta.get("designation") or leaf
    item = {
        "name": title or leaf or name,
        "designation": designation,
        "file": part_file(part),
        "kind": kind,
        "qty": 1,
        "material": meta.get("material") or "",
        "revision": meta.get("revision") or "",
        "drawnBy": meta.get("drawnBy") or "",
        "checkedBy": meta.get("checkedBy") or "",
        "mass": w["mass"],
        "volume": w["volume"],
        "density": w["density"],
        "massUnit": "кг",
        "children": children,
    }
    properties = {}
    if part is not None:
        for info in part.GetUserAttributes():
            title = str(info.Title)
            for field in ("StringValue", "IntegerValue", "RealValue", "BooleanValue"):
                try:
                    value = getattr(info, field)
                    if str(info.Type).lower().startswith(field.replace("Value", "").lower()):
                        properties[title] = value
                        break
                except Exception:
                    pass
    item["customProperties"] = properties
    return item


def walk_component(comp, uf, stack, prototype_cache):
    part = part_of_component(comp)
    suppressed = bool(comp.IsSuppressed)
    if part is None and not suppressed:
        raise RuntimeError("Компонент NX не загружен: " + str(comp.DisplayName))
    file_path = part_file(part)
    key = (file_path or "").lower() or str(getattr(comp, "JournalIdentifier", "") or "")
    kids = children_of(comp)
    kind = "assembly" if kids else "part"
    try:
        raw_name = comp.DisplayName or comp.Name or ""
    except Exception:
        raw_name = ""
    name = clean_name(raw_name) or part_leaf(part, raw_name)
    if key and key in stack:
        return {
            "name": name,
            "designation": name,
            "file": file_path,
            "kind": "part",
            "qty": 1,
            "material": "",
            "revision": "",
            "mass": 0.0,
            "volume": 0.0,
            "density": 0.0,
            "massUnit": "кг",
            "children": [],
            "cyclic": True,
        }
    next_stack = set(stack)
    if key:
        next_stack.add(key)
    child_nodes = [walk_component(ch, uf, next_stack, prototype_cache) for ch in kids]
    prototype_key = (int(part.Tag), kind) if part is not None else None
    if prototype_key is not None:
        if prototype_key not in prototype_cache:
            prototype_cache[prototype_key] = node_from_part(part, name, uf, kind, [])
        item = dict(prototype_cache[prototype_key], children=child_nodes)
    else:
        item = node_from_part(part, name, uf, kind, child_nodes)
    item["instanceName"] = str(comp.JournalIdentifier)
    item["referenceSet"] = str(comp.ReferenceSet)
    item["suppressed"] = suppressed
    try:
        w = weight_of_comp(uf, comp, kind == "assembly")
        if w.get("mass"):
            item["mass"] = w["mass"]
            item["volume"] = w["volume"]
            item["density"] = w["density"]
    except Exception:
        pass
    if not item.get("name"):
        item["name"] = name
    return item


def group_children(nodes):
    grouped = []
    index = {}
    for node in nodes:
        key = (node.get("file") or "").lower() or (node.get("name") or "").lower()
        if key in index:
            grouped[index[key]]["qty"] = int(grouped[index[key]].get("qty") or 1) + 1
            continue
        index[key] = len(grouped)
        node["qty"] = int(node.get("qty") or 1)
        if node.get("children"):
            node["children"] = group_children(node["children"])
        grouped.append(node)
    return grouped


def collect_unique(node, acc, seen):
    key = (node.get("file") or node.get("name") or "").lower()
    if key and key not in seen:
        seen.add(key)
        acc.append(node)
    for ch in node.get("children") or []:
        collect_unique(ch, acc, seen)


def saved_preview(part, path):
    width, height, pixels = part.GetPreviewImage()
    if width <= 0 or height <= 0 or len(pixels) != width * height:
        return False
    data = b"".join(struct.pack("<I", int(pixel) & 0xffffffff) for pixel in pixels)
    with open(path, "wb") as image:
        image.write(struct.pack("<2sIHHI", b"BM", 54 + len(data), 0, 0, 54))
        image.write(struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 32, 0, len(data), 0, 0, 0, 0))
        image.write(data)
    return True


def export_quest_glb(session, path):
    creator = session.DexManager.CreateExtendedRealityFileCreator()
    try:
        creator.Format = NXOpen.ExtendedRealityFileCreator.OutputFormat.Glb
        creator.ExportEntity = NXOpen.ExtendedRealityFileCreator.ObjectToExport.EntirePart
        creator.DataCompression = False
        creator.FileLocation = path
        creator.Commit()
    finally:
        creator.Destroy()
    if not os.path.isfile(path) or not os.path.getsize(path):
        raise RuntimeError("NX не создал GLB. Проверьте доступность экспорта Extended Reality.")


def main():
    ensure_dir(OUT_DIR)
    log("start")
    session = NXOpen.Session.GetSession()
    uf = NXOpen.UF.UFSession.GetUFSession()
    source = "" if LIVE else os.environ.get("AURA_NX_FILE", "")
    capture = not LIVE and os.environ.get("AURA_NX_ACTION") == "capture"
    if source:
        display, load_status = session.Parts.OpenBaseDisplay(source)
        try:
            if not capture and load_status.NumberUnloadedParts:
                raise RuntimeError("NX не загрузил все компоненты сборки (%s). Проверьте пути к деталям." % load_status.NumberUnloadedParts)
        finally:
            load_status.Dispose()
    else:
        display = session.Parts.Display
    if display is None:
        raise RuntimeError("В NX нет отображаемой детали")
    if not LIVE and os.environ.get("AURA_NX_ACTION") == "quest-glb":
        output = os.environ["AURA_NX_GLB"]
        export_quest_glb(session, output)
        write_dump({"glb": output})
        return
    if capture:
        path = os.path.join(OUT_DIR, "cover.bmp")
        if not saved_preview(display, path):
            raise RuntimeError("В файле NX нет сохранённого изображения модели.")
        write_dump({"photo": path})
        return
    root_comp = None
    try:
        root_comp = display.ComponentAssembly.RootComponent
    except Exception:
        root_comp = None
    kids = children_of(root_comp) if root_comp is not None else []
    if root_comp is not None and kids:
        prototype_cache = {}
        child_nodes = [walk_component(ch, uf, set(), prototype_cache) for ch in kids]
        tree = node_from_part(display, part_leaf(display, display.Leaf), uf, "assembly", child_nodes)
    else:
        tree = node_from_part(display, part_leaf(display, display.Leaf), uf, "part", [])
    tree["file"] = part_file(display) or tree.get("file")
    write_dump({"system": "nx", "root": tree})


def write_dump(dump):
    out = os.path.join(OUT_DIR, "dump.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(dump, f, ensure_ascii=False, separators=(",", ":"))
    log("wrote " + out)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        ensure_dir(OUT_DIR)
        log(traceback.format_exc())
        dump = {"system": "nx", "root": None, "error": traceback.format_exc()}
        try:
            with open(os.path.join(OUT_DIR, "dump.json"), "w", encoding="utf-8") as f:
                f.write(json.dumps(dump, ensure_ascii=False, indent=2))
        except Exception:
            pass
        raise
