"""Хранилище файлов AURA PLM: структура проекта и копирование при импорте/создании."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from itertools import islice
from pathlib import Path

from .cad.systems import CAD_SYSTEMS, classify_cad_file, get_system, slot_for_path
from .model import ensure_cad_files

CREATE_NO_WINDOW = 0x08000000

SUBDIRS = ("native", "step", "stl", "drawings", "photos", "docs")

_README = """AURA PLM — хранилище файлов
==============================
Каждый проект лежит в Projects\\<имя>__<id>\\

  00_Project      документы проекта
  01_Assemblies   сборки (native / step / stl / drawings / photos / docs)
  02_Parts        детали (те же папки)
  03_Imports      исходники выгрузки CAD / Teamcenter

При импорте файлы копируются сюда. Новая деталь или сборка сразу получает папки.
Открывайте модели из AURA — CAD запускается с файла в этом хранилище.
"""


def default_vault_root(username: str | None = None) -> Path:
    base = Path.home() / "Documents" / "AURA_Vault"
    if username:
        return base / slug(username, "user")
    return base


def vault_root(doc: dict | None, username: str | None = None) -> Path:
    raw = ((doc or {}).get("vault") or {}).get("root") or ""
    if raw:
        return Path(raw)
    owner = username or ((doc or {}).get("owner") or "")
    return default_vault_root(owner or None)


def set_vault_root(doc: dict, path: str | Path) -> Path:
    doc.setdefault("vault", {})["root"] = str(Path(path).resolve())
    return init_vault(Path(path))


def translate_stored_path(value: str, old: Path, new: Path) -> str:
    """Переписать абсолютный путь, если он лежит внутри old."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if len(text) < 3:
        return value
    drive = text[1:3] in {":\\", ":/"}
    unc = text.startswith("\\\\") or text.startswith("//")
    if not drive and not unc:
        return value
    old_r = Path(old).resolve()
    new_r = Path(new).resolve()
    try:
        rel = Path(text).resolve().relative_to(old_r)
    except (ValueError, OSError):
        return value
    return str(new_r / rel)


def _looks_absolute(value: str) -> bool:
    text = value.strip()
    if len(text) < 3:
        return False
    return text[1:3] in {":\\", ":/"} or text.startswith("\\\\") or text.startswith("//")


def _map_stored_path(value: str, mapping: list[tuple[Path, Path]]) -> str:
    if not isinstance(value, str) or not _looks_absolute(value):
        return value
    resolved = Path(value.strip()).resolve()
    for src, dst in mapping:
        try:
            rel = resolved.relative_to(Path(src).resolve())
        except (ValueError, OSError):
            continue
        return str(Path(dst).resolve() / rel)
    return value


def _rewrite_paths(node, old: Path, new: Path, mapping: list[tuple[Path, Path]] | None = None) -> None:
    if isinstance(node, dict):
        for key, value in list(node.items()):
            node[key] = _rewrite_value(value, old, new, mapping)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            node[index] = _rewrite_value(value, old, new, mapping)


def _rewrite_value(value, old: Path, new: Path, mapping: list[tuple[Path, Path]] | None = None):
    if isinstance(value, str):
        if mapping:
            mapped = _map_stored_path(value, mapping)
            if mapped != value:
                return mapped
        return translate_stored_path(value, old, new)
    if isinstance(value, (dict, list)):
        _rewrite_paths(value, old, new, mapping)
    return value


def _same_dir(left: Path, right: Path) -> bool:
    try:
        return left.resolve() == right.resolve()
    except OSError:
        return str(left).rstrip("\\/").casefold() == str(right).rstrip("\\/").casefold()


def _is_inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
    except (ValueError, OSError):
        return False
    return child.resolve() != parent.resolve()


def _unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    n = 2
    while True:
        cand = path.with_name(f"{path.stem}_{n}{path.suffix}")
        if not cand.exists():
            return cand
        n += 1


def _file_count(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file():
        return 1
    return sum(1 for item in path.rglob("*") if item.is_file())


def _remove_empty_dirs(root: Path) -> None:
    if not root.exists() or not root.is_dir():
        return
    for child in list(root.iterdir()):
        if child.is_dir():
            _remove_empty_dirs(child)
    try:
        root.rmdir()
    except OSError:
        pass


def _rollback_moves(journal: list[tuple[Path, Path]]) -> None:
    for src, dst in reversed(journal):
        if not dst.exists() or src.exists():
            continue
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))


def _move_children(src_dir: Path, dst_dir: Path, journal: list[tuple[Path, Path]]) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for child in list(src_dir.iterdir()):
        target = dst_dir / child.name
        if child.is_dir() and target.exists() and target.is_dir():
            _move_children(child, target, journal)
            continue
        if child.is_file() and target.exists() and child.name.casefold() in {"readme.txt", "vault.json"}:
            try:
                child.unlink()
            except OSError:
                pass
            continue
        if target.exists():
            target = _unique_path(target)
        shutil.move(str(child), str(target))
        journal.append((child, target))


def relocate_vault(doc: dict, new_root: str | Path) -> dict:
    """Перенести хранилище в новую папку и обновить пути в документе."""
    old = vault_root(doc).resolve()
    new = Path(new_root).expanduser().resolve()
    if new.exists() and not new.is_dir():
        raise ValueError("Укажите папку, а не файл.")
    if _same_dir(old, new):
        root = set_vault_root(doc, new)
        return {"root": root, "files": 0}
    if _is_inside(new, old) or _is_inside(old, new):
        raise ValueError("Новая папка не должна быть внутри текущей, и текущая — внутри новой.")
    from .workspace_db import materialize_projects

    materialize_projects(doc)
    new.mkdir(parents=True, exist_ok=True)
    journal: list[tuple[Path, Path]] = []
    try:
        if old.exists():
            _move_children(old, new, journal)
            _remove_empty_dirs(old)
    except Exception as exc:
        try:
            _rollback_moves(journal)
        except Exception as back:
            raise ValueError(
                f"Не удалось перенести файлы:\n{exc}\n\nОткат тоже не завершился:\n{back}\nПроверьте обе папки."
            ) from exc
        raise ValueError(f"Не удалось перенести файлы:\n{exc}") from exc
    files = sum(_file_count(dst) for _src, dst in journal)
    mapping = sorted(journal, key=lambda pair: len(str(pair[0])), reverse=True)
    _rewrite_paths(doc, old, new, mapping)
    root = set_vault_root(doc, new)
    return {"root": root, "files": files}


def align_document_vault(doc: dict, preferred: str | Path) -> bool:
    """Если документ ссылается на уже перенесённое хранилище, обновить пути."""
    preferred_p = Path(preferred).expanduser().resolve()
    current = vault_root(doc).resolve()
    if _same_dir(current, preferred_p):
        init_vault(preferred_p)
        return False
    projects = current / "Projects"
    try:
        has_files = projects.exists() and any(projects.rglob("*"))
    except OSError:
        has_files = True
    if has_files:
        return False
    _rewrite_paths(doc, current, preferred_p)
    set_vault_root(doc, preferred_p)
    return True


def init_vault(root: Path | None = None) -> Path:
    root = Path(root) if root else default_vault_root()
    (root / "Projects").mkdir(parents=True, exist_ok=True)
    readme = root / "README.txt"
    if not readme.exists():
        readme.write_text(_README, encoding="utf-8")
    idx = root / "vault.json"
    if not idx.exists():
        idx.write_text(json.dumps({"app": "AURA PLM Vault", "version": 1}, ensure_ascii=False, indent=2), encoding="utf-8")
    return root


def slug(text: str, fallback: str = "item") -> str:
    s = re.sub(r'[<>:"/\\|?*\n\r\t]', "_", str(text or "").strip())
    s = re.sub(r"\s+", "_", s)
    s = s.strip(" ._")[:72]
    return s or fallback


def _id6(node: dict) -> str:
    return str(node.get("id") or "x")[-6:]


def _label(node: dict) -> str:
    return (node.get("designation") or node.get("code") or node.get("name") or "item").strip()


def project_dir(doc: dict, prj: dict) -> Path:
    parent = vault_root(doc) / "Projects"
    stored = prj.get("vaultPath")
    if stored and Path(stored).name == "00_Project":
        folder = Path(stored).parent
        if folder.parent == parent and folder.is_dir():
            if folder.name.endswith("__" + _id6(prj)):
                return folder
            try:
                metadata = json.loads((Path(stored) / "docs" / "_aura.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
            else:
                if isinstance(metadata, dict) and metadata.get("id") == prj.get("id"):
                    return folder
            if prj.get("id") == "vault-project:" + folder.name:
                return folder
    name = slug(_label(prj), "project")
    return parent / f"{name}__{_id6(prj)}"


def node_dir(doc: dict, prj: dict, node: dict, kind: str) -> Path:
    root = project_dir(doc, prj)
    if kind == "project":
        return root / "00_Project"
    folder = "01_Assemblies" if kind == "assembly" else "02_Parts"
    stored = node.get("vaultPath")
    if stored:
        path = Path(stored)
        project = path.parent.parent
        if (path.parent.name == folder and project.parent == root.parent
                and project.name.endswith("__" + _id6(prj)) and path.is_dir()):
            if path.name.endswith(("__" + _id6(node), "__" + slug(str(node.get("id") or "x")[-16:], "node"))):
                return path
    return _storage_node_path(root / folder, node, kind, compact=False)


def _storage_node_path(parent: Path, node: dict, kind: str, compact: bool) -> Path:
    # A large CAD import may contain thousands of occurrences with the same
    # designation. Keep their storage addresses distinct and reopen them later.
    identifier = str(node.get("id") or "x")
    long_suffix = slug(identifier[-16:], "node")
    stored = node.get("vaultPath")
    if len(identifier) > 6 and stored:
        path = Path(stored)
        if path.parent == parent and path.name.endswith("__" + long_suffix):
            return path
        if path.parent == parent and path.name.endswith("__" + _id6(node)) and path.is_dir():
            return path
    suffix = long_suffix if compact else _id6(node)
    return parent / f"{slug(_label(node), kind)}__{suffix}"


def slot_dir_for_file(node_folder: Path, path: Path) -> Path:
    ext = path.suffix.lower()
    if ext in {".stp", ".step", ".stpz", ".p21"}:
        return node_folder / "step"
    if ext == ".stl":
        return node_folder / "stl"
    if ext in {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff"}:
        return node_folder / "photos"
    if ext in {".pdf", ".dwg", ".dxf", ".slddrw", ".cdw", ".idw", ".spw", ".frw", ".dft"}:
        return node_folder / "drawings"
    if ext in {".txt", ".doc", ".docx", ".xls", ".xlsx", ".json", ".xml", ".plmxml"}:
        return node_folder / "docs"
    return node_folder / "native"


def ensure_node_storage(doc: dict, prj: dict, node: dict, kind: str) -> Path:
    init_vault(vault_root(doc))
    project = project_dir(doc, prj)
    folder = node_dir(doc, prj, node, kind)
    if kind == "project":
        (project / "03_Imports").mkdir(parents=True, exist_ok=True)
    elif not (project / "00_Project" / "docs" / "_aura.json").is_file():
        _write_node_storage(doc, prj, "project", project / "00_Project", compact=True)
    return _write_node_storage(doc, node, kind, folder, compact=False)


def _write_node_storage(doc, node, kind, folder, compact):
    for sub in ("docs",) if compact else SUBDIRS:
        (folder / sub).mkdir(parents=True, exist_ok=True)
    sidecar = {
        "id": node.get("id"),
        "kind": kind,
        "name": node.get("name"),
        "designation": node.get("designation") or node.get("code") or "",
        "revision": node.get("revision") or "",
        "owner": doc.get("owner") or "",
        "parentId": node.get("storageParentId"),
        "qty": node.get("qty", 1),
    }
    (folder / "docs" / "_aura.json").write_text(json.dumps(sidecar, ensure_ascii=False, indent=2), encoding="utf-8")
    hint = folder / "native" / "СОХРАНИТЕ_МОДЕЛЬ_СЮДА.txt"
    if not compact and kind in {"part", "assembly"} and not node.get("filePath") and not hint.exists():
        hint.write_text(
            f"Узел AURA: {node.get('name')}\n"
            f"Обозначение: {node.get('designation') or node.get('code') or '—'}\n\n"
            "Сохраните модель CAD в эту папку native\\.\n"
            "STEP — в папку step\\, STL — в stl\\, чертежи — в drawings\\, фото — в photos\\.\n",
            encoding="utf-8",
        )
    node["vaultPath"] = str(folder)
    node["folderPath"] = str(folder)
    return folder


def remove_node_storage(doc: dict, prj: dict, node: dict, kind: str) -> None:
    target = project_dir(doc, prj) if kind == "project" else node_dir(doc, prj, node, kind)
    if not is_in_vault(doc, target) or target.resolve() == vault_root(doc).resolve():
        raise ValueError("Папка узла находится за пределами хранилища.")
    try:
        shutil.rmtree(target)
    except FileNotFoundError:
        if target.exists():
            raise


def is_in_vault(doc: dict, path: Path) -> bool:
    try:
        path.resolve().relative_to(vault_root(doc).resolve())
        return True
    except ValueError:
        return False


_COMPANION_EXT = {
    ".slddrw", ".pdf", ".dxf", ".dwg", ".cdw", ".idw", ".spw", ".frw", ".dft",
    ".stp", ".step", ".stpz", ".p21", ".stl",
}
_COMPANION_DIRS = (
    "drawings", "drawing", "чертёжи", "чертежи", "pdf", "step", "stp", "export", "exports", "dxf",
)
_SW_MODELS = {".sldprt", ".sldasm"}
_SIDE_FILES = _COMPANION_EXT | {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp", ".tif", ".tiff",
}
_MODEL_EXT = _SW_MODELS | {
    ".prt", ".asm", ".ipt", ".iam", ".m3d", ".a3d", ".par", ".psm",
    ".catpart", ".catproduct", ".fcstd", ".grb",
}


def sibling_companions(model: Path, index: dict | None = None) -> list[Path]:
    """Чертежи, STEP и STL с тем же именем рядом с моделью."""
    model = Path(model)
    if index is None and not model.exists():
        return []
    stem = model.stem.lower()
    folders = [model.parent]
    bases = [model.parent]
    parent = model.parent.parent
    if parent != model.parent:
        bases.append(parent)
    folders.extend(base / name for base in bases for name in _COMPANION_DIRS)
    found: list[Path] = []
    seen: set[str] = set()
    for folder in folders:
        if index is None:
            catalog = _companion_index(folder)
        else:
            if folder not in index:
                index[folder] = _companion_index(folder)
            catalog = index[folder]
        for entry in catalog.get(stem, ()):
            try:
                key = str(entry.resolve()).lower()
            except OSError:
                key = str(entry).lower()
            if key in seen:
                continue
            seen.add(key)
            found.append(entry)
    return found


def _companion_index(folder: Path) -> dict[str, list[Path]]:
    index = defaultdict(list)
    try:
        for entry in folder.iterdir():
            if entry.suffix.lower() not in _COMPANION_EXT or not entry.is_file():
                continue
            stem = entry.stem.lower()
            index[stem].append(entry)
            for match in re.finditer(r"[-_]", stem):
                if match.start():
                    index[stem[:match.start()]].append(entry)
    except OSError:
        pass
    return index


def _remember_extra(node: dict, dest: Path) -> None:
    ensure_cad_files(node)
    extra = node["cadFiles"].setdefault("extra", [])
    dest_s = str(dest)
    for item in extra:
        if isinstance(item, dict) and item.get("filePath") == dest_s:
            return
        if item == dest_s:
            return
    extra.append({"filePath": dest_s, "folderPath": str(dest.parent)})


def ingest_file(
    doc: dict,
    prj: dict,
    node: dict,
    kind: str,
    src: str | Path,
    as_photo=False,
    keep_model: bool = False,
    prepared_folder: Path | None = None,
) -> Path:
    src = Path(src)
    folder = prepared_folder if prepared_folder is not None else ensure_node_storage(doc, prj, node, kind)
    if not src.exists() or not src.is_file():
        raise FileNotFoundError(src)
    if is_in_vault(doc, src):
        dest = src.resolve()
    else:
        dest_dir = folder / "photos" if as_photo else slot_dir_for_file(folder, src)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        if dest.exists() and dest.resolve() != src.resolve():
            stem, ext = dest.stem, dest.suffix
            n = 2
            while dest.exists():
                dest = dest_dir / f"{stem}_{n}{ext}"
                n += 1
        if dest.resolve() != src.resolve():
            shutil.copy2(src, dest)
    ensure_cad_files(node)
    if as_photo:
        node["photo"] = str(dest)
        return dest

    ext = dest.suffix.lower()
    current = (node.get("filePath") or "").strip()
    current_is_model = bool(current) and Path(current).suffix.lower() in _MODEL_EXT

    def set_main() -> None:
        node["filePath"] = str(dest)
        node["folderPath"] = str(dest.parent)

    def set_slot(slot: str) -> None:
        bucket = node["cadFiles"].get(slot)
        if not isinstance(bucket, dict):
            _remember_extra(node, dest)
            return
        if keep_model and bucket.get("filePath"):
            _remember_extra(node, dest)
            return
        bucket["filePath"] = str(dest)
        bucket["folderPath"] = str(dest.parent)

    if ext in _SW_MODELS:
        if not (keep_model and current_is_model):
            set_main()
            set_slot("sw")
            set_slot("native")
        else:
            _remember_extra(node, dest)
        return dest

    if ext in _SIDE_FILES:
        if not current and not keep_model:
            set_main()
        if ext == ".slddrw":
            _remember_extra(node, dest)
            return dest
        if ext == ".pdf":
            set_slot("pdf")
            return dest
        if ext in {".stp", ".step", ".stpz", ".p21"}:
            set_slot("stp")
            return dest
        _remember_extra(node, dest)
        return dest

    if not keep_model or not current:
        set_main()
    set_slot(slot_for_path(dest))
    return dest


def ingest_project(doc: dict, prj: dict, source: str | Path | None = None) -> int:
    """Скопировать все привязанные файлы проекта в хранилище. Возвращает число копий."""
    root = init_vault(vault_root(doc)).resolve()
    project_folder = project_dir(doc, prj)
    imports = project_folder / "03_Imports"
    imports.mkdir(parents=True, exist_ok=True)
    project_storage = _write_node_storage(doc, prj, "project", project_folder / "00_Project", compact=False)
    companions: dict = {}
    resolved_paths: dict[Path, Path] = {}

    def resolve(path: Path) -> Path:
        if path not in resolved_paths:
            resolved_paths[path] = path.resolve()
        return resolved_paths[path]

    def nodes():
        pending = [(prj, "project")]
        while pending:
            node, kind = pending.pop()
            yield node, kind
            pending.extend((child, "assembly") for child in reversed(node.get("assemblies") or []))
            pending.extend((child, "part") for child in reversed(node.get("parts") or []))

    compact = sum(1 for _ in islice(nodes(), 501)) > 500
    copied = 0
    issue_count = 0
    issues = []

    def report_copy_error(path, error):
        nonlocal issue_count
        issue_count += 1
        if len(issues) < 5:
            issues.append(f"{path}: {error}")

    if source:
        src = Path(source)
        if src.is_file():
            dest = imports / src.name
            if not dest.exists():
                shutil.copy2(src, dest)
                copied += 1
        elif src.is_dir():
            marker = imports / (slug(src.name, "import") + "_source.txt")
            marker.write_text(str(src.resolve()), encoding="utf-8")

    def take(node, kind):
        nonlocal copied
        if kind == "project":
            folder = project_storage
        else:
            parent = project_folder / ("01_Assemblies" if kind == "assembly" else "02_Parts")
            folder = _storage_node_path(parent, node, kind, compact)
            _write_node_storage(doc, node, kind, folder, compact=compact)
        if node.get("photo"):
            try:
                ingest_file(doc, prj, node, kind, node["photo"], as_photo=True, prepared_folder=folder)
                copied += 1
            except OSError as error:
                report_copy_error(node["photo"], error)
        paths: list[str] = []
        if node.get("filePath"):
            paths.append(node["filePath"])
        cf = node.get("cadFiles") or {}
        for key in ("sw", "stp", "pdf", "native"):
            p = (cf.get(key) or {}).get("filePath")
            if p:
                paths.append(p)
        for raw in node.get("extraFiles") or []:
            if raw:
                paths.append(raw)
        for item in cf.get("extra") or []:
            if isinstance(item, str) and item:
                paths.append(item)
            elif isinstance(item, dict) and item.get("filePath"):
                paths.append(item["filePath"])
        origin = ""
        raw_main = node.get("filePath") or ""
        if raw_main:
            try:
                origin = os.path.normcase(str(resolve(Path(raw_main))))
            except OSError:
                origin = str(raw_main).lower()
            try:
                for sib in sibling_companions(Path(raw_main), companions):
                    paths.append(str(sib))
            except OSError:
                pass
        seen_src: set[str] = set()
        for raw in paths:
            if not raw:
                continue
            p = Path(raw)
            try:
                resolved = resolve(p)
                key = os.path.normcase(str(resolved))
            except OSError as error:
                report_copy_error(p, error)
                continue
            if key in seen_src:
                continue
            seen_src.add(key)
            if not resolved.is_file():
                report_copy_error(p, "файл не найден")
                continue
            if resolved.is_relative_to(root):
                continue
            try:
                ingest_file(doc, prj, node, kind, p, keep_model=bool(origin) and key != origin, prepared_folder=folder)
                copied += 1
            except OSError as error:
                report_copy_error(p, error)
        node.pop("extraFiles", None)

    for node, kind in nodes():
        if kind != "part":
            for child in (node.get("assemblies") or []):
                child["storageParentId"] = node["id"]
            for child in (node.get("parts") or []):
                child["storageParentId"] = node["id"]
        take(node, kind)
    for raw in list(prj.get("looseFiles") or []):
        try:
            ingest_file(doc, prj, prj, "project", raw, keep_model=True, prepared_folder=project_storage)
            copied += 1
        except OSError as error:
            report_copy_error(raw, error)
    prj.pop("looseFiles", None)
    if issues:
        prj["cadCopyIssueCount"] = issue_count
        prj["cadCopyIssues"] = issues
    return copied


def preferred_cad_file(node: dict) -> Path | None:
    ensure_cad_files(node)
    for key in ("native", "sw", "stp"):
        raw = (node.get("cadFiles") or {}).get(key, {}).get("filePath")
        if raw and Path(raw).exists():
            return Path(raw)
    raw = node.get("filePath")
    if raw and Path(raw).exists():
        return Path(raw)
    vault = node.get("vaultPath")
    if vault:
        native = Path(vault) / "native"
        if native.exists():
            files = [p for p in native.iterdir() if p.is_file() and p.suffix.lower() not in {".txt", ".json"}]
            if files:
                return files[0]
    return None


def find_cad_executable(system_id: str) -> Path | None:
    from .cad.detect import _path_hit

    sys = get_system(system_id)
    if not sys or not sys.exes:
        return None
    if system_id == "nx":
        base = os.environ.get("UGII_BASE_DIR") or os.environ.get("UGII_ROOT_DIR")
        if base:
            cand = Path(base) / "NXBIN" / "ugraf.exe"
            if cand.exists():
                return cand
    install = _path_hit(sys)
    roots = [Path(install)] if install else []
    for env in ("ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
        v = os.environ.get(env)
        if v:
            roots.append(Path(v))
    for exe in sys.exes:
        which = shutil.which(exe)
        if which:
            return Path(which)
        for root in roots:
            if not root.exists():
                continue
            for cand in (
                root / exe,
                root / "BIN" / exe,
                root / "Bin" / exe,
                root / "NXBIN" / exe,
                root / "SOLIDWORKS" / exe,
            ):
                if cand.exists():
                    return cand
            try:
                hits = list(root.glob(exe)) + list(root.glob(f"*/{exe}")) + list(root.glob(f"*/*/{exe}"))
            except OSError:
                hits = []
            if hits:
                return hits[0]
    return None


def launch_cad(system_id: str | None, target: Path) -> None:
    """Открыть файл или папку в CAD. system_id=None — ассоциация Windows."""
    target = Path(target)
    exe = find_cad_executable(system_id) if system_id and system_id not in {"step", "teamcenter"} else None
    if target.is_file():
        if exe:
            subprocess.Popen([str(exe), str(target)], cwd=str(target.parent), creationflags=CREATE_NO_WINDOW)
            return
        os.startfile(str(target))  # type: ignore[attr-defined]
        return
    folder = target if target.is_dir() else target.parent
    folder.mkdir(parents=True, exist_ok=True)
    if exe:
        subprocess.Popen([str(exe)], cwd=str(folder), creationflags=CREATE_NO_WINDOW)
        return
    os.startfile(str(folder))  # type: ignore[attr-defined]


def open_node_in_cad(doc: dict, prj: dict, node: dict, kind: str, system_id: str | None = None) -> Path:
    folder = ensure_node_storage(doc, prj, node, kind)
    path = preferred_cad_file(node)
    if path is None:
        path = folder / "native"
    if system_id is None and node.get("filePath") == str(path):
        system_id = node.get("cadSystem")
    if system_id is None and path.is_file():
        sys, _k = classify_cad_file(path)
        system_id = sys.id if sys else None
    launch_cad(system_id, path)
    return path
