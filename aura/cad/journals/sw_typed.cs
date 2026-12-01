using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.ComTypes;
using System.Text;
using SolidWorks.Interop.sldworks;

public static class AuraSolidWorksReader {
    public static void CreatePart(object application, string path, IDictionary properties) {
        var app = (ISldWorks)application;
        app.Visible = true;
        string template = app.GetDocumentTemplate(1, "", 0, 0.0, 0.0);
        if (String.IsNullOrEmpty(template))
            throw new InvalidOperationException("Set a default part template in SOLIDWORKS.");
        if (File.Exists(path)) throw new IOException("File already exists: " + path);
        var doc = app.NewDocument(template, 0, 0.0, 0.0) as IModelDoc2;
        if (doc == null) throw new InvalidOperationException("SOLIDWORKS did not create a part.");
        var manager = doc.Extension.get_CustomPropertyManager("");
        foreach (DictionaryEntry property in properties) {
            int result = manager.Add3((string)property.Key, 30, (string)property.Value, 2);
            if (result != 0) throw new InvalidOperationException("Cannot save property " + property.Key + ": " + result);
        }
        int errors = 0, warnings = 0;
        if (!doc.Extension.SaveAs(path, 0, 1, null, ref errors, ref warnings) || errors != 0)
            throw new IOException("SOLIDWORKS SaveAs failed: " + errors);
    }

    [DllImport("ole32.dll", PreserveSig = false)]
    static extern void CreateBindCtx(uint reserved, out IBindCtx context);

    public static object FindSession(int processId) {
        IBindCtx context = null;
        IRunningObjectTable table = null;
        IEnumMoniker entries = null;
        try {
            CreateBindCtx(0, out context);
            context.GetRunningObjectTable(out table);
            table.EnumRunning(out entries);
            var entry = new IMoniker[1];
            string expected = "SolidWorks_PID_" + processId.ToString(CultureInfo.InvariantCulture);
            while (entries.Next(1, entry, IntPtr.Zero) == 0) {
                try {
                    string name;
                    entry[0].GetDisplayName(context, null, out name);
                    if (String.Equals(name.TrimStart('!'), expected, StringComparison.OrdinalIgnoreCase)) {
                        object app;
                        if (table.GetObject(entry[0], out app) == 0) return app;
                    }
                } catch (COMException) {
                } catch (UnauthorizedAccessException) {
                } finally {
                    Marshal.ReleaseComObject(entry[0]);
                }
            }
            return null;
        } finally {
            if (entries != null) Marshal.ReleaseComObject(entries);
            if (table != null) Marshal.ReleaseComObject(table);
            if (context != null) Marshal.ReleaseComObject(context);
        }
    }

    const int InlineMassComponentLimit = 250;
    static Dictionary<string,Hashtable> propertyCache;
    static Dictionary<string,double[]> massCache;
    static string progressPath;
    static int visited;

    static void Report(string phase) {
        if (!String.IsNullOrEmpty(progressPath))
            File.AppendAllText(progressPath, phase + System.Environment.NewLine, new UTF8Encoding(false));
    }
    static string ModelKey(IModelDoc2 doc,string cfg) {
        string path=doc.GetPathName();
        if(String.IsNullOrEmpty(path)) {
            IntPtr identity=Marshal.GetIUnknownForObject(doc);
            try { path="virtual:"+identity.ToInt64(); }
            finally { Marshal.Release(identity); }
        } else path=path.ToUpperInvariant();
        return path+"\0"+cfg;
    }
    static Hashtable Map() { return new Hashtable(); }
    static void WriteString(TextWriter writer, string text) {
        writer.Write('"');
        foreach (char ch in text) {
            if (ch == '"' || ch == '\\') { writer.Write('\\'); writer.Write(ch); }
            else if (ch < ' ') { writer.Write("\\u"); writer.Write(((int)ch).ToString("x4")); }
            else writer.Write(ch);
        }
        writer.Write('"');
    }
    static void WriteValue(TextWriter writer, object value) {
        if (value == null) { writer.Write("null"); return; }
        var text = value as string;
        if (text != null) { WriteString(writer, text); return; }
        var map = value as IDictionary;
        if (map != null) {
            writer.Write('{');
            bool first = true;
            foreach (DictionaryEntry item in map) {
                if (!first) writer.Write(',');
                first = false;
                WriteString(writer, (string)item.Key);
                writer.Write(':');
                WriteValue(writer, item.Value);
            }
            writer.Write('}');
            return;
        }
        var array = value as IEnumerable;
        if (array != null) {
            writer.Write('[');
            bool first = true;
            foreach (object item in array) {
                if (!first) writer.Write(',');
                first = false;
                WriteValue(writer, item);
            }
            writer.Write(']');
            return;
        }
        if (value is bool) { writer.Write((bool)value ? "true" : "false"); return; }
        if (value is double && (Double.IsNaN((double)value) || Double.IsInfinity((double)value))) {
            writer.Write("null");
            return;
        }
        writer.Write(Convert.ToString(value, CultureInfo.InvariantCulture));
    }
    public static void WriteDump(Hashtable dump, string path) {
        using (var writer = new StreamWriter(path, false, new UTF8Encoding(false)))
            WriteValue(writer, dump);
    }
    static object[] Ordered(object[] children, IFeature feature) {
        if (children == null) return new object[0];
        var remaining = new Dictionary<string, object>(StringComparer.OrdinalIgnoreCase);
        var names = new string[children.Length];
        for (int i = 0; i < children.Length; i++) {
            names[i] = ((IComponent2)children[i]).Name2;
            remaining[names[i]] = children[i];
        }
        var ordered = new List<object>();
        while (feature != null && remaining.Count > 0) {
            if (feature.GetTypeName2() == "Reference") {
                var component = feature.GetSpecificFeature2() as IComponent2;
                if (component != null) {
                    string name = component.Name2;
                    object value;
                    if (remaining.TryGetValue(name, out value)) {
                        ordered.Add(value); remaining.Remove(name);
                    }
                }
            }
            feature = feature.GetNextFeature() as IFeature;
        }
        for (int i = 0; i < children.Length; i++)
            if (remaining.ContainsKey(names[i])) ordered.Add(children[i]);
        return ordered.ToArray();
    }
    static string Property(ICustomPropertyManager manager, string name) {
        string raw = "", resolved = "";
        try { manager.Get4(name, false, out raw, out resolved); }
        catch { }
        return String.IsNullOrEmpty(resolved) ? raw : resolved;
    }
    static Hashtable Properties(IModelDoc2 doc, string cfg, string key) {
        var values = Map();
        if (doc == null) return values;
        if(propertyCache.TryGetValue(key,out values)) return values;
        values=Map();
        foreach (string scope in new [] { "", cfg }) {
            var manager = doc.Extension.get_CustomPropertyManager(scope);
            var names = manager.GetNames() as string[];
            if (names == null) continue;
            foreach (string name in names) values[name] = Property(manager, name);
        }
        propertyCache[key]=values;
        return values;
    }
    static string First(Hashtable props, params string[] names) {
        foreach (var name in names) if (props.ContainsKey(name) && !String.IsNullOrEmpty(Convert.ToString(props[name]))) return Convert.ToString(props[name]);
        return "";
    }
    static double[] ReadMass(IModelDoc2 doc) {
        var mass = (IMassProperty)doc.Extension.CreateMassProperty();
        if (mass == null) throw new InvalidOperationException("SOLIDWORKS не предоставил физические свойства модели.");
        return new [] {mass.Mass, mass.Volume, mass.Density};
    }
    static void SetMass(Hashtable node, double[] values) {
        node["mass"] = values[0]; node["volume"] = values[1]; node["density"] = values[2];
        node["massUnit"] = "кг";
    }
    static Hashtable Node(IModelDoc2 doc, string path, string cfg, string instance, bool suppressed, bool assembly, bool deferMass) {
        var n = Map();
        n["name"] = String.IsNullOrEmpty(path) ? instance : System.IO.Path.GetFileNameWithoutExtension(path);
        n["file"] = path; n["configuration"] = cfg; n["instanceName"] = instance;
        n["suppressed"] = suppressed; n["kind"] = assembly ? "assembly" : "part";
        n["qty"] = 1; n["children"] = new object[0];
        string modelKey = doc == null ? null : ModelKey(doc, cfg);
        var props = Properties(doc, cfg, modelKey); n["customProperties"] = props;
        n["designation"] = First(props, "Обозначение", "Number", "PartNumber");
        n["material"] = First(props, "Материал", "Material", "SW-Material");
        n["revision"] = First(props, "Ревизия", "Revision");
        n["drawnBy"] = First(props, "Разработал", "Author");
        n["checkedBy"] = First(props, "Проверил", "CheckedBy");
        if (deferMass && !suppressed) {
            n["massDeferred"] = true;
        } else if (doc != null && !suppressed) {
            try {
                double[] values;
                if(!massCache.TryGetValue(modelKey,out values)) {
                    if (doc.ConfigurationManager.ActiveConfiguration.Name != cfg) return n;
                    values = ReadMass(doc);
                    massCache[modelKey]=values;
                }
                SetMass(n, values);
            } catch { }
        }
        return n;
    }
    static Hashtable Walk(IComponent2 c, HashSet<string> ancestors, int depth, bool deferMass) {
        if (visited++ % 128 == 0) Report("Начато чтение компонента " + visited + ": " + c.Name2);
        if (depth > 80) throw new InvalidOperationException("Превышена глубина сборки; импорт остановлен.");
        string path = c.GetPathName() ?? "", cfg = c.ReferencedConfiguration ?? "";
        string key = path + "|" + cfg;
        bool suppressed = c.IsSuppressed();
        var doc = suppressed ? null : c.GetModelDoc2() as IModelDoc2;
        var kids = suppressed ? null : c.GetChildren() as object[];
        if (!suppressed && doc == null && (kids == null || kids.Length == 0)
            && path.EndsWith(".sldasm", StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Подсборка не загружена: " + c.Name2);
        var node = Node(doc, path, cfg, c.Name2, suppressed,
            path.EndsWith(".sldasm", StringComparison.OrdinalIgnoreCase) || (kids != null && kids.Length > 0), deferMass);
        if (suppressed) node["notes"] = "погашен";
        if (kids != null && kids.Length > 0) {
            if (!ancestors.Add(key)) throw new InvalidOperationException("Цикл в структуре сборки: " + c.Name2);
            var children = new List<object>();
            foreach (object child in Ordered(kids, c.FirstFeature() as IFeature))
                children.Add(Walk((IComponent2)child, ancestors, depth + 1, deferMass));
            ancestors.Remove(key); node["children"] = children.ToArray();
        }
        return node;
    }
    public static Hashtable Capture(object application, string path, string cfg, string directory) {
        var app = (ISldWorks)application;
        var original = app.IActiveDoc2;
        var model = app.GetOpenDocumentByName(path) as IModelDoc2;
        bool opened = model == null;
        if (opened) {
            int errors = 0, warnings = 0;
            model = app.OpenDoc6(path, path.EndsWith(".sldasm", StringComparison.OrdinalIgnoreCase) ? 2 : 1,
                3, cfg, ref errors, ref warnings) as IModelDoc2;
            if (model == null) throw new InvalidOperationException("SolidWorks не открыл модель, код " + errors);
        }
        try {
            int error = 0;
            var active = app.ActivateDoc3(model.GetTitle(), false, 0, ref error) as IModelDoc2;
            if (active == null || !String.Equals(active.GetPathName(), path, StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Не удалось активировать нужный документ SolidWorks.");
            string oldCfg = model.ConfigurationManager.ActiveConfiguration.Name;
            var oldView = model.ActiveView as IModelView;
            if (oldView == null) throw new InvalidOperationException("Нет окна модели SolidWorks.");
            var orientation = oldView.Orientation3;
            var translation = oldView.Translation3;
            double scale = oldView.Scale2;
            bool perspective = oldView.HasPerspective();
            try {
                if (!String.IsNullOrEmpty(cfg) && oldCfg != cfg && !model.ShowConfiguration2(cfg))
                    throw new InvalidOperationException("Конфигурация SolidWorks недоступна: " + cfg);
                var view = model.ActiveView as IModelView;
                if (view == null) throw new InvalidOperationException("Нет окна выбранной конфигурации SolidWorks.");
                model.ShowNamedView2("", 7); // swIsometricView
                if (!view.HasPerspective()) view.AddPerspective();
                model.ViewZoomtofit2();
                model.GraphicsRedraw2();
                string bmp = Path.Combine(directory, "capture.bmp");
                if (!model.SaveBMP(bmp, 800, 600) || !File.Exists(bmp))
                    throw new InvalidOperationException("SolidWorks не сохранил снимок.");
                string png = Path.Combine(directory, "cover.png");
                using (var image = System.Drawing.Image.FromFile(bmp))
                    image.Save(png, System.Drawing.Imaging.ImageFormat.Png);
                var result = Map();
                result["photo"] = png;
                return result;
            } finally {
                if (!opened) {
                    if (model.ConfigurationManager.ActiveConfiguration.Name != oldCfg)
                        model.ShowConfiguration2(oldCfg);
                    var view = model.ActiveView as IModelView;
                    if (view != null) {
                        if (perspective && !view.HasPerspective()) view.AddPerspective();
                        if (!perspective && view.HasPerspective()) view.RemovePerspective();
                        view.Orientation3 = orientation; view.Translation3 = translation; view.Scale2 = scale;
                        model.GraphicsRedraw2();
                    }
                }
            }
        } finally {
            if (opened) app.CloseDoc(model.GetTitle());
            if (original != null) {
                int error = 0;
                app.ActivateDoc3(original.GetTitle(), false, 0, ref error);
            }
        }
    }
    public static Hashtable CalculateMass(object application, string path, string cfg) {
        var app = (ISldWorks)application;
        var original = app.IActiveDoc2;
        var doc = app.GetOpenDocumentByName(path) as IModelDoc2;
        bool opened = doc == null;
        if (opened) {
            int errors = 0, warnings = 0;
            doc = app.OpenDoc6(path, path.EndsWith(".sldasm", StringComparison.OrdinalIgnoreCase) ? 2 : 1,
                3, cfg, ref errors, ref warnings) as IModelDoc2;
            if (doc == null) throw new InvalidOperationException("SOLIDWORKS не открыл модель, код " + errors);
        }
        string previous = null;
        bool activated = false;
        try {
            previous = doc.ConfigurationManager.ActiveConfiguration.Name;
            if (!String.IsNullOrEmpty(cfg) && previous != cfg && !doc.ShowConfiguration2(cfg))
                throw new InvalidOperationException("Конфигурация SOLIDWORKS недоступна: " + cfg);
            var asm = doc as IAssemblyDoc;
            if (asm != null && asm.GetLightWeightComponentCount() > 0) {
                int error = 0;
                var active = app.ActivateDoc3(doc.GetTitle(), false, 0, ref error) as IModelDoc2;
                activated = active != null;
                if (active == null || !String.Equals(active.GetPathName(), path, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidOperationException("Не удалось активировать сборку SOLIDWORKS.");
                if (asm.ResolveAllLightWeightComponents(false) != 0 || asm.GetLightWeightComponentCount() > 0)
                    throw new InvalidOperationException("Не удалось загрузить все облегчённые компоненты для расчёта.");
            }
            var result = Map();
            SetMass(result, ReadMass(doc));
            return result;
        } finally {
            if (opened) {
                app.CloseDoc(doc.GetTitle());
            } else if (previous != null && doc.ConfigurationManager.ActiveConfiguration.Name != previous) {
                doc.ShowConfiguration2(previous);
            }
            if ((opened || activated) && original != null) {
                int error = 0;
                app.ActivateDoc3(original.GetTitle(), false, 0, ref error);
            }
        }
    }
    public static Hashtable QuestDocument(object application) {
        var doc = ((ISldWorks)application).IActiveDoc2;
        if (doc == null || (doc.GetType() != 1 && doc.GetType() != 2)) return null;
        var path = doc.GetPathName() ?? "";
        var title = doc.GetTitle();
        var configuration = doc.ConfigurationManager.ActiveConfiguration.Name;
        var stamp = String.IsNullOrEmpty(path) ? "" : File.GetLastWriteTimeUtc(path).Ticks.ToString(CultureInfo.InvariantCulture);
        return new Hashtable {
            {"key", String.Join("\n", path, title, configuration, stamp)},
            {"title", title}
        };
    }

    public static Hashtable ExportForQuest(object application, string path, string cfg, string step, string glb, string directory) {
        progressPath = Path.Combine(directory, "sw-progress.log");
        var app = (ISldWorks)application;
        Report("Ищем документ SOLIDWORKS");
        var original = app.IActiveDoc2;
        var expected = System.Environment.GetEnvironmentVariable("AURA_SW_QUEST_EXPECTED");
        if (!String.IsNullOrEmpty(expected)) {
            var current = QuestDocument(application);
            if (current == null || !String.Equals(expected, current["key"] as string, StringComparison.Ordinal))
                throw new InvalidOperationException("Активная модель сменилась. Ожидаем следующий документ.");
        }
        bool useActive = String.IsNullOrEmpty(path);
        bool pdf = !String.IsNullOrEmpty(step) && step.EndsWith(".pdf", StringComparison.OrdinalIgnoreCase);
        if (useActive && (original == null || (original.GetType() != 1 && original.GetType() != 2)))
            throw new InvalidOperationException("Откройте сборку или деталь в SOLIDWORKS.");
        var doc = useActive ? original : app.GetOpenDocumentByName(path) as IModelDoc2;
        bool opened = doc == null;
        bool activated = false;
        int errors = 0, warnings = 0;
        if (opened) {
            Report("SOLIDWORKS открывает документ");
            doc = app.OpenDoc6(path, pdf ? 3 : path.EndsWith(".sldasm", StringComparison.OrdinalIgnoreCase) ? 2 : 1,
                3, cfg, ref errors, ref warnings) as IModelDoc2;
            if (doc == null) throw new InvalidOperationException("SOLIDWORKS не открыл модель, код " + errors);
        }
        string previous = null;
        try {
            var active = doc;
            if (!useActive && (original == null || !String.Equals(original.GetPathName(), path, StringComparison.OrdinalIgnoreCase))) {
                Report("SOLIDWORKS активирует сборку");
                int activationError = 0;
                active = app.ActivateDoc3(doc.GetTitle(), false, 0, ref activationError) as IModelDoc2;
                activated = true;
                if (active == null || !String.Equals(active.GetPathName(), path, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidOperationException("SOLIDWORKS не активировал выбранную модель, код " + activationError);
            }
            if (pdf) {
                if (active.GetType() != 3)
                    throw new InvalidOperationException("Для экспорта PDF нужен чертёж SOLIDWORKS.");
                Report("SOLIDWORKS сохраняет листы чертежа в PDF");
                errors = 0; warnings = 0;
                if (!active.Extension.SaveAs(step, 0, 3, null, ref errors, ref warnings) || errors != 0
                    || !File.Exists(step) || new FileInfo(step).Length == 0)
                    throw new InvalidOperationException("Не удалось сохранить чертёж в PDF, код " + errors);
                return new Hashtable {{"pdf", step}};
            }
            previous = active.ConfigurationManager.ActiveConfiguration.Name;
            if (!String.IsNullOrEmpty(cfg) && cfg != previous) {
                Report("SOLIDWORKS переключает конфигурацию");
                if (!active.ShowConfiguration2(cfg))
                    throw new InvalidOperationException("Конфигурация SOLIDWORKS недоступна: " + cfg);
            }
            var asm = active as IAssemblyDoc;
            if (asm != null && asm.GetLightWeightComponentCount() > 0) {
                Report("SOLIDWORKS загружает облегчённые компоненты");
                if (asm.ResolveAllLightWeightComponents(false) != 0 || asm.GetLightWeightComponentCount() > 0)
                    throw new InvalidOperationException("Не удалось загрузить все облегчённые компоненты для отправки.");
            }
            var selection = (ISelectionMgr)active.SelectionManager;
            selection.SuspendSelectionList();
            try {
                active.ClearSelection2(true);
                var result = Map();
                if (!String.IsNullOrEmpty(glb)) {
                    Report("SOLIDWORKS готовит GLB для Quest");
                    try {
                        errors = 0; warnings = 0;
                        if (active.Extension.SaveAs(glb, 0, 3, null, ref errors, ref warnings) && errors == 0 &&
                            File.Exists(glb) && new FileInfo(glb).Length >= 20 && new FileInfo(glb).Length <= 128L * 1024 * 1024) {
                            result["glb"] = glb;
                            return result;
                        }
                    } catch (System.Runtime.InteropServices.COMException ex) {
                        if (ex.ErrorCode != unchecked((int)0x80004005))
                            throw;
                    }
                }
                Report("SOLIDWORKS готовит STEP для Quest");
                errors = 0; warnings = 0;
                if (!active.Extension.SaveAs(step, 0, 3, null, ref errors, ref warnings) || errors != 0
                    || !File.Exists(step) || new FileInfo(step).Length == 0)
                    throw new InvalidOperationException("Не удалось подготовить STEP в SOLIDWORKS, код " + errors);
                result["step"] = step;
                return result;
            } finally {
                selection.ResumeSelectionList2(false);
            }
        } finally {
            if (opened) app.CloseDoc(doc.GetTitle());
            else if (previous != null && doc.ConfigurationManager.ActiveConfiguration.Name != previous)
                doc.ShowConfiguration2(previous);
            if ((opened || activated) && original != null) {
                int error = 0;
                app.ActivateDoc3(original.GetTitle(), false, 0, ref error);
            }
        }
    }
    public static Hashtable Read(object application, string path) {
        string directory = System.Environment.GetEnvironmentVariable("AURA_SW_OUT");
        progressPath = String.IsNullOrEmpty(directory) ? null : Path.Combine(directory, "sw-progress.log");
        visited = 0;
        Report("Подключение к документу SolidWorks");
        // Cache only within one import; edits in CAD are seen on the next import.
        propertyCache=new Dictionary<string,Hashtable>(StringComparer.Ordinal);
        massCache=new Dictionary<string,double[]>(StringComparer.Ordinal);
        var app = (ISldWorks)application;
        var initialActive = app.IActiveDoc2;
        bool opened = false;
        IModelDoc2 doc = null;
        if (!String.IsNullOrEmpty(path)) {
            doc = app.GetOpenDocumentByName(path) as IModelDoc2;
            if (doc == null) {
                int errors = 0, warnings = 0;
                doc = app.OpenDoc6(path, path.EndsWith(".sldprt", StringComparison.OrdinalIgnoreCase) ? 1 : 2,
                    3, "", ref errors, ref warnings) as IModelDoc2;
                if (doc == null) throw new InvalidOperationException("SolidWorks не открыл файл, код " + errors);
                opened = true;
            }
        } else doc = app.IActiveDoc2;
        if (doc == null) throw new InvalidOperationException("Нет открытой модели SolidWorks.");
        try {
            bool assembly = doc.GetType() == 2;
            var asm = assembly ? (IAssemblyDoc)doc : null;
            Report("Определение размера сборки");
            bool deferMass = assembly && asm.GetComponentCount(false) > InlineMassComponentLimit;
            string cfg = doc.ConfigurationManager.ActiveConfiguration.Name;
            Report(deferMass ? "Чтение свойств корневого документа без расчёта массы" : "Чтение свойств корневого документа");
            var root = Node(doc, doc.GetPathName(), cfg, doc.GetTitle(), false, assembly, deferMass);
            if (assembly) {
                Report("Загрузка облегчённых компонентов");
                if (asm.GetLightWeightComponentCount() > 0) asm.ResolveAllLightWeightComponents(false);
                Report("Обход дерева компонентов");
                var configuration = doc.ConfigurationManager.ActiveConfiguration;
                var component = configuration.GetRootComponent3(true) as IComponent2;
                if (component == null) throw new InvalidOperationException("Не получен корневой компонент конфигурации.");
                var kids = component.GetChildren() as object[];
                var children = new List<object>();
                foreach (object child in Ordered(kids, doc.FirstFeature() as IFeature))
                    children.Add(Walk((IComponent2)child, new HashSet<string>(StringComparer.OrdinalIgnoreCase), 0, deferMass));
                root["children"] = children.ToArray();
            }
            var dump = Map(); dump["system"] = "solidworks"; dump["root"] = root;
            Report("Запись дерева компонентов");
            return dump;
        } finally {
            if (opened) {
                app.CloseDoc(doc.GetTitle());
                if (initialActive != null) {
                    int error = 0;
                    app.ActivateDoc3(initialActive.GetTitle(), false, 0, ref error);
                }
            }
        }
    }
}
