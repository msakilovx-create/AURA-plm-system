"""Выгрузка CAD-проекта в дерево AURA PLM."""

from __future__ import annotations

import os
import subprocess
from collections import Counter
from pathlib import Path

from ..model import ensure_cad_files, new_assembly, new_part, new_project, uid
from .parse import (
    child_counts_for,
    clean_cad_name,
    index_files,
    list_cad_files,
    looks_like_designation,
    parse_step_tree,
    resolve_ref,
)
from .systems import classify_cad_file, slot_for_path

CREATE_NO_WINDOW = 0x08000000


def attach_cad_file(node: dict, path: Path) -> None:
    path = path.resolve()
    ensure_cad_files(node)
    node["filePath"] = str(path)
    node["folderPath"] = str(path.parent)
    slot = slot_for_path(path)
    node["cadFiles"][slot]["filePath"] = str(path)
    node["cadFiles"][slot]["folderPath"] = str(path.parent)
    if path.suffix.lower() in {".sldprt", ".sldasm", ".slddrw"}:
        node["cadFiles"]["sw"]["filePath"] = str(path)
        node["cadFiles"]["sw"]["folderPath"] = str(path.parent)


def _ensure_assembly_node(node: dict) -> dict:
    if "assemblies" in node and "parts" in node:
        return node
    wrap = new_assembly(node.get("name") or "Сборка")
    wrap["parts"] = [node]
    wrap["filePath"] = node.get("filePath") or ""
    wrap["folderPath"] = node.get("folderPath") or ""
    return wrap


def _apply_name(node: dict, raw: str) -> None:
    name = clean_cad_name(raw) or raw
    if name:
        node["name"] = name
    if looks_like_designation(name) and not node.get("designation"):
        node["designation"] = name


def _embedded_step_tree(path: Path, step: dict) -> dict:
    graph = step["graph"]
    roots = step["roots"]
    visited = set()

    def make(ref, qty):
        source = graph[ref]
        node = (new_assembly if source["children"] else new_part)(source["name"], defer_checklist=True)
        node.update(qty=qty, designation=source["ident"], cadMetadata={"componentId": ref})
        return node

    def build(ref):
        root = make(ref, 1)
        pending = [(root, iter(graph[ref]["children"].items()))]
        ancestors = {ref}
        visited.add(ref)
        while pending:
            parent, children = pending[-1]
            item = next(children, None)
            if item is None:
                ancestors.remove(parent["cadMetadata"]["componentId"])
                pending.pop()
                continue
            child_ref, qty = item
            if child_ref in ancestors:
                raise ValueError(f"STEP: циклическая ссылка на компонент #{child_ref}.")
            child = make(child_ref, qty)
            child["navOrder"] = len(parent["parts"]) + len(parent["assemblies"])
            visited.add(child_ref)
            if "assemblies" in child:
                parent["assemblies"].append(child)
                ancestors.add(child_ref)
                pending.append((child, iter(graph[child_ref]["children"].items())))
            else:
                parent["parts"].append(child)
        return root

    if len(roots) == 1:
        node = build(roots[0])
    else:
        node = new_assembly(clean_cad_name(path.stem) or path.stem)
        for ref in roots:
            child = build(ref)
            node["assemblies" if "assemblies" in child else "parts"].append(child)
    if len(visited) != len(graph):
        raise ValueError("STEP: в части структуры обнаружены циклические ссылки.")
    attach_cad_file(node, path)
    if step.get("material"):
        node["material"] = step["material"]
    return node


def _build_from_assembly(asm_path: Path, index: dict[str, Path], stack: set[str] | None = None,
                         parsed: dict | None = None) -> dict:
    # Cache source metadata, never nodes: each occurrence needs its own IDs.
    parsed = {} if parsed is None else parsed
    stack = set(stack) if stack is not None else set()
    key = str(asm_path.resolve()).lower()
    if key in stack:
        node = new_part(clean_cad_name(asm_path.stem) or asm_path.stem, defer_checklist=True)
        node["productType"] = "Заимствованное"
        attach_cad_file(node, asm_path)
        return node
    next_stack = stack | {key}

    sys, kind = classify_cad_file(asm_path)
    is_step = asm_path.suffix.lower() in {".stp", ".step", ".p21"}
    if key not in parsed:
        step = parse_step_tree(asm_path) if is_step else None
        counts = Counter(step["children"]) if step else (Counter() if is_step else child_counts_for(asm_path, index))
        parsed[key] = (counts, step)
    child_counts, step = parsed[key]
    if is_step and not step:
        raise ValueError(f"В STEP не удалось прочитать данные изделия: {asm_path.name}.")
    if is_step and step and "graph" in step:
        return _embedded_step_tree(asm_path, step)
    if is_step:
        if step:
            child_counts = step["children"]
            if step["kind"] == "part" and not child_counts:
                part = new_part(step["name"], defer_checklist=True)
                _apply_name(part, step["name"])
                if step.get("ident"):
                    part["designation"] = step["ident"]
                if step.get("material"):
                    part["material"] = step["material"]
                attach_cad_file(part, asm_path)
                return part

    if not child_counts and kind != "assembly" and not is_step:
        node = new_part(clean_cad_name(asm_path.stem) or asm_path.stem, defer_checklist=True)
        _apply_name(node, asm_path.stem)
        attach_cad_file(node, asm_path)
        return node

    node = new_assembly(clean_cad_name(asm_path.stem) or asm_path.stem, defer_checklist=True)
    _apply_name(node, asm_path.stem)
    attach_cad_file(node, asm_path)
    if is_step:
        if step:
            node["name"] = step["name"] or node["name"]
            if step.get("ident"):
                node["designation"] = step["ident"]
            if step.get("material"):
                node["material"] = step["material"]
            child_counts = step["children"]

    for raw_name, qty in child_counts.items():
        resolved = resolve_ref(raw_name, index, asm_path.parent)
        if resolved is None:
            base = Path(str(raw_name).replace("\\", "/")).name
            resolved = resolve_ref(base, index, asm_path.parent)
        if resolved is None:
            _sys, ck = classify_cad_file(raw_name)
            leaf = Path(str(raw_name).replace("\\", "/")).name
            child_name = clean_cad_name(raw_name) or Path(leaf).stem
            child = (new_assembly if ck == "assembly" else new_part)(child_name, defer_checklist=True)
            _apply_name(child, child_name)
            child["qty"] = int(qty) if qty else 1
            child["notes"] = f"Файл не найден: {raw_name}"
            if ck == "assembly":
                node["assemblies"].append(child)
            else:
                node["parts"].append(child)
            continue
        child = _build_from_assembly(resolved, index, next_stack, parsed)
        child["qty"] = int(qty) if qty else 1
        if child.get("productType") == "Деталь" or "parts" not in child:
            node["parts"].append(child)
        else:
            node["assemblies"].append(child)
    if not node["assemblies"] and not node["parts"] and kind == "part":
        part = new_part(node.get("name") or asm_path.stem, defer_checklist=True)
        _apply_name(part, part["name"])
        attach_cad_file(part, asm_path)
        return part
    return node


def _node_file(node: dict) -> str:
    return (
        node.get("filePath")
        or (node.get("cadFiles") or {}).get("native", {}).get("filePath")
        or (node.get("cadFiles") or {}).get("sw", {}).get("filePath")
        or ""
    )


def _collect_files(node: dict, acc: set[str]) -> None:
    raw = _node_file(node)
    if raw:
        try:
            acc.add(str(Path(raw).resolve()).lower())
        except OSError:
            acc.add(raw.lower())
    for p in node.get("parts") or []:
        _collect_files(p, acc)
    for a in node.get("assemblies") or []:
        _collect_files(a, acc)


def _folder_project(root: Path) -> dict:
    single = root.is_file()
    is_step = single and root.suffix.lower() in {".stp", ".step", ".p21"}
    index = {} if is_step else index_files(root)
    files = [root] if single else list_cad_files(root)
    assemblies = []
    parts = []
    drawings = []
    for p in files:
        _sys, kind = classify_cad_file(p)
        if kind == "assembly" or p.suffix.lower() in {".stp", ".step", ".p21"}:
            assemblies.append(p)
        elif kind == "drawing":
            drawings.append(p)
        elif kind == "part":
            parts.append(p)

    if single and not assemblies and parts:
        # одиночный .prt может быть сборкой — разбираем как сборку
        assemblies = list(parts)
        parts = []

    referenced: set[str] = set()
    built = []
    parsed: dict = {}
    for asm in assemblies:
        node = _ensure_assembly_node(_build_from_assembly(asm, index, parsed=parsed))
        built.append(node)
        _collect_files(node, referenced)

    name = clean_cad_name(root.stem if root.is_file() else root.name) or (root.stem if root.is_file() else root.name)
    prj = new_project(name)
    if looks_like_designation(name):
        prj["code"] = name
    prj["notes"] = f"Выгружено из CAD: {root}"
    prj["folderPath"] = str(root if root.is_dir() else root.parent)
    prj["cadSource"] = str(root)

    child_files = {_node_file(child) for node in built for child in node.get("assemblies") or []}
    top = [node for node in built if not _node_file(node) or _node_file(node) not in child_files]
    if not top:
        top = built
    if single and top:
        prj["assemblies"] = top[:1]
    else:
        prj["assemblies"] = top

    if not single:
        orphans = []
        for p in parts:
            try:
                key = str(p.resolve()).lower()
            except OSError:
                key = str(p).lower()
            if key in referenced:
                continue
            part = new_part(clean_cad_name(p.stem) or p.stem, defer_checklist=True)
            attach_cad_file(part, p)
            orphans.append(part)
        if orphans:
            bucket = new_assembly("Прочие детали")
            bucket["parts"] = orphans
            bucket["notes"] = "Файлы, не входящие в разобранные сборки"
            prj["assemblies"].append(bucket)

    if drawings and not prj["assemblies"]:
        bucket = new_assembly("Чертежи")
        for p in drawings:
            part = new_part(clean_cad_name(p.stem) or p.stem, defer_checklist=True)
            part["productType"] = "Документация"
            attach_cad_file(part, p)
            bucket["parts"].append(part)
        prj["assemblies"].append(bucket)

    if not prj["assemblies"] and parts:
        bucket = new_assembly(name or "Состав")
        for p in parts:
            part = new_part(clean_cad_name(p.stem) or p.stem, defer_checklist=True)
            attach_cad_file(part, p)
            bucket["parts"].append(part)
        prj["assemblies"].append(bucket)

    return prj


def _try_live_project(system_id: str | None, source: str | Path | None = None) -> dict | None:
    from .live_tree import dump_live_tree, dump_matches_source, project_from_dump

    sid = (system_id or "").lower()
    if sid not in {"", "nx", "solidworks"}:
        return None
    dump = dump_live_tree(sid or None)
    if not dump:
        return None
    if dump.get("error"):
        raise RuntimeError(dump["error"])
    if source is not None and not dump_matches_source(dump, source):
        return None
    return project_from_dump(dump)


def _pick_sw_file(path: Path) -> Path | None:
    """Какой файл SolidWorks открыть: саму модель или главную сборку папки."""

    def usable_asm(candidate: Path) -> bool:
        return candidate.is_file() and candidate.suffix.lower() == ".sldasm" and not candidate.name.startswith("~$")

    if path.is_file():
        if path.name.startswith("~$"):
            return None
        if path.suffix.lower() in {".sldasm", ".sldprt"}:
            return path
        return None
    if not path.is_dir():
        return None
    try:
        top = [item for item in path.iterdir() if usable_asm(item)]
    except OSError:
        return None
    pool = top
    if not pool:
        try:
            pool = [item for item in path.rglob("*.sldasm") if usable_asm(item)]
        except OSError:
            pool = []
    if not pool:
        try:
            parts = [
                item
                for item in path.iterdir()
                if item.is_file() and item.suffix.lower() == ".sldprt" and not item.name.startswith("~$")
            ]
        except OSError:
            parts = []
        return parts[0] if len(parts) == 1 else None
    named = [item for item in pool if item.stem.lower() == path.name.lower()]
    if named:
        try:
            root = path.resolve()
        except OSError:
            root = path
        top_named = []
        for item in named:
            try:
                if item.parent.resolve() == root:
                    top_named.append(item)
            except OSError:
                continue
        pick_from = top_named or named
        return max(pick_from, key=lambda item: item.stat().st_size)
    return max(pool, key=lambda item: item.stat().st_size)


def _project_from_solidworks(sw_file: Path, *, on_progress=None) -> dict:
    """Открыть указанный файл в SolidWorks и снять дерево компонентов."""
    from .live_tree import dump_sw_file, project_from_dump

    dump = dump_sw_file(sw_file, on_progress=on_progress)
    if dump and dump.get("root") and not dump.get("error"):
        return project_from_dump(dump)
    error = str((dump or {}).get("error") or "SolidWorks не вернул дерево компонентов.")
    raise RuntimeError(error + " Сборка не импортирована: точный состав получить не удалось.")


def import_cad_source(source: str | Path, system_id: str | None = None, allow_live: bool = True, *,
                      on_progress=None) -> dict:
    """Импортировать файл или папку. Возвращает проект."""
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(path)
    from .teamcenter import import_teamcenter, looks_like_teamcenter

    if system_id == "teamcenter" or looks_like_teamcenter(path):
        return import_teamcenter(path)
    sid = (system_id or "").lower()
    if sid in {"", "solidworks"}:
        sw_file = _pick_sw_file(path)
        if sw_file is not None:
            return _project_from_solidworks(sw_file, on_progress=on_progress)
    from .systems import classify_cad_file
    detected, _kind = classify_cad_file(path) if path.is_file() else (None, "other")
    if sid == "nx" or (detected is not None and detected.id == "nx"):
        from .live_tree import dump_nx_tree, project_from_dump
        if not path.is_file():
            raise RuntimeError("Для точного импорта NX выберите главный файл сборки .prt или .jt.")
        dump = dump_nx_tree(source=path)
        if not dump or dump.get("error"):
            raise RuntimeError((dump or {}).get("error") or "NX не вернул состав.")
        return project_from_dump(dump)
    if allow_live:
        live = _try_live_project(system_id, path)
        if live:
            return live
    return _folder_project(path)


def import_from_running_cad(system_id: str, *, on_progress=None) -> dict:
    from .live_connectors import read_active_document
    from .live_tree import project_from_dump

    return project_from_dump(read_active_document(system_id, on_progress=on_progress))


def resync_link(project: dict) -> dict:
    """Повторно прочитать исходную папку/файл и вернуть новый проект (вызывающий мержит)."""
    source = project.get("cadSource") or project.get("folderPath")
    if not source:
        raise RuntimeError("У проекта нет связанного CAD-источника.")
    path = Path(source)
    if not path.exists():
        raise FileNotFoundError(source)
    fresh = import_cad_source(path)
    fresh["id"] = project.get("id") or fresh["id"]
    return fresh


def open_in_cad(path: str | Path) -> None:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(p)
    os.startfile(str(p))  # type: ignore[attr-defined]


def reveal_in_explorer(path: str | Path) -> None:
    p = Path(path)
    if p.is_dir():
        os.startfile(str(p))  # type: ignore[attr-defined]
        return
    if not p.exists():
        raise FileNotFoundError(p)
    subprocess.Popen(["explorer", "/select,", str(p)], creationflags=CREATE_NO_WINDOW)


def new_cad_link(system_id: str, source: str, project_id: str) -> dict:
    return {
        "id": uid("cad"),
        "system": system_id,
        "sourcePath": source,
        "projectId": project_id,
        "lastSync": "",
    }
