"""Оконное приложение AURA PLM System."""

from __future__ import annotations

import threading
from concurrent.futures import Future
from functools import wraps
from queue import Empty, SimpleQueue
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from pathlib import Path

from . import __app_name__, __version__
from .model import (
    STATUS_LABELS,
    STATUS_MARKS,
    checklist_stats,
    delete_node,
    duplicate_node,
    empty_document,
    find_assembly,
    find_part_in_assembly,
    find_project,
    format_money,
    materials_from_library,
    new_assembly,
    new_category,
    new_item,
    new_part,
    new_project,
    new_worker,
    node_checklist,
    next_status,
    node_labor_cost,
    node_material_cost,
    node_matches,
    node_unit_cost,
    product_types,
    project_labor_cost,
    project_material_cost,
    project_total_cost,
    seed_document,
    tree_label,
    walk_checklists,
    workers_pay_sum,
)
from .cad.detect import detect_cad_systems
from .cad.importing import attach_cad_file
from .cad.systems import file_dialog_filter
from .cad_ui import build_cad_card, calculate_node_mass, open_cad_hub, open_node_cad
from .clipboard import install_text_clipboard
from .media import load_preview, node_model_path, node_photo_path, placeholder_icon
from .view3d import cached_mesh_path, draw_mesh_preview, load_model, load_stl, open_model
from .storage import JSON_FILTER, load_document, merge_document, save_document
from .workspace_db import WorkspaceConflict, is_deferred, materialize_projects
from .theme import (
    CMD_BG,
    DANGER,
    DIM,
    FM_BG,
    FM_HDR,
    FM_SEL,
    FM_SEL_FG,
    NAVY,
    NAVY_DEEP,
    OK,
    PM_BG,
    PM_BORDER,
    PM_GROUP,
    PM_GROUP_HDR,
    PM_HDR,
    STATUS_BG,
    SW_BLUE,
    SW_ORANGE,
    SW_RED,
    TEXT,
    WORK,
    apply_style,
    command_group,
    panel_header,
    v_sep,
)

KIND_ICONS = {"project": "📁", "assembly": "🧩", "part": "🔧"}
KIND_TITLES = {"project": "Проект", "assembly": "Сборка", "part": "Деталь"}


def requires_edit(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        if not self.require_edit():
            return False
        return method(self, *args, **kwargs)
    return guarded


def _parse_custom_checklist(raw: str) -> list:
    cats = []
    current = None

    def ensure_cat(title: str):
        nonlocal current
        current = new_category(title.strip() or "Чек-лист", [])
        cats.append(current)
        return current

    for line in (raw or "").splitlines():
        text = line.strip()
        if not text:
            continue
        if text.startswith("#"):
            ensure_cat(text.lstrip("#").strip() or "Чек-лист")
            continue
        if text.endswith(":") and not text.startswith(("-", "•", "*")):
            ensure_cat(text[:-1].strip() or "Чек-лист")
            continue
        if text[0] in "-•*" and len(text) > 1 and text[1] in " \t":
            text = text[1:].strip()
        if not current:
            ensure_cat("Чек-лист")
        if text:
            current["items"].append(new_item(text))
    return [c for c in cats if c.get("items")]


class Scrollable(ttk.Frame):
    def __init__(self, parent, **kw):
        super().__init__(parent, **kw)
        self.canvas = tk.Canvas(self, highlightthickness=0, bg=PM_BG, bd=0)
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.body = ttk.Frame(self.canvas, style="PM.TFrame")
        self._win = self.canvas.create_window((0, 0), window=self.body, anchor="nw")
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self.vsb.pack(side="right", fill="y")
        self.body.bind("<Configure>", self._on_body)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<Enter>", lambda _e: self._bind_wheel(True))
        self.canvas.bind("<Leave>", lambda _e: self._bind_wheel(False))

    def _on_body(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event):
        self.canvas.itemconfigure(self._win, width=event.width)

    def _bind_wheel(self, on: bool):
        if on:
            self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        else:
            self.canvas.unbind_all("<MouseWheel>")

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def clear(self):
        for child in self.body.winfo_children():
            child.destroy()
        self.canvas.yview_moveto(0)


class AuraApp:
    def __init__(self):
        self.root = tk.Tk()
        install_text_clipboard(self.root)
        self.root.title(__app_name__)
        self.root.geometry("1280x800")
        self.root.minsize(960, 600)
        self.root.configure(bg=WORK)

        self.doc = empty_document()
        self.path: Path | None = None
        self.dirty = False
        self.search_query = ""
        self._building = False
        self._index: dict[str, tuple] = {}
        self._lib_win: tk.Toplevel | None = None
        self._cad_win: tk.Toplevel | None = None
        self._cart_win: tk.Toplevel | None = None
        self._preview_job = None
        self._preview_images = []
        self.user: dict | None = None
        self._file_key: bytes | None = None
        self._autosave_job = None
        self._workspace_ids = set()
        self._workspace_snapshot = {}
        self._workspace_name_edits = {}
        self._workspace_other_edits = False

        self._setup_style()
        self._ui_ready = False
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    def run(self):
        from .login import mount_login

        mount_login(self.root, self._after_login)
        self.root.mainloop()

    def _after_login(self, session: dict):
        for w in self.root.winfo_children():
            w.destroy()
        self.root.geometry("1280x800")
        self.root.minsize(960, 600)
        frame = ttk.Frame(self.root, padding=24)
        frame.place(relx=0.5, rely=0.5, anchor="center")
        label = ttk.Label(frame, text="Открываем рабочую область аккаунта…")
        label.pack(pady=(0, 12))
        progress = ttk.Progressbar(frame, mode="indeterminate", length=290)
        progress.pack()
        progress.start(15)
        result = Future()
        updates = SimpleQueue()
        snapshot_state = {}
        vault_window = None

        def open_files():
            nonlocal vault_window
            from .vault_files_ui import VaultFilesPanel

            if vault_window is None or not vault_window.winfo_exists():
                vault_window = tk.Toplevel(self.root)
                vault_window.title("Файлы хранилища AURA")
                vault_window.geometry("870x570")
                ttk.Label(vault_window, text="Файлы доступны, пока загружается полный состав проектов.",
                          padding=10).pack(anchor="w")
                VaultFilesPanel(vault_window, self, username=session["user"]["username"]).pack(fill="both", expand=True)
            vault_window.lift()

        ttk.Button(frame, text="Открыть файлы хранилища", command=open_files).pack(pady=(12, 0))

        def restore():
            try:
                from .workspace import load_account_workspace

                result.set_result(load_account_workspace(
                    session["user"], session["key"], updates.put, snapshot_state=snapshot_state
                ))
            except Exception as exc:
                result.set_exception(exc)

        def finish():
            message = None
            try:
                while True:
                    message = updates.get_nowait()
            except Empty:
                pass
            if message is not None:
                label.configure(text=message)
            if not result.done():
                self.root.after(100, finish)
                return
            frame.destroy()
            if result.exception() is not None and vault_window is not None and vault_window.winfo_exists():
                vault_window.destroy()
            self._workspace_snapshot = snapshot_state
            self._finish_login(session, result)

        threading.Thread(target=restore, daemon=True).start()
        self.root.after(100, finish)

    def _finish_login(self, session: dict, result: Future):
        try:
            doc, path, warnings, save_error = result.result()
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось открыть данные аккаунта:\n{exc}\n\nСохранённые данные не изменены.")
            from .login import mount_login
            self.user = None
            self._file_key = None
            mount_login(self.root, self._after_login)
            return
        self.user = session["user"]
        self._file_key = session["key"]
        self.doc = doc
        self.path = path
        self.search_query = ""
        selected = (doc.get("selection") or {}).get("projectId")
        if selected and is_deferred(find_project(doc, selected)):
            self.doc["selection"] = {}
        self._workspace_ids = {p["id"] for p in doc.get("projects") or []}
        self._workspace_name_edits = {}
        self._workspace_other_edits = bool(save_error)
        self._build_menu()
        self._build_ui()
        self._bind_keys()
        self._ui_ready = True
        self.refresh_all()
        self._set_dirty(False)
        self._enable_assembly_drop()
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        if warnings:
            messagebox.showwarning(__app_name__, "Не удалось прочитать некоторые файлы:\n" + "\n".join(warnings[:10]))
        if save_error:
            self._set_dirty(True)
            messagebox.showwarning(__app_name__, f"Не удалось сохранить найденные изменения:\n{save_error}", parent=self.root)

    def can_edit(self):
        from .auth import can_edit
        return can_edit(self.user)

    def require_edit(self):
        if self.can_edit():
            return True
        messagebox.showinfo(__app_name__, "Для этой учётной записи разрешён только просмотр. Права изменяет администратор.")
        return False

    def _cancel_autosave(self):
        if self._autosave_job is not None:
            self.root.after_cancel(self._autosave_job)
            self._autosave_job = None

    def _save_workspace(self):
        self._cancel_autosave()
        if not self.can_edit():
            return False
        from .auth import user_vault_root
        from .workspace import persist_workspace, save_workspace_names, save_workspace_snapshot, workspace_path

        try:
            username = self.user["username"]
            root = user_vault_root(username)
            snapshot = workspace_path(root, username)
            state = getattr(self, "_workspace_snapshot", {})
            rebased = False
            if snapshot in state:
                try:
                    state[snapshot] = save_workspace_snapshot(snapshot, username, self._file_key, self.doc, state[snapshot])
                except WorkspaceConflict:
                    edits = self._workspace_name_edits
                    if self._workspace_other_edits or not edits:
                        raise
                    self.doc, state[snapshot] = save_workspace_names(
                        snapshot, username, self._file_key, edits, self.doc.get("selection") or {}
                    )
                    rebased = True
            else:
                persist_workspace(root, username, self._file_key, self.doc, self._workspace_ids)
            self._workspace_ids = {p["id"] for p in self.doc.get("projects") or []}
            self._workspace_name_edits = {}
            self._workspace_other_edits = False
            if rebased:
                self.refresh_all()
            return True
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось автоматически сохранить проекты:\n{exc}")
            return False

    def _autosave_workspace(self):
        if self._save_workspace():
            self.status_dirty.configure(text="Сохранено в аккаунте")

    def open_account_permissions(self):
        from .auth import find_user, load_users, set_edit_permission

        if (find_user((self.user or {}).get("username", "")) or {}).get("role") != "admin":
            messagebox.showinfo(__app_name__, "Права доступа назначает администратор.")
            return
        win = tk.Toplevel(self.root)
        win.title("Учётные записи — права доступа")
        win.transient(self.root)
        win.grab_set()
        listing = ttk.Treeview(win, columns=("name", "access"), show="headings", selectmode="browse")
        listing.heading("name", text="Учётная запись")
        listing.heading("access", text="Доступ")
        listing.pack(fill="both", expand=True, padx=12, pady=12)

        def reload():
            listing.delete(*listing.get_children())
            for record in load_users().get("users") or []:
                admin = record.get("role") == "admin"
                listing.insert("", "end", iid=record["username"], values=(record["username"],
                               "Администратор" if admin else ("Редактирование" if record.get("canEdit", True) else "Только просмотр")))

        def assign(allowed):
            selected = listing.selection()
            if not selected:
                return
            try:
                set_edit_permission(self.user["username"], selected[0], allowed)
            except (PermissionError, ValueError) as exc:
                messagebox.showerror(__app_name__, str(exc), parent=win)
            reload()

        ttk.Button(win, text="Разрешить редактирование", command=lambda: assign(True)).pack(padx=12, pady=4)
        ttk.Button(win, text="Только просмотр", command=lambda: assign(False)).pack(padx=12, pady=(4, 12))
        reload()

    # ------------------------------------------------------------------ UI
    def _setup_style(self):
        apply_style(self.root)

    def _build_menu(self):
        menubar = tk.Menu(self.root)
        file_menu = tk.Menu(menubar, tearoff=0)
        file_menu.add_command(label="Новый документ", command=self.file_new, accelerator="Ctrl+N")
        file_menu.add_command(label="Создать пример…", command=self.file_seed)
        file_menu.add_separator()
        file_menu.add_command(label="Открыть…", command=self.file_open, accelerator="Ctrl+O")
        file_menu.add_command(label="Импортировать в текущий…", command=self.file_import)
        file_menu.add_separator()
        file_menu.add_command(label="Сохранить", command=self.file_save, accelerator="Ctrl+S")
        file_menu.add_command(label="Сохранить как…", command=self.file_save_as, accelerator="Ctrl+Shift+S")
        file_menu.add_separator()
        self._add_cad_export_menu(file_menu)
        file_menu.add_command(label="Экспорт иерархии в Excel…", command=self.export_hierarchy_excel)
        file_menu.add_command(label="Экспорт корзины в Excel…", command=self.export_cart_excel)
        file_menu.add_separator()
        file_menu.add_command(label="Место сохранения…", command=self.choose_vault)
        file_menu.add_command(label="Открыть хранилище", command=self.open_vault_folder)
        file_menu.add_separator()
        file_menu.add_command(label="Выход", command=self.on_close)
        menubar.add_cascade(label="Файл", menu=file_menu)

        edit_menu = tk.Menu(menubar, tearoff=0)
        edit_menu.add_command(label="Новый проект", command=self.add_project)
        edit_menu.add_command(label="Добавить сборку", command=self.add_assembly)
        edit_menu.add_command(label="Добавить деталь", command=self.add_part)
        edit_menu.add_separator()
        edit_menu.add_command(label="Дублировать", command=self.duplicate_selected)
        edit_menu.add_command(label="Удалить", command=self.delete_selected)
        menubar.add_cascade(label="Правка", menu=edit_menu)

        view_menu = tk.Menu(menubar, tearoff=0)
        view_menu.add_command(label="Развернуть всё", command=lambda: self.expand_all(True))
        view_menu.add_command(label="Свернуть всё", command=lambda: self.expand_all(False))
        view_menu.add_separator()
        view_menu.add_command(label="Библиотека…", command=self.open_library)
        menubar.add_cascade(label="Вид", menu=view_menu)

        cad_menu = tk.Menu(menubar, tearoff=0)
        cad_menu.add_command(label="Связь с CAD…", command=self.open_cad_hub)
        cad_menu.add_separator()
        cad_menu.add_command(label="Выгрузить файл сборки…", command=self.cad_import_file)
        cad_menu.add_command(label="Выгрузить папку проекта…", command=self.cad_import_folder)
        cad_menu.add_command(label="Импорт из CAD…", command=self.cad_grab_running)
        cad_menu.add_command(label="Выгрузить из Teamcenter…", command=self.cad_import_teamcenter)
        cad_menu.add_separator()
        cad_menu.add_command(label="Открыть узел в CAD", command=self.cad_open_selected)
        cad_menu.add_command(label="Отправить модель в Quest", command=self.send_to_quest)
        cad_menu.add_command(label="Просмотр CAD на ПК", command=self.preview_cad_model)
        cad_menu.add_command(label="Отправить открытую модель NX в Quest", command=self.send_live_nx_to_quest)
        cad_menu.add_command(label="Отправить открытую модель SOLIDWORKS в Quest", command=self.send_live_sw_to_quest)
        cad_menu.add_command(label="Отправить файл в Quest…", command=self.send_file_to_quest)
        cad_menu.add_command(label="Quest · Следить за ПК (SOLIDWORKS)", command=self.open_quest_follow)
        cad_menu.add_command(label="Открыть в выбранной CAD…", command=self.cad_open_with)
        cad_menu.add_command(label="Папка узла в хранилище", command=self.open_node_vault)
        menubar.add_cascade(label="CAD", menu=cad_menu)

        acc_menu = tk.Menu(menubar, tearoff=0)
        from .usb_keys_ui import open_key_manager

        acc_menu.add_command(label="Флешки-ключи…", command=lambda: open_key_manager(self))
        acc_menu.add_command(label="Сменить пароль…", command=self.change_password)
        acc_menu.add_command(label="Запросы на удаление…", command=self.open_delete_requests)
        acc_menu.add_command(label="Учётные записи и права…", command=self.open_account_permissions)
        acc_menu.add_separator()
        acc_menu.add_command(label="Выйти из аккаунта", command=self.logout)
        menubar.add_cascade(label="Аккаунт", menu=acc_menu)

        help_menu = tk.Menu(menubar, tearoff=0)
        help_menu.add_command(label="О программе", command=self.show_about)
        menubar.add_cascade(label="Справка", menu=help_menu)
        self.root.config(menu=menubar)

    def _build_ui(self):
        title = tk.Frame(self.root, bg=NAVY)
        title.pack(fill="x")
        logo = tk.Canvas(title, width=26, height=26, bg=NAVY, highlightthickness=0)
        logo.pack(side="left", padx=(12, 8), pady=8)
        logo.create_rectangle(1, 1, 25, 25, fill=SW_RED, outline=NAVY_DEEP)
        logo.create_text(13, 13, text="A", fill="#FFFFFF", font=("Segoe UI", 12, "bold"))
        names = tk.Frame(title, bg=NAVY)
        names.pack(side="left", pady=6)
        tk.Label(names, text="AURA PLM System", bg=NAVY, fg="#FFFFFF", font=("Segoe UI", 13, "bold")).pack(anchor="w")
        tk.Label(
            names,
            text="Состав изделия  ·  проект → сборка → деталь",
            bg=NAVY,
            fg="#A9C4DA",
            font=("Segoe UI", 8),
        ).pack(anchor="w")

        cart_box = tk.Frame(title, bg=NAVY)
        cart_box.pack(side="right", padx=(0, 8), pady=6)
        self._cart_header_btn = tk.Button(
            cart_box, text="🛒 Корзина", command=self.open_cart,
            bg="#B91C1C", fg="#fff", relief="flat", font=("Segoe UI", 9, "bold"),
            cursor="hand2", activebackground="#991B1B", activeforeground="#fff",
        )
        self._cart_header_btn.pack(side="left")
        self._cart_badge = tk.Label(cart_box, text="0", bg="#FBBF24", fg="#111", font=("Segoe UI", 8, "bold"), padx=6)
        self._cart_badge.pack(side="left", padx=(4, 8), pady=4)

        cost_box = tk.Frame(title, bg=NAVY)
        cost_box.pack(side="right", padx=16, pady=6)
        tk.Label(cost_box, text="ИТОГО ПРОЕКТ", bg=NAVY, fg="#F0C27A", font=("Segoe UI", 7, "bold")).pack(anchor="e")
        self.header_cost = tk.Label(cost_box, text="—", bg=NAVY, fg="#FFFFFF", font=("Segoe UI", 14, "bold"))
        self.header_cost.pack(anchor="e")
        tk.Frame(self.root, bg=SW_ORANGE, height=3).pack(fill="x")

        cmd = tk.Frame(self.root, bg=CMD_BG)
        cmd.pack(fill="x")
        inner = tk.Frame(cmd, bg=CMD_BG)
        inner.pack(fill="x", padx=6, pady=(4, 0))
        command_group(inner, "Файл", [
            ("📄", "Новый", self.file_new),
            ("📂", "Открыть", self.file_open),
            ("💾", "Сохранить", self.file_save),
        ]).pack(side="left")
        v_sep(inner).pack(side="left", fill="y")
        command_group(inner, "Состав", [
            ("📁", "Проект", self.add_project),
            ("🧩", "Сборка", self.add_assembly),
            ("🔧", "Деталь", self.add_part),
            ("✕", "Удалить", self.delete_selected),
        ]).pack(side="left")
        v_sep(inner).pack(side="left", fill="y")
        command_group(inner, "Сервис", [
            ("📚", "Библиотека", self.open_library),
            ("▾", "Развернуть", lambda: self.expand_all(True)),
            ("▸", "Свернуть", lambda: self.expand_all(False)),
        ]).pack(side="left")
        v_sep(inner).pack(side="left", fill="y")
        command_group(inner, "CAD", [
            ("🔗", "Связь", self.open_cad_hub),
            ("⇩", "Из CAD", self.cad_grab_running),
            ("⬇", "Файл", self.cad_import_file),
            ("📦", "Папка", self.cad_import_folder),
            ("▣", "Тимц.", self.cad_import_teamcenter),
            ("▶", "В CAD", self.cad_open_selected),
            ("◇", "В Quest", self.send_to_quest),
            ("🗂", "Хран.", self.open_node_vault),
        ]).pack(side="left")
        tk.Frame(self.root, bg="#A8B0B8", height=1).pack(fill="x")

        work = tk.Frame(self.root, bg=WORK)
        work.pack(fill="both", expand=True)
        body = ttk.Panedwindow(work, orient="horizontal")
        body.pack(fill="both", expand=True, padx=5, pady=5)

        side = tk.Frame(body, bg=FM_BG, highlightthickness=1, highlightbackground="#8A929A")
        body.add(side, weight=1)
        panel_header(side, "Дерево изделия", FM_HDR, "FeatureManager")
        search_row = tk.Frame(side, bg=FM_BG)
        search_row.pack(fill="x", padx=8, pady=6)
        tk.Label(search_row, text="⌕", bg=FM_BG, fg=DIM, font=("Segoe UI", 11)).pack(side="left")
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.on_search())
        search_entry = ttk.Entry(search_row, textvariable=self.search_var)
        search_entry.pack(side="left", fill="x", expand=True, padx=(6, 0))
        search_entry.bind("<Return>", lambda _e: "break")
        search_entry.bind("<KP_Enter>", lambda _e: "break")

        tree_wrap = tk.Frame(side, bg=FM_BG)
        tree_wrap.pack(fill="both", expand=True, padx=1, pady=(0, 1))
        self.tree = ttk.Treeview(tree_wrap, show="tree", selectmode="browse")
        yscroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self._drop_hint = tk.Label(
            tree_wrap,
            text="Перетащите сюда сборку\nили папку проекта\n\nAURA создаст проект,\nразберёт подсборки и детали\nи скопирует файлы в хранилище",
            bg=FM_BG,
            fg=DIM,
            font=("Segoe UI", 9),
            justify="center",
            wraplength=220,
        )
        self.tree.tag_configure("project", font=("Segoe UI", 9, "bold"))
        self.tree.bind("<<TreeviewSelect>>", self.on_tree_select)
        self.tree.bind("<<TreeviewOpen>>", self.on_tree_open)
        self.tree.bind("<Button-3>", self.on_tree_menu)
        self.tree.bind("<Delete>", lambda _e: self.delete_selected())

        right = tk.Frame(body, bg=PM_BG, highlightthickness=1, highlightbackground="#8A929A")
        body.add(right, weight=3)
        _bar, self.pm_title, self.pm_sub = panel_header(right, "Свойства", PM_HDR, "Выберите элемент дерева")
        self.crumb = tk.Label(right, text="Нет выбора", bg=PM_BG, fg=DIM, font=("Segoe UI", 8))
        self.crumb.pack(anchor="w", padx=10, pady=(6, 0))

        self.tabs = ttk.Notebook(right)
        self.tabs.pack(fill="both", expand=True, padx=4, pady=4)
        self.tab_data = Scrollable(self.tabs)
        self.tab_check = ttk.Frame(self.tabs, style="PM.TFrame")
        self.tab_bom = ttk.Frame(self.tabs, style="PM.TFrame")
        self.tabs.add(self.tab_data, text="Параметры")
        from .documents_ui import DocumentPanel

        self.tab_spec = DocumentPanel(self.tabs, self, "spec")
        self.tab_scheme = DocumentPanel(self.tabs, self, "scheme")
        self.tabs.add(self.tab_spec, text="Спецификация")
        self.tabs.add(self.tab_scheme, text="Схема деления")
        self.tabs.add(self.tab_check, text="Чек-лист")
        self.tabs.add(self.tab_bom, text="Состав")
        from .vault_files_ui import VaultFilesPanel
        self.tab_files = VaultFilesPanel(self.tabs, self)
        self.tabs.add(self.tab_files, text="Все файлы хранилища")

        self._build_checklist_tab()
        self._build_bom_tab()

        status = tk.Frame(self.root, bg=STATUS_BG)
        status.pack(fill="x")
        tk.Frame(self.root, bg="#A8B0B8", height=1).pack(fill="x", before=status)
        self.status_ready = tk.Label(status, text="Готово", bg=STATUS_BG, fg=OK, font=("Segoe UI", 8, "bold"))
        self.status_ready.pack(side="left", padx=(10, 12), pady=3)
        tk.Frame(status, bg="#A8B0B8", width=1).pack(side="left", fill="y", pady=4)
        self.status_file = tk.Label(status, text="Файл не сохранён", bg=STATUS_BG, fg=TEXT, font=("Segoe UI", 8))
        self.status_file.pack(side="left", padx=10, pady=3)
        self.status_dirty = tk.Label(status, text="", bg=STATUS_BG, fg=SW_ORANGE, font=("Segoe UI", 8, "bold"))
        self.status_dirty.pack(side="right", padx=10)
        self.status_vault = tk.Label(status, text="", bg=STATUS_BG, fg=DIM, font=("Segoe UI", 8), cursor="hand2")
        self.status_vault.pack(side="right", padx=10)
        self.status_vault.bind("<Button-1>", lambda _e: self.choose_vault())

        self.ctx = tk.Menu(self.root, tearoff=0)

    def _build_checklist_tab(self):
        top = ttk.Frame(self.tab_check, style="PM.TFrame")
        top.pack(fill="x", padx=8, pady=8)
        self.check_summary = ttk.Label(top, text="", style="Dim.TLabel")
        self.check_summary.pack(side="left")
        ttk.Button(top, text="Сбросить статусы", command=self.reset_checklist).pack(side="right", padx=4)
        ttk.Button(top, text="+ Пункт", command=self.add_check_item).pack(side="right", padx=4)
        ttk.Button(top, text="+ Категория", command=self.add_check_category).pack(side="right", padx=4)
        ttk.Button(top, text="Свой чек-лист", command=self.custom_checklist).pack(side="right", padx=4)
        ttk.Button(top, text="Убрать всё", command=self.clear_checklist).pack(side="right", padx=4)

        wrap = ttk.Frame(self.tab_check, style="PM.TFrame")
        wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        cols = ("status", "comment")
        self.check_tree = ttk.Treeview(wrap, columns=cols, show="tree headings", selectmode="browse")
        self.check_tree.heading("#0", text="Пункт")
        self.check_tree.heading("status", text="Статус")
        self.check_tree.heading("comment", text="Комментарий")
        self.check_tree.column("#0", width=520, stretch=True)
        self.check_tree.column("status", width=160, stretch=False, anchor="center")
        self.check_tree.column("comment", width=220, stretch=True)
        cy = ttk.Scrollbar(wrap, orient="vertical", command=self.check_tree.yview)
        self.check_tree.configure(yscrollcommand=cy.set)
        self.check_tree.pack(side="left", fill="both", expand=True)
        cy.pack(side="right", fill="y")
        self.check_tree.tag_configure("pass", foreground=OK)
        self.check_tree.tag_configure("fail", foreground=DANGER)
        self.check_tree.tag_configure("na", foreground=DIM)
        self.check_tree.tag_configure("pending", foreground=TEXT)
        self.check_tree.tag_configure("cat", font=("Segoe UI", 10, "bold"))
        self.check_tree.bind("<Double-1>", self.on_check_double)
        self.check_tree.bind("<Button-1>", self.on_check_click)

    def _build_bom_tab(self):
        wrap = ttk.Frame(self.tab_bom, style="PM.TFrame")
        wrap.pack(fill="both", expand=True, padx=8, pady=8)
        cols = ("kind", "name", "code", "type", "qty", "cost")
        self.bom_tree = ttk.Treeview(wrap, columns=cols, show="headings", selectmode="browse")
        headings = {
            "kind": "Вид",
            "name": "Наименование",
            "code": "Обозначение",
            "type": "Тип",
            "qty": "Кол-во",
            "cost": "Стоимость, ₽",
        }
        widths = {"kind": 90, "name": 240, "code": 180, "type": 160, "qty": 70, "cost": 120}
        for c in cols:
            self.bom_tree.heading(c, text=headings[c])
            self.bom_tree.column(c, width=widths[c], stretch=c in ("name", "code"))
        by = ttk.Scrollbar(wrap, orient="vertical", command=self.bom_tree.yview)
        self.bom_tree.configure(yscrollcommand=by.set)
        self.bom_tree.pack(side="left", fill="both", expand=True)
        by.pack(side="right", fill="y")
        self.bom_tree.bind("<Double-1>", self.on_bom_open)
        self.tabs.bind("<<NotebookTabChanged>>", self._refresh_visible_bom, add="+")
        self._bom_pending = None

    def _bind_keys(self):
        for seq in ("<Return>", "<KP_Enter>"):
            try:
                self.root.unbind(seq)
            except tk.TclError:
                pass
        self.root.bind("<Control-n>", lambda _e: self.file_new())
        self.root.bind("<Control-o>", lambda _e: self.file_open())
        self.root.bind("<Control-s>", lambda _e: self.file_save())
        self.root.bind("<Control-S>", lambda _e: self.file_save_as())
        self.root.bind("<Control-Shift-S>", lambda _e: self.file_save_as())

    # ------------------------------------------------------------------ state
    def _set_dirty(self, value: bool):
        self.dirty = value
        mark = "Требуется сохранение" if value else ""
        self.status_dirty.configure(text=mark)
        self.status_ready.configure(text=("Изменено" if value else "Готово") if self.can_edit() else "Только просмотр", fg=SW_ORANGE if value else OK)
        name = self.path.name if self.path else "без имени"
        star = "*" if value else ""
        user = (self.user or {}).get("username") or ""
        who = f" — {user}" if user else ""
        self.root.title(f"{star}{name}{who} — {__app_name__}")

    def mark_dirty(self, *, name_edit=None):
        if self._building or not self.can_edit():
            return
        if name_edit is None:
            self._workspace_other_edits = True
        else:
            field, before, value = name_edit
            edits = self._workspace_name_edits
            original = edits.get(field, (before, before))[0]
            edits[field] = (original, value)
        self._set_dirty(True)
        self.update_header_cost()
        self.update_status_file()
        self._cancel_autosave()
        self._autosave_job = self.root.after(800, self._autosave_workspace)

    def update_status_file(self):
        if self.path:
            self.status_file.configure(text=str(self.path))
        else:
            self.status_file.configure(text="Файл не сохранён")
        if getattr(self, "status_vault", None):
            from .vault import vault_root

            self.status_vault.configure(text="Сохранение: " + str(vault_root(self.doc)))

    def confirm_discard(self) -> bool:
        if getattr(self, "_cad_import_busy", False):
            messagebox.showinfo(__app_name__, "Дождитесь завершения импорта CAD.")
            return False
        if self.dirty and self.can_edit():
            if not self._save_workspace():
                return False
            self._set_dirty(False)
            return True
        if not self.dirty:
            return True
        ans = messagebox.askyesnocancel(
            __app_name__,
            "Документ изменён. Сохранить перед продолжением?",
        )
        if ans is None:
            return False
        if ans:
            return self.file_save()
        return True

    # ------------------------------------------------------------------ file
    def _auth_kwargs(self) -> dict:
        name = (self.user or {}).get("username")
        return {"username": name, "key": self._file_key} if name and self._file_key else {}

    def _reset_doc(self, doc: dict) -> dict:
        self._workspace_ids = set()
        self._workspace_snapshot = {}
        self._workspace_name_edits = {}
        self._workspace_other_edits = True
        name = (self.user or {}).get("username")
        vault = ((self.doc or {}).get("vault") or {}).get("root")
        if name:
            doc["owner"] = name
        if vault:
            doc.setdefault("vault", {})["root"] = vault
        return doc

    @requires_edit
    def file_new(self):
        if not self.confirm_discard():
            return
        self.doc = self._reset_doc(empty_document())
        self.path = None
        self.refresh_all()
        self._set_dirty(False)

    @requires_edit
    def file_seed(self):
        if not self.confirm_discard():
            return
        self.doc = self._reset_doc(seed_document())
        self.path = None
        self.refresh_all()
        self._set_dirty(True)

    def file_open(self):
        from .vault import vault_root
        from .cad.systems import classify_cad_file
        from .cad.teamcenter import looks_like_teamcenter

        path = filedialog.askopenfilename(
            title="Открыть документ AURA PLM или сборку CAD",
            filetypes=JSON_FILTER[:-1] + file_dialog_filter(),
            initialdir=str(self.path.parent) if self.path else str(vault_root(self.doc)),
        )
        if not path:
            return
        system, kind = classify_cad_file(path)
        if system is not None or kind == "drawing" or looks_like_teamcenter(Path(path)):
            from .cad_ui import _run_import

            _run_import(self, path, system.id if system else None, self.root)
            return
        if not self.confirm_discard():
            return
        try:
            self.doc = load_document(path, **self._auth_kwargs())
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось открыть файл:\n{exc}")
            return
        self.path = Path(path)
        self._workspace_snapshot = {}
        self._workspace_ids = {p["id"] for p in self.doc.get("projects") or []}
        info = self.path.stat()
        self.doc.setdefault("workspaceSources", {})[str(self.path.resolve())] = [info.st_mtime_ns, info.st_size]
        retargeted = False
        name = (self.user or {}).get("username")
        if name:
            from .auth import user_vault_root
            from .vault import align_document_vault

            retargeted = align_document_vault(self.doc, user_vault_root(name))
        self.refresh_all()
        self._set_dirty(retargeted)
        if self.can_edit():
            self._save_workspace()

    @requires_edit
    def file_import(self):
        from .vault import vault_root

        path = filedialog.askopenfilename(
            title="Импортировать JSON в текущий документ",
            filetypes=JSON_FILTER,
            initialdir=str(self.path.parent) if self.path else str(vault_root(self.doc)),
        )
        if not path:
            return
        try:
            incoming = load_document(path, **self._auth_kwargs())
            merge_document(self.doc, incoming)
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось импортировать файл:\n{exc}")
            return
        self.refresh_all()
        self.mark_dirty()
        messagebox.showinfo(__app_name__, "Данные добавлены в текущий документ.")

    @requires_edit
    def file_save(self) -> bool:
        if self.path is None:
            return self.file_save_as()
        return self._write(self.path)

    @requires_edit
    def file_save_as(self) -> bool:
        suggested = self.path or Path("aura-plm.json")
        if suggested.suffix.lower() == ".sqlite3":
            suggested = suggested.with_suffix(".json")
        path = filedialog.asksaveasfilename(
            title="Сохранить документ AURA PLM",
            defaultextension=".json",
            filetypes=JSON_FILTER,
            initialfile=suggested.name,
            initialdir=str(self.path.parent) if self.path else str(self.doc.get("vault", {}).get("root") or Path.cwd()),
        )
        if not path:
            return False
        if self._write(Path(path)):
            self.path = Path(path)
            self.update_status_file()
            self._set_dirty(False)
            return True
        return False

    @requires_edit
    def _write(self, path: Path) -> bool:
        try:
            from .vault import init_vault, vault_root

            init_vault(vault_root(self.doc))
            from .auth import user_vault_root
            from .workspace import workspace_path
            snapshot = workspace_path(user_vault_root(self.user["username"]), self.user["username"])
            if path != snapshot:
                save_document(path, self.doc, **self._auth_kwargs())
                info = path.stat()
                self.doc.setdefault("workspaceSources", {})[str(path.resolve())] = [info.st_mtime_ns, info.st_size]
            if not self._save_workspace():
                return False
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось сохранить файл:\n{exc}")
            return False
        self.path = path
        self.update_status_file()
        self._set_dirty(False)
        return True

    def on_close(self):
        if not self.confirm_discard():
            return
        self._cancel_autosave()
        self.root.destroy()

    @requires_edit
    def change_password(self):
        if not self.user:
            return
        from .auth import change_password as _chg
        from .login import ask_password

        win = tk.Toplevel(self.root)
        win.title("Смена пароля")
        win.configure(bg=WORK)
        win.transient(self.root)
        win.grab_set()
        win.geometry("360x260")
        panel_header(win, "Смена пароля", NAVY, self.user.get("username"))
        frm = ttk.Frame(win, style="PM.TFrame")
        frm.pack(fill="both", expand=True, padx=14, pady=12)
        old_v, new_v, new2_v = tk.StringVar(), tk.StringVar(), tk.StringVar()
        for label, var in (("Текущий пароль", old_v), ("Новый пароль", new_v), ("Ещё раз", new2_v)):
            ttk.Label(frm, text=label, style="Dim.TLabel").pack(anchor="w")
            ttk.Entry(frm, textvariable=var, show="•").pack(fill="x", pady=(0, 8))

        def go():
            if new_v.get() != new2_v.get():
                messagebox.showerror(__app_name__, "Новые пароли не совпадают.", parent=win)
                return
            try:
                materialize_projects(self.doc)
                if not self._save_workspace():
                    return
                from .auth import user_vault_root
                from .workspace import save_workspace_snapshot, snapshot_signature, workspace_path
                snapshot = workspace_path(user_vault_root(self.user["username"]), self.user["username"])
                signature = snapshot_signature(snapshot)
                collection = load_document(snapshot, **self._auth_kwargs())
                from .auth import find_user, load_users, save_users
                old_record = find_user(self.user["username"])
                rec, key = _chg(self.user["username"], old_v.get(), new_v.get())
                try:
                    new_signature = save_workspace_snapshot(
                        snapshot, rec["username"], key, collection, signature, previous_key=self._file_key
                    )
                    if snapshot in self._workspace_snapshot:
                        self._workspace_snapshot[snapshot] = new_signature
                except Exception:
                    # Keep the old password valid if the collection could not be re-encrypted.
                    accounts = load_users()
                    for record in accounts.get("users") or []:
                        if record.get("id") == old_record["id"]:
                            for field in ("salt", "hash", "rounds"):
                                record[field] = old_record[field]
                    save_users(accounts)
                    raise
            except Exception as exc:
                messagebox.showerror(__app_name__, str(exc), parent=win)
                return
            self.user = rec
            self._file_key = key
            self.mark_dirty()
            win.destroy()
            messagebox.showinfo(__app_name__, "Пароль изменён. Сохраните документ, чтобы перешифровать файл.")

        ttk.Button(frm, text="Сохранить пароль", command=go, style="Accent.TButton").pack(anchor="e")

    def logout(self):
        if not self.confirm_discard():
            return
        from .login import mount_login

        self._cancel_autosave()
        self._stop_preview()
        self._ui_ready = False
        for binding in ("<Control-n>", "<Control-o>", "<Control-s>", "<Control-S>", "<Control-Shift-S>"):
            self.root.unbind(binding)
        self._lib_win = self._cad_win = self._cart_win = None
        self.user = None
        self._file_key = None
        self.doc = empty_document()
        self.path = None
        self.root.config(menu="")
        for w in self.root.winfo_children():
            w.destroy()
        mount_login(self.root, self._after_login)

    @requires_edit
    def open_delete_requests(self, request_id=None):
        from .auth import is_admin, list_delete_requests

        win = tk.Toplevel(self.root)
        win.title("Запросы на удаление")
        win.geometry("720x400")
        win.transient(self.root)
        win.configure(bg=WORK)
        cols = ("who", "what", "kind", "when", "status")
        table = ttk.Treeview(win, columns=cols, show="headings", height=12)
        for c, h, wdt in (
            ("who", "Кто", 120),
            ("what", "Что", 220),
            ("kind", "Вид", 80),
            ("when", "Когда", 130),
            ("status", "Статус", 100),
        ):
            table.heading(c, text=h)
            table.column(c, width=wdt)
        table.pack(fill="both", expand=True, padx=8, pady=8)

        username = self.user["username"]
        admin = is_admin(self.user)

        def reload():
            table.delete(*table.get_children())
            for r in list_delete_requests(None):
                if not admin and r.get("username", "").casefold() != username.casefold():
                    continue
                node_id = r.get("nodeId") or ""
                title = r.get("title") or ""
                table.insert("", "end", iid=r["id"], values=(
                    r.get("username") or "",
                    f"{title} [{node_id[-6:]}]" if node_id else title,
                    r.get("kind") or "",
                    r.get("created") or "",
                    r.get("status") or "",
                ))

        def resolve(approve):
            selected = table.selection()
            if selected:
                self._resolve_delete_request(selected[0], approve, win)
                reload()

        btns = ttk.Frame(win)
        btns.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(btns, text="Одобрить и удалить файлы", command=lambda: resolve(True)).pack(side="left", padx=(0, 6))
        ttk.Button(btns, text="Отклонить", command=lambda: resolve(False)).pack(side="left")
        reload()
        if request_id and table.exists(request_id):
            table.selection_set(request_id)
            table.see(request_id)

    @requires_edit
    def _resolve_delete_request(self, request_id, approve, parent):
        from .auth import admin_name, find_user, list_delete_requests, set_delete_request
        from .login import ask_password

        req = next((r for r in list_delete_requests() if r.get("id") == request_id), None)
        if req is None:
            messagebox.showinfo(__app_name__, "Этот запрос уже обработан.", parent=parent)
            return
        owner = req.get("username") or ""
        username = self.user["username"]
        if owner.casefold() != username.casefold():
            messagebox.showinfo(__app_name__, f"Откройте рабочую область «{owner}» и подтвердите запрос там.", parent=parent)
            return

        doc = self.doc
        kind, project_id, assembly_id, part_id = (req.get(k) for k in ("kind", "projectId", "assemblyId", "partId"))
        project = find_project(doc, project_id)
        node = None
        if project:
            if kind == "project":
                node = project
            elif kind in ("assembly", "part"):
                assembly = find_assembly(doc, project_id, assembly_id)
                node = assembly if kind == "assembly" else find_part_in_assembly(assembly, part_id)
        if not node or node.get("id") != req.get("nodeId"):
            messagebox.showinfo(__app_name__, "Узел не найден. Откройте документ, из которого отправили запрос.", parent=parent)
            return

        actor = username if (find_user(username) or {}).get("role") == "admin" else admin_name()
        action = "Удаление из хранилища" if approve else "Отклонение удаления"
        if not ask_password(parent, actor, action):
            return
        if (find_user(actor) or {}).get("role") != "admin" or self.doc is not doc or not self.require_edit():
            return
        if approve:
            if not self._delete_from_vault(project, node, kind, project_id, assembly_id, part_id, parent):
                return
        else:
            node["pendingDelete"] = False
            self.mark_dirty()
            self.rebuild_tree()
        set_delete_request(request_id, "approved" if approve else "denied")

    def _delete_from_vault(self, project, node, kind, project_id, assembly_id, part_id, parent):
        from .vault import remove_node_storage

        try:
            remove_node_storage(self.doc, project, node, kind)
        except (OSError, ValueError) as exc:
            messagebox.showerror(__app_name__, f"Не удалось удалить файлы из хранилища.\n{exc}", parent=parent)
            return False
        if not delete_node(self.doc, kind, project_id, assembly_id, part_id):
            return False
        self.doc["selection"] = {"type": None, "projectId": None, "assemblyId": None, "partId": None}
        self.mark_dirty()
        self.refresh_all()
        return True

    @requires_edit
    def open_cad_hub(self):
        open_cad_hub(self)

    def _enable_assembly_drop(self):
        try:
            from .dropfiles import enable_file_drop

            enable_file_drop(self.root, self._on_assembly_drop)
        except Exception:
            return

    @requires_edit
    def _on_assembly_drop(self, paths: list[str]):
        if not getattr(self, "_ui_ready", False) or getattr(self, "_drop_busy", False):
            return
        from .dropfiles import pick_drop_target

        target = pick_drop_target(paths or [])
        if target is None:
            messagebox.showinfo(__app_name__, "Перетащите файл сборки или папку проекта.")
            return
        self._drop_busy = True
        try:
            if getattr(self, "status_ready", None):
                suffix = Path(str(target)).suffix.lower()
                opening = suffix in {".sldasm", ".sldprt"} or Path(str(target)).is_dir()
                text = "Определяю CAD и читаю состав…" if opening else "Разбор сборки…"
                self.status_ready.configure(text=text, fg=SW_ORANGE)
                self.root.update_idletasks()
            from .cad_ui import _run_import

            # Read the dropped file, never a different model open in CAD.
            _run_import(self, str(target), None, self.root, allow_live=False)
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось принять сборку:\n{exc}")
        finally:
            self._drop_busy = False
            try:
                if getattr(self, "status_ready", None):
                    self.status_ready.configure(text="Изменено" if self.dirty else "Готово", fg=SW_ORANGE if self.dirty else OK)
            except tk.TclError:
                pass

    @requires_edit
    def cad_import_file(self):
        from .cad_ui import _run_import

        path = filedialog.askopenfilename(
            title="Выгрузить сборку или деталь из CAD",
            filetypes=file_dialog_filter(),
        )
        if path:
            _run_import(self, path, None, self.root)

    @requires_edit
    def cad_import_folder(self):
        from .cad_ui import _run_import

        path = filedialog.askdirectory(title="Папка проекта CAD")
        if path:
            _run_import(self, path, None, self.root)

    @requires_edit
    def cad_grab_running(self):
        from .cad_ui import choose_live_cad

        choose_live_cad(self)

    @requires_edit
    def cad_import_teamcenter(self):
        from .cad_ui import import_teamcenter_into

        import_teamcenter_into(self, self.root)

    def current_project(self):
        sel = self.doc.get("selection") or {}
        if sel.get("projectId"):
            return find_project(self.doc, sel["projectId"])
        return None

    @requires_edit
    def choose_vault(self):
        from .auth import set_user_vault_path
        from .vault import relocate_vault, translate_stored_path, vault_root

        current = vault_root(self.doc)
        start = current if current.exists() else current.parent
        if not start.exists():
            start = Path.home()
        path = filedialog.askdirectory(
            title="Место сохранения файлов AURA",
            initialdir=str(start),
        )
        if not path:
            return
        new = Path(path)
        try:
            same = new.resolve() == current.resolve()
        except OSError:
            same = False
        if same:
            messagebox.showinfo(__app_name__, f"Файлы уже сохраняются сюда:\n{current}")
            return
        if not messagebox.askyesno(
            __app_name__,
            "Переместить все файлы в новую папку?\n\n"
            f"Откуда:\n{current}\n\n"
            f"Куда:\n{new}",
        ):
            return
        old_doc = self.path
        try:
            info = relocate_vault(self.doc, new)
        except Exception as exc:
            messagebox.showerror(__app_name__, str(exc))
            return
        root = Path(info["root"])
        if old_doc:
            mapped = Path(translate_stored_path(str(old_doc), current, root))
            if mapped != old_doc and mapped.exists():
                self.path = mapped
        user = (self.user or {}).get("username") or ""
        if user:
            set_user_vault_path(user, root)
            if self.user is not None:
                self.user["vault"] = str(root)
        saved = False
        if self.path:
            saved = self._write(self.path)
        else:
            self.mark_dirty()
        self.update_status_file()
        note = "Документ обновлён." if saved else "Сохраните документ, чтобы запомнить новые пути."
        messagebox.showinfo(
            __app_name__,
            f"Место сохранения:\n{root}\n\nПеремещено файлов: {info['files']}.\n{note}",
        )

    def open_vault_folder(self):
        from .vault import init_vault, vault_root
        from .cad.importing import reveal_in_explorer

        root = init_vault(vault_root(self.doc))
        reveal_in_explorer(root)

    def open_node_vault(self):
        from .vault import ensure_node_storage
        from .cad.importing import reveal_in_explorer

        kind, node = self.current_node()
        prj = self.current_project()
        if not node or not prj:
            self.open_vault_folder()
            return
        folder = ensure_node_storage(self.doc, prj, node, kind)
        reveal_in_explorer(folder)

    def cad_open_selected(self):
        kind, node = self.current_node()
        prj = self.current_project()
        if not node:
            messagebox.showinfo(__app_name__, "Выберите сборку или деталь в дереве.")
            return
        if prj and kind:
            from .vault import open_node_in_cad

            try:
                open_node_in_cad(self.doc, prj, node, kind)
            except Exception as exc:
                messagebox.showerror(__app_name__, str(exc))
            return
        open_node_cad(self, node)

    def send_to_quest(self):
        from .quest_ui import send_selected

        send_selected(self)

    def preview_cad_model(self):
        from .quest_ui import send_selected

        send_selected(self, preview_only=True)

    def send_live_nx_to_quest(self):
        from .quest_ui import send_live_nx

        send_live_nx(self)

    def send_live_sw_to_quest(self):
        from .quest_ui import send_selected

        send_selected(self, active_solidworks=True)

    def send_file_to_quest(self):
        from .quest_ui import send_selected

        send_selected(self, choose_file=True)

    def open_quest_follow(self):
        from .quest_follow import open_quest_follow

        open_quest_follow(self)

    @requires_edit
    def open_cart(self):
        from .cart_ui import open_cart_window

        open_cart_window(self)

    def update_cart_badge(self):
        from .cart import cart_count

        n = len(self.doc.get("cart") or [])
        qty = cart_count(self.doc)
        if getattr(self, "_cart_badge", None):
            self._cart_badge.configure(text=str(qty if n else "0"))
        if getattr(self, "_cart_win", None) and self._cart_win.winfo_exists():
            from .cart_ui import _fill

            _fill(self)

    @requires_edit
    def add_selected_to_cart(self):
        from .cart import add_node_to_cart

        ref = self.current_ref()
        if not ref or ref[0] == "project":
            messagebox.showinfo(__app_name__, "В корзину добавляют сборку или деталь.")
            return
        kind, prj_id, asm_id, part_id = ref
        try:
            msg = add_node_to_cart(self.doc, kind, prj_id, asm_id, part_id, 1)
        except Exception as exc:
            messagebox.showinfo(__app_name__, str(exc))
            return
        self.mark_dirty()
        self.update_cart_badge()
        messagebox.showinfo(__app_name__, msg)

    def _add_cad_export_menu(self, parent):
        menu = parent.children.get("cad_export")
        if menu is None:
            menu = tk.Menu(parent, name="cad_export", tearoff=False)
            for label, mode in (("Модели STEP…", "step"), ("Чертежи PDF…", "pdf"),
                                ("Чертежи в формате CAD…", "drawing"), ("Модели и чертежи CAD…", "cad")):
                menu.add_command(label=label, command=lambda mode=mode: self.export_selected_cad(mode))
        parent.add_cascade(label="Экспорт выбранного узла", menu=menu)

    def export_selected_cad(self, mode):
        from .cad.exporting import export_files, plan_export
        from .vault import slug

        kind, node = self.current_node()
        if not node:
            messagebox.showinfo(__app_name__, "Выберите проект, сборку или деталь в дереве.", parent=self.root)
            return
        if is_deferred(node) and not self._materialize_project(node):
            return

        def finish(files):
            if not files:
                details = {
                    "step": "Прикрепите файл STEP или модель SOLIDWORKS.",
                    "pdf": "Прикрепите файл PDF или чертёж SOLIDWORKS (.slddrw).",
                    "drawing": "Прикрепите исходный чертёж CAD к выбранному узлу или его компонентам.",
                    "cad": "Прикрепите исходный файл CAD к выбранному узлу или его компонентам.",
                }
                messagebox.showinfo(__app_name__, details[mode], parent=self.root)
                return
            archive = len(files) > 1 or (mode == "cad" and kind != "part")
            if archive:
                extension = ".zip"
                name = (node.get("designation") or node.get("code") or node.get("name") or "CAD")
                filename = slug(name) + "-" + mode.upper() + extension
            else:
                filename = files[0].name
                extension = "".join(Path(filename).suffixes[-2:]) if Path(filename).suffix[1:].isdigit() else Path(filename).suffix
            path = filedialog.asksaveasfilename(
                title="Экспорт CAD", parent=self.root, initialfile=filename, defaultextension=extension,
                filetypes=[("Архив ZIP" if archive else "Файл " + extension.upper(), "*" + extension)],
            )
            if path:
                destination = Path(path)
                if not destination.name.casefold().endswith(extension.casefold()):
                    messagebox.showerror(__app_name__, f"Укажите имя с расширением {extension}.", parent=self.root)
                    return
                self._run_cad_export(
                    "Сохраняем файлы…", lambda: export_files(files, destination, archive=archive),
                    lambda _: messagebox.showinfo(__app_name__, f"Сохранено {len(files)} файл(ов).\n{destination}", parent=self.root),
                )

        self._run_cad_export("Ищем файлы выбранного узла…", lambda: plan_export(node, mode), finish)

    def _run_cad_export(self, title, action, complete):
        win = tk.Toplevel(self.root)
        win.title("Экспорт CAD")
        win.transient(self.root)
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", lambda: None)
        ttk.Label(win, text=title, padding=(18, 12)).pack(fill="x")
        progress = ttk.Progressbar(win, mode="indeterminate", length=280)
        progress.pack(padx=18, pady=(0, 15))
        progress.start(15)
        win.grab_set()
        result = Future()

        def work():
            try:
                result.set_result(action())
            except Exception as exc:
                result.set_exception(exc)

        def poll():
            if not result.done():
                win.after(100, poll)
                return
            win.destroy()
            try:
                value = result.result()
            except Exception as exc:
                messagebox.showerror(__app_name__, f"Экспорт не завершён.\n{exc}", parent=self.root)
                return
            complete(value)

        threading.Thread(target=work, daemon=True).start()
        win.after(100, poll)

    def export_hierarchy_excel(self):
        from .excel_export import default_hierarchy_xlsx_name, export_hierarchy_csv, export_hierarchy_xlsx

        prj = self.current_project()
        if not prj:
            messagebox.showinfo(__app_name__, "Сначала выберите проект.")
            return
        path = filedialog.asksaveasfilename(
            title="Экспорт иерархии в Excel",
            defaultextension=".xlsx",
            initialfile=default_hierarchy_xlsx_name(prj),
            filetypes=[("Excel", "*.xlsx"), ("CSV", "*.csv")],
        )
        if not path:
            return
        dest = Path(path)
        try:
            if dest.suffix.lower() == ".csv":
                export_hierarchy_csv(prj, dest)
            else:
                try:
                    export_hierarchy_xlsx(prj, dest)
                except ImportError:
                    dest = dest.with_suffix(".csv")
                    export_hierarchy_csv(prj, dest)
                    messagebox.showinfo(__app_name__, f"openpyxl не установлен, сохранён CSV:\n{dest}")
                    return
        except Exception as exc:
            messagebox.showerror(__app_name__, str(exc))
            return
        messagebox.showinfo(__app_name__, f"Сохранено:\n{dest}")

    def export_cart_excel(self):
        from .excel_export import default_cart_xlsx_name, export_cart_csv, export_cart_xlsx

        if not (self.doc.get("cart") or []):
            messagebox.showinfo(__app_name__, "Корзина пуста.")
            return
        path = filedialog.asksaveasfilename(
            title="Экспорт корзины в Excel",
            defaultextension=".xlsx",
            initialfile=default_cart_xlsx_name(),
            filetypes=[("Excel", "*.xlsx"), ("CSV", "*.csv")],
        )
        if not path:
            return
        dest = Path(path)
        try:
            if dest.suffix.lower() == ".csv":
                export_cart_csv(self.doc, dest)
            else:
                try:
                    export_cart_xlsx(self.doc, dest)
                except ImportError:
                    dest = dest.with_suffix(".csv")
                    export_cart_csv(self.doc, dest)
                    messagebox.showinfo(__app_name__, f"openpyxl не установлен, сохранён CSV:\n{dest}")
                    return
        except Exception as exc:
            messagebox.showerror(__app_name__, str(exc))
            return
        messagebox.showinfo(__app_name__, f"Сохранено:\n{dest}")

    def cad_open_with(self):
        kind, node = self.current_node()
        prj = self.current_project()
        if not node or not prj:
            messagebox.showinfo(__app_name__, "Выберите сборку или деталь.")
            return
        systems = [s for s in detect_cad_systems() if s.get("installed") and s.get("id") not in {"step", "teamcenter"}]
        if not systems:
            messagebox.showinfo(__app_name__, "Установленная CAD не найдена.")
            return
        win = tk.Toplevel(self.root)
        win.title("Открыть в CAD")
        win.configure(bg=PM_BG)
        win.transient(self.root)
        win.geometry("360x320")
        panel_header(win, "Запуск CAD", PM_HDR, "из хранилища AURA")
        frm = ttk.Frame(win, style="PM.TFrame")
        frm.pack(fill="both", expand=True, padx=12, pady=10)
        ttk.Label(frm, text="Система:", style="Dim.TLabel").pack(anchor="w")
        lst = tk.Listbox(frm, font=("Segoe UI", 10), height=10)
        lst.pack(fill="both", expand=True, pady=6)
        for s in systems:
            mark = " ●" if s.get("running") else ""
            lst.insert("end", f"{s['name']}{mark}")
        lst.selection_set(0)

        def go():
            sel = lst.curselection()
            if not sel:
                return
            sid = systems[sel[0]]["id"]
            from .vault import open_node_in_cad

            try:
                open_node_in_cad(self.doc, prj, node, kind, sid)
            except Exception as exc:
                messagebox.showerror(__app_name__, str(exc), parent=win)
            win.destroy()

        ttk.Button(frm, text="Открыть", command=go, style="Accent.TButton").pack(anchor="e")

    def show_about(self):
        messagebox.showinfo(
            "О программе",
            f"{__app_name__}  v{__version__}\n\n"
            "Оконный PLM-менеджер состава изделия.\n"
            "Проект → сборка → деталь, чек-листы, библиотека.\n"
            "Связь с CAD: SolidWorks, КОМПАС-3D, Inventor, STEP и другие.\n"
            "Документы сохраняются в JSON, шифруются ключом аккаунта.\n"
            "Хранилище файлов — отдельно на каждого пользователя.",
        )

    # ------------------------------------------------------------------ tree
    def on_search(self):
        self.search_query = self.search_var.get().strip()
        self.rebuild_tree()

    def refresh_all(self):
        if getattr(self, "tab_files", None):
            self.tab_files.refresh()
        self.rebuild_tree()
        self.show_selection()
        self.update_header_cost()
        self.update_status_file()
        self.update_cart_badge()

    def rebuild_tree(self):
        states = getattr(self, "_tree_open_states", {})
        if not getattr(self, "_tree_was_filtered", False):
            pending = list(self.tree.get_children())
            while pending:
                iid = pending.pop()
                if iid in self._index:
                    states[iid] = bool(self.tree.item(iid, "open"))
                    pending.extend(self.tree.get_children(iid))
        self._tree_open_states = states

        previous = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        self._index.clear()
        self._pending_tree = {}
        self._inserting_tree = {}
        query = self.search_query
        self._tree_was_filtered = bool(query)
        for prj in self.doc.get("projects") or []:
            if query and not self._materialize_project(prj):
                continue
            matches = self._tree_filter(prj, query) if query else None
            pid = prj["id"]
            if matches is not None and pid not in matches:
                continue
            # Large projects keep their full model while only expanded levels
            # are rendered. Older and smaller projects keep their default state.
            large = matches is None and not is_deferred(prj) and self._large_tree(prj)
            self._insert_tree_node("", pid, "project", prj, matches, states, large)

        sel = self.doc.get("selection") or {}
        want = sel.get("partId") or sel.get("assemblyId") or sel.get("projectId")
        if previous and self.tree.exists(previous[0]):
            want = previous[0]
        if getattr(self, "_drop_hint", None):
            if self.doc.get("projects"):
                self._drop_hint.place_forget()
            else:
                self._drop_hint.place(relx=0.5, rely=0.42, anchor="center")
                self._drop_hint.lift()
        if want and self._reveal_tree_item(want):
            self.tree.selection_set(want)
            self.tree.see(want)

    @staticmethod
    def _large_tree(project):
        # Check only up to the threshold, even for much larger assemblies.
        remaining = 1500
        pending = [project]
        while pending:
            node = pending.pop()
            assemblies = node.get("assemblies") or []
            remaining -= len(assemblies) + len(node.get("parts") or [])
            if remaining < 0:
                return True
            pending.extend(assemblies)
        return False

    @staticmethod
    def _tree_filter(project, query):
        matches = set()
        pending = [(project, None)]
        parents = {}
        for node, parent in pending:
            key = node["id"]
            parents[key] = parent
            pending.extend((child, key) for child in node.get("assemblies") or [])
            pending.extend((child, key) for child in node.get("parts") or [])
            if node_matches(node, query):
                while key is not None and key not in matches:
                    matches.add(key)
                    key = parents[key]
        return matches

    def _insert_tree_node(self, parent, project_id, kind, node, matches, states, large):
        iid = node["id"]
        asm_id = iid if kind == "assembly" else parent if kind == "part" else None
        self._index[iid] = (kind, project_id, asm_id, iid if kind == "part" else None)
        default_open = node.get("expanded", True) and (not large or kind == "project")
        deferred = is_deferred(node)
        opened = not deferred and kind != "part" and (matches is not None or states.get(iid, default_open))
        self.tree.insert(
            parent, "end", iid=iid,
            text=f"{KIND_ICONS[kind]}  {tree_label(kind, node)}"
            + ("  ⚠ на удаление" if node.get("pendingDelete") else ""),
            tags=(kind,), open=opened,
        )
        if deferred or node.get("assemblies") or node.get("parts"):
            self._pending_tree[iid] = (project_id, node, matches, states, large)
            if opened:
                self._load_tree_children(iid)
            else:
                self.tree.insert(iid, "end", iid="__aura_pending__" + iid)

    def _materialize_project(self, node):
        if not is_deferred(node):
            return True
        from .vault_loading import recover_vault_projects

        cursor = self.root.cget("cursor")
        self.root.configure(cursor="watch")
        self.root.update_idletasks()
        warnings = []
        try:
            node.materialize()
            root = (self.doc.get("vault") or {}).get("root")
            if root and recover_vault_projects(self.doc, Path(root), self.user["username"], warnings,
                                               only_project=node["id"]):
                self.mark_dirty()
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось загрузить проект:\n{exc}", parent=self.root)
            return False
        finally:
            self.root.configure(cursor=cursor)
        if warnings:
            messagebox.showwarning(__app_name__, "Не удалось прочитать некоторые файлы:\n" + "\n".join(warnings[:10]))
        return True

    def _load_tree_children(self, parent, complete=False):
        branch = self._pending_tree.get(parent)
        if branch is not None:
            project_id, node, matches, states, large = branch
            if is_deferred(node):
                if not self._materialize_project(node):
                    return False
                large = self._large_tree(node)
            self._pending_tree.pop(parent)
            placeholder = "__aura_pending__" + parent
            if self.tree.exists(placeholder):
                self.tree.delete(placeholder)
            children = [("assembly", child) for child in node.get("assemblies") or []]
            children.extend(("part", child) for child in node.get("parts") or [])
            if "cadMetadata" in node:
                children.sort(key=lambda entry: entry[1].get("navOrder", 0))
            filtered = (entry for entry in children if matches is None or entry[1]["id"] in matches)
            self._inserting_tree[parent] = (project_id, filtered, matches, states, large)
            # Keep normal-sized branches immediate. Large expanded branches
            # yield to Tk between chunks.
            complete = complete or len(children) <= 400
        batch = self._inserting_tree.get(parent)
        if batch is not None:
            self._insert_tree_batch(parent, batch, complete)
        return True

    def _insert_tree_batch(self, parent, batch, complete=False):
        if self._inserting_tree.get(parent) is not batch:
            return
        from itertools import islice

        project_id, rows, matches, states, large = batch
        count = 0
        for kind, child in rows if complete else islice(rows, 400):
            self._insert_tree_node(parent, project_id, kind, child, matches, states, large)
            count += 1
        if complete or count < 400:
            self._inserting_tree.pop(parent, None)
        else:
            self.root.after(1, self._insert_tree_batch, parent, batch)

    def on_tree_open(self, _event=None):
        self._load_tree_children(self.tree.focus())

    def _reveal_tree_item(self, iid):
        if self.tree.exists(iid):
            return True
        pending = [(node, None) for node in self.doc.get("projects") or []]
        parents = {}
        while pending:
            node, parent = pending.pop()
            key = node["id"]
            parents[key] = parent
            if key == iid:
                ancestors = []
                while parent is not None:
                    ancestors.append(parent)
                    parent = parents[parent]
                for ancestor in reversed(ancestors):
                    if not self.tree.exists(ancestor):
                        return False
                    self._load_tree_children(ancestor, complete=True)
                    self.tree.item(ancestor, open=True)
                return self.tree.exists(iid)
            if not is_deferred(node):
                pending.extend((child, key) for child in node.get("assemblies") or [])
                pending.extend((child, key) for child in node.get("parts") or [])
        return False

    def current_ref(self):
        sel = self.tree.selection()
        if not sel:
            return None
        return self._index.get(sel[0])

    def current_node(self):
        ref = self.current_ref()
        if not ref:
            return None, None
        kind, prj_id, asm_id, part_id = ref
        if kind == "project":
            return kind, find_project(self.doc, prj_id)
        if kind == "assembly":
            return kind, find_assembly(self.doc, prj_id, asm_id)
        prj = find_project(self.doc, prj_id)
        asm = find_assembly(self.doc, prj_id, asm_id) if prj else None
        part = find_part_in_assembly(asm, part_id) if asm else None
        return kind, part

    def on_tree_select(self, _event=None):
        if self._building:
            return
        ref = self.current_ref()
        if not ref:
            self.doc["selection"] = {"type": None, "projectId": None, "assemblyId": None, "partId": None}
        else:
            kind, prj_id, asm_id, part_id = ref
            if kind == "project" and is_deferred(find_project(self.doc, prj_id)):
                if not self._load_tree_children(prj_id):
                    return
                self.tree.item(prj_id, open=True)
            self.doc["selection"] = {
                "type": kind,
                "projectId": prj_id,
                "assemblyId": asm_id,
                "partId": part_id,
            }
        self.show_selection()
        self.update_header_cost()

    def on_tree_menu(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.tree.selection_set(row)
        self.ctx.delete(0, "end")
        self.ctx.add_command(label="Новый проект", command=self.add_project)
        self.ctx.add_command(label="Добавить сборку", command=self.add_assembly)
        self.ctx.add_command(label="Добавить деталь", command=self.add_part)
        self.ctx.add_separator()
        self.ctx.add_command(label="В корзину покупнины", command=self.add_selected_to_cart)
        self._add_cad_export_menu(self.ctx)
        self.ctx.add_separator()
        self.ctx.add_command(label="Дублировать", command=self.duplicate_selected)
        self.ctx.add_command(label="Удалить", command=self.delete_selected)
        self.ctx.tk_popup(event.x_root, event.y_root)

    def expand_all(self, opened: bool):
        pending = list(self.tree.get_children())
        while pending:
            iid = pending.pop()
            if iid not in self._index:
                continue
            if opened:
                self._load_tree_children(iid, complete=True)
            self.tree.item(iid, open=opened)
            pending.extend(self.tree.get_children(iid))

    @requires_edit
    def add_project(self):
        prj = new_project("Новый проект")
        self.doc.setdefault("projects", []).append(prj)
        from .vault import ensure_node_storage

        ensure_node_storage(self.doc, prj, prj, "project")
        self.mark_dirty()
        self.rebuild_tree()
        if self.tree.exists(prj["id"]):
            self.tree.selection_set(prj["id"])
            self.on_tree_select()

    @requires_edit
    def add_assembly(self):
        ref = self.current_ref()
        if not ref:
            messagebox.showinfo(__app_name__, "Сначала выберите проект или сборку.")
            return
        kind, prj_id, asm_id, _part_id = ref
        parent = None
        if kind == "project":
            parent = find_project(self.doc, prj_id)
            bucket = "assemblies"
        elif kind in ("assembly", "part"):
            parent = find_assembly(self.doc, prj_id, asm_id)
            bucket = "assemblies"
        else:
            return
        if parent is None:
            return
        asm = new_assembly("Новая сборка")
        asm["storageParentId"] = parent["id"]
        parent.setdefault(bucket, []).append(asm)
        parent["expanded"] = True
        prj = find_project(self.doc, prj_id)
        if prj:
            from .vault import ensure_node_storage

            ensure_node_storage(self.doc, prj, asm, "assembly")
        self.mark_dirty()
        self.rebuild_tree()
        if self._reveal_tree_item(asm["id"]):
            self.tree.selection_set(asm["id"])
            self.on_tree_select()

    @requires_edit
    def add_part(self):
        ref = self.current_ref()
        if not ref or ref[0] == "project":
            messagebox.showinfo(__app_name__, "Сначала выберите сборку.")
            return
        _kind, prj_id, asm_id, _part_id = ref
        asm = find_assembly(self.doc, prj_id, asm_id)
        prj = find_project(self.doc, prj_id)
        if not asm or not prj:
            return
        part = new_part("Новая деталь")
        part["storageParentId"] = asm["id"]
        asm.setdefault("parts", []).append(part)
        asm["expanded"] = True
        from .vault import ensure_node_storage

        ensure_node_storage(self.doc, prj, part, "part")
        self.mark_dirty()
        self.rebuild_tree()
        if self._reveal_tree_item(part["id"]):
            self.tree.selection_set(part["id"])
            self.on_tree_select()

    @requires_edit
    def create_part_in_cad(self):
        from .cad.creating import NATIVE_CREATORS, PART_FIELDS, create_cad_part, part_fields, write_cad_properties
        from .cad.detect import authoring_cad_systems
        from .cad.systems import get_system
        from .vault import ensure_node_storage, node_dir

        ref = self.current_ref()
        if not ref or ref[0] == "project":
            messagebox.showinfo(__app_name__, "Выберите сборку для новой детали.")
            return
        _, prj_id, asm_id, _ = ref
        doc = self.doc
        asm = find_assembly(doc, prj_id, asm_id)
        prj = find_project(doc, prj_id)
        if not asm or not prj:
            return
        cads = authoring_cad_systems()
        win = tk.Toplevel(self.root)
        win.title("Создать деталь в CAD")
        win.configure(bg=WORK)
        win.transient(self.root)
        win.grab_set()
        panel_header(win, "Новая деталь", PM_HDR, "создание документа в хранилище")
        frm = ttk.Frame(win, style="PM.TFrame", padding=14)
        frm.pack(fill="both", expand=True)
        frm.columnconfigure(1, weight=1)
        part = new_part()
        entries = {key: tk.StringVar(value=value) for key, value in part_fields(part).items()}
        for row, (key, label) in enumerate(PART_FIELDS.items()):
            ttk.Label(frm, text=label, style="Dim.TLabel").grid(row=row, column=0, sticky="w", padx=(0, 10), pady=2)
            field = ttk.Entry(frm, textvariable=entries[key], width=38)
            field.grid(row=row, column=1, sticky="ew", pady=2)
            if row == 0:
                field.focus_set()
                field.selection_range(0, "end")
        row = len(entries)
        systems = {entry["name"]: entry["id"] for entry in cads}
        systems["Только в AURA"] = "none"
        preferred = asm.get("cadSystem") or prj.get("cadSystem")
        cad_name = tk.StringVar(value=next((name for name, sid in systems.items() if sid == preferred), next(iter(systems))))
        ttk.Label(frm, text="CAD-система", style="Dim.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 2))
        cad_choice = ttk.Combobox(frm, textvariable=cad_name, values=list(systems), state="readonly")
        cad_choice.grid(row=row, column=1, sticky="ew", pady=(8, 2))
        status = tk.StringVar()
        ttk.Label(frm, textvariable=status, style="Dim.TLabel", wraplength=400).grid(
            row=row + 1, columnspan=2, sticky="w", pady=(4, 10)
        )
        pending = False

        def update_status(_event=None):
            sid = systems[cad_name.get()]
            if sid == "none":
                status.set("Деталь будет создана в дереве проекта.")
            elif sid not in NATIVE_CREATORS:
                status.set("Выберите пустой файл-шаблон. AURA откроет его копию и запишет реквизиты рядом с моделью.")
            else:
                status.set("CAD сохранит новый документ и откроет его для редактирования.")

        def finish(target=None, warning=""):
            if target is not None:
                system = get_system(part["cadSystem"])
                part["filePath"] = str(target)
                part["cadFiles"][system.slot].update(filePath=str(target), folderPath=str(target.parent))
            folder = ensure_node_storage(doc, prj, part, "part")
            if target is not None:
                write_cad_properties(folder / "docs", part)
            asm.setdefault("parts", []).append(part)
            asm["expanded"] = True
            self.mark_dirty()
            win.destroy()
            self.rebuild_tree()
            if self._reveal_tree_item(part["id"]):
                self.tree.selection_set(part["id"])
                self.on_tree_select()
            if warning:
                messagebox.showwarning(__app_name__, warning)

        def go():
            nonlocal pending
            if pending:
                return
            part.update({key: entry.get().strip() for key, entry in entries.items()})
            part["name"] = part["name"] or "Новая деталь"
            part["storageParentId"] = asm["id"]
            sid = systems[cad_name.get()]
            if sid == "none":
                part.pop("cadSystem", None)
                try:
                    finish()
                except OSError as exc:
                    messagebox.showerror(__app_name__, str(exc), parent=win)
                return
            template = None
            if sid not in NATIVE_CREATORS:
                ext = get_system(sid).part_ext[0]
                path = filedialog.askopenfilename(
                    parent=win, title="Выберите пустой шаблон CAD", filetypes=[(cad_name.get(), f"*{ext}")]
                )
                if not path:
                    return
                template = Path(path)
            part["cadSystem"] = sid
            native = node_dir(doc, prj, part, "part").resolve() / "native"
            result = Future()
            pending = True
            create_btn.state(["disabled"])
            cad_choice.state(["disabled"])
            status.set("Создаём документ CAD… Если CAD откроет диалог, проверьте её окно.")
            payload = part.copy()

            def work():
                try:
                    native.mkdir(parents=True, exist_ok=True)
                    result.set_result(create_cad_part(sid, native, payload, template))
                except Exception as exc:
                    result.set_exception(exc)

            def check():
                nonlocal pending
                if not result.done():
                    win.after(100, check)
                    return
                pending = False
                try:
                    finish(*result.result())
                except Exception as exc:
                    create_btn.state(["!disabled"])
                    cad_choice.state(["!disabled"])
                    update_status()
                    messagebox.showerror(__app_name__, str(exc), parent=win)

            threading.Thread(target=work, daemon=True).start()
            win.after(100, check)

        cad_choice.bind("<<ComboboxSelected>>", update_status)
        update_status()
        win.protocol("WM_DELETE_WINDOW", lambda: None if pending else win.destroy())
        create_btn = ttk.Button(frm, text="Создать", command=go, style="Accent.TButton")
        create_btn.grid(row=row + 2, columnspan=2, sticky="e")

    @requires_edit
    def delete_selected(self):
        ref = self.current_ref()
        if not ref:
            return
        kind, prj_id, asm_id, part_id = ref
        _, node = self.current_node()
        if not node:
            return
        title = node.get("name") or kind
        from .auth import add_delete_request, is_admin
        from .login import ask_password
        from .vault import node_dir

        prj = find_project(self.doc, prj_id)
        if not prj:
            return
        vault_folder = ""
        try:
            vault_folder = str(node_dir(self.doc, prj, node, kind))
        except Exception:
            vault_folder = node.get("vaultPath") or ""

        if is_admin(self.user):
            if not messagebox.askyesno(__app_name__, f"Удалить «{title}» и файлы из хранилища?"):
                return
            user = (self.user or {}).get("username") or ""
            if not ask_password(self.root, user, "Удаление из хранилища"):
                return
            self._delete_from_vault(prj, node, kind, prj_id, asm_id, part_id, self.root)
            return

        if not messagebox.askyesno(
            __app_name__,
            f"Файлы «{title}» в хранилище удаляет только администратор.\n"
            "Отправить запрос на удаление?",
        ):
            return
        request = add_delete_request(
            (self.user or {}).get("username") or "",
            {
                "title": title,
                "kind": kind,
                "nodeId": node.get("id"),
                "projectId": prj_id,
                "assemblyId": asm_id,
                "partId": part_id,
                "vaultPath": vault_folder,
            },
        )
        if not node.get("pendingDelete"):
            node["pendingDelete"] = True
            self.mark_dirty()
            self.rebuild_tree()
        self.open_delete_requests(request["id"])

    @requires_edit
    def duplicate_selected(self):
        ref = self.current_ref()
        if not ref:
            return
        kind, prj_id, asm_id, part_id = ref
        if kind == "project":
            src = find_project(self.doc, prj_id)
            if not src:
                return
            clone = duplicate_node(src, "project")
            self.doc["projects"].append(clone)
            new_id = clone["id"]
        elif kind == "assembly":
            prj = find_project(self.doc, prj_id)
            src = find_assembly(self.doc, prj_id, asm_id)
            if not prj or not src:
                return
            from .model import parent_of_assembly

            loc = parent_of_assembly(prj, asm_id)
            if not loc:
                return
            parent, list_name = loc
            clone = duplicate_node(src, "assembly")
            parent[list_name].append(clone)
            new_id = clone["id"]
        else:
            prj = find_project(self.doc, prj_id)
            src_asm = find_assembly(self.doc, prj_id, asm_id)
            src = find_part_in_assembly(src_asm, part_id) if src_asm else None
            if not prj or not src or not src_asm:
                return
            clone = duplicate_node(src, "part")
            src_asm.setdefault("parts", []).append(clone)
            new_id = clone["id"]
        self.mark_dirty()
        self.rebuild_tree()
        if self._reveal_tree_item(new_id):
            self.tree.selection_set(new_id)
            self.on_tree_select()

    def update_header_cost(self):
        sel = self.doc.get("selection") or {}
        prj = find_project(self.doc, sel.get("projectId")) if sel.get("projectId") else None
        if not prj and len(self.doc.get("projects") or []) == 1:
            prj = self.doc["projects"][0]
        if not prj or is_deferred(prj):
            self.header_cost.configure(text="—")
            return
        total = project_total_cost(prj)
        self.header_cost.configure(text=f"{format_money(total)} ₽")

    # ------------------------------------------------------------------ details
    def show_selection(self):
        kind, node = self.current_node()
        self._stop_preview()
        self.tab_data.clear()
        if not kind or not node:
            ttk.Label(
                self.tab_data.body,
                text="Выберите элемент в дереве изделия\nили создайте новый проект на панели Command Manager.",
                style="Dim.TLabel",
                justify="center",
            ).pack(pady=80)
            self.crumb.configure(text="Нет выбора")
            self.pm_title.configure(text="Свойства")
            self.pm_sub.configure(text="Выберите элемент дерева")
            self._fill_checklist(None)
            self._fill_bom(None, None)
            return

        self._building = True
        try:
            crumb = self._breadcrumb()
            self.crumb.configure(text=crumb)
            self.pm_title.configure(text=f"{KIND_TITLES.get(kind, 'Свойства')}:  {node.get('name') or ''}")
            self.pm_sub.configure(text=KIND_TITLES.get(kind, ""))
            if kind == "project":
                self._form_project(node)
            elif kind == "assembly":
                self._form_assembly(node)
            else:
                self._form_part(node)
            self._fill_checklist(node)
            self._fill_bom(kind, node)
            if not self.can_edit():
                self._disable_editors(self.tab_data.body)
        finally:
            self._building = False

    def _disable_editors(self, parent):
        for widget in parent.winfo_children():
            if isinstance(widget, (ttk.Entry, ttk.Combobox, tk.Entry, tk.Text)):
                widget.configure(state="disabled")
            elif isinstance(widget, (ttk.Button, tk.Button)):
                text = str(widget.cget("text")).lower()
                if not any(word in text for word in ("открыть", "просмотр", "3d", "папка")):
                    widget.configure(state="disabled")
            self._disable_editors(widget)

    def _breadcrumb(self) -> str:
        sel = self.doc.get("selection") or {}
        parts = []
        prj = find_project(self.doc, sel.get("projectId")) if sel.get("projectId") else None
        if prj:
            parts.append(f"📁 {prj.get('name')}")
        if sel.get("assemblyId") and prj:
            asm = find_assembly(self.doc, prj["id"], sel["assemblyId"])
            if asm:
                parts.append(f"🧩 {asm.get('name')}")
        if sel.get("partId") and prj and sel.get("assemblyId"):
            asm = find_assembly(self.doc, prj["id"], sel["assemblyId"])
            part = find_part_in_assembly(asm, sel["partId"]) if asm else None
            if part:
                parts.append(f"🔧 {part.get('name')}")
        return "  ›  ".join(parts) if parts else ""

    def _card(self, parent, title: str) -> ttk.Frame:
        outer = tk.Frame(parent, bg=PM_GROUP, highlightthickness=1, highlightbackground=PM_BORDER)
        outer.pack(fill="x", padx=8, pady=6)
        hdr = tk.Frame(outer, bg=PM_GROUP_HDR)
        hdr.pack(fill="x")
        tk.Label(hdr, text=f"  {title}", bg=PM_GROUP_HDR, fg="#FFFFFF", font=("Segoe UI", 9, "bold"), anchor="w").pack(
            fill="x", ipady=4
        )
        inner = ttk.Frame(outer, style="Card.TFrame")
        inner.pack(fill="x", padx=12, pady=10)
        return inner

    def _stop_preview(self):
        if self._preview_job:
            try:
                self.root.after_cancel(self._preview_job)
            except tk.TclError:
                pass
            self._preview_job = None
        self._preview_images = []

    def _preview_column(self, parent, node: dict, kind: str):
        box = tk.Frame(parent, bg="#1A2330", width=188, height=210, highlightthickness=1, highlightbackground=PM_BORDER)
        box.pack()
        box.pack_propagate(False)
        icon = placeholder_icon(kind)
        cv = tk.Canvas(box, bg="#1A2330", highlightthickness=0, width=186, height=208, cursor="hand2")
        cv.pack(fill="both", expand=True)
        photo = node_photo_path(node)
        model = node_model_path(node)
        if photo:
            try:
                single, frames, durs = load_preview(photo)
            except Exception:
                single, frames, durs = None, [], []
            if single:
                self._preview_images = frames
                img_id = cv.create_image(93, 104, image=single)
                cv.image = single
                if len(frames) > 1:
                    self._cycle_gif_canvas(cv, img_id, frames, durs, 0)
                cv.bind("<Button-1>", lambda _e, p=photo: self._photo_lightbox(p))
            else:
                cv.create_text(93, 104, text=icon, fill="#8AA0B5", font=("Segoe UI", 42))
        else:
            cv.create_text(93, 104, text=icon, fill="#8AA0B5", font=("Segoe UI", 42), tags="ph")
            if model:
                self._fill_model_thumb(cv, model)
                cv.bind("<Button-1>", lambda _e, n=node: self._open_node_3d(n))
            else:
                cv.bind("<Button-1>", lambda _e, n=node: self._open_node_3d(n))
        btns = ttk.Frame(parent, style="Card.TFrame")
        btns.pack(fill="x", pady=(8, 0))

        def pick_photo():
            if not self.require_edit():
                return
            path = filedialog.askopenfilename(
                title="Фото / GIF",
                filetypes=[("Изображения", "*.png;*.jpg;*.jpeg;*.gif;*.bmp;*.webp"), ("Все файлы", "*.*")],
            )
            if not path:
                return
            prj = self.current_project()
            if prj:
                from .vault import ingest_file

                ingest_file(self.doc, prj, node, kind, path, as_photo=True)
            else:
                node["photo"] = str(Path(path).resolve())
            self.mark_dirty()
            self.show_selection()

        def clear_photo():
            if not self.require_edit():
                return
            node["photo"] = ""
            self.mark_dirty()
            self.show_selection()

        def open_3d():
            self._open_node_3d(node)

        if kind in {"assembly", "part"}:
            from .cad_ui import capture_node_cover

            ttk.Button(btns, text="Сделать скрин", command=lambda: capture_node_cover(self, node, kind)).pack(
                fill="x", pady=(0, 4),
            )
        tk.Button(
            btns, text="📷  Фото / GIF", command=pick_photo,
            bg=SW_BLUE, fg="#fff", relief="flat", font=("Segoe UI", 9, "bold"),
            activebackground="#1A7FBF", activeforeground="#fff", cursor="hand2",
        ).pack(fill="x", pady=(0, 4), ipady=4)
        model = node_model_path(node)
        tk.Button(
            btns, text="🧊  3D STEP / STL", command=open_3d,
            bg="#0A84FF" if model else "#8AA0B5", fg="#fff", relief="flat",
            font=("Segoe UI", 9, "bold"),
            activebackground="#1A7FBF", activeforeground="#fff", cursor="hand2",
        ).pack(fill="x", ipady=4)
        ttk.Button(btns, text="Папка хранилища", command=self.open_node_vault).pack(fill="x", pady=(4, 0))
        if kind in {"assembly", "part"}:
            ttk.Button(btns, text="Создать деталь в CAD…", command=self.create_part_in_cad).pack(fill="x", pady=(4, 0))
        if photo:
            ttk.Button(btns, text="Убрать фото", command=clear_photo).pack(fill="x", pady=(4, 0))

    def _cycle_gif(self, label, frames, durs, i):
        if not frames or not label.winfo_exists():
            return
        frame = frames[i % len(frames)]
        label.configure(image=frame)
        delay = durs[i % len(durs)] if durs else 100
        self._preview_job = self.root.after(delay, lambda: self._cycle_gif(label, frames, durs, i + 1))

    def _cycle_gif_canvas(self, canvas, img_id, frames, durs, i):
        if not frames or not canvas.winfo_exists():
            return
        canvas.itemconfigure(img_id, image=frames[i % len(frames)])
        delay = durs[i % len(durs)] if durs else 100
        self._preview_job = self.root.after(
            delay, lambda: self._cycle_gif_canvas(canvas, img_id, frames, durs, i + 1)
        )

    def _fill_model_thumb(self, canvas, model: Path):
        def paint(tris):
            if not canvas.winfo_exists() or not tris:
                return
            canvas.delete("ph")
            draw_mesh_preview(canvas, tris)

        hit = cached_mesh_path(model)
        if hit:
            try:
                paint(load_stl(hit))
                return
            except Exception:
                pass

        def work():
            try:
                tris = load_model(model)
            except Exception:
                return
            self.root.after(0, lambda: paint(tris))

        threading.Thread(target=work, daemon=True).start()

    def _photo_lightbox(self, path: Path):
        win = tk.Toplevel(self.root)
        win.title(path.name)
        win.configure(bg="#111")
        try:
            single, frames, durs = load_preview(path, size=(900, 700))
        except Exception as exc:
            messagebox.showerror(__app_name__, str(exc), parent=win)
            win.destroy()
            return
        if not single:
            messagebox.showinfo(__app_name__, "Не удалось открыть изображение.", parent=win)
            win.destroy()
            return
        lbl = tk.Label(win, image=single, bg="#111")
        lbl.image = single
        lbl.pack()
        win._frames = frames
        if len(frames) > 1:
            def cycle(i=0):
                if not lbl.winfo_exists():
                    return
                lbl.configure(image=frames[i % len(frames)])
                win.after(durs[i % len(durs)], lambda: cycle(i + 1))
            cycle(0)

    def _open_node_3d(self, node: dict):
        path = node_model_path(node)
        if path is None:
            picked = filedialog.askopenfilename(
                title="3D STEP / STL",
                filetypes=[
                    ("STEP / STL", "*.step;*.stp;*.stl"),
                    ("STEP", "*.step;*.stp"),
                    ("STL", "*.stl"),
                    ("Все файлы", "*.*"),
                ],
            )
            if not picked:
                return
            path = Path(picked)
            prj = self.current_project()
            if prj:
                from .vault import ingest_file

                kind, _n = self.current_node()
                ingest_file(self.doc, prj, node, kind or "part", path)
            else:
                attach_cad_file(node, path)
            self.mark_dirty()
        try:
            open_model(self.root, path, node.get("name") or path.name)
        except Exception as exc:
            messagebox.showerror(__app_name__, f"Не удалось открыть 3D:\n{exc}")
        self.show_selection()

    def _bind_str(self, var: tk.StringVar, node: dict, key: str, refresh_tree=False):
        def on_write(*_):
            if self._building or not self.can_edit():
                return
            before, value = node.get(key) or "", var.get()
            if before == value:
                return
            node[key] = value
            ref = self._index.get(node.get("id")) if key in {"name", "code", "designation"} else None
            self.mark_dirty(name_edit=((*ref, key), before, value) if ref else None)
            if refresh_tree:
                iid = node.get("id")
                if iid and self.tree.exists(iid):
                    info = self._index.get(iid)
                    k = info[0] if info else "part"
                    icon = KIND_ICONS.get(k, "")
                    self.tree.item(iid, text=f"{icon}  {tree_label(k, node)}")
                    self.crumb.configure(text=self._breadcrumb())
                    self.update_header_cost()

        var.trace_add("write", on_write)

    def _fmt_num(self, value) -> str:
        try:
            n = float(value or 0)
        except (TypeError, ValueError):
            return ""
        if n == 0:
            return ""
        if abs(n) >= 100:
            return f"{n:.4g}"
        return f"{n:.6g}"

    def _bind_num(self, var: tk.StringVar, node: dict, key: str, as_int=False, min_value=0):
        def on_write(*_):
            if self._building or not self.can_edit():
                return
            raw = var.get().replace(",", ".").strip()
            try:
                value = int(float(raw)) if as_int else float(raw)
            except ValueError:
                return
            if value < min_value:
                value = min_value
            node[key] = value
            self.mark_dirty()
            self.update_header_cost()

        var.trace_add("write", on_write)

    def _field(self, parent, label, var, width=None):
        box = ttk.Frame(parent, style="Card.TFrame")
        box.pack(fill="x", pady=4)
        ttk.Label(box, text=label, style="CardDim.TLabel").pack(anchor="w")
        entry = ttk.Entry(box, textvariable=var)
        entry.pack(fill="x", pady=(2, 0))
        entry.bind("<Return>", lambda _e: "break")
        entry.bind("<KP_Enter>", lambda _e: "break")
        return entry

    def _combo(self, parent, label, var, values):
        box = ttk.Frame(parent, style="Card.TFrame")
        box.pack(fill="x", pady=4)
        ttk.Label(box, text=label, style="CardDim.TLabel").pack(anchor="w")
        cb = ttk.Combobox(box, textvariable=var, values=values, state="normal")
        cb.pack(fill="x", pady=(2, 0))
        return cb

    def _grid_pair(self, parent):
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill="x")
        left = ttk.Frame(row, style="Card.TFrame")
        right = ttk.Frame(row, style="Card.TFrame")
        left.pack(side="left", fill="x", expand=True, padx=(0, 6))
        right.pack(side="left", fill="x", expand=True, padx=(6, 0))
        return left, right

    def _money_line(self, parent, caption, value):
        box = ttk.Frame(parent, style="Card.TFrame")
        box.pack(fill="x", pady=2)
        ttk.Label(box, text=caption, style="CardDim.TLabel").pack(anchor="w")
        ttk.Label(box, text=f"{format_money(value)} ₽", style="Card.TLabel", font=("Segoe UI", 11, "bold")).pack(anchor="w")

    def _form_project(self, prj: dict):
        card = self._card(self.tab_data.body, "Данные проекта")
        name = tk.StringVar(value=prj.get("name") or "")
        code = tk.StringVar(value=prj.get("code") or "")
        notes = tk.StringVar(value=prj.get("notes") or "")
        self._bind_str(name, prj, "name", refresh_tree=True)
        self._bind_str(code, prj, "code", refresh_tree=True)
        self._bind_str(notes, prj, "notes")
        self._field(card, "Название проекта", name)
        self._field(card, "Номер / шифр проекта", code)

        money = self._card(self.tab_data.body, "Стоимость")
        pair = self._grid_pair(money)
        self._money_line(pair[0], "Состав, ₽  (детали / закупка)", project_material_cost(prj))
        self._money_line(pair[1], "Работы, ₽", project_labor_cost(prj))
        self._money_line(money, "Итого, ₽  (состав + работы)", project_total_cost(prj))

        notes_card = self._card(self.tab_data.body, "Описание / примечания")
        self._field(notes_card, "Примечания", notes)
        if prj.get("cadSource"):
            cad_card = self._card(self.tab_data.body, "Связь с CAD")
            ttk.Label(cad_card, text=f"Источник: {prj.get('cadSource')}", style="Card.TLabel", wraplength=640).pack(anchor="w")
            ttk.Button(cad_card, text="Связь с CAD-системами…", command=self.open_cad_hub).pack(anchor="w", pady=(8, 0))

        own = checklist_stats(prj.get("checklist") or [])
        all_s = walk_checklists(prj, "assembly")
        stats_card = self._card(self.tab_data.body, "Статус проверки")
        ttk.Label(stats_card, text=self._stats_text("Этот уровень", own), style="Card.TLabel").pack(anchor="w")
        ttk.Label(stats_card, text=self._stats_text("Весь проект", all_s), style="Card.TLabel").pack(anchor="w", pady=(4, 0))

    def _form_assembly(self, asm: dict):
        card = self._card(self.tab_data.body, "Данные сборки")
        name = tk.StringVar(value=asm.get("name") or "")
        des = tk.StringVar(value=asm.get("designation") or "")
        ptype = tk.StringVar(value=asm.get("productType") or "Сборочная единица")
        qty = tk.StringVar(value=str(asm.get("qty") if asm.get("qty") is not None else 1))
        cost = tk.StringVar(value=str(asm.get("cost") if asm.get("cost") is not None else 0))
        notes = tk.StringVar(value=asm.get("notes") or "")
        self._bind_str(name, asm, "name", refresh_tree=True)
        self._bind_str(des, asm, "designation", refresh_tree=True)
        self._bind_str(ptype, asm, "productType")
        self._bind_num(qty, asm, "qty", as_int=True, min_value=1)
        self._bind_num(cost, asm, "cost", min_value=0)
        self._bind_str(notes, asm, "notes")
        split = ttk.Frame(card, style="Card.TFrame")
        split.pack(fill="x")
        prev = ttk.Frame(split, style="Card.TFrame")
        prev.pack(side="left", padx=(0, 14), anchor="n")
        self._preview_column(prev, asm, "assembly")
        fields = ttk.Frame(split, style="Card.TFrame")
        fields.pack(side="left", fill="x", expand=True)
        self._field(fields, "Наименование сборки", name)
        self._field(fields, "Обозначение", des)
        left, right = self._grid_pair(fields)
        self._combo(left, "Тип изделия", ptype, product_types(self.doc))
        self._field(right, "Кол-во в родительской сборке", qty)
        mass = tk.StringVar(value=self._fmt_num(asm.get("mass")))
        volume = tk.StringVar(value=self._fmt_num(asm.get("volume")))
        density = tk.StringVar(value=self._fmt_num(asm.get("density")))
        self._bind_num(mass, asm, "mass", min_value=0)
        self._bind_num(volume, asm, "volume", min_value=0)
        self._bind_num(density, asm, "density", min_value=0)
        left, right = self._grid_pair(fields)
        self._field(left, "Масса, кг", mass)
        self._field(right, "Объём", volume)
        left, right = self._grid_pair(fields)
        self._field(left, "Плотность", density)
        self._cad_mass_button(left, asm)
        ttk.Button(fields, text="Создать деталь в CAD…", command=self.create_part_in_cad).pack(anchor="w", pady=(12, 4))
        ttk.Button(fields, text="В корзину покупнины", command=self.add_selected_to_cart).pack(anchor="w", pady=(4, 0))

        money = self._card(self.tab_data.body, "Стоимость")
        pair = self._grid_pair(money)
        self._money_line(pair[0], "Состав (детали), ₽", node_material_cost(asm, "assembly"))
        self._money_line(pair[1], "Работы, ₽", node_labor_cost(asm, "assembly"))
        self._money_line(money, "Итого, ₽", node_unit_cost(asm, "assembly"))
        self._field(money, "Стоимость вручную, ₽ (если тип не «сборочная единица»)", cost)

        notes_card = self._card(self.tab_data.body, "Примечания")
        self._field(notes_card, "Примечания", notes)
        build_cad_card(self, self.tab_data.body, asm)
        self._workers_card(asm)
        own = checklist_stats(asm.get("checklist") or [])
        all_s = walk_checklists(asm, "assembly")
        stats_card = self._card(self.tab_data.body, "Статус проверки")
        ttk.Label(stats_card, text=self._stats_text("Этот уровень", own), style="Card.TLabel").pack(anchor="w")
        ttk.Label(stats_card, text=self._stats_text("Вся сборка", all_s), style="Card.TLabel").pack(anchor="w", pady=(4, 0))

    def _form_part(self, part: dict):
        card = self._card(self.tab_data.body, "Данные детали")
        name = tk.StringVar(value=part.get("name") or "")
        des = tk.StringVar(value=part.get("designation") or "")
        ptype = tk.StringVar(value=part.get("productType") or "Деталь")
        material = tk.StringVar(value=part.get("material") or "")
        coating = tk.StringVar(value=part.get("coating") or "")
        revision = tk.StringVar(value=part.get("revision") or "")
        drawn = tk.StringVar(value=part.get("drawnBy") or "")
        checked = tk.StringVar(value=part.get("checkedBy") or "")
        date = tk.StringVar(value=part.get("date") or "")
        qty = tk.StringVar(value=str(part.get("qty") if part.get("qty") is not None else 1))
        cost = tk.StringVar(value=str(part.get("cost") if part.get("cost") is not None else 0))
        notes = tk.StringVar(value=part.get("notes") or "")
        self._bind_str(name, part, "name", refresh_tree=True)
        self._bind_str(des, part, "designation", refresh_tree=True)
        self._bind_str(ptype, part, "productType")
        self._bind_str(material, part, "material")
        self._bind_str(coating, part, "coating")
        self._bind_str(revision, part, "revision")
        self._bind_str(drawn, part, "drawnBy")
        self._bind_str(checked, part, "checkedBy")
        self._bind_str(date, part, "date")
        self._bind_num(qty, part, "qty", as_int=True, min_value=1)
        self._bind_num(cost, part, "cost", min_value=0)
        self._bind_str(notes, part, "notes")
        split = ttk.Frame(card, style="Card.TFrame")
        split.pack(fill="x")
        prev = ttk.Frame(split, style="Card.TFrame")
        prev.pack(side="left", padx=(0, 14), anchor="n")
        self._preview_column(prev, part, "part")
        fields = ttk.Frame(split, style="Card.TFrame")
        fields.pack(side="left", fill="x", expand=True)
        self._field(fields, "Наименование", name)
        self._field(fields, "Обозначение", des)
        left, right = self._grid_pair(fields)
        self._combo(left, "Тип изделия", ptype, product_types(self.doc))
        mats = materials_from_library(self.doc)
        if part.get("material") and part["material"] not in mats:
            mats = mats + [part["material"]]
        self._combo(right, "Материал", material, mats)
        mass = tk.StringVar(value=self._fmt_num(part.get("mass")))
        volume = tk.StringVar(value=self._fmt_num(part.get("volume")))
        density = tk.StringVar(value=self._fmt_num(part.get("density")))
        self._bind_num(mass, part, "mass", min_value=0)
        self._bind_num(volume, part, "volume", min_value=0)
        self._bind_num(density, part, "density", min_value=0)
        left, right = self._grid_pair(fields)
        self._field(left, "Масса, кг", mass)
        self._field(right, "Объём", volume)
        left, right = self._grid_pair(fields)
        self._field(left, "Плотность", density)
        self._cad_mass_button(left, part)
        self._field(right, "Покрытие", coating)
        left, right = self._grid_pair(fields)
        self._field(left, "Ревизия", revision)
        self._field(right, "Разработал", drawn)
        left, right = self._grid_pair(fields)
        self._field(left, "Проверил", checked)
        self._field(right, "Дата", date)
        left, right = self._grid_pair(fields)
        self._field(left, "Кол-во в сборке", qty)
        self._field(right, "Стоимость детали, ₽ (за 1 шт.)", cost)
        self._money_line(fields, "Работы по детали, ₽", workers_pay_sum(part))
        self._field(fields, "Примечания", notes)
        ttk.Button(fields, text="Создать ещё деталь в CAD…", command=self.create_part_in_cad).pack(anchor="w", pady=(12, 4))
        ttk.Button(fields, text="В корзину покупнины", command=self.add_selected_to_cart).pack(anchor="w", pady=(4, 0))
        build_cad_card(self, self.tab_data.body, part)
        self._workers_card(part)
        own = checklist_stats(part.get("checklist") or [])
        stats_card = self._card(self.tab_data.body, "Статус проверки детали")
        ttk.Label(stats_card, text=self._stats_text("Чек-лист", own), style="Card.TLabel").pack(anchor="w")

    def _cad_mass_button(self, parent, node: dict):
        if (node.get("cadMetadata") or {}).get("massDeferred"):
            ttk.Button(parent, text="Рассчитать свойства", command=lambda: calculate_node_mass(self, node)).pack(
                anchor="w", pady=(4, 0),
            )

    def _workers_card(self, node: dict):
        card = self._card(self.tab_data.body, "Работники")
        node.setdefault("workers", [new_worker()])
        cols = ("name", "role", "nick", "pay", "time")
        table = ttk.Treeview(card, columns=cols, show="headings", height=4)
        for c, h, w in (
            ("name", "ФИО", 160),
            ("role", "Роль", 120),
            ("nick", "Ник", 90),
            ("pay", "Оплата, ₽", 90),
            ("time", "Время", 80),
        ):
            table.heading(c, text=h)
            table.column(c, width=w, stretch=c == "name")
        table.pack(fill="x")
        for w in node["workers"]:
            table.insert("", "end", iid=w["id"], values=(
                w.get("name") or "",
                w.get("role") or "",
                w.get("nick") or "",
                w.get("pay") or 0,
                w.get("time") or "",
            ))

        def add():
            if not self.require_edit():
                return
            w = new_worker()
            node["workers"].append(w)
            self.mark_dirty()
            self.show_selection()

        def edit():
            sel = table.selection()
            if not sel:
                return
            wid = sel[0]
            worker = next((x for x in node["workers"] if x["id"] == wid), None)
            if not worker:
                return
            self._edit_worker(worker)

        def remove():
            if not self.require_edit():
                return
            sel = table.selection()
            if not sel:
                return
            wid = sel[0]
            node["workers"] = [w for w in node["workers"] if w["id"] != wid]
            if not node["workers"]:
                node["workers"] = [new_worker()]
            self.mark_dirty()
            self.show_selection()

        btns = ttk.Frame(card, style="Card.TFrame")
        btns.pack(fill="x", pady=(6, 0))
        ttk.Button(btns, text="Добавить", command=add).pack(side="left", padx=(0, 4))
        ttk.Button(btns, text="Изменить", command=edit).pack(side="left", padx=4)
        ttk.Button(btns, text="Удалить", command=remove).pack(side="left", padx=4)
        table.bind("<Double-1>", lambda _e: edit())

    @requires_edit
    def _edit_worker(self, worker: dict):
        win = tk.Toplevel(self.root)
        win.title("Работник")
        win.configure(bg=PM_BG)
        win.transient(self.root)
        win.grab_set()
        win.geometry("380x340")
        panel_header(win, "Работник", PM_HDR, "PropertyManager")
        frm = ttk.Frame(win, style="PM.TFrame")
        frm.pack(fill="both", expand=True, padx=14, pady=12)
        vars_map = {}
        for key, label in (("name", "ФИО"), ("role", "Роль"), ("nick", "Ник"), ("pay", "Оплата, ₽"), ("time", "Время")):
            var = tk.StringVar(value=str(worker.get(key) or ""))
            vars_map[key] = var
            ttk.Label(frm, text=label, style="Dim.TLabel").pack(anchor="w")
            ttk.Entry(frm, textvariable=var).pack(fill="x", pady=(0, 8))

        def ok():
            if not self.require_edit():
                return
            worker["name"] = vars_map["name"].get()
            worker["role"] = vars_map["role"].get()
            worker["nick"] = vars_map["nick"].get()
            worker["time"] = vars_map["time"].get()
            try:
                worker["pay"] = max(0.0, float(vars_map["pay"].get().replace(",", ".") or 0))
            except ValueError:
                worker["pay"] = 0
            self.mark_dirty()
            win.destroy()
            self.show_selection()

        ttk.Button(frm, text="Сохранить", command=ok, style="Accent.TButton").pack(anchor="e")

    def _stats_text(self, title, stats: dict) -> str:
        t = stats.get("total") or 0
        if not t:
            return f"{title}: нет пунктов"
        return (
            f"{title}: {stats.get('pass', 0)} ок · {stats.get('fail', 0)} замечаний · "
            f"{stats.get('na', 0)} н/д · {stats.get('pending', 0)} не проверено  (всего {t})"
        )

    # ------------------------------------------------------------------ checklist
    def _fill_checklist(self, node):
        self.check_tree.delete(*self.check_tree.get_children())
        if not node:
            self.check_summary.configure(text="")
            return
        categories = node_checklist(node)
        stats = checklist_stats(categories)
        self.check_summary.configure(text=self._stats_text("Чек-лист", stats))
        for cat in categories:
            cid = cat["id"]
            items = cat.get("items") or []
            done = sum(1 for it in items if it.get("status") not in (None, "pending"))
            self.check_tree.insert(
                "",
                "end",
                iid=cid,
                text=f"{cat.get('title') or 'Категория'}   ({done}/{len(items)})",
                values=("", ""),
                tags=("cat",),
                open=True,
            )
            for it in items:
                st = it.get("status") or "pending"
                mark = STATUS_MARKS.get(st, "?")
                label = STATUS_LABELS.get(st, st)
                self.check_tree.insert(
                    cid,
                    "end",
                    iid=it["id"],
                    text=it.get("text") or "",
                    values=(f"{mark}  {label}", it.get("comment") or ""),
                    tags=(st,),
                )

    def _checklist_owner(self):
        _kind, node = self.current_node()
        return node

    def _find_check_item(self, item_id: str):
        node = self._checklist_owner()
        if not node:
            return None, None
        for cat in node.get("checklist") or []:
            for it in cat.get("items") or []:
                if it.get("id") == item_id:
                    return cat, it
        return None, None

    def on_check_click(self, event):
        if self.check_tree.identify_region(event.x, event.y) != "cell":
            return
        col = self.check_tree.identify_column(event.x)
        row = self.check_tree.identify_row(event.y)
        if col == "#1" and row:
            self._cycle_status(row)

    def on_check_double(self, event):
        row = self.check_tree.identify_row(event.y)
        if not row:
            return
        region = self.check_tree.identify_region(event.x, event.y)
        col = self.check_tree.identify_column(event.x)
        if region == "tree":
            self._edit_check_text(row)
        elif col == "#2":
            self._edit_check_comment(row)
        elif col == "#1":
            self._cycle_status(row)

    @requires_edit
    def _cycle_status(self, item_id: str):
        _cat, it = self._find_check_item(item_id)
        if not it:
            return
        it["status"] = next_status(it.get("status") or "pending")
        self.mark_dirty()
        self._fill_checklist(self._checklist_owner())

    @requires_edit
    def _edit_check_text(self, item_id: str):
        node = self._checklist_owner()
        if not node:
            return
        for cat in node.get("checklist") or []:
            if cat.get("id") == item_id:
                value = simpledialog.askstring("Категория", "Название категории:", initialvalue=cat.get("title") or "", parent=self.root)
                if value is not None:
                    cat["title"] = value
                    self.mark_dirty()
                    self._fill_checklist(node)
                return
        _cat, it = self._find_check_item(item_id)
        if not it:
            return
        value = simpledialog.askstring("Пункт", "Текст пункта:", initialvalue=it.get("text") or "", parent=self.root)
        if value is not None:
            it["text"] = value
            self.mark_dirty()
            self._fill_checklist(node)

    @requires_edit
    def _edit_check_comment(self, item_id: str):
        _cat, it = self._find_check_item(item_id)
        if not it:
            return
        value = simpledialog.askstring("Комментарий", "Комментарий / замечание:", initialvalue=it.get("comment") or "", parent=self.root)
        if value is not None:
            it["comment"] = value
            self.mark_dirty()
            self._fill_checklist(self._checklist_owner())

    @requires_edit
    def add_check_category(self):
        node = self._checklist_owner()
        if not node:
            return
        title = simpledialog.askstring("Категория", "Название новой категории:", parent=self.root)
        if not title:
            return
        node.setdefault("checklist", []).append(new_category(title, []))
        self.mark_dirty()
        self._fill_checklist(node)

    @requires_edit
    def add_check_item(self):
        node = self._checklist_owner()
        if not node:
            return
        cats = node.get("checklist") or []
        if not cats:
            self.add_check_category()
            return
        sel = self.check_tree.selection()
        cat = None
        if sel:
            cid = sel[0]
            cat = next((c for c in cats if c["id"] == cid), None)
            if not cat:
                parent = self.check_tree.parent(cid)
                cat = next((c for c in cats if c["id"] == parent), None)
        if not cat:
            cat = cats[-1]
        text = simpledialog.askstring("Пункт", "Текст нового пункта:", parent=self.root)
        if not text:
            return
        cat.setdefault("items", []).append(new_item(text))
        self.mark_dirty()
        self._fill_checklist(node)

    @requires_edit
    def reset_checklist(self):
        node = self._checklist_owner()
        if not node:
            return
        if not messagebox.askyesno(__app_name__, "Сбросить статусы чек-листа на «не проверено»?"):
            return
        for cat in node.get("checklist") or []:
            for it in cat.get("items") or []:
                it["status"] = "pending"
        self.mark_dirty()
        self._fill_checklist(node)

    @requires_edit
    def clear_checklist(self):
        node = self._checklist_owner()
        if not node:
            messagebox.showinfo(__app_name__, "Сначала выберите проект, сборку или деталь.")
            return
        if not messagebox.askyesno(__app_name__, "Убрать весь чек-лист у этого узла?"):
            return
        from .login import ask_password

        user = (self.user or {}).get("username") or ""
        if not user or not ask_password(self.root, user, "Удаление чек-листа"):
            return
        node["checklist"] = []
        self.mark_dirty()
        self._fill_checklist(node)

    @requires_edit
    def custom_checklist(self):
        node = self._checklist_owner()
        if not node:
            messagebox.showinfo(__app_name__, "Сначала выберите проект, сборку или деталь.")
            return
        win = tk.Toplevel(self.root)
        win.title("Свой чек-лист")
        win.configure(bg=PM_BG)
        win.transient(self.root)
        win.geometry("640x480")
        win.grab_set()
        panel_header(win, "Свой чек-лист", PM_HDR, "категории и пункты")
        frm = ttk.Frame(win, style="PM.TFrame")
        frm.pack(fill="both", expand=True, padx=12, pady=10)
        ttk.Label(
            frm,
            text="Категория — строка с двоеточием в конце или с # в начале.\n"
            "Пункты — по одному на строку, можно с «- » в начале.",
            style="Dim.TLabel",
            justify="left",
        ).pack(anchor="w", pady=(0, 8))
        text = tk.Text(frm, font=("Segoe UI", 10), wrap="word", height=16, bg="#FFFEF6", fg=TEXT, relief="solid", bd=1)
        text.pack(fill="both", expand=True)
        sample = (
            "Мой чек-лист:\n"
            "- Проверить обозначение\n"
            "- Проверить материал\n"
            "- Проверить комплектность\n"
        )
        text.insert("1.0", sample)
        replace_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(
            frm,
            text="Заменить текущий чек-лист (иначе добавить к нему)",
            variable=replace_var,
        ).pack(anchor="w", pady=8)

        def apply():
            raw = text.get("1.0", "end")
            cats = _parse_custom_checklist(raw)
            if not cats:
                messagebox.showinfo(__app_name__, "Нет пунктов. Добавьте хотя бы одну строку.", parent=win)
                return
            if replace_var.get():
                from .login import ask_password

                user = (self.user or {}).get("username") or ""
                if not user or not ask_password(self.root, user, "Замена чек-листа"):
                    return
                node["checklist"] = cats
            else:
                node.setdefault("checklist", []).extend(cats)
            self.mark_dirty()
            self._fill_checklist(node)
            win.destroy()

        btns = ttk.Frame(frm, style="PM.TFrame")
        btns.pack(fill="x")
        ttk.Button(btns, text="Сохранить", command=apply, style="Accent.TButton").pack(side="right")
        ttk.Button(btns, text="Отмена", command=win.destroy).pack(side="right", padx=6)

    # ------------------------------------------------------------------ BOM
    def _fill_bom(self, kind, node):
        self.tab_spec.set_node(kind, node)
        self.tab_scheme.set_node(kind, node)
        self._bom_pending = (kind, node)
        self._refresh_visible_bom()

    def _refresh_visible_bom(self, _event=None):
        if self._bom_pending is None or self.tabs.select() != str(self.tab_bom):
            return
        kind, node = self._bom_pending
        self._bom_pending = None
        self.bom_tree.delete(*self.bom_tree.get_children())
        if not node:
            return
        children = []
        if kind == "project":
            for a in node.get("assemblies") or []:
                children.append(("Сборка", a))
        elif kind == "assembly":
            for a in node.get("assemblies") or []:
                children.append(("Сборка", a))
            for p in node.get("parts") or []:
                children.append(("Деталь", p))
        for label, child in children:
            cost = node_unit_cost(child, "assembly" if label == "Сборка" else "part")
            self.bom_tree.insert("", "end", iid=child["id"], values=(
                label,
                child.get("name") or "",
                child.get("designation") or child.get("code") or "",
                child.get("productType") or "",
                child.get("qty") if child.get("qty") is not None else 1,
                format_money(cost),
            ))

    def on_bom_open(self, _event=None):
        sel = self.bom_tree.selection()
        if not sel:
            return
        iid = sel[0]
        if self._reveal_tree_item(iid):
            self.tree.selection_set(iid)
            self.tree.see(iid)
            self.on_tree_select()
            self.tabs.select(self.tab_data)

    # ------------------------------------------------------------------ library
    @requires_edit
    def open_library(self):
        if self._lib_win and self._lib_win.winfo_exists():
            self._lib_win.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("Библиотека")
        win.configure(bg=WORK)
        win.geometry("640x480")
        win.transient(self.root)
        self._lib_win = win
        panel_header(win, "Библиотека", FM_HDR, "Design Library")
        nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=6, pady=6)
        mats = ttk.Frame(nb, style="PM.TFrame")
        types = ttk.Frame(nb, style="PM.TFrame")
        nb.add(mats, text="Материалы")
        nb.add(types, text="Типы изделий")
        self._list_editor(mats, "materials", "Материал")
        self._list_editor(types, "productTypes", "Тип изделия", defaults_ok=True)

    def _list_editor(self, parent, lib_key: str, item_name: str, defaults_ok=False):
        lib = self.doc.setdefault("library", {})
        values = lib.setdefault(lib_key, [])

        def as_text(item):
            if isinstance(item, str):
                return item
            return str((item or {}).get("name") or "")

        lst = tk.Listbox(
            parent,
            font=("Segoe UI", 10),
            bg=FM_BG,
            fg=TEXT,
            selectbackground=FM_SEL,
            selectforeground=FM_SEL_FG,
            relief="flat",
            highlightthickness=1,
            highlightbackground="#8A929A",
            activestyle="none",
        )
        lst.pack(fill="both", expand=True, padx=8, pady=8)

        def reload():
            lst.delete(0, "end")
            for item in values:
                text = as_text(item)
                if text:
                    lst.insert("end", text)

        def add():
            value = simpledialog.askstring("Библиотека", f"Новый {item_name.lower()}:", parent=self._lib_win)
            if not value or not value.strip():
                return
            value = value.strip()
            existing = {as_text(x).casefold() for x in values}
            if value.casefold() in existing:
                return
            values.append(value)
            self.mark_dirty()
            reload()

        def remove():
            sel = lst.curselection()
            if not sel:
                return
            name = lst.get(sel[0])
            keep = []
            for item in values:
                if as_text(item) != name:
                    keep.append(item)
            values[:] = keep
            self.mark_dirty()
            reload()

        btns = ttk.Frame(parent, style="PM.TFrame")
        btns.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(btns, text="Добавить", command=add).pack(side="left", padx=(0, 4))
        ttk.Button(btns, text="Удалить", command=remove).pack(side="left")
        reload()
