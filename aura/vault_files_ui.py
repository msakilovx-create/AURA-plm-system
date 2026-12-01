"""Lazy directory browser for the signed-in account's entire storage."""
import os
from pathlib import Path
from tkinter import messagebox, ttk

from .auth import user_vault_root
from .vault import slug


class VaultFilesPanel(ttk.Frame):
    def __init__(self, parent, app, *, username=None):
        super().__init__(parent)
        self.app = app
        self.username = username or app.user["username"]
        self.paths = {}
        self.loaded = set()
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=8, pady=8)
        ttk.Button(bar, text="Обновить список", command=self.refresh).pack(side="left")
        ttk.Button(bar, text="Открыть выбранное", command=self.open_selected).pack(side="left", padx=6)
        self.location = ttk.Label(self, wraplength=900)
        self.location.pack(fill="x", padx=8)
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, padx=8, pady=8)
        self.tree = ttk.Treeview(body, columns=("type",), selectmode="browse")
        self.tree.heading("#0", text="Все папки и файлы аккаунта")
        self.tree.heading("type", text="Тип")
        self.tree.column("type", width=110, stretch=False)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewOpen>>", self.expand)
        self.tree.bind("<Double-1>", self.open_selected)
        self.refresh()

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.paths.clear()
        self.loaded.clear()
        root = user_vault_root(self.username)
        self.location.configure(text=str(root))
        self.populate("", root)

    def populate(self, parent, folder):
        try:
            children = sorted(folder.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
            for path in children:
                # A shared vault can contain encrypted collections of other users.
                if folder.name == ".aura_accounts" and path.name != slug(self.username.casefold(), "user"):
                    continue
                item = self.tree.insert(parent, "end", text=path.name,
                                        values=("Папка" if path.is_dir() else path.suffix or "Файл",))
                self.paths[item] = path
                if path.is_dir() and not path.is_symlink() and not getattr(path, "is_junction", lambda: False)():
                    self.tree.insert(item, "end", text="…")
        except OSError as exc:
            self.tree.insert(parent, "end", text=f"Не удалось прочитать папку: {exc}")

    def expand(self, _event=None):
        item = self.tree.focus()
        if item in self.loaded or item not in self.paths:
            return
        if self.paths[item].is_symlink() or getattr(self.paths[item], "is_junction", lambda: False)():
            return
        self.tree.delete(*self.tree.get_children(item))
        self.populate(item, self.paths[item])
        self.loaded.add(item)

    def open_selected(self, _event=None):
        selected = self.tree.selection()
        if not selected:
            return
        path = self.paths.get(selected[0])
        if path is None:
            return
        if path.is_dir():
            self.tree.focus(selected[0])
            self.expand()
            self.tree.item(selected[0], open=True)
            return "break"
        try:
            if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}:
                self.app._photo_lightbox(path)
            elif path.suffix.lower() in {".stp", ".step", ".stl"}:
                from .view3d import open_model

                open_model(self.winfo_toplevel(), path, path.name)
            else:
                os.startfile(str(path))
        except Exception as exc:
            messagebox.showerror("Файлы хранилища", str(exc), parent=self)
        return "break"
