import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from aura.model import empty_document, new_assembly, new_part, new_project
from aura.vault import ensure_node_storage, ingest_project, node_dir, project_dir
from aura.vault_loading import recover_vault_projects
from aura.workspace import save_workspace_snapshot, restore_workspace_with_changes
from aura.workspace_db import is_deferred


class VaultLoadingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = self.root / "Projects" / "Saved__123"
        self.write_node("00_Project", "project", "p1", "Saved project")

    def write_node(self, relative, kind, identity, name, **extra):
        folder = self.project / relative
        docs = folder / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "_aura.json").write_text(json.dumps(dict(id=identity, kind=kind, name=name, **extra)), encoding="utf-8")
        native = folder / "native"
        native.mkdir(exist_ok=True)
        if kind != "project":
            (native / (identity + ".sldasm" if kind == "assembly" else identity + ".sldprt")).touch()
        return folder

    def recover(self, doc=None):
        doc = doc if doc is not None else empty_document()
        warnings = []
        recover_vault_projects(doc, self.root, "alice", warnings)
        self.assertEqual(warnings, [])
        return doc

    def test_old_folders_restore_without_document_or_cad(self):
        self.write_node("01_Assemblies/Assembly", "assembly", "a1", "Assembly")
        part = self.write_node("02_Parts/Part", "part", "d1", "Part", designation="A.001")
        (part / "photos").mkdir()
        (part / "photos" / "image.png").touch()
        (part / "docs" / "instructions.pdf").touch()
        doc = self.recover()
        project = doc["projects"][0]
        self.assertEqual((project["id"], project["name"]), ("p1", "Saved project"))
        group = project["assemblies"][0]
        self.assertIn("состав не восстановлен", group["name"])
        self.assertEqual(group["assemblies"][0]["id"], "a1")
        restored = group["parts"][0]
        self.assertEqual(restored["designation"], "A.001")
        self.assertTrue(Path(restored["filePath"]).is_file())
        self.assertEqual(Path(restored["filePath"]).suffix, ".sldprt")
        self.assertTrue(Path(restored["photo"]).is_file())
        self.assertEqual(len(restored["cadFiles"]["extra"]), 3)
        self.recover(doc)
        self.assertEqual(len(project["assemblies"]), 1)
        self.assertEqual(len(group["parts"]), 1)

    def test_parent_links_restore_exact_hierarchy(self):
        self.write_node("01_Assemblies/Assembly", "assembly", "a1", "Assembly", parentId="p1")
        self.write_node("01_Assemblies/Sub", "assembly", "a2", "Sub", parentId="a1")
        self.write_node("02_Parts/Part", "part", "d1", "Part", parentId="a2", qty=7)
        project = self.recover()["projects"][0]
        part = project["assemblies"][0]["assemblies"][0]["parts"][0]
        self.assertEqual((part["id"], part["qty"]), ("d1", 7))

    def test_exported_sidecars_record_owner_and_real_parent_links(self):
        doc = empty_document()
        doc["owner"] = "alice"
        doc["vault"]["root"] = str(self.root / "new-vault")
        project, assembly, part = new_project("New"), new_assembly("Assembly"), new_part("Part")
        part["qty"] = 4
        assembly["parts"] = [part]
        project["assemblies"] = [assembly]
        doc["projects"] = [project]
        ingest_project(doc, project)
        restored = empty_document()
        warnings = []
        recover_vault_projects(restored, Path(doc["vault"]["root"]), "alice", warnings)
        result = restored["projects"][0]["assemblies"][0]["parts"][0]
        self.assertEqual((result["id"], result["qty"]), (part["id"], 4))
        self.assertEqual(warnings, [])

    def test_existing_document_hierarchy_and_properties_are_preserved(self):
        self.write_node("01_Assemblies/Assembly", "assembly", "a1", "Old name", qty=1)
        doc = empty_document()
        project, assembly = new_project("Current"), new_assembly("Edited")
        project["id"], assembly["id"], assembly["qty"] = "p1", "a1", 9
        project["assemblies"] = [assembly]
        doc["projects"] = [project]
        self.recover(doc)
        self.assertEqual((assembly["name"], assembly["qty"]), ("Edited", 9))
        self.assertEqual(len(project["assemblies"]), 1)
        self.assertTrue(Path(assembly["filePath"]).exists())

    def test_renaming_project_or_assembly_keeps_existing_storage(self):
        doc = empty_document()
        doc.update(owner="alice", vault={"root": str(self.root)})
        project = new_project("Original")
        assembly = new_assembly("Assembly")
        assembly["storageParentId"] = project["id"]
        project["assemblies"] = [assembly]
        project_folder = ensure_node_storage(doc, project, project, "project").parent
        assembly_folder = ensure_node_storage(doc, project, assembly, "assembly")
        project.update(name="Renamed", code="NEW")
        assembly.update(name="Renamed assembly", designation="NEW.01")

        self.assertEqual(ensure_node_storage(doc, project, assembly, "assembly"), assembly_folder)
        subassembly = new_assembly("Subassembly")
        subassembly["storageParentId"] = assembly["id"]
        assembly["assemblies"].append(subassembly)
        self.assertEqual(ensure_node_storage(doc, project, subassembly, "assembly").parent.parent, project_folder)
        self.assertEqual({path.name for path in project_folder.parent.iterdir()}, {self.project.name, project_folder.name})

    def test_restart_folds_legacy_project_alias_into_saved_tree(self):
        suffix = "d97c71"
        project_id = "prj_generated_" + suffix
        assembly_id = "asm_generated_4e9920"
        self.project = self.root / "Projects" / ("Original__" + suffix)
        self.write_node("00_Project", "project", project_id, "Original", owner="alice")
        original = self.project
        self.project = original.with_name("Renamed__" + suffix)
        folder = self.write_node("01_Assemblies/Assembly__4e9920", "assembly", assembly_id, "Assembly", owner="alice")
        alias_id = "vault-project:" + self.project.name
        project, parent, assembly = new_project("Renamed"), new_assembly("Parent"), new_assembly("Assembly")
        project.update(id=project_id, vaultPath=str(original / "00_Project"))
        assembly.update(id=assembly_id, qty=5)
        parent["assemblies"] = [assembly]
        project["assemblies"] = [parent]
        alias, recovery = new_project(self.project.name), new_assembly("Recovery group")
        alias.update(id=alias_id, recoveredFromVault=True, assemblies=[recovery])
        recovery["assemblies"] = [{**assembly, "vaultPath": str(folder)}]
        doc = empty_document()
        doc.update(owner="alice", projects=[project, alias], selection={"type": "project", "projectId": alias_id},
                   vaultDiscoveredIds=[alias_id, assembly_id])
        key = b"x" * 32
        snapshot = self.root / "workspace.sqlite3"
        with patch("aura.auth.can_edit", return_value=True):
            revision = save_workspace_snapshot(snapshot, "alice", key, doc, None)

        restored, warnings, changed = restore_workspace_with_changes(
            self.root, "alice", key, source=snapshot, project_index=True, expected_revision=revision)
        self.assertEqual(warnings, [])
        self.assertTrue(changed)
        self.assertEqual([p["id"] for p in restored["projects"]], [project_id, "p1"])
        self.assertEqual(restored["selection"]["projectId"], project_id)
        result = restored["projects"][0]
        self.assertTrue(is_deferred(result))
        result.materialize()
        recover_vault_projects(restored, self.root, "alice", warnings, only_project=project_id)
        self.assertEqual(warnings, [])
        self.assertEqual(project_dir(restored, result), original)
        self.assertEqual(len(result["assemblies"]), 1)
        subassemblies = result["assemblies"][0]["assemblies"]
        self.assertEqual([(node["id"], node["qty"]) for node in subassemblies], [(assembly_id, 5)])
        self.assertTrue(Path(subassemblies[0]["filePath"]).is_file())
        self.assertEqual(node_dir(restored, result, subassemblies[0], "assembly"), folder)
        self.assertFalse(recover_vault_projects(restored, self.root, "alice", warnings))
        with patch("aura.auth.can_edit", return_value=True):
            revision = save_workspace_snapshot(snapshot, "alice", key, restored, revision)
        reopened, warnings, changed = restore_workspace_with_changes(
            self.root, "alice", key, source=snapshot, project_index=True, expected_revision=revision)
        self.assertFalse(changed)
        self.assertEqual(warnings, [])
        self.assertEqual([p["id"] for p in reopened["projects"]], [project_id, "p1"])

    def test_new_files_are_attached_but_deleted_nodes_are_not_resurrected(self):
        folder = self.write_node("02_Parts/Part", "part", "d1", "Part")
        doc = self.recover()
        group = doc["projects"][0]["assemblies"][0]
        (folder / "docs" / "new.txt").touch()
        self.recover(doc)
        self.assertTrue(any(Path(item["filePath"]).name == "new.txt" for item in group["parts"][0]["cadFiles"]["extra"]))
        group["parts"] = []
        self.recover(doc)
        self.assertEqual(group["parts"], [])

    def test_foreign_owned_projects_are_skipped(self):
        self.write_node("00_Project", "project", "p1", "Private", owner="bob")
        self.assertEqual(self.recover()["projects"], [])

    def test_cyclic_parent_links_do_not_create_recursive_document(self):
        self.write_node("01_Assemblies/A", "assembly", "a1", "A", parentId="a2")
        self.write_node("01_Assemblies/B", "assembly", "a2", "B", parentId="a1")
        doc = self.recover()
        json.dumps(doc)
        group = doc["projects"][0]["assemblies"][0]
        self.assertEqual(len(group["assemblies"]), 2)
