"""HTTP integration checks against a copied app and synthetic private notebooks.

No existing users, credentials, notes, sharing records, or OAuth databases are
copied into the disposable server. No model request is made by these tests.
"""

import base64
import hashlib
import http.client
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit


HERE = Path(__file__).resolve().parent


class FormInputs(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.fields = {}
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name"):
            self.fields[attrs["name"]] = attrs.get("value", "")


class CodexIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="glyph-codex-integration-")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name).resolve()
        # Copy implementation and public assets only, including new modules
        # introduced by this feature. The source checkout's users/ is untouched.
        for path in HERE.iterdir():
            if not path.is_file():
                continue
            implementation = path.suffix == ".py" and not path.name.startswith("test_")
            asset = path.suffix in (".html", ".css", ".js") or path.name == "manifest.json"
            if implementation or asset:
                shutil.copy2(path, cls.root / path.name)
        shutil.copytree(HERE / "icons", cls.root / "icons")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        cls.origin = "http://127.0.0.1:" + str(cls.port)
        cls.resource = cls.origin + "/mcp"
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("DAKSH_", "GLYPH_"))}
        env.update(GLYPH_HOST="127.0.0.1", GLYPH_PORT=str(cls.port),
                   GLYPH_PUBLIC_URL=cls.origin)
        cls.log = open(cls.root / "server-test.log", "w+", encoding="utf-8")
        cls.addClassCleanup(cls.log.close)
        cls.proc = subprocess.Popen([sys.executable, str(cls.root / "server.py")],
                                    cwd=str(cls.root), env=env,
                                    stdout=cls.log, stderr=cls.log)
        cls.addClassCleanup(cls.stop_server)
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", cls.port), timeout=.2):
                    break
            except OSError:
                if cls.proc.poll() is not None:
                    cls.log.flush()
                    cls.log.seek(0)
                    raise RuntimeError("Disposable Glyph server exited: " + cls.log.read())
                time.sleep(.05)
        else:
            raise RuntimeError("Disposable Glyph server did not start")
        cls.cookies = {}
        for user in ("alice", "bob"):
            status, body, headers = cls.request("POST", "/api/auth/signup", body={
                "username": user, "password": "synthetic-test-password"})
            if status != 200:
                raise AssertionError("Synthetic signup failed: " + str(body))
            cls.cookies[user] = headers["set-cookie"].split(";", 1)[0]

    @classmethod
    def stop_server(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
            cls.proc.wait(timeout=5)

    @classmethod
    def request(cls, method, path, *, user=None, body=None, bearer=None,
                form=False, extra_headers=None):
        headers = {"Accept": "application/json, text/event-stream"}
        if user:
            headers["Cookie"] = cls.cookies[user]
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded" if form else "application/json"
            body = urlencode(body) if form else json.dumps(body)
        headers.update(extra_headers or {})
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers)
            response = conn.getresponse()
            raw = response.read()
            returned_headers = {key.lower(): value for key, value in response.getheaders()}
            decoded = raw.decode("utf-8")
            if "application/json" in returned_headers.get("content-type", ""):
                decoded = json.loads(decoded) if decoded else None
            return response.status, decoded, returned_headers
        finally:
            conn.close()

    def status(self, user="alice"):
        status, body, headers = self.request("GET", "/api/codex/status", user=user)
        self.assertEqual(status, 200, body)
        self.assertIsInstance(body.get("csrf"), str)
        self.assertIn("no-store", headers.get("cache-control", ""))
        return body

    def personal(self, user="alice"):
        csrf = self.status(user)["csrf"]
        status, body, headers = self.request("POST", "/api/codex/token", user=user,
                                            body={"name": "Synthetic desktop", "csrf": csrf},
                                            extra_headers={"Origin": self.origin})
        self.assertEqual(status, 200, body)
        self.assertIsInstance(body.get("token"), str)
        self.assertIn("no-store", headers.get("cache-control", ""))
        return body

    def rpc(self, method, *, token=None, params=None, user=None, extra_headers=None):
        return self.request("POST", "/mcp", user=user, bearer=token,
                            body={"jsonrpc": "2.0", "id": 1, "method": method,
                                  "params": params or {}}, extra_headers=extra_headers)

    def call(self, token, name, arguments):
        status, body, _ = self.rpc("tools/call", token=token,
                                   params={"name": name, "arguments": arguments})
        self.assertEqual(status, 200, body)
        self.assertEqual(body.get("id"), 1)
        self.assertIn("result", body, body)
        return body["result"]

    def success(self, result):
        self.assertFalse(result.get("isError", False), result)
        self.assertIsInstance(result.get("structuredContent"), dict, result)
        return result["structuredContent"]

    def register(self):
        status, client, _ = self.request("POST", "/oauth/register", body={
            "client_name": "Synthetic Codex", "redirect_uris": ["http://127.0.0.1:45678/callback"],
            "token_endpoint_auth_method": "none"})
        self.assertEqual(status, 201, client)
        return client

    def auth_query(self, client, **changes):
        verifier = "v" * 43
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = {"client_id": client["client_id"], "redirect_uri": client["redirect_uris"][0],
                 "response_type": "code", "resource": self.resource, "scope": "notes:read notes:write",
                 "code_challenge": challenge, "code_challenge_method": "S256", "state": "synthetic-client-state"}
        query.update(changes)
        return query

    def test_public_discovery_and_registration(self):
        status, body, _ = self.request("GET", "/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["resource"], self.resource)
        self.assertEqual(body["authorization_servers"], [self.origin])
        status, body, _ = self.request("GET", "/.well-known/oauth-authorization-server")
        self.assertEqual(status, 200, body)
        self.assertEqual(body["issuer"], self.origin)
        self.assertEqual(body["code_challenge_methods_supported"], ["S256"])
        self.assertTrue(body["authorization_response_iss_parameter_supported"])
        self.assertEqual(self.register()["token_endpoint_auth_method"], "none")
        status, body, _ = self.request("POST", "/oauth/register", body={"redirect_uris": ["http://remote.example/callback"]})
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"], "invalid_redirect_uri")

    def test_oauth_login_return_consent_pkce_and_bearer(self):
        client = self.register()
        query = self.auth_query(client)
        authorization_path = "/oauth/authorize?" + urlencode(query)
        status, _, headers = self.request("GET", authorization_path)
        self.assertEqual(status, 302)
        login = headers["location"]
        self.assertTrue(login.startswith("/login?"), login)
        self.assertIn("/oauth/authorize", str(parse_qs(urlsplit(login).query)))
        status, _, headers = self.request("GET", login, user="alice")
        self.assertEqual(status, 302)
        self.assertEqual(headers["location"], authorization_path)
        status, _, headers = self.request("GET", "/login?next=https%3A%2F%2Fattacker.example", user="alice")
        self.assertEqual(status, 302)
        self.assertEqual(headers["location"], "/")
        status, page, headers = self.request("GET", authorization_path, user="alice")
        self.assertEqual(status, 200, page)
        self.assertIn("no-store", headers.get("cache-control", ""))
        fields = FormInputs(page).fields
        self.assertIn("request_id", fields)
        self.assertIn("csrf", fields)
        consent = {"request_id": fields["request_id"], "csrf": "incorrect", "decision": "allow"}
        status, _, _ = self.request("POST", "/oauth/consent", user="alice", body=consent, form=True)
        self.assertEqual(status, 403)
        consent["csrf"] = fields["csrf"]
        status, _, _ = self.request("POST", "/oauth/consent", user="bob", body=consent, form=True)
        self.assertEqual(status, 403)
        status, _, headers = self.request("POST", "/oauth/consent", user="alice", body=consent, form=True)
        self.assertEqual(status, 302)
        callback = parse_qs(urlsplit(headers["location"]).query)
        self.assertEqual(callback["state"], ["synthetic-client-state"])
        self.assertEqual(callback["iss"], [self.origin])
        payload = {"grant_type": "authorization_code", "code": callback["code"][0],
                   "client_id": client["client_id"], "redirect_uri": client["redirect_uris"][0],
                   "resource": self.resource, "code_verifier": "wrong" * 12}
        status, body, _ = self.request("POST", "/oauth/token", body=payload, form=True)
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"], "invalid_grant")
        payload["code_verifier"] = "v" * 43
        status, body, headers = self.request("POST", "/oauth/token", body=payload, form=True)
        self.assertEqual(status, 200, body)
        self.assertIn("no-store", headers.get("cache-control", ""))
        self.assertEqual(body["token_type"], "Bearer")
        result = self.call(body["access_token"], "glyph_list_notes", {})
        self.assertIn("notes", self.success(result))
        status, _, _ = self.request("POST", "/oauth/token", body=payload, form=True)
        self.assertEqual(status, 400)

    def test_authorization_rejects_callback_audience_and_plain_pkce(self):
        client = self.register()
        for changes, error in [({"redirect_uri": "http://127.0.0.1:45678/other"}, "invalid_request"),
                               ({"resource": "https://other.example/mcp"}, "invalid_target"),
                               ({"code_challenge_method": "plain"}, "invalid_request")]:
            with self.subTest(changes=changes):
                status, body, _ = self.request("GET", "/oauth/authorize?" + urlencode(self.auth_query(client, **changes)), user="alice")
                self.assertEqual(status, 400, body)
                self.assertEqual(body["error"], error)

    def test_consent_form_keeps_same_origin_identity_without_cross_origin_referrer(self):
        client = self.register()
        status, page, headers = self.request(
            "GET", "/oauth/authorize?" + urlencode(self.auth_query(client)), user="alice")
        self.assertEqual(status, 200, page)
        # Fetch's Origin-header algorithm serializes non-CORS form POST origins
        # as null under no-referrer. same-origin retains Glyph's identity for
        # this POST while withholding the referrer from the external callback.
        self.assertEqual(headers.get("referrer-policy"), "same-origin")
        self.assertIn("no-store", headers.get("cache-control", ""))
        csp = headers.get("content-security-policy", "")
        self.assertIn("frame-ancestors 'none'", csp)
        directives = [directive.strip().split() for directive in csp.split(";")
                      if directive.strip()]
        form_sources = [directive[1:] for directive in directives
                        if directive[0] == "form-action"]
        # Browsers enforce form-action on the consent POST's redirect too.
        # Permit the exact registered callback origin, without broad sources.
        self.assertEqual(form_sources, [["'self'", "http://127.0.0.1:45678"]])
        self.assertNotIn("*", csp)
        self.assertIn('method="post" action="/oauth/consent"', page)

    def test_consent_rejects_callback_authorities_that_could_inject_csp(self):
        callbacks = ("https://evil.example;other/callback",
                     "https://evil.example'/callback",
                     "https://evil.example\\ignored/callback",
                     "http://[::1%x;other]/callback",
                     "http://[::1%x'other]/callback")
        for callback in callbacks:
            with self.subTest(callback=callback):
                status, client, _ = self.request("POST", "/oauth/register", body={
                    "client_name": "Synthetic unsafe callback",
                    "redirect_uris": [callback], "token_endpoint_auth_method": "none"})
                self.assertEqual(status, 201, client)
                status, body, headers = self.request(
                    "GET", "/oauth/authorize?" + urlencode(self.auth_query(client)),
                    user="alice")
                self.assertEqual(status, 400, body)
                self.assertEqual(body["error"], "invalid_redirect_uri")
                self.assertIn("application/json", headers["content-type"])
                self.assertNotIn(callback, headers.get("content-security-policy", ""))
                self.assertNotIn("request_id", body)

    def test_consent_origin_csrf_account_binding_and_replay_guards(self):
        client = self.register()
        status, page, _ = self.request(
            "GET", "/oauth/authorize?" + urlencode(self.auth_query(client)), user="alice")
        self.assertEqual(status, 200, page)
        consent = {**FormInputs(page).fields, "decision": "allow"}
        canonical_headers = {"Origin": self.origin}
        for rejected_origin in ("null", "https://attacker.example"):
            with self.subTest(origin=rejected_origin):
                status, body, _ = self.request(
                    "POST", "/oauth/consent", user="alice", body=consent, form=True,
                    extra_headers={"Origin": rejected_origin})
                self.assertEqual(status, 403, body)
                self.assertEqual(body["error"], "invalid_request")
        for user, csrf in (("alice", "incorrect"), ("bob", consent["csrf"])):
            with self.subTest(user=user, valid_csrf=csrf == consent["csrf"]):
                status, body, _ = self.request(
                    "POST", "/oauth/consent", user=user,
                    body={**consent, "csrf": csrf}, form=True,
                    extra_headers=canonical_headers)
                self.assertEqual(status, 403, body)
                self.assertEqual(body["error"], "access_denied")
        # Rejected submissions must leave the legitimate request usable.
        status, _, headers = self.request(
            "POST", "/oauth/consent", user="alice", body=consent, form=True,
            extra_headers=canonical_headers)
        self.assertEqual(status, 302)
        callback_url = urlsplit(headers["location"])
        self.assertEqual((callback_url.scheme, callback_url.netloc, callback_url.path),
                         ("http", "127.0.0.1:45678", "/callback"))
        callback = parse_qs(callback_url.query)
        self.assertEqual(callback["state"], ["synthetic-client-state"])
        self.assertEqual(callback["iss"], [self.origin])
        self.assertEqual(len(callback["code"]), 1)
        status, body, _ = self.request(
            "POST", "/oauth/consent", user="alice", body=consent, form=True,
            extra_headers=canonical_headers)
        self.assertEqual(status, 400, body)
        self.assertEqual(body["error"], "invalid_request")
        self.assertNotIn("code", body)

    def test_browser_csrf_and_origin_enforced_on_token_management(self):
        csrf = self.status()["csrf"]
        for body, headers in [({"name": "Synthetic desktop"}, {}),
                              ({"name": "Synthetic desktop", "csrf": "wrong"}, {}),
                              ({"name": "Synthetic desktop", "csrf": csrf}, {"Origin": "https://attacker.example"})]:
            status, _, _ = self.request("POST", "/api/codex/token", user="alice", body=body, extra_headers=headers)
            self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/codex/status")
        self.assertEqual(status, 401)

    def test_malformed_connection_revoke_ids_return_structured_errors(self):
        csrf = self.status()["csrf"]
        for value in ({}, [], None):
            with self.subTest(value=value):
                status, body, headers = self.request("POST", "/api/codex/revoke", user="alice",
                                                     body={"id": value, "csrf": csrf})
                self.assertEqual(status, 400, body)
                self.assertEqual(body["error"], "invalid_request")
                self.assertIsInstance(body.get("error_description"), str)
                self.assertIn("application/json", headers["content-type"])

    def test_mcp_requires_bearer_and_supports_initialization_and_tools(self):
        for user in (None, "alice"):
            status, _, headers = self.rpc("initialize", user=user)
            self.assertEqual(status, 401)
            self.assertIn("resource_metadata", headers.get("www-authenticate", ""))
        token = self.personal()["token"]
        status, body, _ = self.rpc("initialize", token=token, params={
            "protocolVersion": "2025-06-18", "capabilities": {},
            "clientInfo": {"name": "synthetic-test", "version": "1.0"}})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["id"], 1)
        self.assertIn("tools", body["result"]["capabilities"])
        status, body, _ = self.rpc("tools/list", token=token)
        self.assertEqual(status, 200, body)
        names = {tool["name"] for tool in body["result"]["tools"]}
        self.assertEqual(names, {"glyph_list_notes", "glyph_search_notes", "glyph_read_note", "glyph_create_note", "glyph_update_note", "glyph_list_workspaces", "glyph_workspace_records", "glyph_workspace_search", "glyph_workspace_read", "glyph_workspace_create", "glyph_workspace_update"})
        for tool in body["result"]["tools"]:
            self.assertFalse(tool["inputSchema"]["additionalProperties"])

    def test_mcp_transport_validates_origin_protocol_version_and_get_method(self):
        token = self.personal()["token"]
        status, body, _ = self.request("GET", "/mcp", bearer=token,
                                       extra_headers={"Origin": "https://attacker.example"})
        self.assertEqual(status, 403, body)
        self.assertEqual(body["error"], "invalid_request")
        for method in ("GET", "POST"):
            with self.subTest(method=method):
                body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}} if method == "POST" else None
                status, reply, _ = self.request(method, "/mcp", bearer=token, body=body,
                                                extra_headers={"MCP-Protocol-Version": "unsupported-version"})
                self.assertEqual(status, 400, reply)
                self.assertEqual(reply["error"], "invalid_request")
        status, reply, headers = self.request("GET", "/mcp", bearer=token,
                                              extra_headers={"MCP-Protocol-Version": "2025-06-18", "Origin": self.origin})
        self.assertEqual(status, 405, reply)
        self.assertEqual(reply["error"], "method_not_allowed")
        self.assertEqual(headers["allow"], "POST")

    def test_mcp_malformed_tool_calls_and_notifications(self):
        token = self.personal()["token"]
        invalid = [{"name": value, "arguments": {}} for value in ({}, [], None, 123)]
        invalid += [{"name": "glyph_list_notes", "arguments": value} for value in ([], None, "bad", 123)]
        for params in invalid:
            with self.subTest(params=params):
                status, body, _ = self.rpc("tools/call", token=token, params=params)
                self.assertEqual(status, 200, body)
                self.assertEqual(body["id"], 1)
                self.assertEqual(body["error"]["code"], -32602)
                self.assertNotIn("result", body)
        status, body, headers = self.request("POST", "/mcp", bearer=token,
                                            body={"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        self.assertEqual(status, 202)
        self.assertEqual(body, "")
        self.assertEqual(headers["content-length"], "0")

    def test_mcp_creates_reads_updates_conflicts_searches_and_isolates_accounts(self):
        alice = self.personal("alice")["token"]
        bob = self.personal("bob")["token"]
        unique = "integration-" + os.urandom(6).hex()
        created = self.success(self.call(alice, "glyph_create_note", {"title": unique, "content": "Synthetic private first draft"}))
        self.assertEqual(created["title"], unique)
        self.assertEqual(created["body"], "Synthetic private first draft")
        self.assertEqual(created["url"], self.origin + "/#/n/" + created["id"])
        read = self.success(self.call(alice, "glyph_read_note", {"id": created["id"]}))
        self.assertEqual(read["revision"], created["revision"])
        updated = self.success(self.call(alice, "glyph_update_note", {"id": read["id"], "revision": read["revision"], "content": "Synthetic private final draft"}))
        self.assertNotEqual(updated["revision"], read["revision"])
        conflict = self.call(alice, "glyph_update_note", {"id": read["id"], "revision": read["revision"], "content": "Stale overwrite"})
        self.assertTrue(conflict["isError"], conflict)
        preserved = self.success(self.call(alice, "glyph_read_note", {"id": created["id"]}))
        self.assertEqual(preserved["body"], "Synthetic private final draft")
        found = self.success(self.call(alice, "glyph_search_notes", {"query": unique}))
        self.assertIn(created["id"], [note["id"] for note in found["notes"]])
        self.assertTrue(self.call(bob, "glyph_read_note", {"id": created["id"]})["isError"])
        bob_search = self.success(self.call(bob, "glyph_search_notes", {"query": unique}))
        self.assertEqual(bob_search["notes"], [])
        bob_list = self.success(self.call(bob, "glyph_list_notes", {}))
        self.assertNotIn(created["id"], [note["id"] for note in bob_list["notes"]])
        self.assertTrue(self.call(bob, "glyph_read_note", {"id": created["id"], "owner": "alice"})["isError"])

    def test_revoked_token_stops_working_and_other_user_cannot_revoke_it(self):
        personal = self.personal("alice")
        bob_csrf = self.status("bob")["csrf"]
        self.request("POST", "/api/codex/revoke", user="bob", body={"id": personal["id"], "csrf": bob_csrf})
        self.success(self.call(personal["token"], "glyph_list_notes", {}))
        alice_csrf = self.status()["csrf"]
        status, body, _ = self.request("POST", "/api/codex/revoke", user="alice", body={"id": personal["id"], "csrf": alice_csrf})
        self.assertEqual(status, 200, body)
        status, _, _ = self.rpc("tools/list", token=personal["token"])
        self.assertEqual(status, 401)

    def test_read_only_grant_denies_mcp_writes(self):
        client = self.register()
        query = self.auth_query(client, scope="notes:read")
        code, page, _ = self.request("GET", "/oauth/authorize?" + urlencode(query), user="alice")
        self.assertEqual(code, 200)
        fields = FormInputs(page).fields
        code, _, headers = self.request("POST", "/oauth/consent", user="alice",
                                        body={**fields, "decision": "allow"}, form=True)
        self.assertEqual(code, 302)
        callback = parse_qs(urlsplit(headers["location"]).query)
        code, token, _ = self.request("POST", "/oauth/token", form=True, body={
            "grant_type": "authorization_code", "code": callback["code"][0],
            "client_id": client["client_id"], "redirect_uri": client["redirect_uris"][0],
            "resource": self.resource, "code_verifier": "v" * 43})
        self.assertEqual(code, 200, token)
        self.assertEqual(token["scope"], "notes:read")
        self.success(self.call(token["access_token"], "glyph_list_notes", {}))
        code, body, headers = self.rpc("tools/call", token=token["access_token"], params={
            "name": "glyph_create_note", "arguments": {"title": "Denied synthetic note", "content": "Denied"}})
        self.assertEqual(code, 403, body)
        self.assertEqual(body["error"], "insufficient_scope")
        self.assertIn("insufficient_scope", headers.get("www-authenticate", ""))

    def test_account_deletion_revokes_grants_even_if_username_is_registered_again(self):
        code, body, headers = self.request("POST", "/api/auth/signup", body={
            "username": "charlie", "password": "synthetic-test-password"})
        self.assertEqual(code, 200, body)
        self.cookies["charlie"] = headers["set-cookie"].split(";", 1)[0]
        token = self.personal("charlie")["token"]
        self.success(self.call(token, "glyph_list_notes", {}))
        code, body, _ = self.request("DELETE", "/api/auth/account", user="charlie",
                                     body={"password": "synthetic-test-password"})
        self.assertEqual(code, 200, body)
        code, _, _ = self.rpc("tools/list", token=token)
        self.assertEqual(code, 401)
        code, body, headers = self.request("POST", "/api/auth/signup", body={
            "username": "charlie", "password": "different-synthetic-password"})
        self.assertEqual(code, 200, body)
        self.cookies["charlie"] = headers["set-cookie"].split(";", 1)[0]
        code, _, _ = self.rpc("tools/list", token=token)
        self.assertEqual(code, 401)

    def test_source_and_oauth_state_are_not_served_as_public_files(self):
        paths = ["/glyph_oauth.py", "/glyph_tools.py", "/glyph_chat.py", "/glyph_connect.py",
                 "/users/.glyph-connect/oauth.sqlite3", "/users/.glyph-chat/hosted.sqlite3"]
        for user in (None, "alice"):
            for path in paths:
                with self.subTest(user=user, path=path):
                    status, _, _ = self.request("GET", path, user=user)
                    self.assertEqual(status, 401 if user is None else 404)

    def test_hosted_chat_waits_for_approved_integration_and_rejects_missing_csrf(self):
        status = self.status()
        self.assertFalse(status["chat"]["configured"])
        for path, body in [("/api/codex/signin", {}), ("/api/codex/chat", {"message": "Write a synthetic note"})]:
            code, _, _ = self.request("POST", path, user="alice", body=body)
            self.assertEqual(code, 403)
            code, reply, _ = self.request("POST", path, user="alice", body={**body, "csrf": status["csrf"]})
            self.assertEqual(code, 503, reply)
            self.assertIsInstance(reply.get("error"), str)


if __name__ == "__main__":
    unittest.main()
