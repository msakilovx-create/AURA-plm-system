"""Read existing vault folders without launching CAD or copying their files."""
import json
from collections import defaultdict
from pathlib import Path

from .model import ensure_cad_files, new_assembly, new_part, new_project
from .cad.systems import classify_cad_file, slot_for_path


def _metadata(folder, warnings):
    path = folder / "docs" / "_aura.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError) as exc:
        warnings.append(f"{path}: {exc}")
        return {}


def _files(node, folder, *, primary=True):
    def priority(path):
        _system, kind = classify_cad_file(path)
        if kind in {"assembly", "part"} and path.suffix.lower() not in {".step", ".stp", ".stl"}:
            return 0
        if path.suffix.lower() in {".step", ".stp", ".stl"}:
            return 1
        return 2

    folder_text = str(folder)
    changed = False
    if primary:
        changed = node.get("vaultPath") != folder_text or node.get("folderPath") != folder_text
        node["vaultPath"] = node["folderPath"] = folder_text
    slots = ensure_cad_files(node)
    extras = slots.setdefault("extra", [])
    known = {str(item.get("filePath") if isinstance(item, dict) else item) for item in extras}
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name in {"_aura.json", "СОХРАНИТЕ_МОДЕЛЬ_СЮДА.txt"}:
            continue
        text = str(path)
        if text not in known:
            extras.append({"filePath": text, "folderPath": str(path.parent)})
            known.add(text)
            changed = True
        if path.parent.name == "photos" and not node.get("photo"):
            node["photo"] = text
            changed = True
        _system, kind = classify_cad_file(path)
        if kind in {"assembly", "part", "drawing"} or path.suffix.lower() in {".step", ".stp", ".stl", ".pdf"}:
            slot = slots.setdefault(slot_for_path(path), {})
            if not slot.get("filePath") or not Path(slot["filePath"]).exists():
                slot.update(filePath=text, folderPath=str(path.parent))
                changed = True
            if (not node.get("filePath") or not Path(node["filePath"]).exists()
                    or priority(path) < priority(Path(node["filePath"]))):
                node["filePath"] = text
                changed = True
    return changed


def _project_folders(directory, projects, username, warnings):
    candidates = []
    identities = set(projects)
    for folder in sorted(directory.iterdir()):
        if not folder.is_dir():
            continue
        meta = _metadata(folder / "00_Project", warnings)
        if meta.get("owner") and meta["owner"].casefold() != username.casefold():
            continue
        candidates.append((folder, meta))
        if isinstance(meta.get("id"), str) and meta["id"]:
            identities.add(meta["id"])

    by_suffix = defaultdict(set)
    for identity in identities:
        if not identity.startswith("vault-project:"):
            by_suffix[identity[-6:]].add(identity)

    grouped = defaultdict(list)
    aliases = {}
    for folder, meta in candidates:
        fallback = "vault-project:" + folder.name
        identity = (meta.get("id") or fallback) if isinstance(meta.get("id"), str) else fallback
        if identity == fallback:
            _prefix, sep, suffix = folder.name.rpartition("__")
            matches = by_suffix.get(suffix, ()) if sep else ()
            if len(matches) == 1:
                identity = next(iter(matches))
                aliases[fallback] = identity
        grouped[identity].append((folder, meta))
    return grouped, aliases


def recover_vault_projects(doc, root: Path, username: str, warnings, *, skip_deferred=False, only_project=None):
    """Merge files by stable project and node IDs while preserving saved BOMs."""
    from .workspace_db import is_deferred

    projects = {p["id"]: p for p in doc.get("projects") or []}
    discovered = set(doc.get("vaultDiscoveredIds") or [])
    directory = root / "Projects"
    if not directory.is_dir():
        return False
    folders, aliases = _project_folders(directory, projects, username, warnings)
    obsolete = {alias for alias, identity in aliases.items()
                if projects.get(alias, {}).get("recoveredFromVault") and (only_project is None or identity == only_project)}
    changed = bool(obsolete)
    if obsolete:
        doc["projects"] = [project for project in doc["projects"] if project["id"] not in obsolete]
        selection = doc.get("selection") or {}
        if selection.get("projectId") in obsolete:
            doc["selection"] = {"type": "project", "projectId": aliases[selection["projectId"]]}
    for identity, entries in folders.items():
        if only_project is not None and identity != only_project:
            continue
        # Remember aliases even if the saved project is removed later.
        discovered.update("vault-project:" + folder.name for folder, _ in entries
                          if aliases.get("vault-project:" + folder.name) == identity)
        if skip_deferred and is_deferred(projects.get(identity)):
            continue
        stored = (projects.get(identity) or {}).get("vaultPath")
        entries.sort(key=lambda entry: (entry[1].get("id") != identity,
                                        stored is None or entry[0] / "00_Project" != Path(stored)))
        folder, meta = entries[0]
        if identity not in projects:
            if identity in discovered:
                continue
            project = new_project(meta.get("name") or folder.name)
            project.update(id=identity, code=meta.get("designation") or "", recoveredFromVault=True)
            doc.setdefault("projects", []).append(project)
            projects[identity] = project
            changed = True
        project = projects[identity]
        discovered.add(identity)
        changed |= _files(project, folder / "00_Project")
        if project.get("vaultProjectPath") != str(folder):
            project["vaultProjectPath"] = str(folder)
            changed = True
        nodes = {identity: project}

        def index(node):
            nodes[node["id"]] = node
            for child in (node.get("assemblies") or []) + (node.get("parts") or []):
                index(child)
        index(project)
        by_path = {Path(node["vaultPath"]): node_id for node_id, node in nodes.items() if node.get("vaultPath")}
        pending = []
        located = set()
        for location, _ in entries:
            if location != folder:
                changed |= _files(project, location / "00_Project", primary=False)
            for group, kind, factory in (("01_Assemblies", "assembly", new_assembly), ("02_Parts", "part", new_part)):
                group_folder = location / group
                if not group_folder.is_dir():
                    continue
                for node_folder in sorted(group_folder.iterdir()):
                    if not node_folder.is_dir():
                        continue
                    data = _metadata(node_folder, warnings)
                    if data.get("owner") and data["owner"].casefold() != username.casefold():
                        continue
                    node_id = data.get("id") or by_path.get(node_folder)
                    if not node_id:
                        node_id = f"vault-node:{location.name}/{group}/{node_folder.name}"
                    node = nodes.get(node_id)
                    if node is None:
                        if node_id in discovered:
                            continue
                        node = factory(data.get("name") or node_folder.name, defer_checklist=True)
                        for field in ("designation", "revision", "qty", "material", "productType"):
                            if field in data:
                                node[field] = data[field]
                        node["id"] = node_id
                        nodes[node_id] = node
                        pending.append((node, kind, data.get("parentId")))
                        changed = True
                    discovered.add(node_id)
                    changed |= _files(node, node_folder, primary=node_id not in located)
                    located.add(node_id)
        # Older sidecars contain no parent links. Keep these files in an explicit
        # recovery group instead of assigning them to an arbitrary assembly.
        bucket = None
        parents = {item[0]["id"]: item[2] for item in pending}
        for node, kind, parent_id in pending:
            parent = nodes.get(parent_id)
            ancestors = {node["id"]}
            candidate = parent_id
            while candidate in parents and candidate not in ancestors:
                ancestors.add(candidate)
                candidate = parents[candidate]
            if candidate in ancestors:
                parent = None
            if parent is None or ("assemblies" if kind == "assembly" else "parts") not in parent:
                if bucket is None:
                    bucket_id = "vault-recovery:" + identity
                    bucket = nodes.get(bucket_id)
                    if bucket is None:
                        bucket = new_assembly("Файлы из хранилища — состав не восстановлен")
                        bucket["id"] = bucket_id
                        bucket["notes"] = "Старые папки не содержат связей между узлами. Здесь показан перечень файлов, а не подтверждённый состав сборки."
                        project["assemblies"].append(bucket)
                parent = bucket
            parent["assemblies" if kind == "assembly" else "parts"].append(node)
    previous = doc.get("vaultDiscoveredIds") or []
    doc["vaultDiscoveredIds"] = sorted(discovered)
    return changed or doc["vaultDiscoveredIds"] != previous
