import gzip
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from aura.cad.exporting import ExportFile, export_files, plan_export


class CadExportTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)

    def file(self, name, data=b"fixture"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def test_branch_includes_components_and_drawings(self):
        main = self.file("Workshop.sldasm")
        step = self.file("Workshop.step")
        part = self.file("components/Block.sldprt")
        self.file("components/Block.step")
        drawing = self.file("drawings/Block.slddrw")
        pdf = self.file("drawings/Block.pdf")
        node = {"filePath": str(main), "parts": [{"filePath": str(part)}]}
        self.assertEqual(plan_export(node, "step"), [ExportFile(step)])
        self.assertEqual(plan_export(node, "drawing"), [ExportFile(drawing)])
        self.assertEqual(plan_export(node, "pdf"), [ExportFile(pdf)])
        files = plan_export(node, "cad")
        archive = self.root / "workshop.zip"
        export_files(files, archive, archive=True)
        with ZipFile(archive) as saved:
            self.assertEqual(set(saved.namelist()), {main.name, part.name, drawing.name})

    def test_zip_preserves_distinct_files_with_the_same_name(self):
        first = self.file("one/Bracket.sldprt", b"first")
        second = self.file("two/Bracket.sldprt", b"second")
        archive = self.root / "two.zip"
        export_files([ExportFile(first), ExportFile(second)], archive, archive=True)
        with ZipFile(archive) as saved:
            self.assertEqual(saved.read("Bracket.sldprt"), b"first")
            self.assertEqual(saved.read("2/Bracket.sldprt"), b"second")

    def test_step_and_pdf_conversion_and_failed_export(self):
        model = self.file("Block.sldprt")
        drawing = self.file("Sheet.slddrw")
        node = {"filePath": str(model), "cadFiles": {"extra": [str(drawing)]}}
        step = self.root / "export.step"
        pdf = self.root / "export.pdf"

        def fake_cad(source, *, configuration, quest_step):
            quest_step.write_bytes(b"converted")
            return {"output": str(quest_step)}

        with patch("aura.cad.live_tree._run_sw_dump", side_effect=fake_cad):
            export_files(plan_export(node, "step"), step)
            export_files(plan_export(node, "pdf"), pdf)
        self.assertEqual(pdf.read_bytes(), b"converted")
        self.assertEqual(step.read_bytes(), b"converted")
        with patch("aura.cad.live_tree._run_sw_dump", return_value={"error": "CAD closed"}):
            with self.assertRaisesRegex(RuntimeError, "CAD closed"):
                export_files(plan_export(node, "step"), step)
        self.assertEqual(step.read_bytes(), b"converted")

    def test_compressed_step_is_saved_as_plain_step(self):
        compressed = self.file("Block.stpz", gzip.compress(b"ISO-10303-21;"))
        output = self.root / "Block.step"
        export_files(plan_export({"filePath": str(compressed)}, "step"), output)
        self.assertEqual(output.read_bytes(), b"ISO-10303-21;")
