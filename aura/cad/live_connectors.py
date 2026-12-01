"""Read the actual active CAD document through a CAD-specific connector."""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from .live import GrabError, nx_looks_managed, teamcenter_running
from .live_tree import _run_sw_dump
from .systems import get_system
from .journals.aura_bridge import mailbox


DIRECT_SYSTEMS = ("nx", "kompas", "tflex", "nanocad", "solidworks", "fusion", "catia", "freecad")
JOURNALS = Path(__file__).with_name("journals")
BRIDGED_SYSTEMS = {"fusion", "freecad"}


def _powershell(name, *args, timeout):
    return subprocess.run(
        ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File",
         str(JOURNALS / name), *map(str, args)],
        capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _read_nx():
    with tempfile.TemporaryDirectory(prefix="aura_nx_active_") as folder:
        work = Path(folder)
        source = (JOURNALS / "nx_dump_tree.py").read_text(encoding="utf-8")
        journal = work / "AURA-Import-Assembly.py"
        # Use a Python literal so Cyrillic paths and backslashes survive NX's journal loader.
        source = source.replace('r"__OUT_DIR__"', ascii(str(work))).replace("LIVE = False", "LIVE = True")
        journal.write_text(source, encoding="utf-8")
        result = _powershell("launch_nx.ps1", "-JournalPath", journal, timeout=25)
        if result.returncode:
            raise RuntimeError(result.stderr.strip() or "NX не открыл окно воспроизведения журнала.")
        output = work / "dump.json"
        deadline = time.monotonic() + 900
        while time.monotonic() < deadline:
            if output.exists():
                try:
                    dump = json.loads(output.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, PermissionError):
                    time.sleep(.2)
                    continue
                return dump
            time.sleep(.2)
    raise RuntimeError("NX не вернул состав. Проверьте открытые окна и команды в NX.")


def _read_com(system):
    with tempfile.TemporaryDirectory(prefix="aura_cad_active_") as folder:
        output = Path(folder) / "dump.json"
        if system == "tflex":
            result = _powershell("read_active_tflex.ps1", "-Output", output, timeout=120)
        else:
            result = _powershell("read_active_com.ps1", "-System", system, "-Output", output, timeout=120)
        if not output.exists():
            raise RuntimeError(result.stderr.strip() or "CAD не вернула данные открытого документа.")
        return json.loads(output.read_text(encoding="utf-8"))


def _read_bridge(system):
    directory = mailbox(system)
    directory.mkdir(parents=True, exist_ok=True)
    name = uuid4().hex
    request = directory / (name + ".request")
    response = directory / (name + ".json")
    started = directory / (name + ".started")
    request.touch(exist_ok=False)
    try:
        submitted = time.monotonic()
        while time.monotonic() - submitted < 180:
            if response.exists():
                return json.loads(response.read_text(encoding="utf-8"))
            if not started.exists() and time.monotonic() - submitted >= 15:
                raise RuntimeError("Коннектор не ответил. Откройте сборку и запустите коннектор AURA внутри CAD.")
            time.sleep(.2)
    finally:
        request.unlink(missing_ok=True)
        response.unlink(missing_ok=True)
        started.unlink(missing_ok=True)
    raise RuntimeError("CAD приняла запрос, но чтение сборки заняло более трёх минут.")


def read_active_document(system, *, on_progress=None):
    title = get_system(system)
    name = title.name if title else system
    try:
        if system == "nx":
            dump = _read_nx()
        elif system == "solidworks":
            dump = _run_sw_dump(None, on_progress=on_progress)
        elif system in {"kompas", "catia", "nanocad", "tflex"}:
            dump = _read_com(system)
        elif system in BRIDGED_SYSTEMS:
            dump = _read_bridge(system)
        else:
            raise RuntimeError("Прямой импорт для этой CAD ещё не настроен.")
        if not dump or not isinstance(dump.get("root"), dict) or not dump["root"].get("name"):
            raise RuntimeError((dump or {}).get("error") or "Не удалось прочитать активную 3D-модель.")
        if dump.get("system") != system:
            raise RuntimeError("Ответ получен от другой CAD-системы.")
        return dump
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        managed = system == "nx" and (nx_looks_managed() or teamcenter_running())
        raise GrabError(system, f"{name}. {error}", managed=managed) from error
