"""Follow the active SOLIDWORKS document and send each observed revision."""

from __future__ import annotations

from dataclasses import dataclass
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
from time import monotonic
import tkinter as tk
from tkinter import messagebox, ttk

from . import __app_name__
from .cad.live_tree import CREATE_NO_WINDOW, _SW_SCRIPT_FILE
from .quest_ui import send_selected


class QuestOffline(RuntimeError):
    pass


def check_paired_receiver():
    settings = Path(os.environ["LOCALAPPDATA"]) / "NXQuestViewer" / "connection.json"
    try:
        connection = json.loads(settings.read_text(encoding="utf-8"))
        host = str(ipaddress.IPv4Address(connection["host"]))
        if not re.fullmatch(r"[0-9A-F]{32}", connection.get("code", "")):
            raise ValueError("No pairing key")
    except (OSError, ValueError, TypeError, KeyError) as error:
        raise RuntimeError("Сначала включите Pair PC в Quest и один раз отправьте модель вручную.") from error
    try:
        with socket.create_connection((host, 8765), timeout=2):
            pass
    except OSError as error:
        raise QuestOffline("Quest недоступен. Откройте просмотрщик в шлеме. Повторное подключение через 12 секунд.") from error


@dataclass(frozen=True)
class FollowTransfer:
    owner: QuestFollow
    key: str
    title: str

    def check_receiver(self):
        if not self.is_current():
            raise RuntimeError("Активная модель изменилась.")
        check_paired_receiver()

    def is_current(self):
        return not self.owner.stopped and self.key == self.owner.observed[0]

    def finished(self, error):
        self.owner.transfer_finished(self, error)

    def progress(self, text):
        if not self.owner.stopped:
            self.owner.status.set(f"{self.title}\n{text}")


class QuestFollow:
    def __init__(self, app):
        self.app = app
        self.stopped = False
        self.observed = ("", "", monotonic())
        self.attempted = ""
        self.retry_at = 0.0
        self.in_flight = False
        self.failure = ""
        self.work = tempfile.TemporaryDirectory(prefix="aura_quest_watch_")
        env = os.environ.copy()
        env.update(AURA_SW_ACTION="quest-watch", AURA_SW_OUT=self.work.name, AURA_SW_FILE="")
        try:
            self.process = subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
                 "-File", str(_SW_SCRIPT_FILE)],
                env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                text=True, encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW,
            )
        except OSError:
            self.work.cleanup()
            raise

        self.window = tk.Toplevel(app.root)
        self.window.title("Quest · Следить за ПК")
        self.window.transient(app.root)
        self.window.protocol("WM_DELETE_WINDOW", self.stop)
        self.window.bind("<Destroy>", self._destroyed, add=True)
        self.status = tk.StringVar(value="Подключаемся к SOLIDWORKS…")
        ttk.Label(self.window, textvariable=self.status, width=52, wraplength=355,
                  padding=12).pack(fill="x")
        buttons = ttk.Frame(self.window, padding=(12, 0, 12, 12))
        buttons.pack(fill="x")
        ttk.Button(buttons, text="Повторить", command=self.retry).pack(side="left")
        ttk.Button(buttons, text="Остановить", command=self.stop).pack(side="right")
        threading.Thread(target=self._read_documents, daemon=True).start()
        self.window.after(500, self._tick)

    def _read_documents(self):
        with self.process.stdout as lines:
            for line in lines:
                try:
                    record = json.loads(line)
                    key, title = record.get("key", ""), record.get("title", "")
                except (ValueError, AttributeError):
                    continue
                if key != self.observed[0]:
                    self.observed = (key, title, monotonic())
        self.process.wait()
        try:
            result = Path(self.work.name, "dump.json")
            self.failure = json.loads(result.read_text(encoding="utf-8")).get("error", "")
        except (OSError, ValueError):
            pass
        finally:
            self.work.cleanup()

    def _tick(self):
        if self.stopped:
            return
        key, title, observed_at = self.observed
        now = monotonic()
        if self.process.poll() is not None:
            self.status.set(self.failure or "Наблюдение SOLIDWORKS остановилось.")
            return
        if not self.in_flight and key and key != self.attempted and now >= self.retry_at and now - observed_at >= 1:
            ticket = FollowTransfer(self, key, title)
            self.attempted = key
            self.in_flight = True
            self.status.set(f"Готовим для Quest\n{title}")
            if not send_selected(self.app, follow=ticket) and self.in_flight:
                self.in_flight = False
                self.attempted = ""
                self.status.set("Ждём завершения текущей отправки.")
        elif not self.in_flight and not key:
            self.attempted = ""
            self.status.set("Откройте деталь или сборку в SOLIDWORKS.")
        self.window.after(500, self._tick)

    def transfer_finished(self, ticket, error):
        if self.stopped:
            return
        self.in_flight = False
        if not ticket.is_current():
            self.attempted = ""
            return
        if isinstance(error, QuestOffline):
            self.attempted = ""
            self.retry_at = monotonic() + 12
        self.status.set(str(error) if error else f"Quest подтвердил приём\n{ticket.title}")

    def retry(self):
        if self.process.poll() is not None:
            self.stop()
            open_quest_follow(self.app)
            return
        if not self.in_flight:
            self.attempted = ""
            self.retry_at = 0

    def _destroyed(self, event):
        if event.widget is self.window:
            self._stop_process()

    def _stop_process(self):
        self.stopped = True
        if self.process.poll() is None:
            self.process.terminate()

    def stop(self):
        if not self.stopped:
            self._stop_process()
            self.window.destroy()


def open_quest_follow(app):
    current = getattr(app, "_quest_follow", None)
    if current is not None and not current.stopped:
        current.window.lift()
        return
    try:
        app._quest_follow = QuestFollow(app)
    except OSError as error:
        messagebox.showerror(__app_name__, str(error), parent=app.root)
