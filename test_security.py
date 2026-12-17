#!/usr/bin/env python3
"""Exercise static-file isolation over HTTP using disposable accounts and files."""
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest


HERE = Path(__file__).resolve().parent


class StaticIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="glyph-security-")
        cls.root = Path(cls.temp.name)
        for name in ("server.py", "index.html", "login.html", "legal.html",
                     "contact.html", "manifest.json", "sw.js", "codex.js", "codex.css", "cookies.js", "cookies.css",
                     "glyph_connect.py", "glyph_oauth.py", "glyph_tools.py", "glyph_chat.py", 'glyph_workspace_store.py', 'glyph_workspace_records.py', 'glyph_workspaces.py', 'glyph_workspace_routes.py', 'glyph_workspace_ai.py', 'glyph_workspace_tools.py', 'glyph_plan_oauth.py', 'glyph_plan_accounts.py', 'glyph_plan_routes.py', 'workspaces.js', 'workspaces.css', 'workspace_views.js', 'workspace_settings.js', 'chatgpt.js'):
            shutil.copy2(HERE / name, cls.root / name)
        shutil.copytree(HERE / "icons", cls.root / "icons")
        for name in ('glyph_planner.py', 'glyph_planner_schedule.py', 'glyph_planner_routes.py', 'glyph_planner.js', 'glyph_planner.css', 'glyph_diary.py', 'glyph_push.py', 'glyph_app_bridge.js', 'glyph_shell.js', 'glyph_shell.css', 'glyph_diary.js', 'glyph_notifications.js', 'glyph_team.js'):
            shutil.copy2(HERE / name, cls.root / name)
        for name in ("server.py.bak", ".env", "contact_messages.jsonl", "shares.json"):
            (cls.root / name).write_text("PRIVATE TEST FIXTURE", encoding="utf-8")
        (cls.root / "icons" / "private.json").write_text("PRIVATE TEST FIXTURE")
        # A real shares store must be valid JSON for the note API.
        (cls.root / "shares.json").write_text("{}")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("DAKSH_")}
        env.update(GLYPH_HOST="127.0.0.1", GLYPH_PORT=str(cls.port))
        cls.proc = subprocess.Popen(
            [sys.executable, str(cls.root / "server.py")], env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", cls.port), timeout=.2):
                    break
            except OSError:
                if cls.proc.poll() is not None:
                    raise RuntimeError("Disposable Glyph server exited")
                time.sleep(.05)
        else:
            raise RuntimeError("Disposable Glyph server did not start")
        cls.cookies = {}
        for user in ("alice", "bob"):
            status, _, headers = cls.request("POST", "/api/auth/signup", body={
                "username": user, "password": "fixture-password-long"})
            if status != 200:
                raise AssertionError("Disposable signup failed")
            cls.cookies[user] = headers["set-cookie"].split(";", 1)[0]
        status, _, _ = cls.request("PUT", "/api/notes/secret", user="alice", body={
            "title": "Privatefixture", "body": "ALICE PRIVATE NOTE"})
        if status != 200:
            raise AssertionError("Disposable note creation failed")
        cls.note_path = next((cls.root / "users" / "alice" / "vault").glob("*private*.md"), None)
        if cls.note_path is None:
            cls.note_path = next(path for path in
                (cls.root / "users" / "alice" / "vault").glob("*.md")
                if "ALICE PRIVATE NOTE" in path.read_text())
        attachments = cls.root / "users" / "alice" / "vault" / "attachments"
        attachments.mkdir()
        cls.attachment_data = (cls.root / "icons" / "192.png").read_bytes()
        (attachments / "fixture.png").write_bytes(cls.attachment_data)

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait()
        cls.temp.cleanup()

    @classmethod
    def request(cls, method, path, user=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if user:
            headers["Cookie"] = cls.cookies[user]
        conn.request(method, path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        result = response.status, response.read(), dict(response.getheaders())
        result = result[0], result[1], {key.lower(): value for key, value in result[2].items()}
        conn.close()
        return result

    def test_chatgpt_routes_require_authentication_and_csrf(self):
        status,_,_=self.request('GET','/api/chatgpt/status')
        self.assertEqual(status,401)
        status,data,headers=self.request('GET','/api/chatgpt/status',user='alice')
        self.assertEqual(status,200)
        self.assertIn('no-store',headers['cache-control'])
        self.assertNotIn('access_token',json.loads(data))
        for path in ('link','select','disconnect','answer'):
            status,_,_=self.request('POST','/api/chatgpt/'+path,user='alice',body={})
            self.assertEqual(status,403,path)
        status,_,_=self.request('POST','/api/chatgpt/pair/complete',body={'code':'invalid','credentials':{}})
        self.assertIn(status,(404,503))

    def test_authenticated_requests_cannot_read_private_files(self):
        paths = ["/users.json", "/shares.json", "/server.py", "/server.py.bak", "/glyph_oauth.py", "/glyph_plan_accounts.py", "/users/.glyph-plan/host.json", "/glyph_connect.py", "/users/.glyph-connect/oauth.sqlite3",
                 "/.env", "/contact_messages.jsonl", "/login.html", "/unknown.txt",
                 "/" + self.note_path.relative_to(self.root).as_posix(),
                 "/users/alice/vault/.glyph/secret.json",
                 "/users/alice/vault/attachments/fixture.png"]
        for user in ("alice", "bob"):
            for path in paths:
                with self.subTest(user=user, path=path):
                    status, data, _ = self.request("GET", path, user=user)
                    self.assertEqual(status, 404)
                    self.assertEqual(json.loads(data), {"error": "not found"})

    def test_public_asset_prefix_cannot_expose_unapproved_files(self):
        paths = ["/icons/private.json", "/icons/../users.json",
                 "/icons/../../users.json", "/icons/%2e%2e/users.json",
                 "/icons//private.json", "/icons/192.png/../private.json"]
        for user in (None, "bob"):
            for path in paths:
                with self.subTest(user=user, path=path):
                    status, data, _ = self.request("GET", path, user=user)
                    self.assertEqual(status, 404)
                    self.assertNotIn(b"PRIVATE TEST FIXTURE", data)

    def test_public_pages_and_pwa_assets_still_load(self):
        for path in ("/login", "/signup", "/legal", "/privacy", "/terms", "/contact",
                     "/manifest.json", "/sw.js", "/chatgpt.js", "/glyph_notifications.js", "/glyph_team.js", "/icons/192.png", "/icons/512.png"):
            with self.subTest(path=path):
                status, data, _ = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertTrue(data)

    def test_public_asset_symlink_cannot_read_private_file(self):
        icon = self.root / "icons" / "192.png"
        original = icon.read_bytes()
        icon.unlink()
        icon.symlink_to(self.root / "users.json")
        try:
            status, data, _ = self.request("GET", "/icons/192.png")
            self.assertEqual(status, 404)
            self.assertEqual(json.loads(data), {"error": "not found"})
        finally:
            icon.unlink()
            icon.write_bytes(original)

    def test_private_api_remains_scoped_to_account(self):
        status, data, _ = self.request("GET", "/api/notes/secret", user="alice")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["body"], "ALICE PRIVATE NOTE")
        status, _, _ = self.request("GET", "/api/notes/secret", user="bob")
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", "/api/shared/alice/secret", user="bob")
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", "/", user="alice")
        self.assertEqual(status, 200)

    def test_attachment_api_remains_scoped_to_account(self):
        status, data, _ = self.request("GET", "/api/file/fixture.png", user="alice")
        self.assertEqual(status, 200)
        self.assertEqual(data, self.attachment_data)
        status, _, _ = self.request("GET", "/api/file/fixture.png", user="bob")
        self.assertEqual(status, 404)

    def test_public_asset_directory_symlink_cannot_read_private_file(self):
        icons = self.root / "icons"
        saved = self.root / "saved-icons"
        private = self.root / "private-icons"
        private.mkdir()
        (private / "192.png").write_text("PRIVATE TEST FIXTURE")
        icons.rename(saved)
        icons.symlink_to(private, target_is_directory=True)
        try:
            status, data, _ = self.request("GET", "/icons/192.png")
            self.assertEqual(status, 404)
            self.assertNotIn(b"PRIVATE TEST FIXTURE", data)
        finally:
            icons.unlink()
            saved.rename(icons)
            shutil.rmtree(private)

    def test_logged_out_private_requests_require_authentication(self):
        for path in ("/users.json", "/api/notes/secret", "/server.py"):
            with self.subTest(path=path):
                status, _, _ = self.request("GET", path)
                self.assertEqual(status, 401)
        status, _, headers = self.request("GET", "/")
        self.assertEqual(status, 302)
        self.assertEqual(headers["location"], "/login")


if __name__ == "__main__":
    unittest.main(verbosity=2)
