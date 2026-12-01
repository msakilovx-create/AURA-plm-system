"""Export the CAD and drawing files associated with a selected PLM branch."""

from dataclasses import dataclass
import gzip
from pathlib import Path
import shutil
import tempfile
from zipfile import ZIP_STORED, ZipFile

from .systems import CAD_SYSTEMS, _norm_ext, all_cad_extensions
from ..vault import sibling_companions


_STEP = {".step", ".stp", ".p21", ".stpz"}
_NATIVE = all_cad_extensions() - _STEP - {".pdf"}
_DRAWINGS = {extension for system in CAD_SYSTEMS for extension in system.drawing_ext} - {".grb"}
_SW_MODELS = {".sldasm", ".sldprt"}


@dataclass(frozen=True)
class ExportFile:
    source: Path
    convert_to: str = ""
    configuration: str = ""

    @property
    def name(self):
        return self.source.with_suffix(self.convert_to).name if self.convert_to else self.source.name


def _linked_files(node, companions):
    slots = node.get("cadFiles") or {}
    candidates = [node.get("filePath"), node.get("cadSource")]
    candidates.extend(value.get("filePath") for value in slots.values() if isinstance(value, dict))
    for entries in (slots.get("extra"), node.get("extraFiles"), node.get("looseFiles")):
        candidates.extend(item.get("filePath") if isinstance(item, dict) else item for item in entries or [])
    direct = list(dict.fromkeys(Path(path) for path in candidates if isinstance(path, str) and path))
    paths = dict.fromkeys(path for path in direct if path.is_file())
    for path in tuple(paths):
        if _norm_ext(path) in _NATIVE:
            paths.update(dict.fromkeys(sibling_companions(path, companions)))
    folder = node.get("vaultPath")
    if folder:
        for name in ("native", "step", "drawings", "docs"):
            directory = Path(folder) / name
            if directory.is_dir():
                paths.update(dict.fromkeys(path for path in directory.iterdir() if path.is_file()))
    return paths


def plan_export(node, mode):
    if mode not in {"step", "pdf", "cad", "drawing"}:
        raise ValueError("Неизвестный формат экспорта.")
    companions = {}
    pending = [node]
    files = []
    seen = set()
    while pending:
        current = pending.pop()
        paths = _linked_files(current, companions)
        if mode == "step":
            selected = [ExportFile(path, ".step" if path.suffix.lower() == ".stpz" else "")
                        for path in paths if _norm_ext(path) in _STEP]
            if not selected:
                metadata = current.get("cadMetadata") or {}
                original = metadata.get("file")
                models = [Path(original)] if original else []
                models.extend(paths)
                source = next((path for path in models if _norm_ext(path) in _SW_MODELS and path.is_file()), None)
                if source:
                    selected.append(ExportFile(source, ".step", metadata.get("configuration") or ""))
        elif mode == "pdf":
            selected = [ExportFile(path) for path in paths if path.suffix.lower() == ".pdf"]
            stems = {item.source.stem.casefold() for item in selected}
            for path in paths:
                stem = path.stem.casefold()
                if path.suffix.lower() == ".slddrw" and stem not in stems:
                    selected.append(ExportFile(path, ".pdf"))
        elif mode == "drawing":
            selected = [ExportFile(path) for path in paths if _norm_ext(path) in _DRAWINGS
                        or (path.suffix.lower() == ".grb" and path.parent.name.casefold() == "drawings")]
        else:
            selected = [ExportFile(path) for path in paths if _norm_ext(path) in _NATIVE]
        for item in selected:
            key = (item.source.resolve(), item.convert_to, item.configuration)
            if key not in seen:
                files.append(item)
                seen.add(key)
        # A STEP of an assembly already represents its positioned components.
        if mode != "step" or not selected:
            pending.extend(reversed(current.get("parts") or []))
            pending.extend(reversed(current.get("assemblies") or []))
    return files


def _write_file(item, target):
    if not item.convert_to:
        shutil.copyfile(item.source, target)
    elif item.source.suffix.lower() == ".stpz":
        with gzip.open(item.source, "rb") as source, target.open("wb") as stream:
            shutil.copyfileobj(source, stream, 1024 * 1024)
    else:
        from .live_tree import _run_sw_dump

        data = _run_sw_dump(item.source, configuration=item.configuration, quest_step=target)
        if not data or data.get("error"):
            raise RuntimeError((data or {}).get("error") or "SOLIDWORKS не вернул результат экспорта.")
        if not target.is_file() or target.stat().st_size == 0:
            raise RuntimeError(f"SOLIDWORKS не сформировал файл {target.name}.")


def export_files(files, destination, *, archive=False):
    """Write all output before replacing the selected destination."""
    destination = Path(destination)
    if not files or (len(files) != 1 and not archive):
        raise ValueError("Для экспорта нескольких файлов нужен архив ZIP.")
    if destination.resolve() in {item.source.resolve() for item in files}:
        raise ValueError("Выберите другое место, чтобы сохранить исходный файл.")

    with tempfile.TemporaryDirectory(prefix=".aura-export-", dir=destination.parent) as temp:
        work = Path(temp)
        output = work / destination.name
        if archive:
            names = set()
            with ZipFile(output, "w", compression=ZIP_STORED) as package:
                for item in files:
                    name = item.name
                    if name.casefold() in names:
                        index = 2
                        while f"{index}/{name}".casefold() in names:
                            index += 1
                        name = f"{index}/{name}"
                    names.add(name.casefold())
                    source = item.source
                    if item.convert_to:
                        target = work / "convert" / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        _write_file(item, target)
                        source = target
                    package.write(source, arcname=name)
        else:
            _write_file(files[0], output)
        output.replace(destination)
