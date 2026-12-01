"""Диалоги связи с CAD и выгрузки проекта в AURA PLM."""

from __future__ import annotations

import tkinter as tk
import os
import shutil
from math import isfinite
from tempfile import TemporaryDirectory
from queue import Empty, Queue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk
from datetime import datetime
from pathlib import Path

from . import __app_name__
from .cad.detect import detect_cad_systems
from .cad.importing import (
    attach_cad_file,
    import_cad_source,
    import_from_running_cad,
    new_cad_link,
    open_in_cad,
    reveal_in_explorer,
    resync_link,
)
from .cad.live import GrabError
from .cad.systems import file_dialog_filter, get_system
from .cad.teamcenter import TC_FILE_FILTER, find_recent_teamcenter_exports, import_teamcenter
from .model import ensure_cad_files
from .theme import DIM, OK, PM_HDR, WORK, panel_header


def choose_live_cad(app):
    from .cad.live_connectors import DIRECT_SYSTEMS, JOURNALS

    window = tk.Toplevel(app.root)
    window.title("Импорт из CAD")
    window.transient(app.root)
    body = ttk.Frame(window, padding=16)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="Откройте сборку в CAD и выберите систему.").pack(anchor="w")
    detected = {item["id"]: item for item in detect_cad_systems()}
    names = [
        get_system(sid).name + (" — запущена" if detected.get(sid, {}).get("running") else "")
        for sid in DIRECT_SYSTEMS
    ]
    picker = ttk.Combobox(body, values=names, state="readonly", width=37)
    picker.current(next((i for i, sid in enumerate(DIRECT_SYSTEMS)
                         if detected.get(sid, {}).get("running")), 0))
    picker.pack(fill="x", pady=8)
    hint = ttk.Label(body, wraplength=350, justify="left")
    hint.pack(anchor="w", pady=(0, 10))
    buttons = ttk.Frame(body)
    buttons.pack(fill="x")

    def selected():
        return DIRECT_SYSTEMS[picker.current()]

    def setup():
        appdata = os.getenv("APPDATA")
        if not appdata:
            messagebox.showerror("Коннектор AURA", "Папка APPDATA недоступна.", parent=window)
            return
        if selected() == "freecad":
            destination = Path(appdata) / "FreeCAD" / "Mod" / "AuraPLM"
            macro = destination / "AURA-FreeCAD.FCMacro"
            try:
                destination.mkdir(parents=True, exist_ok=True)
                for name in (macro.name, "freecad_active.py", "aura_bridge.py"):
                    shutil.copy2(JOURNALS / name, destination / name)
                shutil.copy2(JOURNALS / "freecad_init_gui.py", destination / "InitGui.py")
            except OSError as error:
                messagebox.showerror("Коннектор FreeCAD", str(error), parent=window)
                return
            command = f"import runpy; runpy.run_path({ascii(str(macro.resolve()))})"
            window.clipboard_clear()
            window.clipboard_append(command)
            messagebox.showinfo("Коннектор FreeCAD",
                                "Коннектор установлен и запустится при следующем открытии FreeCAD. "
                                "Чтобы подключить текущий сеанс, откройте «Вид → Панели → Консоль Python», "
                                "вставьте скопированную команду и нажмите Enter.", parent=window)
        elif selected() == "fusion":
            destination = Path(appdata) / "Autodesk" / "Autodesk Fusion 360" / "API" / "AddIns" / "AuraCad"
            try:
                shutil.copytree(JOURNALS / "AuraCad", destination, dirs_exist_ok=True)
                shutil.copy2(JOURNALS / "aura_bridge.py", destination / "aura_bridge.py")
            except OSError as error:
                messagebox.showerror("Коннектор Fusion", str(error), parent=window)
                return
            messagebox.showinfo("Коннектор Fusion", "Откройте в Fusion «Сценарии и надстройки», "
                                "выберите AuraCad и нажмите «Выполнить».", parent=window)

    def submit():
        system = selected()
        window.destroy()
        _run_import(app, None, system, app.root)

    configure = ttk.Button(buttons, text="Настройка коннектора…", command=setup)
    configure.pack(side="left")
    run = ttk.Button(buttons, text="Импортировать открытую сборку", command=submit, style="Accent.TButton")
    run.pack(side="right")

    def change(_event=None):
        system = selected()
        messages = {
            "nx": "NX на несколько секунд станет активным, чтобы прочитать дерево текущей модели.",
            "freecad": "При первом использовании установите коннектор FreeCAD.",
            "fusion": "При первом использовании установите и запустите надстройку AuraCad.",
            "nanocad": "Читаются вложенные блоки и внешние ссылки активного DWG.",
            "tflex": "Импорт читает дерево «Структура сборки». Если окно не открылось, нажмите Alt+7 в T-FLEX CAD.",
        }
        hint.config(text=messages.get(system, "Импортируется активный 3D-документ."))
        configure.state(["!disabled"] if system in {"fusion", "freecad"} else ["disabled"])

    picker.bind("<<ComboboxSelected>>", change)
    change()
    picker.focus_set()


def _node_source_file(node: dict) -> Path | None:
    from .vault import preferred_cad_file

    raw = (node.get("cadMetadata") or {}).get("file")
    original = Path(raw) if raw else None
    # CAD references often depend on the layout of the original project folder.
    return original if original is not None and original.is_file() else preferred_cad_file(node)


def capture_node_cover(app, node: dict, kind: str) -> None:
    from .cad.live_tree import _run_nx_journal, _run_sw_dump
    from .media import node_model_path
    from .vault import ingest_file
    from .view3d import save_mesh_preview

    if not app.require_edit() or getattr(app, "_cad_import_busy", False):
        return
    project = app.current_project()
    if project is None:
        return
    metadata = node.get("cadMetadata") or {}
    native = _node_source_file(node)
    ext = native.suffix.lower() if native else ""
    mesh = node_model_path(node)
    if ext not in {".sldprt", ".sldasm", ".prt"} and not mesh:
        messagebox.showinfo("Обложка", "Привяжите модель SOLIDWORKS, NX, STEP или STL.",
                            parent=app.root)
        return

    result = Queue()
    temp = TemporaryDirectory(prefix="aura_cover_")
    output = Path(temp.name) / ("Обложка.bmp" if ext == ".prt" else "Обложка.png")
    progress = tk.Toplevel(app.root)
    progress.title("Обложка")
    progress.transient(app.root)
    progress.protocol("WM_DELETE_WINDOW", lambda: None)
    ttk.Label(progress, text="Создание снимка модели…", padding=16).pack()
    bar = ttk.Progressbar(progress, mode="indeterminate", length=270)
    bar.pack(padx=16, pady=(0, 16))
    bar.start()
    progress.grab_set()

    def work():
        try:
            if ext in {".sldprt", ".sldasm"}:
                data = _run_sw_dump(native, timeout=300, photo=output,
                                    configuration=metadata.get("configuration") or "")
            elif ext == ".prt":
                data = _run_nx_journal(native, timeout=300, photo=output)
            else:
                save_mesh_preview(mesh, output)
                data = {}
            if data.get("error"):
                raise RuntimeError(data["error"])
        except Exception as exc:
            result.put(exc)
        else:
            result.put(None)

    def poll():
        try:
            error = result.get_nowait()
        except Empty:
            progress.after(100, poll)
            return
        progress.destroy()
        try:
            if error is not None:
                raise error
            ingest_file(app.doc, project, node, kind, output, as_photo=True)
            app.mark_dirty()
            app.show_selection()
        except Exception as exc:
            messagebox.showerror("Обложка", f"Не удалось создать снимок.\n{exc}", parent=app.root)
        finally:
            temp.cleanup()

    Thread(target=work, daemon=True, name="aura-cover").start()
    progress.after(100, poll)


def calculate_node_mass(app, node: dict) -> None:
    from .cad.live_tree import calculate_sw_mass

    if not app.require_edit() or getattr(app, "_cad_import_busy", False):
        return
    metadata = node.get("cadMetadata") or {}
    path = _node_source_file(node)
    if path is None or path.suffix.lower() not in {".sldprt", ".sldasm"}:
        messagebox.showerror("Физические свойства", "Файл модели SOLIDWORKS недоступен.", parent=app.root)
        return
    configuration = metadata.get("configuration") or ""
    result = Queue()
    progress = tk.Toplevel(app.root)
    progress.title("Физические свойства")
    progress.transient(app.root)
    progress.protocol("WM_DELETE_WINDOW", lambda: None)
    ttk.Label(progress, text="SOLIDWORKS рассчитывает массу, объём и плотность…", padding=16).pack()
    bar = ttk.Progressbar(progress, mode="indeterminate", length=300)
    bar.pack(padx=16, pady=(0, 16))
    bar.start()
    progress.grab_set()

    def work():
        try:
            data = calculate_sw_mass(path, configuration)
            if data.get("error"):
                raise RuntimeError(data["error"])
            values = {key: float(data[key]) for key in ("mass", "volume", "density")}
            if not all(isfinite(value) and value >= 0 for value in values.values()):
                raise ValueError("SOLIDWORKS вернул некорректные физические свойства.")
        except (OSError, RuntimeError, KeyError, TypeError, ValueError) as exc:
            result.put((None, exc))
        else:
            result.put((values, None))

    def poll():
        try:
            values, error = result.get_nowait()
        except Empty:
            progress.after(100, poll)
            return
        progress.destroy()
        if error is not None:
            messagebox.showerror("Физические свойства", str(error), parent=app.root)
            return
        node.update(values, massUnit="кг")
        metadata.pop("massDeferred", None)
        app.mark_dirty()
        app.show_selection()

    Thread(target=work, daemon=True, name="aura-cad-mass").start()
    progress.after(100, poll)


def open_cad_hub(app) -> None:
    if getattr(app, "_cad_win", None) and app._cad_win.winfo_exists():
        app._cad_win.lift()
        return
    win = tk.Toplevel(app.root)
    win.title("Связь с CAD")
    win.configure(bg=WORK)
    win.geometry("780x560")
    win.transient(app.root)
    app._cad_win = win
    panel_header(win, "Связь с CAD-системами", PM_HDR, "выгрузка состава в AURA PLM")

    body = ttk.Frame(win, style="PM.TFrame")
    body.pack(fill="both", expand=True, padx=8, pady=8)

    ttk.Label(body, text="Обнаруженные системы", style="Dim.TLabel").pack(anchor="w")
    cols = ("name", "status", "run")
    table = ttk.Treeview(body, columns=cols, show="headings", height=8, selectmode="browse")
    table.heading("name", text="CAD")
    table.heading("status", text="На компьютере")
    table.heading("run", text="Сейчас")
    table.column("name", width=240)
    table.column("status", width=160)
    table.column("run", width=140)
    table.pack(fill="x", pady=(4, 8))

    def reload_systems():
        table.delete(*table.get_children())
        app._cad_detected = detect_cad_systems()
        for sys in app._cad_detected:
            st = "установлена" if sys["installed"] else "не найдена"
            run = "запущена" if sys["running"] else "—"
            table.insert("", "end", iid=sys["id"], values=(sys["name"], st, run), tags=("on",) if sys["installed"] else ("off",))
        table.tag_configure("on", foreground=OK)
        table.tag_configure("off", foreground=DIM)

    reload_systems()

    btns = ttk.Frame(body, style="PM.TFrame")
    btns.pack(fill="x", pady=(0, 10))

    def selected_system():
        sel = table.selection()
        return sel[0] if sel else None

    def do_import_file():
        path = filedialog.askopenfilename(
            title="Выгрузить сборку или деталь из CAD",
            filetypes=file_dialog_filter(),
            parent=win,
        )
        if path:
            _run_import(app, path, selected_system(), win)

    def do_import_folder():
        path = filedialog.askdirectory(title="Папка проекта CAD", parent=win)
        if path:
            _run_import(app, path, selected_system(), win)

    def do_grab_live():
        sid = selected_system()
        if not sid:
            messagebox.showinfo(__app_name__, "Выберите CAD в списке.", parent=win)
            return
        if sid == "teamcenter":
            import_teamcenter_into(app, win)
            return
        _run_import(app, None, sid, win)

    ttk.Button(btns, text="Выгрузить файл сборки…", command=do_import_file).pack(side="left", padx=(0, 6))
    ttk.Button(btns, text="Выгрузить папку проекта…", command=do_import_folder).pack(side="left", padx=6)
    ttk.Button(btns, text="Забрать из запущенной CAD", command=do_grab_live, style="Accent.TButton").pack(side="left", padx=6)
    ttk.Button(btns, text="Teamcenter…", command=lambda: import_teamcenter_into(app, win)).pack(side="left", padx=6)
    ttk.Button(btns, text="Обновить список", command=reload_systems).pack(side="right")

    ttk.Label(
        body,
        text="Для импорта активной модели выберите работающую CAD. "
        "FreeCAD и Fusion требуют запуска коннектора, который настраивается через «Импорт из CAD». "
        "Сохранённые файлы и папки можно импортировать отдельно. "
        "Teamcenter: выгрузите PLMXML / briefcase / CSV BOM из Structure Manager и укажите файл.",
        style="Dim.TLabel",
        wraplength=740,
        justify="left",
    ).pack(anchor="w", pady=(0, 10))

    ttk.Label(body, text="Связанные источники этого документа", style="Dim.TLabel").pack(anchor="w")
    links = ttk.Treeview(body, columns=("sys", "src", "when"), show="headings", height=6)
    links.heading("sys", text="Система")
    links.heading("src", text="Путь")
    links.heading("when", text="Синхронизация")
    links.column("sys", width=140)
    links.column("src", width=420)
    links.column("when", width=150)
    links.pack(fill="both", expand=True, pady=(4, 8))

    def reload_links():
        links.delete(*links.get_children())
        for link in (app.doc.get("cad") or {}).get("links") or []:
            links.insert("", "end", iid=link["id"], values=(
                link.get("system") or "",
                link.get("sourcePath") or "",
                link.get("lastSync") or "",
            ))

    def do_resync():
        sel = links.selection()
        if not sel:
            messagebox.showinfo(__app_name__, "Выберите связь для синхронизации.", parent=win)
            return
        link = next((x for x in (app.doc.get("cad") or {}).get("links") or [] if x["id"] == sel[0]), None)
        if not link:
            return
        from .model import find_project

        prj = find_project(app.doc, link.get("projectId")) if link.get("projectId") else None
        if prj is None:
            messagebox.showerror(__app_name__, "Связанный проект не найден.", parent=win)
            return
        try:
            fresh = resync_link(prj)
        except Exception as exc:
            messagebox.showerror(__app_name__, str(exc), parent=win)
            return
        prj["assemblies"] = fresh.get("assemblies") or []
        prj["cadSource"] = fresh.get("cadSource") or prj.get("cadSource")
        prj["folderPath"] = fresh.get("folderPath") or prj.get("folderPath")
        link["lastSync"] = datetime.now().strftime("%d.%m.%Y %H:%M")
        app.mark_dirty()
        app.refresh_all()
        reload_links()
        messagebox.showinfo(__app_name__, f"Состав обновлён: {prj.get('name')}", parent=win)

    def do_open_source():
        sel = links.selection()
        if not sel:
            return
        link = next((x for x in (app.doc.get("cad") or {}).get("links") or [] if x["id"] == sel[0]), None)
        if not link:
            return
        try:
            reveal_in_explorer(link.get("sourcePath") or "")
        except Exception as exc:
            messagebox.showerror(__app_name__, str(exc), parent=win)

    lbtns = ttk.Frame(body, style="PM.TFrame")
    lbtns.pack(fill="x")
    ttk.Button(lbtns, text="Синхронизировать состав", command=do_resync).pack(side="left", padx=(0, 6))
    ttk.Button(lbtns, text="Показать папку", command=do_open_source).pack(side="left")
    reload_links()
    app._cad_reload_links = reload_links


def import_teamcenter_into(app, parent=None) -> None:
    recent = find_recent_teamcenter_exports()
    path = filedialog.askopenfilename(
        title="Выгрузить состав из Teamcenter (PLMXML, briefcase, CSV)",
        filetypes=TC_FILE_FILTER,
        initialdir=str(recent[0].parent) if recent else None,
        parent=parent or app.root,
    )
    if not path:
        return
    try:
        prj = import_teamcenter(path)
    except Exception as exc:
        messagebox.showerror(__app_name__, f"Не удалось выгрузить Teamcenter:\n{exc}", parent=parent)
        return
    _accept_project(app, prj, "teamcenter", path, parent or app.root)


def _run_import(app, path: str | None, system_id: str | None, parent, allow_live: bool = True) -> None:
    if hasattr(app, "require_edit") and not app.require_edit():
        return
    if getattr(app, "_cad_import_busy", False):
        return
    try:
        parent.config(cursor="watch")
        parent.update_idletasks()
    except Exception:
        pass
    from .theme import SW_ORANGE

    src = Path(path) if path is not None else None
    if system_id is None and src is not None and src.is_file():
        from .cad.systems import classify_cad_file

        detected, _kind = classify_cad_file(src)
        if detected is not None:
            system_id = detected.id
    if system_id == "nx" and getattr(app, "status_ready", None):
        app.status_ready.configure(text="NX: чтение деталей и подсборок…", fg=SW_ORANGE)
        parent.update_idletasks()
    sw_like = src is not None and src.suffix.lower() in {".sldasm", ".sldprt"}
    if not sw_like and src is not None and src.is_dir():
        try:
            sw_like = any(src.glob("*.sldasm")) or any(src.glob("*.sldprt"))
        except OSError:
            sw_like = False
    if sw_like and getattr(app, "status_ready", None):
        try:
            from .theme import SW_ORANGE

            app.status_ready.configure(text="Открываю сборку в SolidWorks…", fg=SW_ORANGE)
            parent.update_idletasks()
        except Exception:
            pass
    # The worker owns the new project until it is accepted on the Tk thread.
    from .vault import ingest_project, vault_root

    storage_doc = {"vault": {"root": str(vault_root(app.doc))}, "owner": app.doc.get("owner", "")}
    result = Queue()
    stages = Queue()
    reading_done = Event()
    storage_shown = False
    app._cad_import_busy = True
    progress = tk.Toplevel(parent)
    progress.title("Импорт CAD")
    progress.transient(parent)
    progress.protocol("WM_DELETE_WINDOW", lambda: None)
    stage = ttk.Label(progress, text="Чтение состава сборки…", padding=16, wraplength=380)
    stage.pack()
    bar = ttk.Progressbar(progress, mode="indeterminate", length=340)
    bar.pack(padx=16, pady=(0, 16))
    bar.start()
    progress.grab_set()

    def work():
        try:
            prj = (import_from_running_cad(system_id, on_progress=stages.put) if path is None
                   else import_cad_source(path, system_id, allow_live=allow_live, on_progress=stages.put))
            reading_done.set()
            try:
                copied = ingest_project(storage_doc, prj, path or prj.get("cadSource"))
            except Exception as exc:
                result.put((None, 0, exc))
                return
            result.put((prj, copied, None))
        except Exception as exc:
            result.put((None, 0, exc))

    def poll():
        nonlocal storage_shown
        try:
            prj, copied, error = result.get_nowait()
        except Empty:
            if not storage_shown and reading_done.is_set():
                stage.configure(text="Копирование файлов в хранилище…")
                storage_shown = True
            elif not storage_shown:
                try:
                    stage.configure(text=stages.get_nowait())
                except Empty:
                    pass
            parent.after(100, poll)
            return
        app._cad_import_busy = False
        bar.stop()
        progress.destroy()
        parent.config(cursor="")
        if error is not None:
            if isinstance(error, GrabError) and error.managed:
                if messagebox.askyesno(__app_name__, f"{error}\n\nУказать выгрузку Teamcenter (PLMXML / CSV)?", parent=parent):
                    import_teamcenter_into(app, parent)
                return
            messagebox.showerror(__app_name__, f"Не удалось выгрузить CAD-проект:\n{error}", parent=parent)
            return
        _accept_project(app, prj, system_id or "", path or prj.get("cadSource", ""), parent, copied=copied)

    Thread(target=work, daemon=True, name="aura-cad-import").start()
    parent.after(100, poll)


def _accept_project(app, prj: dict, system_id: str, source: str, parent, copied: int | None = None) -> None:
    if hasattr(app, "require_edit") and not app.require_edit():
        return
    app.doc.setdefault("projects", []).append(prj)
    app.doc.setdefault("cad", {}).setdefault("links", []).append(
        new_cad_link(system_id or "step", source or prj.get("cadSource") or "", prj["id"])
    )
    if app.doc["cad"]["links"]:
        app.doc["cad"]["links"][-1]["lastSync"] = datetime.now().strftime("%d.%m.%Y %H:%M")
    if copied is None:
        try:
            from .vault import ingest_project, vault_root

            copied = ingest_project(app.doc, prj, source)
        except Exception:
            copied = 0
    try:
        from .cad.live_tree import collect_materials
        from .model import add_library_material

        mats: list[str] = []
        for asm in prj.get("assemblies") or []:
            collect_materials(asm, mats)
        for m in mats:
            add_library_material(app.doc, m)
    except Exception:
        pass
    err = str(prj.pop("swError", "") or "").strip()
    app.mark_dirty()
    app.refresh_all()
    if app.tree.exists(prj["id"]):
        app.tree.selection_set(prj["id"])
        app.on_tree_select()
    n_asm = _count_assemblies(prj)
    n_parts = _count_parts(prj)
    extra = f"\nВ хранилище скопировано файлов: {copied}" if copied else ""
    try:
        from .vault import vault_root

        extra += f"\n{vault_root(app.doc)}"
    except Exception:
        pass
    warn = ""
    if err:
        warn = (
            f"\n\nSolidWorks не отдал дерево:\n{err}\n"
            "Состав собран по файлам на диске и может быть неполным."
        )
    if prj.get("cadPreviewMode") == "root_only":
        warn += "\n\nВ большой сборке автоматически запрашивается превью только верхнего узла."
    if any((asm.get("cadMetadata") or {}).get("massDeferred") for asm in prj.get("assemblies", [])):
        warn += "\n\nМассу, объём и плотность можно получить кнопкой «Рассчитать свойства» в карточке узла."
    if prj.get("cadCopyIssueCount"):
        warn += f"\n\nНе скопировано файлов: {prj['cadCopyIssueCount']}"
        for detail in prj.get("cadCopyIssues", []):
            warn += f"\n{detail}"
    messagebox.showinfo(
        __app_name__,
        f"Выгружено в AURA PLM:\n{prj.get('name')}\nсборок: {n_asm}, деталей: {n_parts}{extra}{warn}",
        parent=parent,
    )
    if getattr(app, "_cad_reload_links", None):
        try:
            app._cad_reload_links()
        except tk.TclError:
            pass


def _count_assemblies(prj: dict) -> int:
    total = 0

    def walk(asm):
        nonlocal total
        total += 1
        for nested in asm.get("assemblies") or []:
            walk(nested)

    for asm in prj.get("assemblies") or []:
        walk(asm)
    return total


def _count_parts(prj: dict) -> int:
    total = 0

    def walk(asm):
        nonlocal total
        total += len(asm.get("parts") or [])
        for a in asm.get("assemblies") or []:
            walk(a)

    for a in prj.get("assemblies") or []:
        walk(a)
    return total


def pick_cad_file_for_node(app, node: dict, slot: str) -> None:
    if not app.require_edit():
        return
    path = filedialog.askopenfilename(
        title="Привязать CAD-файл",
        filetypes=file_dialog_filter(),
        parent=app.root,
    )
    if not path:
        return
    prj = app.current_project()
    if prj:
        from .vault import ingest_file

        kind, _node = app.current_node()
        ingest_file(app.doc, prj, node, kind or "part", path)
    else:
        attach_cad_file(node, Path(path))
        if slot and slot in ensure_cad_files(node):
            node["cadFiles"][slot]["filePath"] = str(Path(path).resolve())
            node["cadFiles"][slot]["folderPath"] = str(Path(path).resolve().parent)
    app.mark_dirty()
    app.show_selection()


def open_node_cad(app, node: dict) -> None:
    ensure_cad_files(node)
    path = (
        node.get("filePath")
        or (node.get("cadFiles") or {}).get("sw", {}).get("filePath")
        or (node.get("cadFiles") or {}).get("native", {}).get("filePath")
        or (node.get("cadFiles") or {}).get("stp", {}).get("filePath")
    )
    if not path:
        messagebox.showinfo(__app_name__, "К этому узлу ещё не привязан CAD-файл.")
        return
    try:
        open_in_cad(path)
    except Exception as exc:
        messagebox.showerror(__app_name__, str(exc))


def build_cad_card(app, parent, node: dict) -> None:
    card = app._card(parent, "Файлы CAD")
    ensure_cad_files(node)
    slots = [
        ("sw", "SolidWorks"),
        ("stp", "STEP"),
        ("native", "Нативный CAD"),
        ("pdf", "PDF / чертёж"),
    ]
    for key, title in slots:
        slot = node["cadFiles"][key]
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", pady=3)
        ttk.Label(row, text=title, style="CardDim.TLabel", width=16).pack(side="left")
        var = tk.StringVar(value=slot.get("filePath") or "")

        def save(k=key, v=var):
            if app._building or not app.can_edit():
                return
            ensure_cad_files(node)[k]["filePath"] = v.get()
            if v.get():
                node["filePath"] = v.get()
                node["folderPath"] = str(Path(v.get()).parent) if v.get() else node.get("folderPath") or ""
            app.mark_dirty()

        var.trace_add("write", lambda *_a, k=key, v=var: save(k, v))
        ttk.Entry(row, textvariable=var).pack(side="left", fill="x", expand=True, padx=6)

        def browse(k=key):
            pick_cad_file_for_node(app, node, k)

        def open_slot(k=key):
            p = node["cadFiles"][k].get("filePath")
            if not p:
                return
            try:
                open_in_cad(p)
            except Exception as exc:
                messagebox.showerror(__app_name__, str(exc))

        def show_slot(k=key):
            p = node["cadFiles"][k].get("filePath")
            if not p:
                return
            try:
                reveal_in_explorer(p)
            except Exception as exc:
                messagebox.showerror(__app_name__, str(exc))

        ttk.Button(row, text="…", width=3, command=browse).pack(side="left", padx=2)
        ttk.Button(row, text="Открыть", command=open_slot).pack(side="left", padx=2)
        ttk.Button(row, text="Папка", command=show_slot).pack(side="left", padx=2)

    extra = ttk.Frame(card, style="Card.TFrame")
    extra.pack(fill="x", pady=(8, 0))
    ttk.Button(extra, text="Папка хранилища", command=app.open_node_vault).pack(side="left", padx=(0, 6))
    ttk.Button(extra, text="Открыть в CAD", command=app.cad_open_selected).pack(side="left", padx=4)
    ttk.Button(extra, text="Выбрать CAD…", command=app.cad_open_with).pack(side="left", padx=4)
    hint = ttk.Label(
        card,
        text="Файлы копируются в хранилище AURA (Documents\\AURA_Vault). «Открыть в CAD» запускает систему с файла из хранилища.",
        style="CardDim.TLabel",
        wraplength=640,
    )
    hint.pack(anchor="w", pady=(6, 0))
