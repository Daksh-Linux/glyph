"""Exercise note tools against disposable real Glyph vaults."""
import os
from pathlib import Path
import tempfile
import unittest
import server
from glyph_tools import GlyphTools, ToolError


class NoteToolsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="glyph-tools-")
        self.root = Path(self.temp.name).resolve()
        self.old = server.USERS_ROOT
        server.USERS_ROOT = str(self.root / "users")
        for user in ("alice", "bob"):
            Path(server.user_vault(user), ".glyph").mkdir(parents=True)
        self.tools = GlyphTools(server, "https://glyph.example.test")

    def tearDown(self):
        server.USERS_ROOT = self.old
        self.temp.cleanup()

    def create(self, user="alice", title="Sample", content="Original"):
        return self.tools.run(user, "glyph_create_note", {"title": title, "content": content})

    def test_full_note_round_trip(self):
        note = self.create(content="Meeting action list")
        self.assertTrue(note["url"].endswith("/#/n/" + note["id"]))
        self.assertEqual(self.tools.run("alice", "glyph_read_note", {"id": note["id"]}), note)
        self.assertEqual(len(self.tools.run("alice", "glyph_search_notes", {"query": "action"})["notes"]), 1)
        self.assertEqual(self.tools.run("bob", "glyph_list_notes", {})["total"], 0)
        with self.assertRaises(ToolError):
            self.tools.run("bob", "glyph_read_note", {"id": note["id"]})

    def test_update_preserves_drawing_and_metadata_and_rejects_stale_revision(self):
        vault = server.user_vault("alice")
        original = server.write_note(vault, "original", "Own", "Text", [{"fixture": "ink"}], None, True, "★", 4)
        result = self.tools.run("alice", "glyph_update_note", {"id": "original", "revision": original["revision"], "content": "Revised"})
        actual = server.read_note(vault, "original")
        self.assertEqual(actual["strokes"], [{"fixture": "ink"}])
        self.assertEqual((actual["pinned"], actual["icon"], actual["order"]), (True, "★", 4))
        with self.assertRaises(ToolError) as error:
            self.tools.run("alice", "glyph_update_note", {"id": "original", "revision": original["revision"], "content": "Stale"})
        self.assertEqual(error.exception.code, "conflict")
        self.assertEqual(error.exception.current["revision"], result["revision"])
        self.assertEqual(server.read_note(vault, "original")["body"], "Revised")

    def test_parent_cycles_and_cross_account_parent_are_rejected(self):
        parent = self.create(title="Parent")
        child = self.tools.run("alice", "glyph_create_note", {"title": "Child", "content": "", "parent_id": parent["id"]})
        with self.assertRaises(ToolError):
            self.tools.run("alice", "glyph_update_note", {"id": parent["id"], "revision": parent["revision"], "parent_id": child["id"]})
        other = self.create("bob")
        with self.assertRaises(ToolError):
            self.tools.run("alice", "glyph_create_note", {"title": "Bad", "content": "", "parent_id": other["id"]})

    def test_linked_note_and_ink_cannot_expose_another_account(self):
        other = self.create("bob", "Secret", "BOB PRIVATE")
        bob_path = Path(server.find_path(server.user_vault("bob"), other["id"]))
        link = Path(server.user_vault("alice"), "Linked.md")
        link.symlink_to(bob_path)
        for name, args in (("glyph_read_note", {"id": other["id"]}), ("glyph_list_notes", {}), ("glyph_search_notes", {"query": "PRIVATE"})):
            with self.assertRaises(ToolError) as error:
                self.tools.run("alice", name, args)
            self.assertEqual(error.exception.code, "unsafe_storage")
        link.unlink()
        own = self.create()
        Path(server.sidecar(server.user_vault("alice"), own["id"])).symlink_to(bob_path)
        with self.assertRaises(ToolError):
            self.tools.run("alice", "glyph_read_note", {"id": own["id"]})

    def test_linked_vault_and_hardlinked_note_are_rejected(self):
        vault = Path(server.user_vault("alice"))
        vault.rename(vault.with_name("original"))
        vault.symlink_to(Path(server.user_vault("bob")), target_is_directory=True)
        with self.assertRaises(ToolError):
            self.tools.run("alice", "glyph_list_notes", {})
        vault.unlink()
        vault.with_name("original").rename(vault)
        other = self.create("bob")
        os.link(server.find_path(server.user_vault("bob"), other["id"]), vault / "Linked.md")
        with self.assertRaises(ToolError):
            self.tools.run("alice", "glyph_list_notes", {})

    def test_predictable_temp_symlink_cannot_redirect_save(self):
        note = self.create()
        path = Path(server.find_path(server.user_vault("alice"), note["id"]))
        outside = self.root / "outside.txt"
        outside.write_text("UNTOUCHED")
        Path(str(path) + ".tmp").symlink_to(outside)
        self.tools.run("alice", "glyph_update_note", {"id": note["id"], "revision": note["revision"], "content": "Updated"})
        self.assertEqual(outside.read_text(), "UNTOUCHED")
        self.assertFalse(list(path.parent.glob(".glyph-save-*")))

    def test_invalid_arguments_fail_without_writing(self):
        for name, args in (("glyph_create_note", {"title": "", "content": "bad"}), ("glyph_create_note", {"title": "New", "content": "x", "username": "bob"}), ("glyph_read_note", {"id": "../../bob"}), ("glyph_list_notes", {"limit": True}), ("execute_shell", {"command": "ls"})):
            with self.assertRaises(ToolError):
                self.tools.run("alice", name, args)
        self.assertEqual(self.tools.run("alice", "glyph_list_notes", {})["total"], 0)


if __name__ == "__main__":
    unittest.main()
