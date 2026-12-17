"""Bulk changes use temporary vaults and the normal Markdown and ink stores."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import server


class PageOrganization(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(server, "USERS_ROOT", tmp))
        self.enterContext(patch.object(server, "SHARES_FILE", str(Path(tmp) / "shares.json")))
        self.vault = server.user_vault("reader")
        Path(self.vault, ".glyph").mkdir(parents=True)
        self.ink = [{"points": [[1, 2], [3, 4]]}]
        server.write_note(self.vault, "a", "Alpha", "My text\n\n<page:b>", self.ink)
        server.write_note(self.vault, "b", "Beta", "Child", None, parent="a")
        server.write_note(self.vault, "c", "Gamma", "Other", None)

    def snapshot(self):
        return {path.name: path.read_bytes() for path in Path(self.vault).rglob("*") if path.is_file()}

    def test_group_retry_and_cycle_check_preserve_content(self):
        args = dict(action="group", ids=["a", "b", "c"], group="1" * 32, title="Courses")
        server.organize_pages("reader", args)
        grouped = self.snapshot()
        server.organize_pages("reader", args)
        with self.assertRaises(ValueError):
            server.organize_pages("reader", dict(action="move", ids=["a", "c"], parent="b"))
        self.assertEqual(self.snapshot(), grouped)
        self.assertEqual(server.read_note(self.vault, "b")["parent"], "a")
        self.assertEqual(server.read_note(self.vault, "a")["strokes"], self.ink)

    def test_failed_group_rolls_back_prior_writes(self):
        before = self.snapshot()
        write = server._atomic_write
        def interrupted(path, content):
            if Path(path).name == "Courses.md":
                raise OSError("interrupted group creation")
            write(path, content)
        with patch.object(server, "_atomic_write", side_effect=interrupted), self.assertRaises(OSError):
            server.organize_pages("reader", dict(action="group", ids=["a", "c"], group="2" * 32, title="Courses"))
        self.assertEqual(self.snapshot(), before)

    def test_failed_share_cleanup_restores_notes_cards_and_ink(self):
        server.create_share("reader", "a")
        before = self.snapshot()
        with patch.object(server, "save_shares", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            server.organize_pages("reader", dict(action="trash", ids=["a", "b"]))
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(server.get_share("reader", "a"))
        server.organize_pages("reader", dict(action="trash", ids=["a", "b"]))
        self.assertIsNone(server.get_share("reader", "a"))
        server.restore_note(self.vault, "a")
        self.assertEqual(server.read_note(self.vault, "a")["strokes"], self.ink)

    def test_missing_page_and_stale_order_leave_vault_unchanged(self):
        before = self.snapshot()
        with self.assertRaises(ValueError):
            server.organize_pages("reader", dict(action="trash", ids=["c", "absent"]))
        with self.assertRaises(ValueError):
            server.organize_pages("reader", dict(action="arrange", ids=["a"],
                groups=[{"ids":["c","a"], "previous":[7,8]}]))
        self.assertEqual(self.snapshot(), before)

    def test_move_and_reorder_two_pages_together(self):
        server.write_note(self.vault, "d", "Delta", "Already here", None, parent="c")
        result = server.organize_pages("reader", dict(action="move", ids=["b", "a"], parent="c"))
        self.assertEqual(result["reveal"], "c")
        self.assertEqual(server.read_note(self.vault, "b")["parent"], "a")
        server.organize_pages("reader", dict(action="move", ids=["b", "d"], parent=None))
        peers = [server.read_note(self.vault, i) for i in ("d", "b", "c")]
        order = dict(ids=[n["id"] for n in peers], previous=[n["order"] for n in peers])
        request = dict(action="arrange", ids=["d","b"], groups=[order])
        server.organize_pages("reader", request)
        server.organize_pages("reader", request)
        self.assertEqual([server.read_note(self.vault, i)["order"] for i in ("d","b","c")], [1,2,3])
