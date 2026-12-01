"""Живое дерево из запущенной CAD: NX (журнал) и SolidWorks (COM)."""

from __future__ import annotations

import json
import ntpath
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ..model import new_assembly, new_part, new_project
from .parse import clean_cad_name, looks_like_designation

CREATE_NO_WINDOW = 0x08000000
JOURNAL = Path(__file__).resolve().parent / "journals" / "nx_dump_tree.py"


def nx_base_dir() -> Path | None:
    def valid_base(raw):
        path = Path(raw)
        for candidate in (path, path.parent):
            if any((candidate / folder / "run_journal.exe").is_file() for folder in ("NXBIN", "UGII")):
                return candidate
        return None

    for env in ("UGII_BASE_DIR", "UGII_ROOT_DIR"):
        raw = os.environ.get(env) or ""
        if raw:
            base = valid_base(raw)
            if base:
                return base
    candidates = []
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            for branch in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
                try:
                    with winreg.OpenKey(hive, branch) as key:
                        for i in range(winreg.QueryInfoKey(key)[0]):
                            try:
                                with winreg.OpenKey(key, winreg.EnumKey(key, i)) as entry:
                                    name = str(winreg.QueryValueEx(entry, "DisplayName")[0])
                                    if re.search(r"\bNX\b", name, re.I):
                                        candidates.append(Path(winreg.QueryValueEx(entry, "InstallLocation")[0]))
                            except OSError:
                                continue
                except OSError:
                    pass
    except ImportError:
        pass
    roots = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Siemens", Path(r"C:\Siemens")]
    for root in roots:
        if root.is_dir():
            candidates.extend(child for child in root.iterdir() if child.is_dir())
    def version_key(path):
        return tuple(int(n) for n in re.findall(r"\d+", path.name))
    for candidate in sorted(candidates, key=version_key, reverse=True):
        base = valid_base(candidate)
        if base:
            return base
    return None


def nx_run_journal() -> Path | None:
    base = nx_base_dir()
    if base is None:
        return None
    for folder in ("NXBIN", "UGII"):
        exe = base / folder / "run_journal.exe"
        if exe.is_file():
            return exe
    return None


def cad_running(*exe_names: str) -> bool:
    names = {n.lower() for n in exe_names}
    try:
        raw = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            creationflags=CREATE_NO_WINDOW,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    except Exception:
        return False
    text = raw.decode("cp866", errors="ignore") or raw.decode("utf-8", errors="ignore")
    for line in text.splitlines():
        exe = line.strip().strip('"').split('","')[0].strip('"').lower()
        if exe in names:
            return True
    return False


def dump_nx_tree(timeout: int = 900, source: str | Path | None = None) -> dict | None:
    """Снять дерево отображаемой сборки NX. None, если NX не запущен."""
    if source is None:
        from .live import active_document_path
        source = active_document_path("nx")
        if source is None:
            return {"error": "Не найден локальный файл открытой сборки NX. Укажите .prt; для Teamcenter используйте PLMXML."}
    return _run_nx_journal(source, timeout)


def _run_nx_journal(source: str | Path, timeout: int, *, photo: Path | None = None,
                    quest_glb: Path | None = None) -> dict:
    exe = nx_run_journal()
    if exe is None:
        return {"error": "Не найден NX run_journal.exe. Проверьте установку NX и UGII_BASE_DIR."}
    work = Path(tempfile.mkdtemp(prefix="aura_nx_dump_"))
    try:
        template = JOURNAL.read_text(encoding="utf-8")
        journal = work / "nx_dump_tree.py"
        journal.write_text(template.replace('r"__OUT_DIR__"', ascii(str(work))), encoding="utf-8")
        env = os.environ.copy()
        env["AURA_NX_FILE"] = str(Path(source).resolve())
        env["AURA_NX_ACTION"] = "capture" if photo is not None else "import"
        if quest_glb is not None:
            env["AURA_NX_ACTION"] = "quest-glb"
            env["AURA_NX_GLB"] = str(quest_glb)
        base = nx_base_dir()
        if base:
            env["UGII_BASE_DIR"] = str(base)
        log_path = work / "run_journal.log"
        with open(log_path, "w", encoding="utf-8") as logf:
            proc = subprocess.run(
                [str(exe), str(journal)],
                cwd=str(exe.parent),
                env=env,
                stdout=logf,
                stderr=subprocess.STDOUT,
                timeout=timeout,
                creationflags=CREATE_NO_WINDOW,
            )
        dump_path = work / "dump.json"
        if not dump_path.exists():
            tail = log_path.read_text(encoding="utf-8", errors="replace")[-1600:]
            return {"error": "NX не вернул результат (код %s). %s" % (proc.returncode, tail)}
        data = json.loads(dump_path.read_text(encoding="utf-8"))
        if data.get("error"):
            return {"error": data["error"]}
        if quest_glb is not None:
            return data
        if photo is not None:
            shutil.copyfile(work / "cover.bmp", photo)
            return {"photo": str(photo)}
        if not data.get("root"):
            return {"error": "NX вернул пустое дерево."}
        data["_journal_exit"] = proc.returncode
        return data
    except Exception as exc:
        return {"error": "Ошибка чтения NX: " + str(exc)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


_SW_SCRIPT_FILE = Path(__file__).resolve().parent / "journals" / "sw_dump.ps1"


def _release_sw() -> None:
    """Снять флаг занятости, если чтение оборвалось и SolidWorks остался заблокирован."""
    script = (
        "$ids = @('SldWorks.Application') + @(Get-ChildItem 'Registry::HKEY_CLASSES_ROOT' | "
        "Where-Object { $_.PSChildName -match '^SldWorks\\.Application\\.\\d+$' } | "
        "ForEach-Object { $_.PSChildName });"
        "foreach ($id in $ids) { try { $a = [Runtime.InteropServices.Marshal]::GetActiveObject($id);"
        " if ($a) { try { $a.CommandInProgress = $false } catch {}; try { $a.UserControl = $true } catch {}; break } } catch {} }"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass", "-Command", script],
            timeout=25,
            creationflags=CREATE_NO_WINDOW,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception:
        return


def _run_sw_dump(source: str | Path | None = None, timeout: int = 900, *,
                 photo: Path | None = None, configuration: str = "",
                 calculate_mass: bool = False, on_progress=None,
                 quest_step: Path | None = None, quest_glb: Path | None = None,
                 quest_expected: str = "") -> dict:
    """Открыть файл в SolidWorks и снять дерево. source=None — уже открытый документ."""
    work = Path(tempfile.mkdtemp(prefix="aura_sw_dump_"))
    log_path = work / "sw.log"
    progress_path = work / "sw-progress.log"
    try:
        script = _SW_SCRIPT_FILE
        if not script.exists():
            return {"error": "Нет сценария чтения SolidWorks."}
        env = os.environ.copy()
        env["AURA_SW_OUT"] = str(work)
        env["AURA_SW_FILE"] = str(Path(source).resolve()) if source else ""
        env["AURA_SW_ACTION"] = "capture" if photo is not None else "import"
        if calculate_mass:
            env["AURA_SW_ACTION"] = "mass"
        if quest_step is not None:
            env["AURA_SW_ACTION"] = "quest-glb" if quest_glb is not None else "quest-step"
            env["AURA_SW_STEP"] = str(quest_step)
            env["AURA_SW_GLB"] = str(quest_glb) if quest_glb is not None else ""
            env["AURA_SW_QUEST_EXPECTED"] = quest_expected
        env["AURA_SW_CONFIG"] = configuration
        with open(log_path, "w", encoding="utf-8", errors="replace") as logf:
            proc = subprocess.Popen(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-STA",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(script),
                ],
                env=env,
                creationflags=CREATE_NO_WINDOW,
                stdout=logf,
                stderr=subprocess.STDOUT,
            )
            last_progress = 0
            phase = ""
            phase_timeout = min(timeout, 45) if quest_step is not None else timeout
            deadline = time.monotonic() + phase_timeout
            while True:
                try:
                    proc.wait(timeout=min(5, max(0, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    try:
                        progress = progress_path.stat().st_size
                    except FileNotFoundError:
                        progress = 0
                    if progress > last_progress:
                        last_progress = progress
                        try:
                            lines = progress_path.read_text(encoding="utf-8", errors="replace").splitlines()
                            if lines:
                                phase = lines[-1]
                        except OSError:
                            pass
                        if quest_step is not None and phase in (
                            "Подключаемся к SOLIDWORKS", "Ищем документ SOLIDWORKS",
                        ):
                            phase_timeout = min(timeout, 45)
                        else:
                            phase_timeout = timeout
                        deadline = time.monotonic() + phase_timeout
                        if on_progress is not None and phase:
                            on_progress(phase)
                    if time.monotonic() < deadline:
                        continue
                    proc.kill()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    if quest_step is None:
                        _release_sw()
                    message = (f"SolidWorks не создал снимок за {timeout} с." if photo is not None
                               else f"Чтение SolidWorks не продвинулось за {timeout} с.")
                    if calculate_mass:
                        message = f"SolidWorks не рассчитал физические свойства за {timeout} с."
                    if quest_step is not None:
                        message = f"SOLIDWORKS не продвинулся на текущем этапе за {phase_timeout} с."
                    if phase:
                        message += f" Последний этап — {phase}."
                    return {"error": message}
        dump_path = work / "dump.json"
        if not dump_path.exists():
            tail = ""
            if log_path.exists():
                tail = log_path.read_text(encoding="utf-8", errors="replace").strip()[-400:]
            msg = f"SolidWorks не ответил (код {proc.returncode})."
            if tail:
                msg = f"{msg} {tail}"
            return {"error": msg}
        data = json.loads(dump_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"error": "SolidWorks вернул пустой ответ."}
        if photo is not None and not data.get("error"):
            shutil.copyfile(work / "cover.png", photo)
            return {"photo": str(photo)}
        return data
    except Exception as exc:
        return {"error": str(exc)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def dump_sw_file(path: str | Path, timeout: int = 900, *, on_progress=None) -> dict:
    return _run_sw_dump(path, timeout=timeout, on_progress=on_progress)


def calculate_sw_mass(path: Path, configuration: str = "") -> dict:
    return _run_sw_dump(path, configuration=configuration, calculate_mass=True)


def dump_sw_tree(timeout: int = 900) -> dict | None:
    if not cad_running("sldworks.exe"):
        return None
    data = _run_sw_dump(None, timeout=timeout)
    if not data or data.get("error") or not data.get("root"):
        return None
    return data



def dump_live_tree(system_id: str | None) -> dict | None:
    sid = (system_id or "").lower()
    if sid == "nx" or (not sid and cad_running("ugraf.exe")):
        data = dump_nx_tree()
        if data:
            return data
    if sid in {"", "solidworks"}:
        data = dump_sw_tree()
        if data:
            return data
    return None


def _file_in_dump(node: dict, path: Path) -> bool:
    raw = node.get("file") or ""
    if raw:
        try:
            if Path(raw).resolve() == path.resolve():
                return True
        except OSError:
            pass
        if Path(raw).name.lower() == path.name.lower():
            return True
        if clean_cad_name(Path(raw).stem).lower() == clean_cad_name(path.stem).lower():
            return True
    children = node.get("children") or []
    if isinstance(children, dict):
        children = [children]
    for ch in children:
        if isinstance(ch, dict) and _file_in_dump(ch, path):
            return True
    return False


def dump_matches_source(dump: dict, source: str | Path | None) -> bool:
    if source is None:
        return True
    path = Path(source)
    root = dump.get("root") or {}
    raw = root.get("file") or ""
    if path.is_dir():
        if raw:
            try:
                rp = Path(raw).resolve()
                return path.resolve() in rp.parents or rp.parent.resolve() == path.resolve()
            except OSError:
                return False
        return False
    if not path.exists():
        return False
    return _file_in_dump(root, path)


def _is_library_path(path: str) -> bool:
    low = str(path or "").replace("/", "\\").lower()
    return "\\toolbox\\" in low or "\\solidworks data\\" in low


def _append_note(node: dict, note: str) -> None:
    note = (note or "").strip()
    if not note:
        return
    prev = (node.get("notes") or "").strip()
    if note in prev:
        return
    node["notes"] = f"{prev}; {note}".strip("; ") if prev else note


def apply_cad_props(node: dict, item: dict) -> None:
    node["cadMetadata"] = {key: item[key] for key in (
        "file", "componentId", "instanceName", "instances", "configuration", "referenceSet",
        "suppressed", "customProperties", "previewSource", "massDeferred"
    ) if key in item}
    name = clean_cad_name(item.get("name") or "") or (item.get("name") or "")
    if name:
        node["name"] = name
    des = clean_cad_name(item.get("designation") or "") or (item.get("designation") or "")
    if des:
        node["designation"] = des
    elif looks_like_designation(name):
        node["designation"] = name
    if item.get("material"):
        node["material"] = str(item["material"]).strip()
    if item.get("revision"):
        node["revision"] = str(item["revision"]).strip()
    if item.get("drawnBy"):
        node["drawnBy"] = str(item["drawnBy"]).strip()
    if item.get("checkedBy"):
        node["checkedBy"] = str(item["checkedBy"]).strip()
    try:
        node["mass"] = float(item.get("mass") or 0)
    except (TypeError, ValueError):
        node["mass"] = 0
    try:
        node["volume"] = float(item.get("volume") or 0)
    except (TypeError, ValueError):
        node["volume"] = 0
    try:
        node["density"] = float(item.get("density") or 0)
    except (TypeError, ValueError):
        node["density"] = 0
    node["massUnit"] = item.get("massUnit") or "кг"
    photo = item.get("photo") or ""
    if photo and Path(photo).exists():
        node["photo"] = str(Path(photo).resolve())
    note = str(item.get("notes") or "").strip()
    if item.get("previewError"):
        _append_note(node, "Превью не создано: " + str(item["previewError"]))
    if note:
        _append_note(node, note)
    file_path = str(item.get("file") or "").strip()
    if file_path and _is_library_path(file_path):
        _append_note(node, "библиотека SolidWorks, файл не копируется")
    elif file_path and Path(file_path).exists():
        from .importing import attach_cad_file

        attach_cad_file(node, Path(file_path))
    elif file_path:
        _append_note(node, f"файл не найден: {file_path}")
    bits = []
    if node.get("mass"):
        unit = node.get("massUnit") or "кг"
        bits.append(f"масса {node['mass']:.4g} {unit}")
    if node.get("volume"):
        bits.append(f"объём {node['volume']:.4g}")
    if node.get("density"):
        bits.append(f"плотность {node['density']:.4g}")
    extra = "; ".join(bits)
    if extra:
        prev = (node.get("notes") or "").strip()
        if extra not in prev:
            node["notes"] = f"{prev}; {extra}".strip("; ") if prev else extra


def _group_dump_children(items: list[dict]) -> list[dict]:
    grouped: list[dict] = []
    index: dict[str, int] = {}
    for item in items:
        key = (item.get("file") or "").lower() or clean_cad_name(item.get("name") or "").lower()
        if key in index:
            existing = grouped[index[key]]
            add = 1 if existing is item else int(item.get("qty") or 1)
            existing["qty"] = int(existing.get("qty") or 1) + add
            continue
        index[key] = len(grouped)
        item = dict(item)
        item["qty"] = int(item.get("qty") or 1)
        grouped.append(item)
    return grouped


def _group_occurrences(items: list[dict]) -> list[dict]:
    """Group only siblings; configurations and suppression remain separate."""
    grouped = []
    index = {}
    for position, source in enumerate(items):
        path = str(source.get("file") or "").strip()
        # A virtual/unsaved component without a file cannot be matched by name.
        identity = source.get("componentId") or (
            ntpath.normcase(ntpath.normpath(path)) if path else ("instance", position)
        )
        key = (identity, source.get("configuration") or "", source.get("referenceSet") or "", bool(source.get("suppressed")), source.get("kind"))
        instance = {key: source[key] for key in ("instanceName", "file", "configuration", "referenceSet", "suppressed") if key in source}
        if key in index:
            target = grouped[index[key]]
            target["qty"] += int(source.get("qty") or 1)
            target["instances"].append(instance)
        else:
            target = dict(source)
            target["qty"] = int(source.get("qty") or 1)
            target["instances"] = [instance]
            index[key] = len(grouped)
            grouped.append(target)
    return grouped


def node_from_dump(item: dict, preserve_instances: bool = False) -> dict:
    raw_children = item.get("children") or []
    if isinstance(raw_children, dict):
        raw_children = [raw_children]
    children = _group_occurrences(list(raw_children)) if preserve_instances else _group_dump_children(list(raw_children))
    kind = item.get("kind") or ("assembly" if children else "part")
    name = clean_cad_name(item.get("name") or "") or (item.get("name") or "Узел")
    if kind == "assembly" or children:
        node = new_assembly(name, defer_checklist=True)
        node["productType"] = "Сборочная единица"
        apply_cad_props(node, item)
        node["qty"] = int(item.get("qty") or 1)
        for position, ch in enumerate(children):
            child = node_from_dump(ch, preserve_instances=preserve_instances)
            child["navOrder"] = position
            child["qty"] = int(ch.get("qty") or child.get("qty") or 1)
            if child.get("productType") == "Сборочная единица" or child.get("assemblies") is not None:
                node["assemblies"].append(child)
            else:
                node["parts"].append(child)
        return node
    node = new_part(name, defer_checklist=True)
    apply_cad_props(node, item)
    node["qty"] = int(item.get("qty") or 1)
    return node


def collect_materials(node: dict, acc: list[str]) -> None:
    mat = (node.get("material") or "").strip()
    if mat:
        acc.append(mat)
    for p in node.get("parts") or []:
        collect_materials(p, acc)
    for a in node.get("assemblies") or []:
        collect_materials(a, acc)


def _as_file_list(value) -> list:
    if value is None or value == "":
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [value]
    try:
        return list(value)
    except TypeError:
        return []


def _index_dump_nodes(node: dict, known: set[str], by_stem: dict[str, list]) -> None:
    raw = node.get("filePath") or ""
    if raw:
        try:
            path = Path(raw)
            known.add(str(path.resolve()).lower())
        except OSError:
            path = Path(raw)
            known.add(str(raw).lower())
        by_stem.setdefault(path.stem.lower(), []).append(node)
    for part in node.get("parts") or []:
        _index_dump_nodes(part, known, by_stem)
    for asm in node.get("assemblies") or []:
        _index_dump_nodes(asm, known, by_stem)


def _attach_extra_file(node: dict, path: Path) -> None:
    items = node.setdefault("extraFiles", [])
    text = str(path)
    if text not in items:
        items.append(text)


def _merge_dump_files(prj: dict, dump: dict) -> None:
    """Добавить файлы SolidWorks, которых нет в дереве компонентов."""
    known: set[str] = set()
    by_stem: dict[str, list] = {}
    for asm in prj.get("assemblies") or []:
        _index_dump_nodes(asm, known, by_stem)
    loose_models: list[Path] = []
    loose_other: list[str] = []
    side_ext = {
        ".slddrw", ".pdf", ".dxf", ".dwg", ".cdw", ".idw", ".spw", ".frw", ".dft",
        ".stp", ".step", ".stpz", ".p21", ".stl",
    }
    for raw in _as_file_list(dump.get("files")):
        if isinstance(raw, dict):
            raw = raw.get("file") or raw.get("path") or ""
        text = str(raw or "").strip()
        if not text or _is_library_path(text):
            continue
        path = Path(text)
        if not path.is_file():
            continue
        try:
            key = str(path.resolve()).lower()
        except OSError:
            key = text.lower()
        if key in known:
            continue
        ext = path.suffix.lower()
        stem = path.stem.lower()
        if ext in side_ext and by_stem.get(stem):
            cands = by_stem[stem]
            target = cands[0]
            if len(cands) > 1:
                for cand in cands:
                    raw_file = cand.get("filePath") or ""
                    try:
                        if raw_file and Path(raw_file).resolve().parent == path.resolve().parent:
                            target = cand
                            break
                    except OSError:
                        continue
            _attach_extra_file(target, path)
            known.add(key)
            continue
        if ext in {".sldprt", ".sldasm"}:
            loose_models.append(path)
            known.add(key)
            continue
        loose_other.append(str(path))
        known.add(key)
    if loose_models:
        bucket = new_assembly("Ещё из SolidWorks")
        bucket["notes"] = "Файлы сборки, которые не попали в дерево компонентов"
        for path in loose_models:
            item = {
                "name": path.stem,
                "file": str(path),
                "kind": "assembly" if path.suffix.lower() == ".sldasm" else "part",
                "qty": 1,
                "children": [],
            }
            child = node_from_dump(item)
            if child.get("productType") == "Сборочная единица" or child.get("assemblies") is not None:
                bucket["assemblies"].append(child)
            else:
                bucket["parts"].append(child)
        prj.setdefault("assemblies", []).append(bucket)
    if loose_other:
        prj["looseFiles"] = loose_other


def project_from_dump(dump: dict) -> dict:
    root = dump.get("root") or {}
    exact = dump.get("system") in {"solidworks", "nx", "kompas", "catia", "freecad", "fusion", "nanocad", "tflex"}
    node = node_from_dump(root, preserve_instances=exact)
    name = node.get("name") or "CAD"
    prj = new_project(name)
    prj["code"] = node.get("designation") or ""
    source = root.get("file") or ""
    if source:
        prj["cadSource"] = source
        prj["folderPath"] = str(Path(source).parent) if Path(source).parent.exists() else ""
        prj["notes"] = f"Выгружено из {dump.get('system') or 'CAD'}: {source}"
    else:
        prj["notes"] = f"Выгружено из запущенной CAD ({dump.get('system') or ''})"
    if node.get("assemblies") is not None:
        prj["assemblies"] = [node]
    else:
        bucket = new_assembly(name)
        apply_cad_props(bucket, root)
        bucket["parts"] = [node]
        prj["assemblies"] = [bucket]
    if exact:
        # Dependencies are attachments, never invented BOM positions.
        prj["looseFiles"] = _as_file_list(dump.get("files"))
        prj["cadImportMode"] = "grouped_occurrences"
    else:
        _merge_dump_files(prj, dump)
    if dump.get("previewMode") == "root_only":
        prj["cadPreviewMode"] = "root_only"
    return prj
