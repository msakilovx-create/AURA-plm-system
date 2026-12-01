"""Persistent, encrypted working collection for an individual account."""
from pathlib import Path

from .model import empty_document, find_assembly, find_part_in_assembly, find_project
from .storage import load_document, merge_document
from .vault import init_vault, slug
from . import workspace_db
from .workspace_format import MAGIC


def workspace_path(root: Path, username: str) -> Path:
    return root / ".aura_accounts" / slug(username.casefold(), "user") / "workspace.sqlite3"


def _workspace_source(snapshot, signature):
    return snapshot if signature is not None else snapshot.with_suffix(".json")


def load_account_workspace(user: dict, key: bytes, progress=None, *, snapshot_state=None) -> tuple[dict, Path, list[str], str]:
    from .auth import can_edit, user_vault_root
    username = user["username"]
    root = init_vault(user_vault_root(username))
    snapshot = workspace_path(root, username)
    signature = snapshot_signature(snapshot)
    source = _workspace_source(snapshot, signature)
    legacy_stamp = snapshot_signature(source) if source != snapshot else None
    doc, warnings, changed = restore_workspace_with_changes(root, username, key, progress=progress, source=source,
                                                            project_index=signature is not None,
                                                            expected_revision=signature)
    save_error = ""
    current_signature = signature
    if (changed or legacy_stamp is not None) and can_edit(user):
        try:
            if progress:
                progress("Сохраняем рабочую область в SQLite…")
            if legacy_stamp is not None and snapshot_signature(source) != legacy_stamp:
                raise RuntimeError("Старый снимок рабочей области изменился. Откройте её заново.")
            current_signature = save_workspace_snapshot(snapshot, username, key, doc, signature)
        except Exception as exc:
            save_error = str(exc)
    if snapshot_state is not None:
        snapshot_state[snapshot] = current_signature
    return doc, snapshot, warnings, save_error


def snapshot_signature(path: Path):
    if path.suffix.lower() == ".sqlite3":
        return workspace_db.revision(path)
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    return info.st_mtime_ns, info.st_size


def save_workspace_snapshot(path, username, key, doc, expected_signature, *, previous_key=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    return workspace_db.save(path, username, key, doc, expected_signature, previous_key=previous_key)


def save_workspace_names(path, username, key, edits, selection):
    """Apply pending names to the latest revision if their saved values still match."""
    revision = snapshot_signature(path)
    if revision is None:
        raise workspace_db.WorkspaceConflict("Рабочая область сейчас недоступна.")
    latest = load_document(path, username, key, project_index=True, expected_revision=revision)
    for (kind, project_id, assembly_id, part_id, field), (old, value) in edits.items():
        if kind == "project":
            node = find_project(latest, project_id)
        else:
            assembly = find_assembly(latest, project_id, assembly_id)
            node = assembly if kind == "assembly" else find_part_in_assembly(assembly, part_id)
        if node is None or (node.get(field) or "") not in (old, value):
            raise workspace_db.WorkspaceConflict(
                "Эта запись изменилась после открытия. Ваш ввод остался в форме."
            )
        node[field] = value
    latest["selection"] = selection
    return latest, save_workspace_snapshot(path, username, key, latest, revision)


def restore_workspace(root: Path, username: str, key: bytes) -> tuple[dict, list[str]]:
    doc, warnings, _ = restore_workspace_with_changes(root, username, key)
    return doc, warnings


def restore_workspace_with_changes(root: Path, username: str, key: bytes, *, progress=None, source=None,
                                   project_index=False, expected_revision=None) -> tuple[dict, list[str], bool]:
    if source is None:
        snapshot = workspace_path(root, username)
        source = _workspace_source(snapshot, snapshot_signature(snapshot))
    if source.exists():
        # A broken snapshot must not be silently replaced by an empty document.
        doc = load_document(source, username, key, progress=progress, project_index=project_index,
                            expected_revision=expected_revision)
    else:
        doc = empty_document()
    doc["owner"] = username
    doc["vault"]["root"] = str(root)
    if progress:
        progress("Проверяем файлы в хранилище…")
    warnings = []
    changed = False
    projects = {p["id"]: p for p in doc.get("projects") or []}
    sources = doc.setdefault("workspaceSources", {})
    # Migrate documents already saved in the selected storage. Newer copies win.
    files = [p for p in root.rglob("*.json") if ".aura_accounts" not in p.parts and p.name != "_aura.json"] if root.exists() else []
    known_files = [(signature, path) for path in files if (signature := snapshot_signature(path)) is not None]
    for stamp, path in sorted(known_files, key=lambda item: (item[0][0], str(item[1]))):
        source = str(path.resolve())
        signature = list(stamp)
        if sources.get(source) == signature:
            continue
        try:
            incoming = load_document(path, username, key)
        except PermissionError as exc:
            from .auth import peek_owner
            header = _document_header(path)
            magic, _, tail = header.partition("\n")
            owner = tail.partition("\n")[0].strip() if magic == MAGIC.decode("ascii") else peek_owner(header)
            if owner == username:
                warnings.append(f"{path}: {exc}")
            continue  # Another account's document or an unavailable encryption key.
        except ValueError as exc:
            if _document_header(path).startswith(("AURAENC1", "AURAZIP1")):
                warnings.append(f"{path}: {exc}")
            continue  # CAD metadata and unrelated JSON are not PLM documents.
        except OSError as exc:
            warnings.append(f"{path}: {exc}")
            continue
        merge_document(doc, incoming)
        for project in incoming.get("projects") or []:
            projects[project["id"]] = project
        sources[source] = signature
        changed = True
    doc["projects"] = list(projects.values())
    from .vault_loading import recover_vault_projects
    changed |= recover_vault_projects(doc, root, username, warnings, skip_deferred=project_index)
    return doc, warnings, changed


def _document_header(path: Path) -> str:
    try:
        with path.open("rb") as stream:
            return stream.read(65536).decode("utf-8", errors="replace")
    except OSError:
        return ""


def persist_workspace(root: Path, username: str, key: bytes, document: dict, previous_ids: set[str]) -> None:
    path = workspace_path(root, username)
    signature = snapshot_signature(path)
    source = _workspace_source(path, signature)
    combined = load_document(source, username, key) if source.exists() else empty_document()
    # Replace just the collection currently being edited; keep other documents.
    current_ids = {p["id"] for p in document.get("projects") or []}
    combined["projects"] = [p for p in combined.get("projects") or [] if p["id"] not in previous_ids | current_ids]
    merge_document(combined, document)
    links = combined.setdefault("cad", {}).get("links") or []
    combined["cad"]["links"] = [link for link in links if link.get("projectId") not in previous_ids | current_ids]
    combined["cad"]["links"].extend((document.get("cad") or {}).get("links") or [])
    for field in ("owner", "vault", "selection", "cart", "workspaceSources", "vaultDiscoveredIds"):
        if field in document:
            combined[field] = document[field]
    save_workspace_snapshot(path, username, key, combined, signature)
