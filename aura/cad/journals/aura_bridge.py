"""User-local, read-only requests for an already running CAD add-in."""

import json
import os
import re
import time
from pathlib import Path


def mailbox(system):
    return Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "AURA PLM" / "CAD bridge" / system


def pending(system):
    directory = mailbox(system)
    for path in directory.glob("*.request"):
        if not re.fullmatch(r"[a-f0-9]{32}", path.stem):
            continue
        try:
            if (time.time() - path.stat().st_mtime <= 20
                    and not path.with_suffix(".started").exists()
                    and not path.with_suffix(".json").exists()):
                yield path
        except FileNotFoundError:
            continue


def respond(system, reader):
    for request in pending(system):
        started = request.with_suffix(".started")
        try:
            started.touch(exist_ok=False)
        except FileExistsError:
            continue
        try:
            payload = {"system": system, "root": reader()}
        except Exception as error:
            payload = {"system": system, "error": str(error)}
        try:
            if request.exists():
                temporary = request.with_suffix(".tmp")
                temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                if request.exists():
                    os.replace(temporary, request.with_suffix(".json"))
                else:
                    temporary.unlink(missing_ok=True)
        finally:
            if not request.exists():
                started.unlink(missing_ok=True)
