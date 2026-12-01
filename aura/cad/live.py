"""Активный документ из запущенной CAD: COM, заголовок окна NX, недавние файлы."""

from __future__ import annotations

import ctypes
import os
import subprocess
from ctypes import wintypes as wt
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000

_SCRIPTS = {
    "solidworks": r"""
function Connect-Sw {
  $ids = @('SldWorks.Application') + @(Get-ChildItem 'Registry::HKEY_CLASSES_ROOT' | Where-Object { $_.PSChildName -match '^SldWorks\.Application\.\d+$' } | ForEach-Object { $_.PSChildName })
  foreach ($id in $ids) {
    try {
      $a = [Runtime.InteropServices.Marshal]::GetActiveObject($id)
      if ($a -ne $null) { return $a }
    } catch {}
  }
  return $null
}
$sw = Connect-Sw
if ($sw -eq $null) { return }
$paths = New-Object System.Collections.Generic.List[string]
try {
  $ad = $sw.ActiveDoc
  if ($ad -ne $null) {
    $p = [string]$ad.GetPathName()
    if ($p) { $paths.Add($p) }
  }
} catch {}
try {
  $n = [int]$sw.GetDocumentCount()
  if ($n -gt 0) {
    $docs = @($sw.GetDocuments())
    foreach ($d in $docs) {
      if ($d -eq $null) { continue }
      try {
        $p = [string]$d.GetPathName()
        if ($p) { $paths.Add($p) }
      } catch {}
    }
  }
} catch {}
foreach ($p in $paths) {
  if ($p.ToLower().EndsWith('.sldasm')) { Write-Output $p; return }
}
if ($paths.Count -gt 0) { Write-Output $paths[0] }
""",
    "inventor": r"""
try {
  $app = [Runtime.InteropServices.Marshal]::GetActiveObject('Inventor.Application')
  $doc = $app.ActiveDocument
  if ($doc -eq $null) { Write-Output '' } else { Write-Output $doc.FullFileName }
} catch { Write-Output '' }
""",
    "kompas": r"""
$ids = @('KOMPAS.Application.7','Kompas.Application.5','KOMPAS.Application.7.0')
foreach ($id in $ids) {
  try {
    $k = [Runtime.InteropServices.Marshal]::GetActiveObject($id)
    try { Write-Output $k.ActiveDocument.Path; return } catch {}
    try { Write-Output $k.ActiveDocument.FullFileName; return } catch {}
  } catch {}
}
Write-Output ''
""",
    "autocad": r"""
try {
  $app = [Runtime.InteropServices.Marshal]::GetActiveObject('AutoCAD.Application')
  $doc = $app.ActiveDocument
  if ($doc -eq $null) { Write-Output '' } else { Write-Output $doc.FullName }
} catch { Write-Output '' }
""",
}

_NX_EXTS = (".prt", ".prt.1", ".asm", ".jt", ".step", ".stp")
_CAD_EXTS = {
    "nx": (".prt", ".jt", ".stp", ".step"),
    "solidworks": (".sldasm", ".sldprt", ".slddrw"),
    "kompas": (".a3d", ".m3d", ".cdw"),
    "inventor": (".iam", ".ipt"),
    "solidedge": (".asm", ".par"),
    "catia": (".catproduct", ".catpart"),
    "freecad": (".fcstd",),
    "autocad": (".dwg", ".dxf"),
    "step": (".step", ".stp"),
}


class GrabError(RuntimeError):
    def __init__(self, system_id: str, message: str, managed=False):
        super().__init__(message)
        self.system_id = system_id
        self.managed = managed


def _ps_output(script: str, timeout: int = 12) -> str:
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-STA", "-Command", script],
            creationflags=CREATE_NO_WINDOW,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
        )
    except Exception:
        return ""
    return raw.decode("utf-8", errors="ignore").strip().strip('"')


def _com_path(system_id: str) -> Path | None:
    script = _SCRIPTS.get(system_id)
    if not script:
        return None
    text = _ps_output(script)
    if not text:
        return None
    path = Path(text)
    return path if path.exists() else None


def _running_pids(*exe_names: str) -> dict[int, str]:
    names = {n.lower() for n in exe_names}
    found: dict[int, str] = {}
    try:
        raw = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            creationflags=CREATE_NO_WINDOW,
            stderr=subprocess.DEVNULL,
            timeout=8,
        )
    except Exception:
        return found
    text = raw.decode("cp866", errors="ignore") or raw.decode("utf-8", errors="ignore")
    for line in text.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if not parts:
            continue
        exe = parts[0]
        if exe.lower() not in names:
            continue
        try:
            found[int(parts[1])] = exe
        except (IndexError, ValueError):
            continue
    return found


def _window_text(hwnd) -> str:
    user32 = ctypes.windll.user32
    n = user32.GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return (buf.value or "").strip()


def _visible_window_titles(pids: set[int] | None = None) -> list[str]:
    user32 = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    titles: list[str] = []
    seen: set[str] = set()

    def add_title(hwnd):
        title = _window_text(hwnd)
        if title and title not in seen:
            seen.add(title)
            titles.append(title)

    def children(hwnd, _lparam):
        add_title(hwnd)
        return True

    child_cb = WNDENUMPROC(children)

    def cb(hwnd, _lparam):
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pids is not None and pid.value not in pids:
            return True
        add_title(hwnd)
        try:
            user32.EnumChildWindows(hwnd, child_cb, 0)
        except Exception:
            pass
        return True

    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return titles


def _filename_from_title(title: str) -> str | None:
    text = (title or "").replace("/", "\\").strip()
    lower = text.lower()
    for ext in (
        ".sldasm", ".sldprt", ".slddrw", ".prt", ".a3d", ".m3d",
        ".iam", ".ipt", ".catproduct", ".catpart", ".step", ".stp", ".jt",
    ):
        idx = lower.find(ext)
        if idx < 0:
            continue
        chunk = text[: idx + len(ext)]
        name = Path(chunk.replace("\\", "/")).name
        if name.lower().endswith(ext) and not name.startswith("~$"):
            return name
    return None


def _path_from_title(title: str) -> Path | None:
    text = title.replace("/", "\\")
    lower = text.lower()
    for ext in (".sldasm", ".sldprt", ".prt", ".a3d", ".m3d", ".iam", ".ipt", ".catproduct", ".step", ".stp", ".jt"):
        idx = lower.find(ext)
        if idx < 0:
            continue
        end = idx + len(ext)
        start = 0
        chunk = text[start:end]
        # путь с диска
        for i, ch in enumerate(chunk):
            if ch.isalpha() and i + 1 < len(chunk) and chunk[i + 1] == ":":
                cand = Path(chunk[i:])
                if cand.exists():
                    return cand
        name = Path(chunk).name
        if name.lower().endswith(ext):
            return Path(name)
    return None


def _resolve_lnk(lnk: Path) -> Path | None:
    script = (
        "$s = New-Object -ComObject WScript.Shell; "
        f"$t = $s.CreateShortcut('{str(lnk).replace(chr(39), chr(39)+chr(39))}').TargetPath; "
        "Write-Output $t"
    )
    text = _ps_output(script, timeout=6)
    if not text:
        return None
    path = Path(text)
    return path if path.exists() else None


def recent_files(exts: tuple[str, ...], limit: int = 15) -> list[Path]:
    rec = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Recent"
    if not rec.exists():
        return []
    wanted = tuple(e.lower() for e in exts)
    lnks = sorted(rec.glob("*.lnk"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[Path] = []
    seen = set()
    for lnk in lnks[:80]:
        name = lnk.stem.lower()
        if not any(name.endswith(ext.lstrip(".")) or any(name.endswith(ext) for ext in wanted) for ext in wanted):
            # shortcut name often includes extension
            if not any(ext.lstrip(".") in name for ext in wanted):
                continue
        target = _resolve_lnk(lnk)
        if target is None:
            continue
        if target.suffix.lower() not in wanted and not any(str(target).lower().endswith(ext) for ext in wanted):
            continue
        key = str(target.resolve()).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(target)
        if len(out) >= limit:
            break
    return out


_EXE_BY_SYSTEM = {
    "nx": ("ugraf.exe", "ugs_router.exe"),
    "solidworks": ("SLDWORKS.exe", "SLDWORKS"),
    "kompas": ("KOMPAS.exe", "Kompas", "kStudy.exe"),
    "inventor": ("Inventor.exe",),
    "autocad": ("acad.exe",),
    "solidedge": ("Edge.exe", "SolidEdge.exe"),
    "catia": ("CNEXT.exe",),
}


def _registry_recent_files(system_id: str) -> list[Path]:
    try:
        import winreg
    except ImportError:
        return []
    out: list[Path] = []
    if system_id != "solidworks":
        return out
    exts = _CAD_EXTS.get(system_id, ())
    seen: set[str] = set()
    hive = winreg.HKEY_CURRENT_USER
    try:
        root = winreg.OpenKey(hive, r"Software\SolidWorks")
    except OSError:
        return out

    def consider(val: str):
        p = Path(val)
        if p.suffix.lower() not in exts:
            return
        if not p.exists() or p.name.startswith("~$"):
            return
        keyn = str(p.resolve()).lower()
        if keyn in seen:
            return
        seen.add(keyn)
        out.append(p)

    def walk(key, depth=0):
        i = 0
        while True:
            try:
                _name, val, _typ = winreg.EnumValue(key, i)
            except OSError:
                break
            i += 1
            if isinstance(val, str):
                consider(val)
        if depth >= 3:
            return
        j = 0
        while True:
            try:
                sub = winreg.EnumKey(key, j)
            except OSError:
                break
            j += 1
            try:
                sk = winreg.OpenKey(key, sub)
            except OSError:
                continue
            try:
                walk(sk, depth + 1)
            finally:
                winreg.CloseKey(sk)

    try:
        walk(root)
    finally:
        winreg.CloseKey(root)
    return out


def _search_named_file(name: str, exts: tuple[str, ...]) -> Path | None:
    want = Path(name).name
    if not want or want.startswith("~$"):
        return None
    want_l = want.lower()
    homes = [
        Path.home() / "Desktop",
        Path.home() / "Documents",
        Path.home() / "Downloads",
        Path.home() / "OneDrive",
        Path.home() / "OneDrive - Personal",
    ]
    for rec in recent_files(exts, limit=30):
        if rec.name.lower() == want_l:
            return rec
    for rec in _registry_recent_files("solidworks" if ".sld" in want_l else "nx"):
        if rec.name.lower() == want_l:
            return rec
    stem = Path(want).stem.lower()
    for root in homes:
        if not root.exists():
            continue
        try:
            for p in root.rglob(want):
                if p.is_file() and not p.name.startswith("~$"):
                    return p
        except OSError:
            continue
        for ext in exts:
            try:
                for p in root.rglob(f"{stem}{ext}"):
                    if p.is_file() and not p.name.startswith("~$"):
                        return p
            except OSError:
                continue
    return None


def _path_from_windows(system_id: str) -> Path | None:
    exes = _EXE_BY_SYSTEM.get(system_id) or ()
    pids = set(_running_pids(*exes)) if exes else None
    titles = _visible_window_titles(pids)
    exts = _CAD_EXTS.get(system_id, ())
    names: list[str] = []
    for title in titles:
        got = _path_from_title(title)
        if got is not None and got.exists() and not got.name.startswith("~$"):
            return got
        fn = _filename_from_title(title)
        if fn:
            names.append(fn)
        if got is not None and got.name:
            names.append(got.name)
    for name in names:
        found = _search_named_file(name, exts)
        if found:
            return found
    return None


def _nx_path_from_windows() -> Path | None:
    return _path_from_windows("nx")


def teamcenter_running() -> bool:
    return bool(_running_pids("teamcenter.exe", "portal.exe", "awclient.exe", "tcserver.exe"))


def nx_looks_managed() -> bool:
    """NX открыт, но в заголовке нет файла на диске — типичный режим Teamcenter."""
    pids = set(_running_pids("ugraf.exe"))
    if not pids:
        return False
    titles = _visible_window_titles(pids)
    has_file = any(_path_from_title(t) for t in titles)
    return (not has_file) and (teamcenter_running() or any("teamcenter" in t.lower() or "тc" in t.lower() for t in titles))


def active_document_path(system_id: str) -> Path | None:
    path = _com_path(system_id)
    if path:
        return path
    path = _path_from_windows(system_id)
    if path:
        return path
    if system_id == "nx":
        return _nx_path_from_windows()
    return None


def file_filter_for(system_id: str) -> list[tuple[str, str]]:
    mapping = {
        "nx": ("Siemens NX", "*.prt;*.jt;*.stp;*.step"),
        "solidworks": ("SolidWorks", "*.sldasm;*.sldprt;*.slddrw"),
        "kompas": ("КОМПАС-3D", "*.a3d;*.m3d;*.cdw"),
        "inventor": ("Inventor", "*.iam;*.ipt"),
        "teamcenter": ("Teamcenter", "*.plmxml;*.xml;*.bcz;*.csv"),
        "step": ("STEP", "*.step;*.stp"),
    }
    spec = mapping.get(system_id, ("CAD", "*.*"))
    return [spec, ("Все файлы", "*.*")]
