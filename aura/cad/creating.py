"""Создание пустых документов средствами установленной CAD."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .systems import get_system
from ..vault import CREATE_NO_WINDOW, find_cad_executable, launch_cad, slug


PART_FIELDS = {
    "name": "Наименование",
    "designation": "Обозначение",
    "productType": "Тип изделия",
    "revision": "Ревизия",
    "material": "Материал",
    "coating": "Покрытие",
    "drawnBy": "Разработал",
    "checkedBy": "Проверил",
    "date": "Дата",
    "notes": "Примечания",
}
COM_CREATORS = {"solidworks", "kompas", "inventor", "autocad", "catia"}
NATIVE_CREATORS = COM_CREATORS | {"nx", "freecad"}
JOURNALS = Path(__file__).with_name("journals")


def _run(command: list[str], cwd: Path, env: dict | None = None) -> None:
    result = subprocess.run(command, cwd=cwd, capture_output=True, encoding="utf-8",
                            errors="replace", creationflags=CREATE_NO_WINDOW, timeout=180, env=env)
    if result.returncode:
        report = cwd / "dump.json"
        if report.is_file():
            error = json.loads(report.read_text(encoding="utf-8")).get("error")
            if error:
                raise RuntimeError(error)
        detail = (result.stderr.strip() or result.stdout.strip())[-2000:]
        raise RuntimeError(detail or f"CAD завершила команду с кодом {result.returncode}.")


def _create_with_journal(system_id: str, target: Path, props: dict, work: Path) -> None:
    env = None
    if system_id == "nx":
        from .live_tree import nx_base_dir, nx_run_journal

        runner = nx_run_journal()
        if not runner:
            raise RuntimeError("Не найден NX run_journal.exe.")
        env = {**os.environ, "UGII_BASE_DIR": str(nx_base_dir())}
        source = """import NXOpen
session = NXOpen.Session.GetSession()
part = session.Parts.NewBaseDisplay(path, NXOpen.BasePart.Units.Millimeters)
for title, value in properties.items():
    part.SetUserAttribute(title, -1, value, NXOpen.Update.Option.Now)
status = part.Save(NXOpen.BasePart.SaveComponents.FalseValue, NXOpen.BasePart.CloseAfterSave.FalseValue)
status.Dispose()
"""
    else:
        executable = find_cad_executable(system_id)
        if not executable:
            raise RuntimeError("Исполняемый файл FreeCAD не найден.")
        runner = Path(os.environ.get("FREECAD_PYTHON") or executable.with_name("python.exe"))
        source = """import FreeCAD as App
doc = App.newDocument("AuraPart")
doc.Label = properties["Наименование"]
doc.CreatedBy = properties.get("Разработал", "")
doc.Comment = properties.get("Примечания", "")
doc.Meta = properties
doc.FileName = path
doc.save()
"""
    if not runner.is_file():
        raise RuntimeError(f"Не найден компонент CAD для создания файла: {runner.name}.")
    journal = work / "create_part.py"
    journal.write_text(f"path = {ascii(str(target))}\nproperties = {ascii(props)}\n" + source, encoding="utf-8")
    _run([str(runner), str(journal)], runner.parent, env)


def create_cad_part(system_id: str, folder: Path, part: dict, template: Path | None = None) -> tuple[Path, str]:
    system = get_system(system_id)
    if not system or not system.part_ext:
        raise ValueError("Выберите CAD для создания детали.")
    folder = folder.resolve()
    stem = slug(part.get("designation") or part["name"], "part")
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", stem.split(".")[0], re.I):
        stem = "_" + stem
    target = folder / (stem + system.part_ext[0])
    if target.exists():
        raise FileExistsError(f"Файл уже существует: {target}")
    props = {label: str(part[key]) for key, label in PART_FIELDS.items() if part.get(key)}
    props["AURA ID"] = part["id"]

    if system_id in COM_CREATORS:
        with TemporaryDirectory(prefix="aura_cad_") as tmp:
            work = Path(tmp)
            request = work / "part.json"
            request.write_text(json.dumps({"path": str(target), "part": part_fields(part), "properties": props}),
                               encoding="utf-8-sig")
            command = ["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File"]
            if system_id == "solidworks":
                env = {**os.environ, "AURA_SW_ACTION": "create-part", "AURA_SW_OUT": str(work)}
                _run(command + [str(JOURNALS / "sw_dump.ps1")], work, env)
            else:
                _run(command + [str(JOURNALS / "create_part_com.ps1"), system_id, str(request)], work)
    elif system_id in NATIVE_CREATORS:
        with TemporaryDirectory(prefix="aura_cad_") as tmp:
            _create_with_journal(system_id, target, props, Path(tmp))
    else:
        if template is None or template.suffix.lower() != target.suffix.lower() or not template.is_file():
            raise ValueError(f"Выберите пустой шаблон {target.suffix} для {system.name}.")
        if not template.stat().st_size:
            raise ValueError("Шаблон имеет размер 0 байт.")
        with template.open("rb") as source, target.open("xb") as dest:
            shutil.copyfileobj(source, dest)

    if not target.is_file() or not target.stat().st_size:
        raise RuntimeError(f"{system.name} не сохранила новый документ.")
    if system_id not in COM_CREATORS:
        try:
            launch_cad(system_id, target)
        except OSError as exc:
            return target, f"Файл сохранён, но CAD не открылась: {exc}"
    return target, ""


def part_fields(part: dict) -> dict:
    return {key: str(part.get(key) or "") for key in PART_FIELDS}


def write_cad_properties(folder: Path, part: dict) -> None:
    payload = {"id": part["id"], **part_fields(part)}
    (folder / "cad-properties.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
