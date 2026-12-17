import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import server


class EmptyNoteCleanup(unittest.TestCase):
    day = 24 * 60 * 60

    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(server, "USERS_ROOT", root))
        self.enterContext(patch.object(server, "SHARES_FILE", str(Path(root) / "shares.json")))
        self.enterContext(patch.object(server, "EMPTY_NOTE_CLEANUP_USERS", {"reader"}))
        self.start = int(server.time.time())
        self.clock = self.enterContext(patch.object(server.time, "time", return_value=self.start))
        self.vault = server.user_vault("reader")
        Path(self.vault, ".glyph").mkdir(parents=True)

    def save(self, note_id, **kw):
        data = dict(title="untitled", body="", strokes=[])
        data.update(kw)
        return server.write_note(self.vault, note_id, **data)

    def test_elapsed_time_survives_noop_saves_and_restore_keeps_page(self):
        self.save("a")
        self.clock.return_value += self.day - 1
        self.save("a", body=" \n")
        self.assertEqual(server.clean_empty_pages("reader")[0], 0)
        self.clock.return_value += 1
        self.assertEqual(server.clean_empty_pages("reader")[0], 1)
        self.assertEqual([n["id"] for n in server.list_trash(self.vault)], ["a"])
        with server.NOTE_LOCK:
            server.restore_note(self.vault, "a")
        self.clock.return_value += self.day * 3
        self.assertEqual(server.clean_empty_pages("reader")[0], 0)
        self.assertIsNotNone(server.read_note(self.vault, "a"))

    def test_written_drawn_and_deliberately_named_pages_survive_clearing(self):
        for i, kwargs in [("words", {"body":"A sentence."}), ("sketch", {"strokes":[{"points":[[0,1]]}]}),
                          ("attachment", {"body":"![scan](/scan.png)"}), ("named", {"title":"Physics"})]:
            self.save(i, **kwargs)
            self.save(i)
        self.save("pinned", pinned=True)
        self.save("icon", icon="*")
        self.clock.return_value += self.day + 1
        self.assertEqual(server.clean_empty_pages("reader")[0], 0)

    def test_parent_and_shared_pages_survive_and_expired_child_card_is_removed(self):
        self.save("folder")
        self.save("child", title="Lesson", parent="folder")
        self.save("direct")
        self.save("team")
        self.save("inteam", parent="team")
        server.create_share("reader", "direct")
        server.create_share("reader", "team", recursive=True)
        self.save("parent", title="Math", body="Notes\n\n<page:temp>")
        self.save("temp", parent="parent")
        self.clock.return_value += self.day
        self.assertEqual(server.clean_empty_pages("reader")[0], 1)
        self.assertEqual([n["id"] for n in server.list_trash(self.vault)], ["temp"])
        self.assertNotIn("<page:temp>", server.read_note(self.vault, "parent")["body"])

    def test_legacy_pages_use_the_later_of_last_save_and_file_change(self):
        for i, mtime in [("old", self.start), ("recent", self.start + self.day)]:
            path = Path(self.vault, "untitled-" + ("2" if i == "old" else "3") + ".md")
            path.write_text(f"---\nid: {i}\nupdated: {self.start}\n---\n\n", encoding="utf-8")
            os.utime(path, (mtime, mtime))
        self.clock.return_value += self.day
        self.assertEqual(server.clean_empty_pages("reader")[0], 1)
        self.assertEqual([n["id"] for n in server.list_trash(self.vault)], ["old"])
        restored = server.restore_note(self.vault, "old")
        self.assertEqual(restored["unused_since"], 0)
        self.clock.return_value += self.day
        self.assertEqual(server.clean_empty_pages("reader")[0], 1)
        self.assertIsNotNone(server.read_note(self.vault, "old"))

    def test_background_worker_scans_enabled_vaults_and_stops(self):
        self.save("a")
        other = server.user_vault("other")
        Path(other, ".glyph").mkdir(parents=True)
        server.write_note(other, "b", "untitled", "", [])
        self.clock.return_value += self.day
        stop = server.threading.Event()
        with patch.object(server.EMPTY_NOTE_WAKE, "wait", side_effect=lambda _: stop.set()):
            server.empty_page_worker(stop)
        self.assertIsNone(server.read_note(self.vault, "a"))
        self.assertIsNotNone(server.read_note(other, "b"))

    def test_unreadable_share_registry_skips_removal(self):
        self.save("a")
        Path(server.SHARES_FILE).write_text("{", encoding="utf-8")
        self.clock.return_value += self.day
        with self.assertRaises(json.JSONDecodeError):
            server.clean_empty_pages("reader")
        self.assertIsNotNone(server.read_note(self.vault, "a"))

    def test_idle_worker_wakes_for_new_draft_and_waits_for_its_deadline(self):
        Path(server.cleanup_settings_path("reader")).write_text(json.dumps({"enabled": True, "retention_minutes": 1}))
        stop = server.threading.Event()
        waits = []
        def wait(delay):
            waits.append(delay)
            if len(waits) == 1:
                self.clock.return_value += 2.25
                self.save("new")
                self.assertTrue(server.EMPTY_NOTE_WAKE.is_set())
            elif len(waits) == 2:
                self.assertIsNotNone(server.read_note(self.vault, "new"))
                self.clock.return_value += delay
            else:
                stop.set()
        with patch.object(server.EMPTY_NOTE_WAKE, "wait", side_effect=wait):
            server.empty_page_worker(stop)
        self.assertEqual(waits, [server.EMPTY_NOTE_CHECK_INTERVAL, 60.75, server.EMPTY_NOTE_CHECK_INTERVAL])
        self.assertEqual([n["id"] for n in server.list_trash(self.vault)], ["new"])

    def test_worker_rechecks_protections_at_scheduled_deadline(self):
        Path(server.cleanup_settings_path("reader")).write_text(json.dumps({"enabled": True, "retention_minutes": 1}))
        for note_id in ("written", "shared", "paused"):
            self.save(note_id)
        self.assertEqual(server.clean_empty_pages("reader"), (0, self.start + 60))
        self.save("written", body="Added before the minute elapsed")
        server.create_share("reader", "shared")
        self.clock.return_value += 60
        Path(server.cleanup_settings_path("reader")).write_text(json.dumps({"enabled": False, "retention_minutes": 1}))
        self.assertEqual(server.clean_empty_pages("reader"), (0, None))
        Path(server.cleanup_settings_path("reader")).write_text(json.dumps({"enabled": True, "retention_minutes": 1}))
        self.assertEqual(server.clean_empty_pages("reader"), (1, None))
        self.assertEqual([n["id"] for n in server.list_trash(self.vault)], ["paused"])

    def test_saved_toggle_and_interval_override_previous_configuration(self):
        self.save("a")
        path = Path(server.cleanup_settings_path("reader"))
        path.write_text(json.dumps({"enabled": False, "retention_minutes": 120}))
        self.clock.return_value += 3 * self.day
        self.assertEqual(server.clean_empty_pages("reader")[0], 0)
        path.write_text(json.dumps({"enabled": True, "retention_minutes": 4 * 1440}))
        self.assertEqual(server.clean_empty_pages("reader")[0], 0)
        self.clock.return_value += self.day
        self.assertEqual(server.clean_empty_pages("reader")[0], 1)

    def test_opt_in_from_settings_works_without_an_environment_default(self):
        with patch.object(server, "EMPTY_NOTE_CLEANUP_USERS", set()):
            self.assertFalse(server.cleanup_settings("reader")["enabled"])
            self.save("written", body="Keep this page")
            self.save("written")
            self.save("blank")
            Path(server.cleanup_settings_path("reader")).write_text(json.dumps({"enabled":True, "retention_minutes":5}))
            self.clock.return_value += 299
            self.assertEqual(server.clean_empty_pages("reader")[0], 0)
            self.clock.return_value += 1
            stop = server.threading.Event()
            with patch.object(server.EMPTY_NOTE_WAKE, "wait", side_effect=lambda _: stop.set()):
                server.empty_page_worker(stop)
            self.assertIsNone(server.read_note(self.vault, "blank"))
            self.assertIsNotNone(server.read_note(self.vault, "written"))

    def test_invalid_settings_never_enable_cleanup(self):
        self.save("a")
        self.clock.return_value += self.day
        path = Path(server.cleanup_settings_path("reader"))
        for enabled, minutes in [("off", 5), (False, 0), (True, -1), (True, 2.5), (True, True), (True, 2**53)]:
            with self.subTest(enabled=enabled, minutes=minutes):
                path.write_text(json.dumps({"enabled":enabled, "retention_minutes":minutes}))
                with self.assertRaises(OSError):
                    server.clean_empty_pages("reader")
        self.assertIsNotNone(server.read_note(self.vault, "a"))
