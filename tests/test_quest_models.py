import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aura.quest_ui import (
    CONVERTER_TIMEOUT,
    attached_model,
    convert_quest_glb,
    prepare_quest_model,
    prepare_solidworks_quest,
)


class QuestModelTests(unittest.TestCase):
    def test_solidworks_uses_original_assembly_and_selected_configuration(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "assembly.SLDASM"
            source.touch()
            vault = base / "vault" / source.name
            vault.parent.mkdir()
            vault.touch()
            target = base / "assembly.step"
            node = {"cadMetadata": {"file": str(source)}, "filePath": str(vault)}
            self.assertEqual(attached_model(node), source)

            def write_step(_, *, configuration, quest_step, quest_glb, on_progress):
                quest_step.write_bytes(b"ISO-10303-21;")
                return {}

            with patch("aura.cad.live_tree._run_sw_dump", side_effect=write_step) as export:
                self.assertEqual(prepare_quest_model(source, "With Fasteners", base), target)
            export.assert_called_once_with(
                source, configuration="With Fasteners", quest_step=target,
                quest_glb=base / "assembly.glb", on_progress=None,
            )

    def test_active_solidworks_prefers_direct_glb(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            def write_glb(source, *, configuration, quest_step, quest_glb, on_progress):
                self.assertIsNone(source)
                self.assertEqual(configuration, "")
                quest_glb.write_bytes(struct.pack("<4sII", b"glTF", 2, 20) + b"\0" * 8)
                return {"glb": str(quest_glb)}

            with patch("aura.cad.live_tree._run_sw_dump", side_effect=write_glb):
                self.assertEqual(prepare_solidworks_quest(None, "", base), base / "SOLIDWORKS.glb")
            self.assertFalse((base / "SOLIDWORKS.step").exists())

    def test_other_cad_uses_step_next_to_selected_file(self):
        with tempfile.TemporaryDirectory() as folder:
            native = Path(folder) / "assembly.a3d"
            native.touch()
            step = native.with_suffix(".step")
            step.touch()
            self.assertEqual(attached_model({"filePath": str(native)}), step)

    def test_jt_is_opened_by_nx_for_local_and_quest_review(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "assembly.jt"
            source.touch()
            output = base / "assembly.glb"
            self.assertEqual(attached_model({"filePath": str(source)}), source)

            def export_model(path, *, timeout, quest_glb):
                self.assertEqual(path, source)
                quest_glb.write_bytes(b"geometry")
                return {"glb": str(quest_glb)}

            with patch("aura.cad.live_tree._run_nx_journal", side_effect=export_model):
                self.assertEqual(prepare_quest_model(source, "", base), output)

    def test_step_is_converted_to_glb_before_transfer(self):
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            source = base / "assembly.step"
            converter = base / "NX" / "Convert-Quest-Model.py"
            converter.parent.mkdir()
            converter.touch()

            def run(command, **options):
                self.assertEqual(options["timeout"], CONVERTER_TIMEOUT)
                Path(command[-1]).write_bytes(struct.pack("<4sII", b"glTF", 2, 20) + b"\0" * 8)
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch("aura.quest_ui.LAUNCHER", base / "Send-to-Quest.bat"), patch(
                "aura.quest_ui._freecad_python", return_value=base / "python.exe",
            ), patch("aura.quest_ui.subprocess.run", side_effect=run):
                output = convert_quest_glb(source, base)
            self.assertEqual(output.suffix, ".glb")


if __name__ == "__main__":
    unittest.main()
