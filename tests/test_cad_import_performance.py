"""Regression checks for bounded reads and repeated assembly references."""
from collections import Counter
from pathlib import Path
import tempfile
from threading import Event, get_ident
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, mock_open, patch

from aura.cad.importing import _build_from_assembly
from aura.cad.parse import _file_texts
from aura.cad_ui import _run_import
from aura.model import new_assembly, new_part, new_project, node_checklist, walk_checklists
from aura.vault import _companion_index, _storage_node_path, ingest_project


class ImportPerformanceTests(unittest.TestCase):
    def test_import_and_storage_run_in_worker_and_accept_on_ui_thread(self):
        parent = Mock()
        app = SimpleNamespace(doc={"vault": {"root": "test-vault"}})
        started, release, finished = Event(), Event(), Event()
        main_thread = get_ident()
        worker_threads = []
        project = {"id": "project"}

        def read(*args, **kwargs):
            worker_threads.append(get_ident())
            started.set()
            if not release.wait(5):
                raise RuntimeError("Test worker timed out")
            return project

        def ingest(*args):
            worker_threads.append(get_ident())
            return 7

        from aura import cad_ui
        original_queue = cad_ui.Queue

        class NotifyingQueue(original_queue):
            def put(self, item, *args, **kwargs):
                super().put(item, *args, **kwargs)
                finished.set()

        with patch.object(cad_ui, "Queue", NotifyingQueue), patch.object(cad_ui.tk, "Toplevel"), \
                patch.object(cad_ui.ttk, "Label"), patch.object(cad_ui.ttk, "Progressbar"), \
                patch.object(cad_ui, "import_cad_source", side_effect=read), \
                patch("aura.vault.ingest_project", side_effect=ingest), \
                patch.object(cad_ui, "_accept_project") as accept:
            try:
                _run_import(app, "test.step", "step", parent)
                self.assertTrue(started.wait(5))
                self.assertTrue(app._cad_import_busy)
                accept.assert_not_called()
            finally:
                release.set()
            self.assertTrue(finished.wait(5))
            poll = parent.after.call_args.args[1]
            poll()
            accept.assert_called_once_with(app, project, "step", "test.step", parent, copied=7)
            self.assertFalse(app._cad_import_busy)
        self.assertEqual(len(worker_threads), 2)
        self.assertTrue(all(thread != main_thread for thread in worker_threads))

    def test_binary_scan_limits_the_read_itself(self):
        opened = mock_open(read_data=b"component.sldprt")
        with patch.object(Path, "open", opened):
            self.assertTrue(_file_texts(Path("large.asm"), limit=1024))
        opened().read.assert_called_once_with(1024)

    def test_step_is_parsed_once_per_import_with_independent_nodes(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "part.step"
            source.touch()
            metadata = {"kind": "part", "name": "Part", "children": Counter()}
            cache = {}
            with patch("aura.cad.importing.parse_step_tree", return_value=metadata) as parse:
                first = _build_from_assembly(source, {}, parsed=cache)
                second = _build_from_assembly(source, {}, parsed=cache)
                parse.assert_called_once_with(source)
            self.assertNotEqual(first["id"], second["id"])
            first["name"] = "Changed"
            self.assertEqual(second["name"], "Part")
            with patch("aura.cad.importing.parse_step_tree", return_value=metadata) as parse:
                _build_from_assembly(source, {})
                parse.assert_called_once()  # A later import must re-read the source.

    def test_repeated_subassemblies_read_once_but_keep_both_branches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = {name: root / name for name in ("root.asm", "left.asm", "right.asm", "shared.asm")}
            for path in paths.values():
                path.touch()
            counts = {
                "root.asm": Counter({"left.asm": 1, "right.asm": 1}),
                "left.asm": Counter({"shared.asm": 2}),
                "right.asm": Counter({"shared.asm": 3}),
                "shared.asm": Counter(),
            }
            with patch("aura.cad.importing.child_counts_for", side_effect=lambda path, index: counts[path.name]) as read:
                tree = _build_from_assembly(paths["root.asm"], paths)
            self.assertEqual(read.call_count, 4)
            left, right = tree["assemblies"]
            a, b = left["assemblies"][0], right["assemblies"][0]
            self.assertEqual((a["qty"], b["qty"]), (2, 3))
            self.assertNotEqual(a["id"], b["id"])

    def test_step_keeps_nested_occurrences_and_quoted_semicolons(self):
        records = """ISO-10303-21;DATA;
        #1=PRODUCT('A','Main; assembly','',());
        #2=PRODUCT('B','Subassembly','',());
        #3=PRODUCT('C','Nut','',());
        #10=PRODUCT_DEFINITION_FORMATION_WITH_SPECIFIED_SOURCE('','',#1,.NOT_KNOWN.);
        #11=PRODUCT_DEFINITION_FORMATION('','',#2);
        #12=PRODUCT_DEFINITION_FORMATION('','',#3);
        #20=PRODUCT_DEFINITION('','',#10,#99);
        #21=PRODUCT_DEFINITION('','',#11,#99);
        #22=PRODUCT_DEFINITION('','',#12,#99);
        /* a comment; deliberately leaves references alone */
        #30=NEXT_ASSEMBLY_USAGE_OCCURRENCE('e;1','','',#20,#21,$);
        #31=NEXT_ASSEMBLY_USAGE_OCCURRENCE('2','','',#21,#22,$);
        #32=NEXT_ASSEMBLY_USAGE_OCCURRENCE('3','','',#21,#22,$);
        ENDSEC;END-ISO-10303-21;"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "source.step"
            path.write_text(records, encoding="utf-8")
            tree = _build_from_assembly(path, {})
            self.assertEqual(tree["name"], "Main; assembly")
            sub = tree["assemblies"][0]
            self.assertEqual(sub["designation"], "B")
            self.assertEqual(sub["parts"][0]["qty"], 2)
            self.assertFalse(sub["parts"][0]["filePath"])

    def test_import_indexes_a_shared_companion_directory_only_once(self):
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            source = temp / "models"
            source.mkdir()
            drawing_dir = source / "drawings"
            drawing_dir.mkdir()
            project, assembly = new_project(), new_assembly()
            project["assemblies"].append(assembly)
            for i in range(12):
                part = new_part(f"Part{i}")
                model = source / f"part{i}.sldprt"
                model.write_bytes(b"CAD")
                (drawing_dir / f"part{i}-rev.pdf").write_bytes(b"Drawing")
                part["filePath"] = str(model)
                assembly["parts"].append(part)
            with patch("aura.vault._companion_index", wraps=_companion_index) as scan:
                self.assertEqual(ingest_project({"vault": {"root": str(temp / "vault")}}, project), 24)
            self.assertEqual(sum(call.args[0] == drawing_dir for call in scan.call_args_list), 1)
            self.assertTrue(all(p["cadFiles"]["pdf"]["filePath"] for p in assembly["parts"]))

    def test_deferred_checklist_preserves_counts_and_editable_defaults(self):
        part = new_part("Imported", defer_checklist=True)
        expected = walk_checklists(new_part(), "part")
        self.assertEqual(walk_checklists(part, "part"), expected)
        self.assertNotIn("checklist", part)
        node_checklist(part)[0]["items"][0]["status"] = "pass"
        self.assertEqual(walk_checklists(part, "part")["pass"], 1)
        part["checklist"] = []
        self.assertEqual(node_checklist(part), [])

    def test_large_storage_paths_do_not_share_short_id_suffixes(self):
        parent = Path("vault") / "parts"
        first = {"id": "part_0123456789abcdef000000", "name": "Bolt"}
        second = {"id": "part_abcdef0123456789000000", "name": "Bolt"}
        saved = _storage_node_path(parent, first, "part", compact=True)
        self.assertNotEqual(saved, _storage_node_path(parent, second, "part", compact=True))
        first["vaultPath"] = str(saved)
        self.assertEqual(saved, _storage_node_path(parent, first, "part", compact=False))


if __name__ == "__main__":
    unittest.main()
