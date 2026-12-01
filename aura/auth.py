"""Аккаунты AURA PLM: вход, хеш пароля, шифрование документов."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from datetime import datetime
from pathlib import Path

from .model import uid

ROUNDS = 180_000
MAGIC = "AURAENC1"


def users_path() -> Path:
    root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    folder = root / "AURA_PLM"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "users.json"


def load_users() -> dict:
    path = users_path()
    if not path.exists():
        return {"users": []}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"users": []}


def save_users(data: dict) -> None:
    data.setdefault("users", [])
    data.setdefault("delete_requests", [])
    if data["users"] and not any(u.get("role") == "admin" for u in data["users"]):
        data["users"][0]["role"] = "admin"
    users_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def is_admin(user: dict | None) -> bool:
    if not user:
        return False
    if user.get("role") == "admin":
        return True
    rec = find_user(user.get("username") or "")
    return bool(rec and rec.get("role") == "admin")


def admin_name() -> str:
    for u in load_users().get("users") or []:
        if u.get("role") == "admin":
            return str(u.get("username") or "")
    users = load_users().get("users") or []
    return str(users[0].get("username") or "") if users else ""


def can_edit(user: dict | None) -> bool:
    """Use the persisted permission, including changes made after login."""
    if not user:
        return False
    record = find_user(user.get("username") or "")
    return bool(record and (record.get("role") == "admin" or record.get("canEdit", True)))


def set_edit_permission(actor: str, username: str, allowed: bool) -> None:
    data = load_users()
    users = data.get("users") or []
    admin = next((u for u in users if u.get("username", "").casefold() == actor.casefold()), None)
    if not admin or admin.get("role") != "admin":
        raise PermissionError("Изменять права может только администратор.")
    target = next((u for u in users if u.get("username", "").casefold() == username.casefold()), None)
    if target is None:
        raise ValueError("Учётная запись не найдена.")
    if target.get("role") == "admin" and not allowed:
        raise ValueError("Администратору нельзя запретить редактирование.")
    target["canEdit"] = bool(allowed)
    save_users(data)


def _hash_pw(password: str, salt: bytes, rounds: int = ROUNDS) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds, dklen=32)


def derive_key(password: str, salt: bytes, rounds: int = ROUNDS) -> bytes:
    return _hash_pw(password, salt, rounds)


def find_user(username: str) -> dict | None:
    name = username.strip().casefold()
    for u in load_users().get("users") or []:
        if str(u.get("username") or "").casefold() == name:
            return u
    return None


def register_user(username: str, password: str, display: str = "") -> dict:
    username = username.strip()
    if len(username) < 2:
        raise ValueError("Логин слишком короткий.")
    if len(password) < 4:
        raise ValueError("Пароль не короче 4 символов.")
    if find_user(username):
        raise ValueError("Такой пользователь уже есть.")
    salt = os.urandom(16)
    data = load_users()
    rec = {
        "id": uid("usr"),
        "username": username,
        "display": (display or username).strip(),
        "salt": salt.hex(),
        "hash": _hash_pw(password, salt).hex(),
        "rounds": ROUNDS,
        "role": "admin" if not (data.get("users") or []) else "user",
        "canEdit": True,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    data.setdefault("users", []).append(rec)
    save_users(data)
    return rec


def verify_password(record: dict, password: str) -> bool:
    salt = bytes.fromhex(record["salt"])
    rounds = int(record.get("rounds") or ROUNDS)
    expected = bytes.fromhex(record["hash"])
    got = _hash_pw(password, salt, rounds)
    return hmac.compare_digest(expected, got)


def login(username: str, password: str) -> tuple[dict, bytes]:
    rec = find_user(username)
    if not rec or not verify_password(rec, password):
        raise ValueError("Неверный логин или пароль.")
    salt = bytes.fromhex(rec["salt"])
    rounds = int(rec.get("rounds") or ROUNDS)
    return rec, derive_key(password, salt, rounds)


def change_password(username: str, old: str, new: str) -> tuple[dict, bytes]:
    rec, _old_key = login(username, old)
    if len(new) < 4:
        raise ValueError("Новый пароль не короче 4 символов.")
    salt = os.urandom(16)
    rec["salt"] = salt.hex()
    rec["hash"] = _hash_pw(new, salt).hex()
    rec["rounds"] = ROUNDS
    data = load_users()
    users = []
    for u in data.get("users") or []:
        if str(u.get("id")) == rec["id"]:
            users.append(rec)
        else:
            users.append(u)
    data["users"] = users
    save_users(data)
    return rec, derive_key(new, salt, ROUNDS)


def _keystream(key: bytes, iv: bytes, length: int, counter: int = 0) -> bytes:
    out = bytearray()
    prefix = key + iv
    while len(out) < length:
        block = hashlib.sha256(prefix + counter.to_bytes(8, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_document(plain: str, username: str, key: bytes) -> str:
    data = plain.encode("utf-8")
    iv = os.urandom(16)
    ct = bytes(a ^ b for a, b in zip(data, _keystream(key, iv, len(data))))
    tag = hmac.new(key, iv + ct, hashlib.sha256).digest()
    payload = base64.b64encode(iv + tag + ct).decode("ascii")
    return "\n".join([
        MAGIC,
        f"owner={username}",
        f"payload={payload}",
        "",
    ])


def is_encrypted(text: str) -> bool:
    return (text or "").lstrip().startswith(MAGIC)


def peek_owner(text: str) -> str | None:
    if not is_encrypted(text):
        return None
    for line in text.splitlines()[:8]:
        if line.startswith("owner="):
            return line.split("=", 1)[1].strip()
    return None


def decrypt_document(text: str, username: str, key: bytes) -> str:
    owner = peek_owner(text)
    if owner and owner.casefold() != username.strip().casefold():
        raise PermissionError(f"Файл принадлежит пользователю «{owner}».")
    payload = ""
    for line in text.splitlines():
        if line.startswith("payload="):
            payload = line.split("=", 1)[1].strip()
            break
    if not payload:
        raise ValueError("Повреждённый защищённый файл.")
    blob = base64.b64decode(payload)
    if len(blob) < 48:
        raise ValueError("Повреждённый защищённый файл.")
    iv, tag, ct = blob[:16], blob[16:48], blob[48:]
    expect = hmac.new(key, iv + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expect):
        raise PermissionError("Неверный пароль или файл повреждён.")
    plain = bytes(a ^ b for a, b in zip(ct, _keystream(key, iv, len(ct))))
    return plain.decode("utf-8")


def encrypted_document_chunks(stream, username: str | None, key: bytes | None):
    """Return an authenticated stream of plaintext chunks for AURAENC1."""
    if stream.readline(32).rstrip(b"\r\n") != MAGIC.encode("ascii"):
        return None
    owner_line = stream.readline(65536)
    if not owner_line.startswith(b"owner=") or not owner_line.endswith(b"\n") or stream.read(8) != b"payload=":
        return None
    owner = owner_line[6:].decode("utf-8").strip()
    if username and owner and owner.casefold() != username.casefold():
        raise PermissionError(f"Файл принадлежит пользователю «{owner}».")
    if not username or not key:
        raise PermissionError("Чтобы открыть файл, войдите в аккаунт.")

    envelope = base64.b64decode(stream.read(64), validate=True)
    if len(envelope) != 48:
        raise ValueError("Повреждённый защищённый файл.")
    iv, tag = envelope[:16], envelope[16:]
    digest = hmac.new(key, iv, hashlib.sha256)
    return _legacy_payload_chunks(stream, key, iv, tag, digest)


def _legacy_payload_chunks(stream, key, iv, tag, digest):
    offset = 0
    # A base64 block decodes to a whole number of 32-byte keystream blocks.
    while chunk := stream.read(1024 * 1024):
        encoded, end, _ = chunk.partition(b"\n")
        ciphertext = base64.b64decode(encoded.rstrip(b"\r"), validate=True)
        digest.update(ciphertext)
        if ciphertext:
            mask = _keystream(key, iv, len(ciphertext), offset // 32)
            decoded = int.from_bytes(ciphertext, "little") ^ int.from_bytes(mask, "little")
            offset += len(ciphertext)
            yield decoded.to_bytes(len(ciphertext), "little")
        if end:
            break
    if not hmac.compare_digest(tag, digest.digest()):
        raise PermissionError("Неверный пароль или файл повреждён.")


def read_encrypted_document(stream, username: str | None, key: bytes | None) -> bytearray | None:
    chunks = encrypted_document_chunks(stream, username, key)
    if chunks is None:
        return None
    plain = bytearray()
    for chunk in chunks:
        plain.extend(chunk)
    return plain


def add_delete_request(username: str, payload: dict) -> dict:
    data = load_users()
    requests = data.setdefault("delete_requests", [])
    for request in requests:
        if request.get("status") == "pending" and _same_delete_target(request, {**payload, "username": username}):
            return request
    req = {
        "id": uid("del"),
        "username": username,
        "status": "pending",
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        **payload,
    }
    requests.append(req)
    save_users(data)
    return req


def list_delete_requests(status: str | None = "pending") -> list:
    reqs = load_users().get("delete_requests") or []
    if status:
        return [r for r in reqs if r.get("status") == status]
    return list(reqs)


def set_delete_request(req_id: str, status: str) -> dict | None:
    data = load_users()
    pending = [r for r in data.get("delete_requests") or [] if r.get("status") == "pending"]
    found = next((r for r in pending if r.get("id") == req_id), None)
    if found is None:
        return None
    resolved = datetime.now().strftime("%Y-%m-%d %H:%M")
    for r in pending:
        if _same_delete_target(r, found):
            r.update(status=status, resolved=resolved)
    save_users(data)
    return found


def _same_delete_target(a: dict, b: dict) -> bool:
    return (a.get("username", "").casefold() == b.get("username", "").casefold()
            and all(a.get(k) == b.get(k) for k in ("kind", "projectId", "assemblyId", "partId", "nodeId")))


def user_vault_root(username: str) -> Path:
    rec = find_user(username) if username else None
    raw = str((rec or {}).get("vault") or "").strip()
    if raw:
        return Path(raw)
    from .vault import slug

    return Path.home() / "Documents" / "AURA_Vault" / slug(username or "user", "user")


def set_user_vault_path(username: str, path: str | Path) -> None:
    target = (username or "").strip().casefold()
    if not target:
        return
    data = load_users()
    found = False
    saved = str(Path(path).resolve())
    for user in data.get("users") or []:
        if str(user.get("username") or "").casefold() == target:
            user["vault"] = saved
            found = True
            break
    if found:
        save_users(data)
