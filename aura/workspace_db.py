"""Transactional storage for an account's working collection."""

from contextlib import closing, contextmanager
from copy import deepcopy
from hashlib import sha256
import hmac
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from .workspace_format import MAGIC, snapshot_chunks, write_snapshot

PROJECT_ADDRESS_LENGTH = len("/projects/000000000000")


class WorkspaceConflict(RuntimeError):
    """The account database changed after this window loaded it."""


class DeferredProject(dict):
    """Project properties with its composition still in the account database."""

    def __init__(self, fields, path, address, username, key, token):
        super().__init__(fields)
        self.source = (path, address, username, key, token)

    def materialize(self):
        if self.source is not None:
            path, address, username, key, token = self.source
            with _read(path, key, token) as (db, _, fingerprints):
                project = _read_nodes(db, username, key, fingerprints, address=address)
            for field in ("assemblies", "parts"):
                if field in project:
                    super().__setitem__(field, project[field])
            self.source = None

    def __getitem__(self, key):
        if key in ("assemblies", "parts"):
            self.materialize()
        return super().__getitem__(key)

    def get(self, key, default=None):
        if key in ("assemblies", "parts"):
            self.materialize()
        return super().get(key, default)

    def __setitem__(self, key, value):
        if key in ("assemblies", "parts"):
            self.materialize()
        super().__setitem__(key, value)

    def setdefault(self, key, default=None):
        if key in ("assemblies", "parts"):
            self.materialize()
        return super().setdefault(key, default)

    def __deepcopy__(self, memo):
        self.materialize()
        return deepcopy(dict(self), memo)


def is_deferred(project):
    return isinstance(project, DeferredProject) and project.source is not None


def materialize_projects(document):
    for project in document.get("projects") or []:
        if is_deferred(project):
            project.materialize()


@contextmanager
def _connect(path, *, readonly=False):
    target = Path(path).resolve().as_uri() + "?mode=ro" if readonly else path
    try:
        with closing(sqlite3.connect(target, uri=readonly)) as db, db:
            yield db
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"Не удалось прочитать или записать базу AURA: {exc}") from exc


def _state(db):
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name = 'workspace_state'").fetchone():
        if db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone():
            raise ValueError("Неизвестный формат базы AURA.")
        return None
    row = db.execute("SELECT revision, signature FROM workspace_state WHERE id = 1").fetchone()
    if row is None:
        raise ValueError("В базе AURA отсутствует состояние рабочей области.")
    return row


def revision(path):
    if Path(path).exists():
        with _connect(path, readonly=True) as db:
            state = _state(db)
            return state[0] if state else None
    return None


def _records(node, path="", collections=("projects",)):
    fields = dict(node)
    if is_deferred(node):
        yield path, fields, node
        return
    children = []
    for name in collections:
        if isinstance(fields.get(name), list):
            children.append((name, fields[name]))
            fields[name] = []
    yield path, fields, None
    for name, items in children:
        for index, item in enumerate(items):
            address = f"{path}/{name}/{index:012d}"
            if isinstance(item, dict):
                yield from _records(item, address, ("assemblies", "parts") if name != "parts" else ())
            else:
                yield address, item, None


def _fingerprint(key, path, content):
    return hmac.digest(key, b"aura-workspace-row\0" + path.encode("ascii") + b"\0" + content, "sha256")


def _signature(key, token, rows):
    digest = hmac.new(key, b"aura-workspace-state\0" + token.encode("ascii"), sha256)
    for path in sorted(rows):
        digest.update(path.encode("ascii") + b"\0" + rows[path])
    return digest.digest()


def _check_state(key, state, fingerprints):
    if not hmac.compare_digest(state[1], _signature(key, state[0], fingerprints)):
        raise PermissionError("Неверный пароль или база рабочей области повреждена.")


@contextmanager
def _read(path, key, expected_revision=None):
    with _connect(path, readonly=True) as db:
        db.execute("BEGIN")
        state = _state(db)
        if state is None:
            raise ValueError("База рабочей области пуста.")
        if expected_revision is not None and state[0] != expected_revision:
            raise WorkspaceConflict("Рабочая область изменилась после открытия. Откройте её заново.")
        fingerprints = dict(db.execute("SELECT path, fingerprint FROM workspace_nodes"))
        _check_state(key, state, fingerprints)
        yield db, state[0], fingerprints


def _read_nodes(db, username, key, fingerprints, *, address="", source=None, progress=None):
    query = "SELECT path, payload FROM workspace_nodes"
    args = ()
    if source is not None:
        query += " WHERE path = '' OR (path >= '/projects/' AND path < '/projects0' AND length(path) = ?)"
        args = (PROJECT_ADDRESS_LENGTH,)
    elif address:
        query += " WHERE path = ? OR (path >= ? AND path < ?)"
        args = (address, address + "/", address + "0")
    nodes = {}
    total = len(fingerprints)
    for index, (row, payload) in enumerate(db.execute(query + " ORDER BY path", args), 1):
        stream = BytesIO(payload)
        if stream.readline() != MAGIC + b"\n":
            raise ValueError("Повреждена запись рабочей области.")
        content = b"".join(snapshot_chunks(stream, username, key))
        if not hmac.compare_digest(fingerprints[row], _fingerprint(key, row, content)):
            raise PermissionError("Запись рабочей области повреждена.")
        node = json.loads(content)
        if source is not None and row and isinstance(node, dict):
            node = DeferredProject(node, source[0], row, username, key, source[1])
        nodes[row] = node
        if row != address:
            parent, field, _ = row.rsplit("/", 2)
            nodes[parent][field].append(node)
        if progress and (index % 512 == 0 or index == total):
            progress(f"Читаем рабочую область · {index * 100 // total}%")
    return nodes[address]


def load(path, username, key, *, progress=None, project_index=False, expected_revision=None):
    if not username or not key:
        raise PermissionError("Чтобы открыть рабочую область, войдите в аккаунт.")
    with _read(path, key, expected_revision) as (db, token, fingerprints):
        source = (Path(path).resolve(), token) if project_index else None
        return _read_nodes(db, username, key, fingerprints, source=source, progress=progress)


def save(path, username, key, document, expected_revision, *, previous_key=None):
    from .auth import can_edit
    from .storage import normalize_document

    if not username or not key or not can_edit({"username": username}):
        raise PermissionError("Для этой учётной записи разрешён только просмотр.")
    document = normalize_document(document)
    document["owner"] = username
    path = Path(path).resolve()
    retained = []
    with _connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        state = _state(db)
        if (state[0] if state else None) != expected_revision:
            raise WorkspaceConflict("Рабочая область изменилась после открытия. Откройте её заново.")
        if state is None:
            db.execute("""CREATE TABLE workspace_state (
                id INTEGER PRIMARY KEY CHECK (id = 1), revision TEXT NOT NULL, signature BLOB NOT NULL
            )""")
            db.execute("""CREATE TABLE workspace_nodes (
                path TEXT PRIMARY KEY, fingerprint BLOB NOT NULL, payload BLOB NOT NULL
            ) WITHOUT ROWID""")
        existing = dict(db.execute("SELECT path, fingerprint FROM workspace_nodes"))
        if state:
            _check_state(previous_key or key, state, existing)
        fingerprints = {}
        for index, project in enumerate(document["projects"]):
            if is_deferred(project):
                origin, address, _owner, origin_key, token = project.source
                if (origin, address, origin_key, token) != (path, f"/projects/{index:012d}", key, expected_revision):
                    project.materialize()
        for address, fields, deferred in _records(document):
            if deferred is not None:
                retained.append((address, deferred))
            content = json.dumps(fields, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            fingerprint = _fingerprint(key, address, content)
            fingerprints[address] = fingerprint
            if existing.get(address) == fingerprint:
                continue
            stream = BytesIO()
            write_snapshot(stream, fields, username, key)
            db.execute("INSERT OR REPLACE INTO workspace_nodes VALUES (?, ?, ?)",
                       (address, fingerprint, stream.getvalue()))
        parents = {address for address, _ in retained}
        fingerprints.update((address, fingerprint) for address, fingerprint in existing.items()
                            if len(address) > PROJECT_ADDRESS_LENGTH and address[:PROJECT_ADDRESS_LENGTH] in parents)
        db.executemany("DELETE FROM workspace_nodes WHERE path = ?",
                       ((address,) for address in existing.keys() - fingerprints.keys()))
        if state and existing == fingerprints:
            return state[0]
        token = uuid4().hex
        db.execute("INSERT OR REPLACE INTO workspace_state VALUES (1, ?, ?)",
                   (token, _signature(key, token, fingerprints)))
    for address, project in retained:
        project.source = (path, address, username, key, token)
    return token
