"""Assembly specifications and division diagrams, shared screen/print geometry.

Dimensions are millimetres. Sources: GOST R 2.106-2019 (forms 1/1a),
GOST R 2.104-2023 (title blocks), GOST R 2.711-2023 (division diagrams).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html import escape
import math
from pathlib import Path
import textwrap

SECTIONS = ("Документация", "Комплексы", "Сборочные единицы", "Детали",
            "Стандартные изделия", "Прочие изделия", "Материалы", "Комплекты")
COLUMNS = ("Формат", "Зона", "Поз.", "Обозначение", "Наименование", "Кол.", "Примечание")
WIDTHS = (6, 6, 8, 70, 63, 10, 22)
KEYS = ("format", "zone", "position", "designation", "name", "quantity", "note")
# GOST type A's cap-height is approximately 0.687 em. Geometry uses
# nominal letter height, not CSS em size (important for the 3.5 mm minimum).
FONT_CAP_RATIO = .687


def children(node):
    return [("assembly", n) for n in node.get("assemblies", [])] + [("part", n) for n in node.get("parts", [])]


def section_for(node, kind):
    explicit = node.get("specData", {}).get("section")
    if explicit in SECTIONS:
        return explicit
    value = str(node.get("productType") or "").lower()
    for needle, section in (("документ", SECTIONS[0]), ("комплекс", SECTIONS[1]),
                            ("стандарт", SECTIONS[4]), ("нормализ", SECTIONS[4]),
                            ("покуп", SECTIONS[5]), ("проч", SECTIONS[5]),
                            ("материал", SECTIONS[6]), ("комплект", SECTIONS[7])):
        if needle in value:
            return section
    return SECTIONS[2] if kind == "assembly" else SECTIONS[3]


def specification_rows(assembly):
    """Immediate BOM only: quantities are per parent, never multiplied by ancestors."""
    items = children(assembly)
    items.sort(key=lambda pair: (SECTIONS.index(section_for(pair[1], pair[0])),
                                pair[1].get("navOrder", 0), pair[1].get("name", "")))
    rows = []
    position = 0
    for kind, node in items:
        section = section_for(node, kind)
        overrides = node.get("specData", {})
        uses_position = section not in (SECTIONS[0], SECTIONS[7])
        if uses_position:
            position += 1
        des = str(node.get("designation") or "")
        name = str(node.get("name") or "")
        if section in (SECTIONS[4], SECTIONS[5]):
            if des and des not in name:
                name += " " + des
            des = ""
        if section == SECTIONS[6]:
            name = str(node.get("material") or name)
            des = ""
        row = dict(zip(KEYS, ("", "", str(node.get("specPos") or position) if uses_position else "",
                              des, name, "" if section == SECTIONS[0] else str(node.get("qty", 1)), "")))
        row.update({key: str(overrides[key]) for key in KEYS if key in overrides})
        row.update(section=section, nodeId=node["id"], kind=kind)
        rows.append(row)
    return rows


def validate_specification(assembly):
    warnings = []
    if not assembly.get("designation"):
        warnings.append("Не заполнено обозначение сборки.")
    used = set()
    for row in specification_rows(assembly):
        label = row["name"] or "Без наименования"
        pos = row["position"]
        if pos:
            if not pos.isdigit() or int(pos) < 1:
                warnings.append(f"{label}: позиция должна быть положительным целым числом.")
            if pos in used:
                warnings.append(f"Повтор номера позиции {pos}.")
            used.add(pos)
        if row["section"] in (SECTIONS[1], SECTIONS[2], SECTIONS[3], SECTIONS[7]) and not row["designation"] and row["format"] != "БЧ":
            warnings.append(f"{label}: нет обозначения; БЧ задаётся явно для детали без чертежа.")
        if not row["name"]:
            warnings.append("Есть строка без наименования.")
        if row["section"] == SECTIONS[0] and not row["quantity"]:
            continue
        try:
            q = float(row["quantity"].replace(",", "."))
            if not math.isfinite(q) or q <= 0:
                raise ValueError()
        except ValueError:
            warnings.append(f"{label}: неверное количество.")
    return warnings


def physical_rows(assembly):
    rows = []
    section = None
    for row in specification_rows(assembly):
        if row["section"] != section:
            if section is not None:
                rows.append({})
            section = row["section"]
            rows.append({"heading": section})
        # Conservative wrapping, including unbroken CAD identifiers. A continuation
        # never repeats the quantity or position.
        lines = {key: textwrap.wrap(row[key], width=max(2, int((width - 1) / 2.1)),
                                   replace_whitespace=True, break_long_words=True) or [""]
                 for key, width in zip(KEYS, WIDTHS)}
        for index in range(max(map(len, lines.values()))):
            line = {key: value[index] if index < len(value) else "" for key, value in lines.items()}
            if index:
                for key in ("format", "zone", "position", "quantity"):
                    line[key] = ""
            rows.append(line)
    return rows


def paginate(rows):
    pending = list(rows)
    pages = []
    while pending or not pages:
        limit = 29 if not pages else 32
        page, pending = pending[:limit], pending[limit:]
        if pending and page and "heading" in page[-1]:
            pending.insert(0, page.pop())
        page.extend({} for _ in range(limit - len(page)))
        pages.append(page)
    return pages


@dataclass
class Page:
    width: float = 210
    height: float = 297
    shapes: list = field(default_factory=list)
    hits: list = field(default_factory=list)
    routes: list = field(default_factory=list)
    arrows: list = field(default_factory=list)

    def line(self, x1, y1, x2, y2, thick=.25):
        self.shapes.append(("line", (x1, y1, x2, y2, thick)))

    def rect(self, x, y, w, h, thick=.5):
        self.line(x, y, x+w, y, thick); self.line(x+w, y, x+w, y+h, thick)
        self.line(x+w, y+h, x, y+h, thick); self.line(x, y+h, x, y, thick)

    def text(self, x, y, value, size=3.5, anchor="middle"):
        self.shapes.append(("text", (x, y, str(value), size, anchor)))

    def vertical_text(self, x, y, value, size=3.5):
        self.shapes.append(("vtext", (x, y, str(value), size, "middle")))

    def arrow(self,x,y,dx,dy):
        """Open arrowhead; direction follows the element-to-parent flow."""
        marker=(x,y,dx,dy)
        if marker in self.arrows:return
        self.arrows.append(marker)
        for side in (-1,1):
            self.line(x,y,x-dx*2.5-dy*side*1.2,y-dy*2.5+dx*side*1.2)

    def svg(self):
        out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.width}mm" height="{self.height}mm" viewBox="0 0 {self.width} {self.height}">', '<rect width="100%" height="100%" fill="white"/>']
        for kind, args in self.shapes:
            if kind == "line":
                x1, y1, x2, y2, thick = args
                out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="black" stroke-width="{thick}"/>')
            else:
                x, y, value, size, anchor = args
                rotation = f' transform="rotate(-90 {x} {y})"' if kind == "vtext" else ""
                out.append(f'<text x="{x}" y="{y}" font-family="GOST type A,Courier New,monospace" font-size="{size/FONT_CAP_RATIO}" text-anchor="{anchor}"{rotation}>{escape(value)}</text>')
        out.append('</svg>')
        return ''.join(out)


def title_block(page, owner, number, total, *, scheme=False):
    """Forms 2/2a for text documents; form 1 for a graphic document."""
    height = 55 if scheme else (40 if number == 1 else 15)
    x, y, w = page.width-190, page.height-5-height, 185
    info = owner.get("documentData", {})
    designation = info.get("schemeDesignation") if scheme else owner.get("designation")
    designation = designation or ((owner.get("designation") or owner.get("code") or "") + ("Е1" if scheme else ""))
    page.rect(x, y, w, height)
    if not scheme and number > 1:
        offsets = (0, 7, 17, 40, 55, 65, 175, 185)
        for offset in offsets[1:-1]: page.line(x+offset, y, x+offset, y+15)
        for offset, label in zip(offsets, ("Изм.", "Лист", "№ докум.", "Подп.", "Дата")):
            page.text(x+offset+1, y+4, label, 2.1, "start")
        page.text(x+120, y+9, designation, 5)
        page.text(x+180, y+5, "Лист", 2.5); page.text(x+180, y+11, number)
        return
    # The signature/change field is 65 mm wide in every form.
    page.line(x+7,y,x+7,y+10)
    for offset in (17, 40, 55, 65): page.line(x+offset, y, x+offset, y+height)
    for dy in range(5, int(height), 5): page.line(x, y+dy, x+65, y+dy)
    for offset, label in zip((0,7,17,40,55), ("Изм.", "Лист", "№ докум.", "Подп.", "Дата")):
        page.text(x+offset+1, y+4, label, 2, "start")
    fields = (("Разраб.", "drawnBy"), ("Пров.", "checkedBy"), ("Т.контр.", "techCheckedBy"),
              ("Н.контр.", "normCheckedBy"), ("Утв.", "approvedBy"))
    for index, (label, key) in enumerate(fields):
        yy = y+height-25+index*5
        page.text(x+1, yy+3.6, label, 2.5, "start")
        page.text(x+18, yy+3.6, info.get(key, owner.get(key, "")), 2.8, "start")
    page.line(x+65, y+15, x+185, y+15)
    page.text(x+125, y+10, designation, 5)
    page.line(x+135, y+15, x+135, y+height)
    page.line(x+135, y+25, x+185, y+25)
    for offset in (150,167): page.line(x+offset, y+15, x+offset, y+25)
    for xx, label, value in ((142.5,"Лит.",info.get("letter","")), (158.5,"Лист",number), (176,"Листов",total)):
        page.text(x+xx,y+18.5,label,2.5); page.text(x+xx,y+23.5,value,3)
    name_lines=textwrap.wrap(info.get("documentName") or owner.get("name") or "",29)
    if len(name_lines)>3:
        raise ValueError("Наименование не помещается в штамп. Задайте краткое наименование в реквизитах документа.")
    for index, line in enumerate(name_lines):
        page.text(x+100,y+22+index*4.5,line,3.5)
    if scheme: page.text(x+100,y+height-5,"Схема деления",3.5)
    for index, line in enumerate(textwrap.wrap(info.get("organization", ""), 21)[:2]):
        page.text(x+160,y+32+index*4,line,3)


def specification_pages(assembly):
    groups = paginate(physical_rows(assembly))
    result = []
    for number, rows in enumerate(groups, 1):
        page = Page()
        bottom = 252 if number == 1 else 277
        page.rect(20,5,185,287)
        xs = [20]
        for width in WIDTHS: xs.append(xs[-1]+width)
        for x in xs[1:-1]: page.line(x,5,x,bottom)
        page.line(20,20,205,20,.5)
        for index, label in enumerate(COLUMNS):
            if index in (0,1,2,5):
                page.vertical_text((xs[index]+xs[index+1])/2+1,12.5,label,3.5)
            else: page.text((xs[index]+xs[index+1])/2,14,label,3.5)
        row_height = (bottom-20)/len(rows)
        for index, row in enumerate(rows):
            yy = 20+index*row_height
            page.line(20,yy+row_height,205,yy+row_height)
            if "heading" in row:
                page.text(xs[4]+WIDTHS[4]/2,yy+5.3,row["heading"],3.5)
                half=len(row["heading"])*2.1/2
                center=xs[4]+WIDTHS[4]/2
                page.line(center-half,yy+6,center+half,yy+6)
            else:
                for col, key in enumerate(KEYS):
                    if col in (3,4,6): page.text(xs[col]+1,yy+5.3,row.get(key,""),3.5,"start")
                    else: page.text((xs[col]+xs[col+1])/2,yy+5.3,row.get(key,""),3.5)
        title_block(page,assembly,number,len(groups))
        result.append(page)
    return result


def development_class(node):
    value = node.get("documentData", {}).get("developmentClass")
    if value in ("new", "borrowed", "cooperative", "purchased"):
        return value
    value = str(node.get("productType") or "").lower()
    if "заимств" in value: return "borrowed"
    if "коопер" in value: return "cooperative"
    if "покуп" in value: return "purchased"
    return "new"


def scheme_box(page, node, x, y, width=76, height=None):
    fields = scheme_fields(node, width)
    height = height or sum(max(6,len(lines)*4.5+3) for lines in fields)
    category = development_class(node)
    # Appendix A: single/double rectangle or single/double parallelogram.
    if category in ("borrowed","cooperative"):
        def contour(inset,thick):
            points=((x+6+inset,y+inset),(x+width-inset,y+inset),
                    (x+width-6-inset,y+height-inset),(x+inset,y+height-inset))
            for first,second in zip(points,points[1:]+points[:1]): page.line(*first,*second,thick)
        contour(0,.5)
        if category=="cooperative": contour(1.5,.25)
    else:
        page.rect(x,y,width,height)
        if category == "purchased": page.rect(x+1.5,y+1.5,width-3,height-3,.25)
    cursor=y
    for index,lines in enumerate(fields):
        row_height=max(6,len(lines)*4.5+3)
        for line_index,line in enumerate(lines):
            page.text(x+width/2,cursor+4.5+line_index*4.5,line,3.5)
        cursor+=row_height
        if index<len(fields)-1:
            inset=6 if category in ("borrowed","cooperative") else 0
            page.line(x+inset,cursor,x+width-inset,cursor,.25)
    page.hits.append((x,y,width,height,node.get("id")))
    return height


def scheme_fields(node, width=76):
    info=node.get("documentData",{})
    values=[node.get("designation") or node.get("code") or "—",node.get("name") or "—"]
    if info.get("index"): values.append(info["index"])
    if info.get("organization"): values.append(info["organization"])
    if info.get("supplier"): values.append(info["supplier"])
    values.append("Количество: "+str(node.get("qty",1)))
    return [textwrap.wrap(str(value),max(8,int((width-14)/2.1))) or [""] for value in values]


def scheme_pages(owner):
    from .scheme_layout import build_scheme
    return build_scheme(owner)


def export_html(owner, mode, path):
    pages = specification_pages(owner) if mode=="spec" else scheme_pages(owner)
    size = "A4 portrait" if mode=="spec" else f"{pages[0].width}mm {pages[0].height}mm"
    title = ("Спецификация" if mode=="spec" else "Схема деления")+": "+owner.get("name","")
    body = ''.join('<section>'+page.svg()+'</section>' for page in pages)
    text = f'''<!doctype html><html lang="ru"><meta charset="utf-8"><title>{escape(title)}</title>
<style>@page{{size:{size};margin:0}} body{{margin:0;background:#ccc}} section{{width:max-content;margin:15px auto;background:white;break-after:page}} section:last-child{{break-after:auto}}svg{{display:block}} nav{{padding:12px;font:14px Arial;background:white}}@media print{{body{{background:white}}nav{{display:none}}section{{margin:0}}}}</style>
<nav><button onclick="window.print()">Печать / сохранить PDF</button> Масштаб 100%; поля отсутствуют; колонтитулы браузера отключены.</nav>{body}</html>'''
    Path(path).write_text(text,encoding="utf-8")
    return Path(path)
