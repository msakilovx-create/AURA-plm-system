"""Checks for active CAD imports where guessing would change the BOM."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from aura.cad.importing import import_from_running_cad
from aura.cad.journals import aura_bridge
from aura.cad.live import GrabError
from aura.cad.live_tree import project_from_dump


class ActiveCadTests(unittest.TestCase):
    def test_connector_claims_each_pending_request_once(self):
        with TemporaryDirectory() as folder, patch.object(aura_bridge, "mailbox", return_value=Path(folder)):
            request = Path(folder) / ("e" * 32 + ".request")
            request.touch()
            calls = []

            def reader():
                calls.append(True)
                self.assertTrue(request.with_suffix(".started").exists())
                return {"name": "Assembly"}

            aura_bridge.respond("freecad", reader)
            aura_bridge.respond("freecad", reader)
            self.assertEqual(calls, [True])
            self.assertTrue(request.with_suffix(".json").is_file())

    def test_occurrence_identity_is_scoped_to_parent(self):
        part = {"name": "Bolt", "componentId": "doc::bolt", "kind": "part"}
        other = {"name": "Bolt", "componentId": "doc::another-bolt", "kind": "part"}
        dump = {"system": "freecad", "root": {"name": "Root", "children": [
            part, other, part,
            {"name": "Subassembly", "kind": "assembly", "children": [part]},
        ]}}
        assembly = project_from_dump(dump)["assemblies"][0]
        self.assertEqual([item["qty"] for item in assembly["parts"]], [2, 1])
        self.assertEqual(assembly["assemblies"][0]["parts"][0]["qty"], 1)

    def test_deferred_mass_survives_import_and_occurrence_grouping(self):
        part = {
            "name": "Bolt", "componentId": "doc::bolt", "kind": "part",
            "massDeferred": True, "material": "Steel",
        }
        root = {"name": "Root", "massDeferred": True, "children": [part, part]}
        assembly = project_from_dump({"system": "solidworks", "root": root})["assemblies"][0]
        self.assertTrue(assembly["cadMetadata"]["massDeferred"])
        grouped = assembly["parts"][0]
        self.assertTrue(grouped["cadMetadata"]["massDeferred"])
        self.assertEqual(grouped["qty"], 2)
        self.assertEqual(grouped["material"], "Steel")

    def test_connector_failure_is_not_replaced_by_file_import(self):
        failure = GrabError("freecad", "No active assembly")
        with patch("aura.cad.live_connectors.read_active_document", side_effect=failure):
            with patch("aura.cad.importing._folder_project") as disk:
                with self.assertRaises(GrabError):
                    import_from_running_cad("freecad")
                disk.assert_not_called()
