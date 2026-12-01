import importlib.util
import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import Mock, patch


class NXPreviewTests(unittest.TestCase):
    def setUp(self):
        nx = types.ModuleType("NXOpen")
        uf = types.ModuleType("NXOpen.UF")
        nx.UF = uf
        nx.Session = Mock()
        uf.UFSession = Mock()
        with patch.dict("sys.modules", {"NXOpen": nx, "NXOpen.UF": uf}):
            spec = importlib.util.spec_from_file_location(
                "aura_test_nx", Path("aura/cad/journals/nx_dump_tree.py"),
            )
            self.journal = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.journal)
        self.session = nx.Session.GetSession.return_value
        self.part = self.session.Parts.Display

    def test_import_does_not_request_a_preview(self):
        self.part.ComponentAssembly.RootComponent = None
        self.part.Leaf = "part.prt"
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            "os.environ", {"AURA_NX_ACTION": "import", "AURA_NX_FILE": ""},
        ), patch.object(self.journal, "node_from_part", return_value={"children": []}):
            self.journal.OUT_DIR = folder
            self.journal.main()
            dump = json.loads((Path(folder) / "dump.json").read_text(encoding="utf-8"))
        self.part.GetPreviewImage.assert_not_called()
        self.assertEqual(dump["root"]["file"], "part.prt")
        self.assertNotIn("photo", dump["root"])

    def test_capture_reads_only_the_selected_saved_image(self):
        self.part.GetPreviewImage.return_value = (1, 1, [0xFFABCDEF])
        with tempfile.TemporaryDirectory() as folder, patch.dict(
            "os.environ", {"AURA_NX_ACTION": "capture", "AURA_NX_FILE": ""},
        ), patch.object(self.journal, "node_from_part") as build_node:
            self.journal.OUT_DIR = folder
            self.journal.main()
            dump = json.loads((Path(folder) / "dump.json").read_text(encoding="utf-8"))
            self.assertEqual(Path(dump["photo"]).read_bytes()[:2], b"BM")
        build_node.assert_not_called()
        self.part.GetPreviewImage.assert_called_once()
        self.session.Parts.SetDisplay.assert_not_called()


if __name__ == "__main__":
    unittest.main()
