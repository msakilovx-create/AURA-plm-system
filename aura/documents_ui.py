"""Specification editor and division diagram tabs for the desktop application."""
from __future__ import annotations

import os
import math
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, font

from .documents import (COLUMNS, KEYS, SECTIONS, FONT_CAP_RATIO, children, development_class,
                        export_html, scheme_pages, specification_pages,
                        specification_rows, validate_specification)


class DocumentPanel(ttk.Frame):
    def __init__(self, parent, app, mode):
        super().__init__(parent)
        self.app, self.mode, self.node, self.kind = app, mode, None, None
        self.pages, self.number = [], 0
        self._needs_refresh=True
        if isinstance(parent,ttk.Notebook):
            parent.bind("<<NotebookTabChanged>>",self._on_tab_selected,add="+")
        self.font_family="GOST type A" if "GOST type A" in font.families(self) else "Courier New"
        bar=ttk.Frame(self); bar.pack(fill="x",padx=6,pady=6)
        ttk.Button(bar,text="Обновить",command=self.refresh).pack(side="left")
        ttk.Button(bar,text="Реквизиты",command=self.edit_stamp).pack(side="left",padx=4)
        ttk.Button(bar,text="Печать / PDF…",command=self.export).pack(side="left")
        if mode=="scheme":
            ttk.Button(bar,text="К родителю",command=self.go_parent).pack(side="left",padx=4)
        else:
            ttk.Button(bar,text="Нумерация",command=self.renumber).pack(side="left",padx=4)
        self.hint=ttk.Label(self,wraplength=720,justify="left")
        self.hint.pack(fill="x",padx=8,pady=4)
        self.warning=ttk.Label(self,wraplength=720,foreground="#9A3412",justify="left")
        self.warning.pack(fill="x",padx=8)
        area=self
        if mode=="spec":
            tabs=ttk.Notebook(self); tabs.pack(fill="both",expand=True)
            rows=ttk.Frame(tabs); area=ttk.Frame(tabs)
            tabs.add(rows,text="Строки (двойной щелчок — изменить)")
            tabs.add(area,text="Листы А4")
            self.table=ttk.Treeview(rows,columns=("section",)+KEYS,show="headings",selectmode="browse")
            for key,label in zip(("section",)+KEYS,("Раздел",)+COLUMNS):
                self.table.heading(key,text=label)
                self.table.column(key,width=160 if key in ("name","designation","section") else 65,stretch=False)
            sy=ttk.Scrollbar(rows,orient="vertical",command=self.table.yview)
            sx=ttk.Scrollbar(rows,orient="horizontal",command=self.table.xview)
            self.table.configure(yscrollcommand=sy.set,xscrollcommand=sx.set)
            rows.rowconfigure(0,weight=1); rows.columnconfigure(0,weight=1)
            self.table.grid(row=0,column=0,sticky="nsew"); sy.grid(row=0,column=1,sticky="ns"); sx.grid(row=1,column=0,sticky="ew")
            self.table.bind("<Double-1>",lambda _e:self.edit_row())
        navigation=ttk.Frame(area); navigation.pack(fill="x",padx=6,pady=4)
        ttk.Button(navigation,text="◀",command=lambda:self.turn(-1)).pack(side="left")
        self.counter=ttk.Label(navigation,text="—"); self.counter.pack(side="left",padx=8)
        ttk.Button(navigation,text="▶",command=lambda:self.turn(1)).pack(side="left")
        self.zoom=tk.StringVar(value="Вписать" if mode=="scheme" else "100%")
        scale=ttk.Combobox(navigation,textvariable=self.zoom,values=("Вписать","50%","75%","100%","125%","150%","200%"),width=9,state="readonly")
        scale.pack(side="left",padx=10); scale.bind("<<ComboboxSelected>>",lambda _e:self.paint())
        wrap=ttk.Frame(area); wrap.pack(fill="both",expand=True)
        self.canvas=tk.Canvas(wrap,bg="#D4D8DE",highlightthickness=0)
        sy=ttk.Scrollbar(wrap,orient="vertical",command=self.canvas.yview)
        sx=ttk.Scrollbar(wrap,orient="horizontal",command=self.canvas.xview)
        self.canvas.configure(xscrollcommand=sx.set,yscrollcommand=sy.set)
        wrap.columnconfigure(0,weight=1); wrap.rowconfigure(0,weight=1)
        self.canvas.grid(row=0,column=0,sticky="nsew"); sy.grid(row=0,column=1,sticky="ns"); sx.grid(row=1,column=0,sticky="ew")
        self.canvas.bind("<Double-1>",self.open_component)
        self.canvas.bind("<Configure>",lambda _e:self.paint() if self.zoom.get()=="Вписать" else None)

    def set_node(self,kind,node):
        if node is not self.node: self.number=0
        self.kind,self.node=kind,node
        self._needs_refresh=True
        parent=self.master
        if not isinstance(parent,ttk.Notebook) or parent.select()==str(self):
            self.refresh()
        else:
            # Release the previous assembly's potentially large vector layout.
            self.pages=[]

    def _on_tab_selected(self,_event=None):
        if self.master.select()==str(self) and self._needs_refresh:
            self.refresh()

    def refresh(self):
        self._needs_refresh=False
        self.pages=[]
        if self.mode=="spec": self.table.delete(*self.table.get_children())
        supported=self.node and (self.kind=="assembly" or (self.mode=="scheme" and self.kind=="project"))
        if not supported:
            self.hint.configure(text="Выберите сборку." if self.mode=="spec" else "Выберите проект или сборку.")
            self.warning.configure(text=""); self.paint(); return
        try:
            if self.mode=="spec":
                self.hint.configure(text="ГОСТ Р 2.106-2019 · формы 1 / 1а · только непосредственный состав выбранной сборки.")
                for row in specification_rows(self.node):
                    self.table.insert("","end",iid=row["nodeId"],values=(row["section"],)+tuple(row[key] for key in KEYS))
                warnings=validate_specification(self.node)
                self.pages=specification_pages(self.node)
            else:
                self.hint.configure(text="Е1 · вся иерархия на одном листе, в несколько рядов · двойной щелчок — выбрать узел.")
                warnings=[]
                if len(children(self.node))<2: warnings.append("Для схемы деления требуется не менее двух составных частей (§4.6).")
                if not (self.node.get("designation") or self.node.get("code")): warnings.append("Не заполнено обозначение изделия.")
                if development_class(self.node) in ("purchased","borrowed"): warnings.append("Покупное / заимствованное изделие дальше не делится (§4.8).")
                self.pages=scheme_pages(self.node)
            self.warning.configure(text="\n".join(warnings[:3])+(f"\nЕщё замечаний: {len(warnings)-3}" if len(warnings)>3 else ""))
        except Exception as exc:
            self.warning.configure(text=str(exc))
        self.number=min(self.number,max(0,len(self.pages)-1)); self.paint()

    def turn(self,delta):
        self.number=max(0,min(len(self.pages)-1,self.number+delta)); self.paint()

    def paint(self):
        c=self.canvas; c.delete("all")
        self.counter.configure(text=f"Лист {self.number+1} / {len(self.pages)}" if self.pages else "—")
        if not self.pages: return
        p=self.pages[self.number]
        if self.zoom.get()=="Вписать":
            factor=max(.1,min(max(100,c.winfo_width()-20)/p.width,max(100,c.winfo_height()-20)/p.height))
        else:factor=2*int(self.zoom.get().rstrip("%"))/100
        self._paint_factor=factor
        c.create_rectangle(8,8,8+p.width*factor,8+p.height*factor,fill="white",outline="white")
        for kind,args in p.shapes:
            if kind=="line":
                x1,y1,x2,y2,width=args
                c.create_line(8+x1*factor,8+y1*factor,8+x2*factor,8+y2*factor,width=max(.5,width*factor),fill="black")
            else:
                x,y,value,size,anchor=args
                c.create_text(8+x*factor,8+(y-size*.36)*factor,text=value,fill="black",font=(self.font_family,-max(4,round(size*factor/FONT_CAP_RATIO))),angle=90 if kind=="vtext" else 0,anchor="w" if anchor=="start" else ("e" if anchor=="end" else "center"))
        c.configure(scrollregion=(0,0,p.width*factor+16,p.height*factor+16))

    def edit_row(self):
        if not self.app.require_edit(): return
        selected=self.table.selection()
        if not selected or not self.node: return
        node=next((n for _kind,n in children(self.node) if n["id"]==selected[0]),None)
        if node is None: return
        row=next(r for r in specification_rows(self.node) if r["nodeId"]==selected[0])
        fields=[("section","Раздел")]+list(zip(KEYS,COLUMNS))
        self.dialog("Строка спецификации",row,fields,lambda values:self.save_row(node,values))

    def save_row(self,node,values):
        if not self.app.require_edit(): return
        quantity=values["quantity"]
        if quantity:
            try:
                q=float(quantity.replace(",","."))
                if q<=0 or not math.isfinite(q): raise ValueError()
            except ValueError: raise ValueError("Количество должно быть положительным числом.")
        if values["position"] and (not values["position"].isdigit() or int(values["position"])<1):
            raise ValueError("Позиция должна быть положительным целым числом.")
        node["specData"]=values; self.app.mark_dirty(); self.refresh()

    def dialog(self,title,initial,fields,save):
        if not self.app.require_edit(): return
        win=tk.Toplevel(self); win.title(title); win.transient(self.app.root)
        variables={}
        for index,(key,label) in enumerate(fields):
            ttk.Label(win,text=label).grid(row=index,column=0,sticky="w",padx=10,pady=4)
            var=tk.StringVar(value=initial.get(key,"")); variables[key]=var
            if key=="section": control=ttk.Combobox(win,textvariable=var,values=SECTIONS,state="readonly",width=48)
            elif key=="developmentClass": control=ttk.Combobox(win,textvariable=var,values=("new","borrowed","cooperative","purchased"),state="readonly",width=48)
            else: control=ttk.Entry(win,textvariable=var,width=51)
            control.grid(row=index,column=1,padx=10,pady=4,sticky="ew")
        def apply():
            if not self.app.require_edit(): return
            try: save({key:var.get().strip() for key,var in variables.items()})
            except ValueError as exc: messagebox.showerror(title,str(exc),parent=win); return
            win.destroy()
        ttk.Button(win,text="Сохранить",command=apply).grid(row=len(fields),column=1,sticky="e",padx=10,pady=10)

    def edit_stamp(self):
        if not self.app.require_edit(): return
        if not self.node: return
        fields=(("documentName","Краткое наименование в штампе"),("organization","Организация-разработчик"),("supplier","Поставщик / изготовитель"),("drawnBy","Разработал"),("checkedBy","Проверил"),
                ("techCheckedBy","Техконтроль"),("normCheckedBy","Нормоконтроль"),("approvedBy","Утвердил"),
                ("letter","Литера"),("index","Индекс"),("schemeDesignation","Обозначение схемы Е1"),
                ("developmentClass","Разработка: new / borrowed / cooperative / purchased"))
        initial=dict(self.node.get("documentData",{})); initial.setdefault("developmentClass",development_class(self.node))
        for key in ("drawnBy","checkedBy"): initial.setdefault(key,self.node.get(key,""))
        def save(values):
            self.node["documentData"]=values; self.app.mark_dirty(); self.refresh()
        self.dialog("Реквизиты документа",initial,fields,save)

    def renumber(self):
        if not self.app.require_edit(): return
        if not self.node or self.kind!="assembly": return
        count=0
        for row in specification_rows(self.node):
            pos=""
            if row["section"] not in (SECTIONS[0],SECTIONS[7]): count+=1; pos=str(count)
            node=next(n for _kind,n in children(self.node) if n["id"]==row["nodeId"])
            node.setdefault("specData",{})["position"]=pos
        self.app.mark_dirty(); self.refresh()

    def open_component(self,event):
        if self.mode!="scheme" or not self.node: return
        factor=getattr(self,"_paint_factor",2)
        x=(self.canvas.canvasx(event.x)-8)/factor; y=(self.canvas.canvasy(event.y)-8)/factor
        if not self.pages:return
        for xx,yy,w,h,iid in self.pages[self.number].hits:
            if xx<=x<=xx+w and yy<=y<=yy+h:
                self.select_node(iid); return

    def select_node(self,iid):
        if self.app.tree.exists(iid):
            self.app.tree.selection_set(iid); self.app.tree.see(iid); self.app.on_tree_select()

    def go_parent(self):
        if self.node and self.app.tree.exists(self.node["id"]): self.select_node(self.app.tree.parent(self.node["id"]))

    def export(self):
        if not self.node or not self.pages: return
        path=filedialog.asksaveasfilename(parent=self,defaultextension=".html",filetypes=[("Печатный документ HTML","*.html")],initialfile="specification.html" if self.mode=="spec" else "division-scheme.html")
        if not path: return
        try:
            export_html(self.node,self.mode,Path(path)); os.startfile(path)
        except Exception as exc: messagebox.showerror("Экспорт документа",str(exc),parent=self)
