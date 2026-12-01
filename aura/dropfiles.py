"""Перетаскивание сборки из Проводника в окно AURA (Windows)."""

from __future__ import annotations

import ctypes
import sys
import traceback
from ctypes import wintypes
from pathlib import Path

WM_DROPFILES = 0x0233
GWLP_WNDPROC = -4
GWL_EXSTYLE = -20
WS_EX_ACCEPTFILES = 0x00000010

_procs: list = []
_user32 = None
_shell32 = None


def pick_drop_target(paths: list[str]) -> Path | None:
    """Выбрать файл сборки или папку проекта из того, что бросили в окно."""
    from .cad.systems import classify_cad_file
    from .cad.teamcenter import looks_like_teamcenter

    items = [Path(raw) for raw in paths if raw and Path(raw).exists()]
    if not items:
        return None
    if len(items) == 1:
        return items[0]
    dirs = [p for p in items if p.is_dir()]
    files = [p for p in items if p.is_file()]
    if dirs and not files:
        return dirs[0]
    parents = {p.parent.resolve() for p in files}
    assemblies = []
    for path in files:
        if looks_like_teamcenter(path):
            assemblies.append(path)
            continue
        _sys, kind = classify_cad_file(path)
        if kind == "assembly":
            assemblies.append(path)
    if len(parents) == 1 and len(files) > 1 and not assemblies:
        return next(iter(parents))
    if assemblies:
        return assemblies[0]
    if len(parents) == 1:
        return next(iter(parents))
    return files[0] if files else dirs[0]


def _apis():
    global _user32, _shell32
    if _user32 is not None:
        return _user32, _shell32
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    user32.GetParent.argtypes = [wintypes.HWND]
    user32.GetParent.restype = wintypes.HWND
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.CallWindowProcW.restype = ctypes.c_ssize_t
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_void_p
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = ctypes.c_long
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
    user32.SetWindowLongW.restype = ctypes.c_long
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragFinish.argtypes = [wintypes.HANDLE]
    # c_wchar_p здесь нельзя: DragQueryFile пишет в буфер и с таким типом роняет процесс.
    shell32.DragQueryFileW.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
    shell32.DragQueryFileW.restype = wintypes.UINT
    _user32, _shell32 = user32, shell32
    return user32, shell32


def _read_drop(handle) -> list[str]:
    _user32, shell32 = _apis()
    hdrop = wintypes.HANDLE(int(handle))
    count = int(shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0))
    if count < 0 or count > 64:
        count = 0
    found = []
    for index in range(count):
        length = int(shell32.DragQueryFileW(hdrop, index, None, 0))
        if length <= 0 or length > 32768:
            continue
        buf = ctypes.create_unicode_buffer(length + 1)
        shell32.DragQueryFileW(hdrop, index, ctypes.addressof(buf), length + 1)
        if buf.value:
            found.append(buf.value)
    shell32.DragFinish(hdrop)
    return found


def enable_file_drop(widget, callback) -> bool:
    """Принять файлы из Проводника. callback вызывается уже после сообщения о броске."""
    if sys.platform != "win32":
        return False
    holder = getattr(widget, "_aura_drop", None)
    if holder is not None:
        holder["cb"] = callback
        return True

    widget.update_idletasks()
    user32, shell32 = _apis()
    hwnds = []
    inner = int(widget.winfo_id())
    hwnds.append(inner)
    parent = int(user32.GetParent(inner) or 0)
    if parent and parent not in hwnds:
        hwnds.append(parent)

    holder = {"cb": callback, "queue": []}
    widget._aura_drop = holder

    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    def pump():
        batch = holder["queue"]
        holder["queue"] = []
        for paths in batch:
            try:
                holder["cb"](paths)
            except Exception:
                traceback.print_exc()
        try:
            widget.after(80, pump)
        except Exception:
            pass

    widget.after(80, pump)

    for hwnd in hwnds:
        exstyle = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, exstyle | WS_EX_ACCEPTFILES)
        shell32.DragAcceptFiles(hwnd, True)
        previous = user32.GetWindowLongPtrW(hwnd, GWLP_WNDPROC)

        @WNDPROC
        def proc(hw, msg, wp, lp, _previous=previous, _holder=holder):
            if msg == WM_DROPFILES:
                # Нельзя звать Tk отсюда: повторный вход в окно закрывает программу.
                try:
                    _holder["queue"].append(_read_drop(wp))
                except Exception:
                    traceback.print_exc()
                    try:
                        shell32.DragFinish(wintypes.HANDLE(int(wp)))
                    except Exception:
                        pass
                return 0
            return user32.CallWindowProcW(_previous, hw, msg, wp, lp)

        _procs.append(proc)
        user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(proc, ctypes.c_void_p))
    return True
