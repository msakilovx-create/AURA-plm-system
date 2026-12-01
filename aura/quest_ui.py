"""Send CAD geometry to an open Quest viewer over the local network."""

from __future__ import annotations

from concurrent.futures import Future
import gzip
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import shutil
import struct
import subprocess
import tempfile
import threading
from time import monotonic
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

from . import __app_name__


QUEST_FORMATS = (".glb", ".step", ".stp", ".fcstd", ".p21", ".stpz")
SW_FORMATS = {".sldasm", ".sldprt"}
CATIA_FORMATS = {".catpart", ".catproduct"}
LAUNCHER = Path(__file__).resolve().parents[2] / "NX Quest Viewer" / "Send-to-Quest.bat"
CONVERTER_TIMEOUT = 1800
QUEST_GLB_LIMIT = 128 * 1024 * 1024
CONVERSION_SCRIPT = Path(__file__).with_name("cad") / "journals" / "quest_convert.py"


def attached_model(node: dict | None, *, allow_native: bool = True) -> Path | None:
    if not node:
        return None
    files = node.get("cadFiles") or {}
    entries = [files.get(slot) for slot in ("stp", "native", "sw")]
    entries.extend(files.get("extra") or [])
    paths = [(node.get("cadMetadata") or {}).get("file"), node.get("filePath"), node.get("cadSource")]
    paths.extend(item.get("filePath") if isinstance(item, dict) else item for item in entries)
    paths.extend(node.get("extraFiles") or [])
    available = list(dict.fromkeys(
        Path(raw).resolve() for raw in paths if isinstance(raw, str) and raw and Path(raw).is_file()
    ))
    if allow_native:
        for path in available:
            if _native_quest_format(path):
                return path
    for suffix in QUEST_FORMATS:
        for path in available:
            if path.suffix.lower() == suffix:
                return path
    for path in available:
        for suffix in (".step", ".stp", ".glb", ".stpz", ".p21", ".jt"):
            companion = path.with_suffix(suffix)
            if companion.is_file():
                return companion
    return None


def _native_quest_format(source: Path) -> str | None:
    from .cad.systems import looks_like_nx_prt

    ext = source.suffix.lower()
    if ext in SW_FORMATS:
        return "solidworks"
    if ext in CATIA_FORMATS:
        return "catia"
    if ext == ".jt" or (ext == ".prt" and looks_like_nx_prt(source)):
        return "nx"
    return None


def prepare_solidworks_quest(source: Path | None, configuration: str, folder: Path, on_progress=None,
                             *, expected: str = "") -> Path:
    from .cad.live_tree import _run_sw_dump

    stem = source.stem if source else "SOLIDWORKS"
    step = folder / (stem + ".step")
    glb = folder / (stem + ".glb")
    watch = {"quest_expected": expected} if expected else {}
    data = _run_sw_dump(source, configuration=configuration, quest_step=step, quest_glb=glb,
                        on_progress=on_progress, **watch)
    if data.get("error"):
        raise RuntimeError(data["error"])
    if data.get("glb") and glb.is_file():
        _validate_glb(glb)
        return glb
    if step.is_file() and step.stat().st_size:
        return step
    raise RuntimeError("SOLIDWORKS не подготовил геометрию для Quest.")


def prepare_quest_model(source: Path, configuration: str, folder: Path, on_progress=None) -> Path:
    from .cad.live_tree import _run_nx_journal

    native = _native_quest_format(source)
    ext = source.suffix.lower()
    if native == "solidworks":
        return prepare_solidworks_quest(source, configuration, folder, on_progress)
    elif native == "catia":
        from .cad.live_connectors import _powershell

        output = folder / (source.stem + ".stp")
        export = _powershell("quest_catia_step.ps1", "-Source", source, "-Output", output, timeout=900)
        if export.returncode:
            detail = (export.stderr or export.stdout).strip()
            raise RuntimeError(f"CATIA V5 не подготовила STEP для Quest.\n{detail}")
        data = {}
    elif native == "nx":
        output = folder / (source.stem + ".glb")
        data = _run_nx_journal(source, timeout=900, quest_glb=output)
    elif ext in {".stpz", ".p21"}:
        output = folder / (source.stem + ".step")
        if ext == ".p21":
            shutil.copyfile(source, output)
        else:
            with gzip.open(source, "rb") as compressed, output.open("wb") as step:
                shutil.copyfileobj(compressed, step, 1024 * 1024)
        data = {}
    elif ext in QUEST_FORMATS:
        return source
    else:
        raise ValueError("Для этого формата прикрепите STEP или GLB к карточке AURA.")
    if data.get("error"):
        raise RuntimeError(data["error"])
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError("CAD не сохранила геометрию для Quest.")
    if output.suffix.lower() == ".glb" and output.stat().st_size > QUEST_GLB_LIMIT:
        raise ValueError("GLB из NX превышает лимит Quest в 128 МБ. Прикрепите STEP или выберите подсборку.")
    return output


def _freecad_python() -> Path:
    from .vault import find_cad_executable

    configured = os.environ.get("FREECAD_PYTHON")
    if configured and Path(configured).is_file():
        return Path(configured)
    freecad = find_cad_executable("freecad")
    if freecad is not None:
        interpreter = freecad.with_name("python.exe")
        if interpreter.is_file():
            return interpreter
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        local = Path(local_app_data)
        for directory in (local / "Programs", local):
            for interpreter in sorted(directory.glob("FreeCAD*/bin/python.exe"), reverse=True):
                if interpreter.is_file():
                    return interpreter
    raise FileNotFoundError("Для преобразования STEP или FCStd в GLB нужен установленный FreeCAD.")


def _validate_glb(output: Path) -> None:
    size = output.stat().st_size
    if size > QUEST_GLB_LIMIT:
        raise ValueError("Модель превысила лимит Quest в 128 МБ. Выберите меньшую подсборку.")
    with output.open("rb") as file:
        header = file.read(12)
    if size < 20 or len(header) != 12 or struct.unpack("<4sII", header) != (b"glTF", 2, size):
        raise ValueError("Получился повреждённый или пустой файл GLB.")


def convert_quest_glb(source: Path, folder: Path) -> Path:
    if source.suffix.lower() == ".glb":
        _validate_glb(source)
        return source

    converter = LAUNCHER.parent / "NX" / "Convert-Quest-Model.py"
    if not converter.is_file():
        raise FileNotFoundError("Не найден конвертер Quest Convert-Quest-Model.py.")
    output = folder / (source.stem + ".glb")
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    try:
        result = subprocess.run(
            [str(_freecad_python()), str(CONVERSION_SCRIPT), str(converter), str(source), str(output)],
            env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=CONVERTER_TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"FreeCAD не успел подготовить геометрию за {CONVERTER_TIMEOUT // 60} мин."
        ) from error
    if result.returncode or not output.is_file():
        details = (result.stderr or result.stdout).strip().splitlines()
        detail = details[-1] if details else f"код завершения {result.returncode}"
        raise RuntimeError(f"FreeCAD не смог создать GLB.\n{detail}")
    _validate_glb(output)
    return output


def launcher_command() -> list[str]:
    if not LAUNCHER.is_file():
        raise FileNotFoundError(f"Батник отправки не найден.\n{LAUNCHER}")
    return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", "call", str(LAUNCHER)]


def send_live_nx(app) -> None:
    try:
        env = os.environ.copy()
        env.pop("NX_QUEST_MODEL", None)
        env["AURA_REVIEW_BRIDGE"] = str(Path(__file__).with_name("quest_review.py"))
        subprocess.Popen(launcher_command(), cwd=LAUNCHER.parent, env=env)
    except OSError as error:
        messagebox.showerror(__app_name__, str(error), parent=app.root)


def send_selected(app, *, active_solidworks: bool = False, choose_file: bool = False,
                  preview_only: bool = False, follow=None) -> bool:
    existing = getattr(app, "_quest_transfer", None)
    if existing is not None and existing.winfo_exists():
        if follow is None:
            existing.lift()
        return False
    active_solidworks = active_solidworks or follow is not None
    kind, node = (None, None) if active_solidworks or choose_file else app.current_node()
    model = None
    if kind == "project" and node:
        assemblies = node.get("assemblies") or []
        if len(assemblies) == 1:
            model = attached_model(assemblies[0])
            if model is not None:
                node = assemblies[0]
    if model is None:
        model = attached_model(node)
    if model is None and not active_solidworks:
        if node is not None:
            messagebox.showinfo(
                __app_name__, "У выбранного элемента нет доступной модели для Quest.\n"
                "Привяжите файл SOLIDWORKS, Siemens NX (PRT или JT), CATIA V5, FreeCAD, STEP или GLB.",
                parent=app.root,
            )
            return False
        selected = filedialog.askopenfilename(
            parent=app.root,
            title="Выберите модель для просмотра" if preview_only else "Выберите модель для Quest",
            filetypes=[("Модели CAD", "*.glb *.step *.stp *.fcstd *.p21 *.stpz *.sldprt *.sldasm *.prt *.jt *.catpart *.catproduct")],
        )
        if not selected:
            return False
        model = Path(selected)
    try:
        command = launcher_command() if not preview_only else None
    except OSError as error:
        if follow is not None:
            follow.finished(error)
        else:
            messagebox.showerror(__app_name__, str(error), parent=app.root)
        return False

    window = tk.Toplevel(app.root)
    app._quest_transfer = window
    window.title("Просмотр CAD на ПК" if preview_only else "Отправка в Quest")
    window.transient(app.root)
    window.protocol("WM_DELETE_WINDOW", lambda: None)
    if follow is not None:
        window.withdraw()
    label = follow.title if follow is not None else model.name if model is not None else "Открытая модель SOLIDWORKS"
    ttk.Label(window, text=label, padding=(16, 12, 16, 4)).pack(anchor="w")
    stage_text = "Готовим файл CAD…"
    stage_started = monotonic()
    stage = ttk.Label(window, text=stage_text, padding=(16, 0, 16, 8), width=56, wraplength=370)
    stage.pack(anchor="w")
    progress = ttk.Progressbar(window, mode="indeterminate")
    progress.pack(fill="x", padx=16, pady=(0, 14))
    progress.start()

    result = Future()
    stages = SimpleQueue()
    configuration = ((node or {}).get("cadMetadata") or {}).get("configuration") or ""
    companion = attached_model(node, allow_native=False) if model and _native_quest_format(model) else None

    def report(phase):
        stages.put((phase, monotonic()))

    def transfer():
        try:
            if follow is not None:
                follow.check_receiver()
            with tempfile.TemporaryDirectory(prefix="aura_quest_") as work:
                try:
                    if active_solidworks:
                        prepared = prepare_solidworks_quest(None, "", Path(work), report,
                                                            expected=follow.key if follow is not None else "")
                    else:
                        prepared = prepare_quest_model(model, configuration, Path(work), report)
                except (OSError, RuntimeError, ValueError):
                    if companion is None or companion == model:
                        raise
                    report("Используем привязанную геометрию CAD")
                    prepared = prepare_quest_model(companion, "", Path(work), report)
                if prepared.suffix.lower() != ".glb":
                    report("FreeCAD готовит геометрию и дерево сборки")
                prepared = convert_quest_glb(prepared, Path(work))
                if follow is not None and not follow.is_current():
                    raise RuntimeError("Открыт другой документ или наблюдение остановлено.")
                from .quest_review import DESKTOP_REVIEW, open_desktop_review

                if preview_only or DESKTOP_REVIEW.is_file():
                    report("Открываем просмотр сборки на ПК")
                    open_desktop_review(prepared, label, follow_quest=not preview_only)
                if preview_only:
                    result.set_result(None)
                    return
                report("Отправляем GLB в Quest")
                env = os.environ.copy()
                env.update(NX_QUEST_MODEL=str(prepared), PYTHONIOENCODING="utf-8")
                receipt = subprocess.run(
                    command, cwd=LAUNCHER.parent, env=env, capture_output=True,
                    encoding="utf-8", errors="replace", timeout=500,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            result.set_result(receipt)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            result.set_exception(error)

    def finish():
        nonlocal stage_text, stage_started
        if not result.done():
            try:
                while True:
                    stage_text, stage_started = stages.get_nowait()
            except Empty:
                pass
            minutes, seconds = divmod(int(monotonic() - stage_started), 60)
            progress_text = f"{stage_text} · {minutes:02d}:{seconds:02d}"
            if follow is not None:
                follow.progress(progress_text)
            else:
                stage.configure(text=progress_text)
            window.after(250, finish)
            return
        window.destroy()
        try:
            receipt = result.result()
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            if follow is not None:
                follow.finished(error)
                return
            messagebox.showerror(__app_name__, str(error), parent=app.root)
            return
        if follow is not None:
            if receipt.returncode or "Model sent to Quest." not in receipt.stdout:
                detail = (receipt.stderr or receipt.stdout).strip()
                follow.finished(RuntimeError(detail or "Шлем не подтвердил приём модели."))
            else:
                follow.finished(None)
            return
        if receipt is None:
            return
        if receipt.returncode:
            detail = (receipt.stderr or receipt.stdout).strip()
            messagebox.showerror(__app_name__, f"Отправка в Quest не удалась.\n{detail}", parent=app.root)
        elif "Model sent to Quest." in receipt.stdout:
            messagebox.showinfo(__app_name__, "Quest подтвердил получение модели.", parent=app.root)

    threading.Thread(target=transfer, daemon=True).start()
    window.after(150, finish)
    return True
