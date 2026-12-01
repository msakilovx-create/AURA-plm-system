from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from aura import auth
from aura.app import AuraApp
from aura.model import empty_document, new_project
from aura.storage import load_document, save_document
from aura.vault import ensure_node_storage, project_dir
from aura.workspace import load_account_workspace, persist_workspace, restore_workspace, save_workspace_snapshot, workspace_path
from aura.workspace_db import WorkspaceConflict, is_deferred


class AccountWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.users = patch("aura.auth.users_path", return_value=self.root / "users.json")
        self.users.start()
        self.addCleanup(self.users.stop)
        auth.register_user("admin", "secret")
        auth.register_user("reader", "secret")
        self.admin, self.key = auth.login("admin", "secret")
        self.reader, self.reader_key = auth.login("reader", "secret")
        self.vault = self.root / "vault"
        self.vault.mkdir()

    def document(self, name):
        doc = empty_document()
        doc["projects"] = [new_project(name)]
        return doc

    def test_delete_request_targets_owner_workspace_and_requires_admin_password(self):
        doc = self.document("Same name")
        doc["owner"] = "reader"
        doc["vault"]["root"] = str(self.vault)
        target = doc["projects"][0]
        other = new_project(target["name"])
        doc["projects"].append(other)
        for project in doc["projects"]:
            ensure_node_storage(doc, project, project, "project")
        folders = [project_dir(doc, project) for project in doc["projects"]]
        payload = {"title": target["name"], "kind": "project", "projectId": target["id"], "nodeId": target["id"]}
        request = auth.add_delete_request("reader", payload)
        self.assertEqual(auth.add_delete_request("reader", payload)["id"], request["id"])
        data = auth.load_users()
        data["delete_requests"].append({**request, "id": "old_duplicate"})
        auth.save_users(data)
        other_request = auth.add_delete_request("reader", {**payload, "projectId": other["id"], "nodeId": other["id"]})

        app = AuraApp.__new__(AuraApp)
        app.doc = doc
        app.mark_dirty = Mock()
        app.refresh_all = Mock()
        with patch("aura.app.messagebox"), patch("aura.login.ask_password", return_value=False) as ask:
            app.user = self.admin
            app._resolve_delete_request(request["id"], True, None)
            ask.assert_not_called()
            app.user = self.reader
            app._resolve_delete_request(request["id"], True, None)
            ask.assert_called_once_with(None, "admin", "Удаление из хранилища")
            self.assertTrue(folders[0].exists())
            self.assertEqual(len(auth.list_delete_requests()), 3)

            ask.return_value = True
            with patch("aura.vault.shutil.rmtree", side_effect=PermissionError("Locked")):
                app._resolve_delete_request(request["id"], True, None)
            self.assertEqual(doc["projects"], [target, other])
            self.assertEqual(len(auth.list_delete_requests()), 3)

            app._resolve_delete_request(request["id"], True, None)
            self.assertFalse(folders[0].exists())
            self.assertTrue(folders[1].exists())
        self.assertEqual(doc["projects"], [other])
        self.assertEqual([r["id"] for r in auth.list_delete_requests()], [other_request["id"]])

    def test_restore_all_saved_documents_and_isolate_accounts(self):
        a, b, private = self.document("A"), self.document("B"), self.document("Private")
        save_document(self.vault / "a.json", a, "admin", self.key)
        save_document(self.vault / "b.json", b, "admin", self.key)
        save_document(self.vault / "reader.json", private, "reader", self.reader_key)
        restored, warnings = restore_workspace(self.vault, "admin", self.key)
        self.assertEqual({p["name"] for p in restored["projects"]}, {"A", "B"})
        self.assertEqual(warnings, [])
        persist_workspace(self.vault, "admin", self.key, restored, set())
        other, _ = restore_workspace(self.vault, "reader", self.reader_key)
        self.assertEqual([p["name"] for p in other["projects"]], ["Private"])
        self.assertNotEqual(workspace_path(self.vault, "admin"), workspace_path(self.vault, "reader"))

    def test_deleted_projects_do_not_reappear_from_unchanged_documents(self):
        doc = self.document("Old")
        save_document(self.vault / "old.json", doc, "admin", self.key)
        restored, _ = restore_workspace(self.vault, "admin", self.key)
        persist_workspace(self.vault, "admin", self.key, restored, set())
        ids = {p["id"] for p in restored["projects"]}
        restored["projects"] = []
        persist_workspace(self.vault, "admin", self.key, restored, ids)
        again, _ = restore_workspace(self.vault, "admin", self.key)
        self.assertEqual(again["projects"], [])

    def test_new_files_are_discovered_after_snapshot_exists(self):
        persist_workspace(self.vault, "admin", self.key, self.document("A"), set())
        save_document(self.vault / "new.json", self.document("New"), "admin", self.key)
        again, _ = restore_workspace(self.vault, "admin", self.key)
        self.assertEqual({p["name"] for p in again["projects"]}, {"A", "New"})

    def test_account_login_saves_new_documents_once(self):
        persist_workspace(self.vault, "admin", self.key, self.document("A"), set())
        snapshot = workspace_path(self.vault, "admin")
        with patch("aura.auth.user_vault_root", return_value=self.vault):
            save_document(self.vault / "new.json", self.document("New"), "admin", self.key)
            restored, path, warnings, save_error = load_account_workspace(self.admin, self.key)
            self.assertEqual({p["name"] for p in restored["projects"]}, {"A", "New"})
            self.assertEqual((path, warnings, save_error), (snapshot, [], ""))
            self.assertEqual(len(load_document(snapshot, "admin", self.key)["projects"]), 2)
            with patch("aura.workspace.load_document", wraps=load_document) as read, patch(
                "aura.workspace.save_workspace_snapshot",
            ) as save:
                load_account_workspace(self.admin, self.key)
            save.assert_not_called()
            self.assertEqual(sum(call.args[0] == snapshot for call in read.call_args_list), 1)

    def test_large_legacy_snapshot_migrates_without_rereading_and_preserves_data(self):
        snapshot = workspace_path(self.vault, "admin")
        snapshot.parent.mkdir(parents=True)
        legacy = snapshot.with_suffix(".json")
        doc = self.document("Проект")
        doc["projects"][0].update(notes="Повторяющиеся данные " * 10000, mass=1.25, legacyNumber=2**80)
        save_document(legacy, doc, "admin", self.key)
        original = legacy.read_bytes()
        with patch("aura.auth.user_vault_root", return_value=self.vault), patch(
            "aura.workspace_format.LEGACY_STREAM_THRESHOLD", 1,
        ), patch("aura.workspace.load_document", wraps=load_document) as read:
            restored, path, warnings, save_error = load_account_workspace(self.admin, self.key)
            self.assertEqual(sum(call.args[0] == legacy for call in read.call_args_list), 1)
        self.assertEqual((path, warnings, save_error), (snapshot, [], ""))
        self.assertEqual(legacy.read_bytes(), original)
        self.assertEqual(load_document(snapshot, "admin", self.key), restored)
        self.assertEqual(restored["projects"], doc["projects"])
        with self.assertRaises(PermissionError):
            load_document(snapshot, "reader", self.reader_key)
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(snapshot)) as db, db:
            db.execute("DELETE FROM workspace_nodes WHERE path <> ''")
        with self.assertRaises(PermissionError):
            load_document(snapshot, "admin", self.key)

    def test_large_snapshot_reads_legacy_envelope_and_checks_integrity(self):
        path = self.vault / "large.json"
        doc = self.document("Проект")
        notes = "Данные" * 135000
        doc["projects"][0]["notes"] = notes
        save_document(path, doc, "admin", self.key)
        self.assertEqual(load_document(path, "admin", self.key)["projects"][0]["notes"], notes)
        with path.open("r+b") as stream:
            stream.seek(-7, 2)
            value = stream.read(1)
            stream.seek(-1, 1)
            stream.write(b"A" if value != b"A" else b"B")
        with self.assertRaises(PermissionError):
            load_document(path, "admin", self.key)

    def test_full_workspace_saves_without_reloading_and_detects_external_change(self):
        initial = self.document("Original")
        persist_workspace(self.vault, "admin", self.key, initial, set())
        state = {}
        with patch("aura.auth.user_vault_root", return_value=self.vault):
            doc, path, _, _ = load_account_workspace(self.admin, self.key, snapshot_state=state)
        doc["projects"][0]["name"] = "Edited"
        with patch("aura.workspace.load_document", side_effect=AssertionError("Unexpected reload")):
            saved = save_workspace_snapshot(path, "admin", self.key, doc, state[path])
        self.assertEqual(load_document(path, "admin", self.key)["projects"][0]["name"], "Edited")
        self.assertNotEqual(saved, state[path])
        with self.assertRaises(RuntimeError):
            save_workspace_snapshot(path, "admin", self.key, initial, state[path])
        self.assertEqual(load_document(path, "admin", self.key)["projects"][0]["name"], "Edited")

    def test_sqlite_updates_only_changed_part_and_rotates_encryption_key(self):
        import sqlite3
        from contextlib import closing

        doc = self.document("A")
        doc["projects"][0]["assemblies"] = [{"id": "a", "parts": [
            {"id": "p1", "name": "One"}, {"id": "p2", "name": "Two"},
        ]}]
        path = workspace_path(self.vault, "admin")
        revision = save_workspace_snapshot(path, "admin", self.key, doc, None)
        with closing(sqlite3.connect(path)) as db:
            before = dict(db.execute("SELECT path, payload FROM workspace_nodes"))
            doc["projects"][0]["assemblies"][0]["parts"][0]["name"] = "Edited"
            revision = save_workspace_snapshot(path, "admin", self.key, doc, revision)
            after = dict(db.execute("SELECT path, payload FROM workspace_nodes"))
        self.assertEqual([p for p in before if before[p] != after[p]],
                         ["/projects/000000000000/assemblies/000000000000/parts/000000000000"])
        new_key = b"n" * len(self.key)
        save_workspace_snapshot(path, "admin", new_key, doc, revision, previous_key=self.key)
        with self.assertRaises(PermissionError):
            load_document(path, "admin", self.key)
        self.assertEqual(load_document(path, "admin", new_key)["projects"], doc["projects"])

    def test_login_opens_only_selected_project_and_keeps_closed_projects_in_autosave(self):
        doc = self.document("A")
        doc["projects"].append(new_project("B"))
        for index, project in enumerate(doc["projects"]):
            project["assemblies"] = [{"id": f"a{index}", "parts": [{"id": f"p{index}", "name": "Original"}]}]
        path = workspace_path(self.vault, "admin")
        token = save_workspace_snapshot(path, "admin", self.key, doc, None)
        with patch("aura.auth.user_vault_root", return_value=self.vault):
            restored, _, warnings, error = load_account_workspace(self.admin, self.key)
        self.assertEqual((warnings, error), ([], ""))
        first, second = restored["projects"]
        self.assertTrue(is_deferred(first) and is_deferred(second))
        self.assertEqual(dict(first)["assemblies"], [])
        self.assertEqual(dict(second)["assemblies"], [])

        app = AuraApp.__new__(AuraApp)
        app.doc, app.user, app._building = restored, self.admin, False
        app.root, app.tree = Mock(), Mock()
        app.current_ref = Mock(return_value=("project", first["id"], None, None))
        app._pending_tree = {first["id"]: (first["id"], first, None, {}, False)}
        app._inserting_tree = {}
        app._insert_tree_batch = Mock()
        app.show_selection, app.update_header_cost = Mock(), Mock()
        app.on_tree_select()
        self.assertFalse(is_deferred(first))
        self.assertTrue(is_deferred(second))
        self.assertEqual(restored["selection"]["projectId"], first["id"])
        app.tree.item.assert_called_with(first["id"], open=True)

        first["assemblies"][0]["parts"][0]["name"] = "Edited"
        token = save_workspace_snapshot(path, "admin", self.key, restored, token)
        self.assertTrue(is_deferred(second))
        self.assertEqual(load_document(path, "admin", self.key)["projects"][1], doc["projects"][1])
        self.assertEqual(second["assemblies"][0]["parts"][0]["name"], "Original")
        self.assertEqual(save_workspace_snapshot(path, "admin", self.key, restored, token), token)

    def test_autosave_rename_rebases_without_overwriting_other_edits(self):
        doc = self.document("Original")
        project = doc["projects"][0]
        project["assemblies"] = [{"id": "assembly", "parts": [{"id": "part", "name": "Part"}]}]
        snapshot = workspace_path(self.vault, "admin")
        revision = save_workspace_snapshot(snapshot, "admin", self.key, doc, None)

        app = AuraApp.__new__(AuraApp)
        app.user, app._file_key = self.admin, self.key
        app.doc = load_document(snapshot, "admin", self.key, project_index=True)
        app._workspace_snapshot = {snapshot: revision}
        app._cancel_autosave, app.refresh_all = Mock(), Mock()
        app._workspace_other_edits = False
        name_field = ("part", project["id"], "assembly", "part", "name")
        app._workspace_name_edits = {name_field: ("Part", "")}
        app.doc["projects"][0]["assemblies"][0]["parts"][0]["name"] = ""

        project["notes"] = "Notes from another window"
        revision = save_workspace_snapshot(snapshot, "admin", self.key, doc, revision)
        with patch("aura.auth.user_vault_root", return_value=self.vault):
            self.assertTrue(app._save_workspace())
        self.assertNotEqual(app._workspace_snapshot[snapshot], revision)
        self.assertEqual(app._workspace_name_edits, {})
        self.assertEqual(app.doc["projects"][0]["notes"], project["notes"])
        part = load_document(snapshot, "admin", self.key)["projects"][0]["assemblies"][0]["parts"][0]
        self.assertEqual(part["name"], "")

        from aura.workspace import save_workspace_names

        with self.assertRaises(WorkspaceConflict):
            save_workspace_names(snapshot, "admin", self.key, {name_field: ("Part", "Stale edit")}, {})
        self.assertEqual(load_document(snapshot, "admin", self.key)["projects"][0]["assemblies"][0]["parts"][0]["name"], "")

    def test_export_and_reordering_preserve_closed_project_composition(self):
        doc = self.document("A")
        doc["projects"].append(new_project("B"))
        doc["projects"][1]["assemblies"] = [{"id": "assembly", "parts": [{"id": "part"}]}]
        path = workspace_path(self.vault, "admin")
        token = save_workspace_snapshot(path, "admin", self.key, doc, None)
        restored = load_document(path, "admin", self.key, project_index=True)
        self.assertTrue(is_deferred(restored["projects"][1]))
        restored["projects"].pop(0)
        save_workspace_snapshot(path, "admin", self.key, restored, token)
        self.assertEqual(load_document(path, "admin", self.key)["projects"], doc["projects"][1:])

        restored = load_document(path, "admin", self.key, project_index=True)
        self.assertTrue(is_deferred(restored["projects"][0]))
        export = self.vault / "export.json"
        save_document(export, restored, "admin", self.key)
        self.assertEqual(load_document(export, "admin", self.key)["projects"], doc["projects"][1:])

    def test_editing_another_document_preserves_previous_projects(self):
        first, second = self.document("A"), self.document("B")
        first["cad"]["links"] = [{"id": "link-a", "projectId": first["projects"][0]["id"]}]
        persist_workspace(self.vault, "admin", self.key, first, set())
        persist_workspace(self.vault, "admin", self.key, second, set())
        second["projects"][0]["name"] = "Updated B"
        persist_workspace(self.vault, "admin", self.key, second, {p["id"] for p in second["projects"]})
        restored, _ = restore_workspace(self.vault, "admin", self.key)
        self.assertEqual({p["name"] for p in restored["projects"]}, {"A", "Updated B"})
        self.assertEqual(restored["cad"]["links"][0]["id"], "link-a")

    def test_permission_updates_apply_to_existing_sessions_and_storage(self):
        stale_session = deepcopy(self.reader)
        self.assertTrue(auth.can_edit(stale_session))
        auth.set_edit_permission("admin", "reader", False)
        self.assertFalse(auth.can_edit(stale_session))
        with self.assertRaises(PermissionError):
            persist_workspace(self.vault, "reader", self.reader_key, self.document("Blocked"), set())
        with self.assertRaises(PermissionError):
            auth.set_edit_permission("reader", "reader", True)
        with self.assertRaises(ValueError):
            auth.set_edit_permission("admin", "admin", False)
        auth.set_edit_permission("admin", "reader", True)
        self.assertTrue(auth.can_edit(stale_session))

    def test_viewer_can_restore_but_ui_commands_cannot_mutate(self):
        doc = self.document("Read me")
        persist_workspace(self.vault, "reader", self.reader_key, doc, set())
        auth.set_edit_permission("admin", "reader", False)
        restored, _ = restore_workspace(self.vault, "reader", self.reader_key)
        self.assertEqual(restored["projects"][0]["name"], "Read me")
        app = AuraApp.__new__(AuraApp)
        app.user, app.doc = self.reader, restored
        before = deepcopy(restored)
        with patch("aura.app.messagebox.showinfo"):
            for method in (app.add_project, app.file_new, app.file_import, app.file_save,
                           app.cad_import_file, app.delete_selected, app.duplicate_selected):
                self.assertFalse(method())
        self.assertEqual(app.doc, before)

    def test_corrupted_snapshot_is_not_replaced(self):
        path = workspace_path(self.vault, "admin")
        path.parent.mkdir(parents=True)
        path.write_text("broken", encoding="utf-8")
        with self.assertRaises(ValueError):
            restore_workspace(self.vault, "admin", self.key)
        with self.assertRaises(ValueError):
            persist_workspace(self.vault, "admin", self.key, self.document("A"), set())
        self.assertEqual(path.read_text(), "broken")

    def test_failed_atomic_save_preserves_previous_document(self):
        path = self.vault / "document.json"
        save_document(path, self.document("Original"), "admin", self.key)
        with patch("os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(OSError):
                save_document(path, self.document("Changed"), "admin", self.key)
        self.assertEqual(load_document(path, "admin", self.key)["projects"][0]["name"], "Original")
        self.assertFalse(list(self.vault.glob("*.tmp")))
