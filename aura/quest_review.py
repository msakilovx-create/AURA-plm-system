"""Start the Windows review player using the same GLB as Quest."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading


DESKTOP_REVIEW = (Path(__file__).resolve().parents[2] / "NX Quest Viewer" /
                  "Builds" / "Desktop" / "AuraCADReview.exe")
_shared_player = None
_shared_lock = threading.Lock()


def open_desktop_review(model: Path, title: str, *, follow_quest: bool = True) -> None:
    global _shared_player
    if not DESKTOP_REVIEW.is_file():
        raise FileNotFoundError("Не найдена сборка AuraCADReview для Windows.")
    work = tempfile.TemporaryDirectory(prefix="aura_cad_review_")
    try:
        target = Path(work.name) / "model.glb"
        shutil.copyfile(model, target)
        env = os.environ.copy()
        env.pop("AURA_REVIEW_PREFS", None)
        env.update(AURA_REVIEW_MODEL=str(target), AURA_REVIEW_TITLE=title)
        if follow_quest and os.environ.get("LOCALAPPDATA"):
            saved = Path(os.environ["LOCALAPPDATA"]) / "NXQuestViewer" / "connection.json"
            env["AURA_REVIEW_PREFS"] = str(saved)
        player = subprocess.Popen([str(DESKTOP_REVIEW)], cwd=DESKTOP_REVIEW.parent, env=env)
    except Exception:
        work.cleanup()
        raise

    if follow_quest:
        with _shared_lock:
            previous, _shared_player = _shared_player, player
        if previous is not None and previous.poll() is None:
            try:
                previous.terminate()
            except OSError:
                pass

    def cleanup():
        player.wait()
        work.cleanup()

    threading.Thread(target=cleanup, daemon=True).start()
