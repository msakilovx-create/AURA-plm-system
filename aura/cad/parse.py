"""Разбор состава: ссылки из CAD-файлов и иерархия STEP / NX."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from .systems import all_cad_extensions, classify_cad_file

_SKIP_BITS = ("~$", "preview", "thumbnail", "template", "sldworks\\data")
_CAD_EXT = (
    ".sldprt", ".sldasm", ".slddrw", ".m3d", ".a3d", ".cdw", ".spw", ".frw",
    ".ipt", ".iam", ".idw", ".catpart", ".catproduct", ".fcstd", ".par", ".psm",
    ".asm", ".prt", ".stp", ".step", ".pdf",
)
_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-я0-9][A-Za-zА-Яа-я0-9._\-]{2,160}", re.UNICODE)
_OCC_RE = re.compile(
    r"([A-Za-zА-Яа-я0-9][A-Za-zА-Яа-я0-9._\-()]{2,160})\^([A-Za-zА-Яа-я0-9._\-()]{2,160})",
    re.UNICODE,
)
_DES_RE = re.compile(
    r"(?i)(?:[A-ZА-Я]{1,8}[_-])?\d{2,}(?:[._-]\d{2,}){1,4}(?:[_-]\d{2,})?",
)


def clean_cad_name(raw: str) -> str:
    """Имя узла без NX-суффикса parent^child и без номера вхождения."""
    s = str(raw or "").strip()
    if not s:
        return ""
    s = s.replace("/", "\\")
    s = Path(s).name
    if "^" in s:
        s = s.split("^", 1)[0]
    low = s.lower()
    for ext in _CAD_EXT:
        if low.endswith(ext):
            s = s[: -len(ext)]
            break
    s = re.sub(r"\(\d+\)$", "", s)
    s = re.sub(r"<\d+>$", "", s)
    return s.strip(" ._") or str(raw or "").strip()


def looks_like_designation(name: str) -> bool:
    text = str(name or "").strip()
    if not text:
        return False
    return bool(_DES_RE.search(text.replace(" ", "")))


def _is_cad_filename(name: str) -> bool:
    low = name.lower().strip()
    if len(low) < 5 or len(low) > 160:
        return False
    if any(bit in low for bit in _SKIP_BITS):
        return False
    return any(low.endswith(ext) for ext in _CAD_EXT)


def _file_texts(path: Path, limit: int = 8_000_000) -> list[str]:
    try:
        with path.open("rb") as stream:
            data = stream.read(limit)
    except OSError:
        return []
    texts = [
        data.decode("latin-1", errors="ignore"),
        data.decode("utf-8", errors="ignore"),
        data.decode("utf-16le", errors="ignore"),
        data[1:].decode("utf-16le", errors="ignore") if len(data) > 1 else "",
        data.decode("utf-16be", errors="ignore"),
        data[1:].decode("utf-16be", errors="ignore") if len(data) > 1 else "",
    ]
    return [t.replace("\x00", " ") for t in texts if t]


def extract_referenced_names(path: Path, texts: list[str] | None = None) -> Counter:
    """Имена файлов, на которые ссылается сборка (без пути)."""
    counts: Counter = Counter()
    texts = _file_texts(path) if texts is None else texts
    if not texts:
        return counts
    self_name = path.name.lower()
    best: Counter = Counter()
    for text in texts:
        local: Counter = Counter()
        for match in _TOKEN_RE.finditer(text):
            token = match[0]
            name = Path(token.replace("\\", "/")).name
            if not _is_cad_filename(name):
                continue
            if name.lower() == self_name:
                continue
            local[name] += 1
        if len(local) > len(best):
            best = local
    counts.update(best)
    return counts


def extract_nx_occurrences(path: Path, texts: list[str] | None = None) -> Counter:
    """Дети NX-сборки из строк вида child^parent."""
    counts: Counter = Counter()
    texts = _file_texts(path) if texts is None else texts
    if not texts:
        return counts
    self_stem = path.stem.lower()
    self_keys = {self_stem, path.name.lower(), clean_cad_name(path.stem).lower()}
    best: Counter = Counter()
    for text in texts:
        local: Counter = Counter()
        for match in _OCC_RE.finditer(text):
            child, parent = match.groups()
            child_name = child.strip()
            if not child_name:
                continue
            cl = child_name.lower()
            if cl == self_stem or cl == path.name.lower():
                continue
            pl = parent.lower()
            if not any(k and (k in pl or pl in k) for k in self_keys if k):
                continue
            local[child_name] += 1
        if sum(local.values()) > sum(best.values()):
            best = local
    counts.update(best)
    return counts


def extract_indexed_refs(path: Path, index: dict[str, Path], texts: list[str] | None = None) -> Counter:
    """Ссылки на файлы из индекса по имени/stem внутри сборки."""
    counts: Counter = Counter()
    texts = _file_texts(path) if texts is None else texts
    if not texts or not index:
        return counts
    blob = max(texts, key=len)
    self_stem = path.stem.lower()
    candidates: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for key, fpath in index.items():
        stem = Path(key).stem
        if len(stem) < 5:
            continue
        low = stem.lower()
        if low == self_stem or low in seen:
            continue
        seen.add(low)
        candidates.append((stem, fpath))
    candidates.sort(key=lambda x: len(x[0]), reverse=True)
    used_spans: list[tuple[int, int]] = []
    for stem, fpath in candidates:
        pattern = re.compile(re.escape(stem), re.IGNORECASE)
        hits = 0
        for m in pattern.finditer(blob):
            span = m.span()
            if any(span[0] < b and span[1] > a for a, b in used_spans):
                continue
            hits += 1
            used_spans.append(span)
        if hits:
            counts[fpath.name] += hits
    return counts


def index_files(root: Path) -> dict[str, Path]:
    index: dict[str, Path] = {}
    if not root.exists():
        return index
    exts = all_cad_extensions()
    if root.is_file():
        scan_root = root.parent
        files = [p for p in scan_root.rglob("*") if p.is_file()] if scan_root.exists() else [root]
        if root not in files:
            files.append(root)
    else:
        files = [p for p in root.rglob("*") if p.is_file()]
    for p in files:
        if p.suffix.lower() not in exts and not _versioned(p):
            continue
        index.setdefault(p.name.lower(), p)
        index.setdefault(p.stem.lower(), p)
        cleaned = clean_cad_name(p.stem).lower()
        if cleaned:
            index.setdefault(cleaned, p)
    return index


def _versioned(path: Path) -> bool:
    name = path.name.lower()
    return bool(re.search(r"\.(prt|asm|drw)\.\d+$", name))


def resolve_ref(name: str, index: dict[str, Path], folder: Path) -> Path | None:
    raw = str(name or "").strip()
    if not raw:
        return None
    parsed = Path(raw.replace("\\", "/"))
    explicit = parsed if parsed.is_absolute() else folder / parsed
    if explicit.is_file():
        return explicit
    direct = folder / parsed.name
    if direct.is_file():
        return direct
    key = parsed.name.lower()
    if key in index:
        return index[key]
    stem = Path(key).stem.lower()
    if stem in index:
        return index[stem]
    cleaned = clean_cad_name(raw).lower()
    if cleaned in index:
        return index[cleaned]
    for extra in (".prt", ".sldprt", ".sldasm", ".stp", ".step"):
        cand = cleaned + extra
        if cand in index:
            return index[cand]
    if cleaned:
        for extra in (".prt", ".sldprt", ".sldasm", ".stp", ".step", ""):
            hit = folder / f"{cleaned}{extra}"
            if hit.exists():
                return hit
    return None


def child_counts_for(path: Path, index: dict[str, Path] | None = None) -> Counter:
    """Дети файла сборки: NX-вхождения, имена файлов, индекс папки."""
    if path.suffix.lower() in {".stp", ".step", ".p21"}:
        step = parse_step_tree(path)
        return Counter(step["children"]) if step else Counter()
    texts = _file_texts(path)
    counts = extract_nx_occurrences(path, texts)
    if counts:
        return counts
    counts = extract_referenced_names(path, texts)
    if counts:
        return counts
    if index:
        return extract_indexed_refs(path, index, texts)
    return counts


_STEP_TOKENS = re.compile(r"/\*|\*/|'|;")
_STEP_RECORD = re.compile(
    r"^\s*#(\d+)\s*=\s*(PRODUCT|PRODUCT_DEFINITION_FORMATION(?:_WITH_SPECIFIED_SOURCE)?|"
    r"PRODUCT_DEFINITION|NEXT_ASSEMBLY_USAGE_OCCURRENCE|MATERIAL)\s*\(",
    re.IGNORECASE,
)
_STEP_ARGUMENT = re.compile(r"'((?:[^']|'')*)'|#(\d+)")


def _step_records(stream):
    parts = []
    quoted = comment = False
    tail = ""
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk and not tail:
            break
        text = tail + chunk
        tail = text[-1:] if chunk and text[-1:] in {"/", "*"} else ""
        if tail:
            text = text[:-1]
        start = 0
        for match in _STEP_TOKENS.finditer(text):
            token = match.group()
            if comment:
                if token == "*/":
                    start = match.end()
                    comment = False
            elif token == "'":
                quoted = not quoted
            elif not quoted and token == "/*":
                parts.append(text[start:match.start()])
                comment = True
            elif not quoted and token == ";":
                parts.append(text[start:match.start()])
                yield "".join(parts)
                parts.clear()
                start = match.end()
        if not comment:
            parts.append(text[start:])


def parse_step_tree(path: Path) -> dict | None:
    """Read STEP product occurrences without retaining geometry records."""
    products, formations, definitions = {}, {}, {}
    usages = []
    materials = []
    try:
        with path.open(encoding="utf-8", errors="ignore") as stream:
            for statement in _step_records(stream):
                record = _STEP_RECORD.match(statement)
                if not record:
                    continue
                key, kind = record.group(1), record.group(2).upper()
                arguments = list(_STEP_ARGUMENT.finditer(statement, record.end()))
                strings = [arg[1].replace("''", "'") for arg in arguments if arg[1] is not None]
                refs = [arg[2] for arg in arguments if arg[2] is not None]
                if kind == "PRODUCT" and len(strings) >= 2:
                    code, name = strings[:2]
                    products[key] = {"id": key, "name": (name or code).strip() or f"PRODUCT_{key}", "ident": code}
                elif kind.startswith("PRODUCT_DEFINITION_FORMATION") and refs:
                    formations[key] = refs[0]
                elif kind == "PRODUCT_DEFINITION" and refs:
                    definitions[key] = refs[0]
                elif kind == "NEXT_ASSEMBLY_USAGE_OCCURRENCE" and len(refs) >= 2:
                    usages.append((refs[0], refs[1]))
                elif kind == "MATERIAL" and strings and strings[0] not in materials:
                    materials.append(strings[0])
    except OSError:
        return None
    if not products:
        return None

    def product_id(ref):
        formation = definitions.get(ref, ref)
        return formations.get(formation, formation)

    graph, child_refs = {}, set()
    if usages:
        for parent, child in usages:
            for ref in (parent, child):
                if ref in graph:
                    continue
                product = products.get(product_id(ref))
                if product is None:
                    raise ValueError(f"STEP: отсутствует описание компонента #{ref}.")
                graph[ref] = dict(product, children=Counter())
            graph[parent]["children"][child] += 1
            child_refs.add(child)
        roots = [ref for ref in graph if ref not in child_refs]
        if not roots:
            raise ValueError("STEP: циклические ссылки в структуре сборки.")
        represented = {entry["id"] for entry in graph.values()}
        for key, product in products.items():
            if key not in represented:
                graph[key] = dict(product, children=Counter())
                roots.append(key)
    else:
        graph = {key: dict(product, children=Counter()) for key, product in products.items()}
        roots = list(graph)
    root = graph[roots[0]]
    counts = Counter()
    for ref, qty in root["children"].items():
        counts[graph[ref]["name"]] += qty
    if not usages:
        counts.update(graph[ref]["name"] for ref in roots[1:])
    return {
        "name": root["name"], "ident": root["ident"], "file": path,
        "kind": "assembly" if usages or len(roots) > 1 else "part",
        "children": counts, "graph": graph, "roots": roots,
        "material": materials[0] if materials else "",
        "products": list(products.values()), "materials": materials,
    }


def list_cad_files(root: Path) -> list[Path]:
    if root.is_file():
        return [root]
    files = []
    for p in sorted(root.rglob("*")):
        if not p.is_file():
            continue
        _sys, kind = classify_cad_file(p)
        if kind in {"part", "assembly", "drawing"} or p.suffix.lower() in {".stp", ".step", ".pdf"}:
            files.append(p)
    return files
