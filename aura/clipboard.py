"""Clipboard shortcuts and context menus for Tk text controls."""

import tkinter as tk
from tkinter import ttk


_TEXT_CLASSES = ("Entry", "TEntry", "TCombobox", "Text", "Spinbox", "TSpinbox")
_EDIT_COMMANDS = (
    ("Вырезать", "X", "<<Cut>>"),
    ("Копировать", "C", "<<Copy>>"),
    ("Вставить", "V", "<<Paste>>"),
    ("Выделить всё", "A", "<<SelectAll>>"),
)
_WINDOWS_KEYS = {ord(key): sequence for _, key, sequence in _EDIT_COMMANDS}
# Tk reports Shift, Mod1 and the Windows Alt flag in event.state.
_SHIFT_OR_ALT = 0x0001 | 0x0008 | 0x20000


def _windows_shortcut(event):
    # Windows virtual key codes for A/C/V/X are independent of the layout.
    sequence = _WINDOWS_KEYS.get(event.keycode)
    if sequence and not event.state & _SHIFT_OR_ALT:
        event.widget.event_generate(sequence)
        return "break"


def _select_all_text(event):
    # Tk always keeps a final newline that is outside the editable contents.
    event.widget.tag_remove("sel", "1.0", "end")
    event.widget.tag_add("sel", "1.0", "end-1c")


def _text_menu(event):
    widget = event.widget
    if isinstance(widget, ttk.Widget):
        disabled = widget.instate(["disabled"])
        readonly = widget.instate(["readonly"])
    else:
        state = str(widget.cget("state"))
        disabled = state == "disabled"
        readonly = state == "readonly"

    if disabled:
        return

    widget.focus_set()
    selected = widget.tag_ranges("sel") if isinstance(widget, tk.Text) else widget.selection_present()
    menu = widget.children.get("clipboard_menu")
    if menu is None:
        menu = tk.Menu(widget, name="clipboard_menu", tearoff=False)
        for label, key, sequence in _EDIT_COMMANDS:
            menu.add_command(label=label, accelerator=f"Ctrl+{key}",
                             command=lambda action=sequence: widget.event_generate(action))

    menu.entryconfigure(0, state="normal" if selected and not readonly else "disabled")
    menu.entryconfigure(1, state="normal" if selected else "disabled")
    menu.entryconfigure(2, state="disabled" if readonly else "normal")
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()
    return "break"


def install_text_clipboard(root):
    windows = root.tk.call("tk", "windowingsystem") == "win32"
    root.bind_class("Text", "<<SelectAll>>", _select_all_text)
    for widget_class in _TEXT_CLASSES:
        root.bind_class(widget_class, "<Button-3>", _text_menu, add=True)
        if windows:
            # Tk's specific native shortcuts take priority over this fallback.
            root.bind_class(widget_class, "<Control-KeyPress>", _windows_shortcut, add=True)
