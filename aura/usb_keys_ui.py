"""USB credential management for the current signed-in user."""
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox, simpledialog

from .auth import find_user
from .usb_keys import issue_key, revoke_key


def open_key_manager(app):
    username=app.user["username"]
    win=tk.Toplevel(app.root);win.title("Флешки-ключи — "+username);win.transient(app.root)
    win.geometry("700x380")
    ttk.Label(win,text="Запишите ключ текущей учётки на флешку. Пароль требуется только при создании и отзыве.",wraplength=660).pack(padx=12,pady=12)
    table=ttk.Treeview(win,columns=("name","created","state"),show="headings",selectmode="browse")
    for key,label in (("name","Название"),("created","Создан"),("state","Состояние")):
        table.heading(key,text=label);table.column(key,width=200)
    table.pack(fill="both",expand=True,padx=12)
    def refresh():
        table.delete(*table.get_children())
        for entry in (find_user(username) or {}).get("usbKeys",[]):
            table.insert("","end",iid=entry["id"],values=(entry["label"],entry["created"],"Отозван" if entry.get("revoked") else "Выдан"))
    def create():
        drive=filedialog.askdirectory(parent=win,title="Выберите флешку (её корневую папку)")
        if not drive:return
        if Path(drive).parent!=Path(drive):
            messagebox.showerror("Выбор флешки","Выберите корень флешки, например E:\\, а не вложенную папку.",parent=win)
            return
        label=simpledialog.askstring("Название ключа","Например: рабочая флешка",parent=win)
        if label is None:return
        pw=simpledialog.askstring("Создание ключа","Пароль учётной записи "+username,parent=win,show="•")
        if pw is None:return
        try:
            issue_key(username,pw,drive,label);refresh()
            messagebox.showinfo("Ключ записан","При запуске AURA на этом компьютере подключите флешку и выберите учётку.\nКопия флешки тоже даст доступ. Не передавайте её другим.",parent=win)
        except Exception as exc:messagebox.showerror("Не удалось записать ключ",str(exc),parent=win)
    def revoke():
        selected=table.selection()
        if not selected:return
        pw=simpledialog.askstring("Отзыв ключа","Пароль учётной записи "+username,parent=win,show="•")
        if pw is None:return
        try:revoke_key(username,pw,selected[0]);refresh()
        except Exception as exc:messagebox.showerror("Отзыв ключа",str(exc),parent=win)
    bar=ttk.Frame(win);bar.pack(fill="x",padx=12,pady=12)
    ttk.Button(bar,text="Записать учётку на флешку…",command=create).pack(side="left")
    ttk.Button(bar,text="Отозвать выбранный ключ",command=revoke).pack(side="left",padx=8)
    refresh()
