"""Открытие и сохранение JSON-документов AURA PLM."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .model import empty_document, empty_library, new_assembly, new_project


JSON_FILTER = [
    ("AURA PLM / JSON", "*.json"),
    ("Все файлы", "*.*"),
]


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def normalize_document(raw: Any) -> dict:
    """Принять полный документ или экспорт проекта/сборки/детали из HTML-менеджера."""
    data = _as_dict(raw)
    export_type = str(data.get("exportType") or "").strip().lower()

    if export_type == "project" and isinstance(data.get("data"), dict):
        doc = empty_document()
        doc["projects"] = [data["data"]]
        return _ensure_shape(doc)

    if export_type == "assembly" and isinstance(data.get("data"), dict):
        doc = empty_document()
        prj = new_project(data.get("projectName") or "Импортированная сборка")
        prj["assemblies"] = [data["data"]]
        doc["projects"] = [prj]
        return _ensure_shape(doc)

    if export_type == "part" and isinstance(data.get("data"), dict):
        doc = empty_document()
        prj = new_project("Импортированная деталь")
        asm = new_assembly("Сборка")
        asm["parts"] = [data["data"]]
        prj["assemblies"] = [asm]
        doc["projects"] = [prj]
        return _ensure_shape(doc)

    if isinstance(data.get("projects"), list):
        return _ensure_shape(data)

    # Иногда экспортируют список проектов напрямую
    if isinstance(raw, list):
        doc = empty_document()
        doc["projects"] = [p for p in raw if isinstance(p, dict)]
        return _ensure_shape(doc)

    raise ValueError("Файл не похож на документ AURA PLM или экспорт менеджера проектов.")


def _ensure_shape(doc: dict) -> dict:
    base = empty_document()
    base.update({k: v for k, v in doc.items() if k != "library"})
    lib = empty_library()
    incoming = _as_dict(doc.get("library"))
    for key in lib:
        if key in incoming and incoming[key] is not None:
            lib[key] = incoming[key]
    base["library"] = lib
    if not isinstance(base.get("projects"), list):
        base["projects"] = []
    if not isinstance(base.get("cart"), list):
        base["cart"] = []
    cad = _as_dict(base.get("cad"))
    if not isinstance(cad.get("links"), list):
        cad["links"] = []
    base["cad"] = cad
    vault = _as_dict(base.get("vault"))
    vault.setdefault("root", "")
    base["vault"] = vault
    base["owner"] = str(base.get("owner") or "")
    sel = _as_dict(base.get("selection"))
    base["selection"] = {
        "type": sel.get("type"),
        "projectId": sel.get("projectId"),
        "assemblyId": sel.get("assemblyId"),
        "partId": sel.get("partId"),
    }
    base["app"] = "AURA PLM System"
    base["version"] = int(base.get("version") or 1)
    return base


def load_document(path: str | Path, username: str | None = None, key: bytes | None = None, *,
                  progress=None, project_index=False, expected_revision=None) -> dict:
    from .auth import decrypt_document, encrypted_document_chunks, is_encrypted, peek_owner, read_encrypted_document
    from .workspace_format import LEGACY_STREAM_THRESHOLD, MAGIC, SnapshotNumberOverflow, parse_snapshot, snapshot_chunks

    path = Path(path)
    if path.suffix.lower() == ".sqlite3":
        from .workspace_db import load

        return normalize_document(load(path, username, key, progress=progress, project_index=project_index,
                                       expected_revision=expected_revision))
    with path.open("rb") as stream:
        size = path.stat().st_size
        compact = stream.peek(len(MAGIC) + 1).startswith(MAGIC + b"\n")
        if compact:
            stream.read(len(MAGIC) + 1)
            chunks = snapshot_chunks(stream, username, key)
        elif size >= LEGACY_STREAM_THRESHOLD:
            chunks = encrypted_document_chunks(stream, username, key)
            if chunks is None:
                stream.seek(0)
                chunks = iter(lambda: stream.read(1024 * 1024), b"")
        else:
            chunks = None
            payload = read_encrypted_document(stream, username, key)
            if payload is None:
                stream.seek(0)
                text = stream.read().decode("utf-8")
                if is_encrypted(text):
                    if not username or not key:
                        raise PermissionError("Чтобы открыть файл, войдите в аккаунт.")
                    text = decrypt_document(text, username, key)
                payload = text
            raw = json.loads(payload)
        if chunks is not None:
            if progress and size:
                chunks = _report_read_progress(chunks, stream, size, progress)
            try:
                raw = parse_snapshot(chunks, fast=compact)
            except SnapshotNumberOverflow:
                stream.seek(len(MAGIC) + 1)
                raw = parse_snapshot(snapshot_chunks(stream, username, key))
    doc = normalize_document(raw)
    owner = doc.get("owner")
    if owner and username and str(owner).casefold() != username.casefold():
        raise PermissionError(f"Файл принадлежит пользователю «{owner}».")
    if username:
        doc["owner"] = username
    return doc


def _report_read_progress(chunks, stream, size, progress):
    previous = 0
    for chunk in chunks:
        percent = min(99, stream.tell() * 100 // size)
        if percent > previous:
            progress(f"Читаем рабочую область · {percent}%")
            previous = percent
        yield chunk


def save_document(path: str | Path, doc: dict, username: str | None = None, key: bytes | None = None,
                  *, compact: bool = False, before_replace=None) -> None:
    if Path(path).suffix.lower() == ".sqlite3":
        raise ValueError("Для экспорта документа выберите файл .json.")
    if username:
        from .auth import can_edit

        if not can_edit({"username": username}):
            raise PermissionError("Для этой учётной записи разрешён только просмотр.")
    payload = normalize_document(doc)
    from .workspace_db import materialize_projects

    materialize_projects(payload)
    if username:
        payload["owner"] = username
    # Replace only a complete file so interrupted autosave preserves the last copy.
    import os
    import tempfile

    target = Path(path)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w+b", dir=target.parent,
                                         prefix=target.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = Path(stream.name)
            if compact and username and key:
                from .workspace_format import write_snapshot

                write_snapshot(stream, payload, username, key)
            else:
                text = json.dumps(payload, ensure_ascii=False, indent=2)
                if username and key:
                    from .auth import encrypt_document

                    text = encrypt_document(text, username, key)
                stream.write(text.encode("utf-8"))
            stream.flush()
            os.fsync(stream.fileno())
        if before_replace:
            before_replace()
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def merge_document(target: dict, incoming: dict) -> None:
    """Добавить проекты и библиотеку из incoming в текущий документ."""
    src = normalize_document(incoming)
    target.setdefault("projects", []).extend(src.get("projects") or [])
    tlib = target.setdefault("library", empty_library())
    slib = src.get("library") or {}
    for key in ("workers", "materials", "productTypes", "standards", "coatings"):
        existing = tlib.setdefault(key, [])
        seen = {json.dumps(x, ensure_ascii=False, sort_keys=True) if not isinstance(x, str) else x.casefold() for x in existing}
        for item in slib.get(key) or []:
            token = item.casefold() if isinstance(item, str) else json.dumps(item, ensure_ascii=False, sort_keys=True)
            if token not in seen:
                existing.append(item)
                seen.add(token)
