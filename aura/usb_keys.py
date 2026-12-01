"""Revocable USB bearer credentials for local AURA accounts.

The drive stores a random secret, never the password or account role.
The registered local credential wraps the document key under that secret.
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
from datetime import datetime

from . import auth

FOLDER = "AURA_KEYS"
FORMAT = "AURA_USB_KEY_V1"


def removable_roots():
    if os.name != "nt":
        return []
    api=ctypes.WinDLL("kernel32",use_last_error=True)
    api.GetDriveTypeW.argtypes=[ctypes.c_wchar_p]
    api.GetDriveTypeW.restype=ctypes.c_uint
    mask=api.GetLogicalDrives()
    return [Path(chr(65+i)+":\\") for i in range(26)
            if mask & (1<<i) and api.GetDriveTypeW(chr(65+i)+":\\")==2]


def _fingerprint(user):
    return hashlib.sha256((user["salt"]+user["hash"]).encode("ascii")).hexdigest()


def issue_key(username,password,drive,label=""):
    user,key=auth.login(username,password)
    secret=secrets.token_bytes(32)
    key_id=secrets.token_hex(16)
    folder=Path(drive)/FOLDER
    folder.mkdir(parents=True,exist_ok=True)
    path=folder/(key_id+".json")
    payload={"format":FORMAT,"userId":user["id"],"keyId":key_id,
             "secret":base64.b64encode(secret).decode("ascii")}
    entry={"id":key_id,"label":label.strip() or "Флешка",
           "created":datetime.now().isoformat(timespec="seconds"),
           "digest":hashlib.sha256(secret).hexdigest(),"fingerprint":_fingerprint(user),
           "wrappedKey":auth.encrypt_document(base64.b64encode(key).decode("ascii"),user["username"],secret)}
    data=auth.load_users()
    record=next(u for u in data["users"] if u["id"]==user["id"])
    record.setdefault("usbKeys",[]).append(entry)
    # Exclusive creation never overwrites another key or account on the drive.
    with path.open("x",encoding="utf-8") as output:
        json.dump(payload,output,ensure_ascii=False)
    try:
        auth.save_users(data)
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return path


def _read_key(path):
    path=Path(path)
    if not path.is_file() or path.stat().st_size>16384:
        raise ValueError("Некорректный файл ключа.")
    payload=json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload,dict) or payload.get("format")!=FORMAT:
        raise ValueError("Неизвестный формат ключа.")
    secret=base64.b64decode(payload["secret"],validate=True)
    if len(secret)!=32:
        raise ValueError("Повреждённый ключ.")
    data=auth.load_users()
    user=next((u for u in data["users"] if u["id"]==payload.get("userId")),None)
    entry=next((k for k in (user or {}).get("usbKeys",[]) if k["id"]==payload.get("keyId")),None)
    if not user or not entry or entry.get("revoked"):
        raise ValueError("Ключ не зарегистрирован на этом компьютере или отозван.")
    if not hmac.compare_digest(entry["digest"],hashlib.sha256(secret).hexdigest()) or not hmac.compare_digest(entry["fingerprint"],_fingerprint(user)):
        raise ValueError("Ключ недействителен; создайте его заново после смены пароля.")
    return user,entry,secret


def login_with_key(path):
    # Re-read on click: a removed drive or a newly revoked key must not log in.
    user,entry,secret=_read_key(path)
    key=base64.b64decode(auth.decrypt_document(entry["wrappedKey"],user["username"],secret),validate=True)
    if len(key)!=32:raise ValueError("Повреждённый ключ шифрования.")
    return user,key


def discover_keys(roots=None):
    result=[]
    for root in removable_roots() if roots is None else roots:
        folder=Path(root)/FOLDER
        try:
            paths=list(folder.glob("*.json"))[:256]
        except OSError:
            continue
        for path in paths:
            try:
                user,entry,_secret=_read_key(path)
                result.append({"path":str(path),"username":user["username"],
                               "display":user.get("display") or user["username"],
                               "label":entry["label"],"keyId":entry["id"]})
            except (OSError,ValueError,KeyError,TypeError):
                continue
    return result


def revoke_key(username,password,key_id):
    user,_=auth.login(username,password)
    data=auth.load_users()
    record=next(u for u in data["users"] if u["id"]==user["id"])
    for entry in record.get("usbKeys",[]):
        if entry["id"]==key_id:
            entry["revoked"]=datetime.now().isoformat(timespec="seconds")
            auth.save_users(data)
            return
    raise ValueError("Ключ не найден.")
