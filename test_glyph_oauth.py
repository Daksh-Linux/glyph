"""Security behavior tests using fresh SQLite files and invented Glyph users."""

import base64
from contextlib import closing
import hashlib
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from glyph_oauth import OAuthError, OAuthStore


class OAuthStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = OAuthStore(self.temp.name, "https://glyph.example")
        self.client = self.store.register({"client_name": "Codex", "redirect_uris": ["https://client.example/callback?existing=yes"]})
        self.verifier = "v" * 43
        self.challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()

    def query(self, **changes):
        query = {"client_id": self.client["client_id"], "redirect_uri": self.client["redirect_uris"][0],
                 "response_type": "code", "resource": self.store.resource,
                 "code_challenge_method": "S256", "code_challenge": self.challenge,
                 "scope": "notes:read notes:write", "state": "random-client-state"}
        query.update(changes)
        return query

    def authorize(self, user="alice", **query_changes):
        request = self.store.begin_authorize(self.query(**query_changes), user)
        redirect = self.store.consent(request["request_id"], request["csrf"], user, True)
        parameters = parse_qs(urlsplit(redirect).query)
        self.assertEqual(parameters["state"], ["random-client-state"])
        self.assertEqual(parameters["iss"], [self.store.origin])
        self.assertEqual(parameters["existing"], ["yes"])
        return parameters["code"][0]

    def token_payload(self, code, **changes):
        payload = {"grant_type": "authorization_code", "client_id": self.client["client_id"],
                   "redirect_uri": self.client["redirect_uris"][0], "resource": self.store.resource,
                   "code_verifier": self.verifier, "code": code}
        payload.update(changes)
        return payload

    def refresh_payload(self, token, **changes):
        payload = {"grant_type": "refresh_token", "client_id": self.client["client_id"],
                   "resource": self.store.resource, "refresh_token": token}
        payload.update(changes)
        return payload

    def assert_oauth(self, code, callback):
        with self.assertRaises(OAuthError) as caught:
            callback()
        self.assertEqual(caught.exception.code, code)
        return caught.exception

    def test_discovery_and_private_state_permissions(self):
        self.assertTrue(self.store.metadata()["authorization_response_iss_parameter_supported"])
        self.assertEqual(self.store.resource_metadata()["authorization_servers"], [self.store.origin])
        self.assertEqual(os.stat(self.store.directory).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(self.store.path).st_mode & 0o777, 0o600)

    def test_redirect_registration_rejects_insecure_or_ambiguous_urls(self):
        invalid = ["http://client.example/callback", "https://user:pass@client.example/callback",
                   "https://client.example/callback#fragment", "https://client.example/callback#",
                   "https://*.example/callback", "javascript:alert(1)", "https://client.example:99999/callback",
                   "https://client.example/callback\n", "http://localhost.attacker.example/callback"]
        for uri in invalid:
            with self.subTest(uri=uri):
                self.assert_oauth("invalid_redirect_uri", lambda: self.store.register({"redirect_uris": [uri]}))
        for uri in ["http://127.0.0.1:8765/callback", "http://[::1]:8765/callback", "http://localhost:8765/callback"]:
            self.assertEqual(self.store.register({"redirect_uris": [uri]})["redirect_uris"], [uri])

    def test_authorization_requires_exact_registered_callback_audience_and_pkce(self):
        changes = [({"redirect_uri": "https://client.example/callback"}, "invalid_request"),
                   ({"resource": "https://other.example/mcp"}, "invalid_target"),
                   ({"code_challenge_method": "plain"}, "invalid_request"),
                   ({"code_challenge": "bad"}, "invalid_request"),
                   ({"scope": "notes:read accounts:admin"}, "invalid_scope"),
                   ({"client_id": [self.client["client_id"], "other"]}, "invalid_request")]
        for query_changes, error in changes:
            with self.subTest(query_changes=query_changes):
                self.assert_oauth(error, lambda: self.store.begin_authorize(self.query(**query_changes), "alice"))

    def test_consent_is_bound_to_signed_in_user_and_csrf_and_single_use(self):
        request = self.store.begin_authorize(self.query(), "alice")
        self.assert_oauth("access_denied", lambda: self.store.consent(request["request_id"], request["csrf"], "bob", True))
        self.assert_oauth("access_denied", lambda: self.store.consent(request["request_id"], "wrong", "alice", True))
        redirect = self.store.consent(request["request_id"], request["csrf"], "alice", False)
        self.assertEqual(parse_qs(urlsplit(redirect).query)["error"], ["access_denied"])
        self.assertEqual(self.store.connections("alice"), [])
        self.assert_oauth("invalid_request", lambda: self.store.consent(request["request_id"], request["csrf"], "alice", True))

    def test_code_exchange_binding_and_single_use(self):
        code = self.authorize()
        for changes, error in [({"client_id": "other-client"}, "invalid_grant"),
                               ({"redirect_uri": "https://client.example/other"}, "invalid_grant"),
                               ({"resource": "https://other.example/mcp"}, "invalid_target"),
                               ({"code_verifier": "w" * 43}, "invalid_grant")]:
            self.assert_oauth(error, lambda: self.store.token(self.token_payload(code, **changes)))
        token = self.store.token(self.token_payload(code))
        self.assertEqual(token["expires_in"], 3600)
        self.assertEqual(self.store.bearer(token["access_token"], "notes:write"), "alice")
        self.assert_oauth("invalid_grant", lambda: self.store.token(self.token_payload(code)))

    def test_two_users_and_revocation_are_isolated(self):
        alice = self.store.token(self.token_payload(self.authorize("alice")))
        bob = self.store.token(self.token_payload(self.authorize("bob")))
        alice_id = self.store.connections("alice")[0]["id"]
        self.assertFalse(self.store.revoke("bob", alice_id))
        self.assertEqual(self.store.bearer(alice["access_token"]), "alice")
        self.assertTrue(self.store.revoke("alice", alice_id))
        self.assert_oauth("invalid_token", lambda: self.store.bearer(alice["access_token"]))
        self.assert_oauth("invalid_grant", lambda: self.store.token(self.refresh_payload(alice["refresh_token"])))
        self.assertEqual(self.store.bearer(bob["access_token"]), "bob")

    def test_scopes_cannot_expand_on_refresh(self):
        token = self.store.token(self.token_payload(self.authorize(scope="notes:read")))
        self.assert_oauth("insufficient_scope", lambda: self.store.bearer(token["access_token"], "notes:write"))
        self.assert_oauth("invalid_scope", lambda: self.store.token(self.refresh_payload(token["refresh_token"], scope="notes:read notes:write")))
        refreshed = self.store.token(self.refresh_payload(token["refresh_token"]))
        self.assertEqual(refreshed["scope"], "notes:read")

    def test_refresh_rotation_and_replay_revoke_the_entire_family(self):
        token = self.store.token(self.token_payload(self.authorize()))
        refreshed = self.store.token(self.refresh_payload(token["refresh_token"]))
        self.assertNotEqual(token["refresh_token"], refreshed["refresh_token"])
        self.assertEqual(self.store.bearer(refreshed["access_token"]), "alice")
        self.assert_oauth("invalid_grant", lambda: self.store.token(self.refresh_payload(token["refresh_token"])))
        self.assert_oauth("invalid_token", lambda: self.store.bearer(refreshed["access_token"]))
        self.assert_oauth("invalid_grant", lambda: self.store.token(self.refresh_payload(refreshed["refresh_token"])))
        self.assertEqual(self.store.connections("alice"), [])

    def test_wrong_client_cannot_trigger_refresh_replay_revocation(self):
        token = self.store.token(self.token_payload(self.authorize()))
        refreshed = self.store.token(self.refresh_payload(token["refresh_token"]))
        self.assert_oauth("invalid_grant", lambda: self.store.token(self.refresh_payload(token["refresh_token"], client_id="another")))
        self.assertEqual(self.store.bearer(refreshed["access_token"]), "alice")

    def test_expired_codes_tokens_and_consent(self):
        request = self.store.begin_authorize(self.query(), "alice")
        with patch("glyph_oauth.time.time", return_value=10 ** 12):
            self.assert_oauth("invalid_request", lambda: self.store.consent(request["request_id"], request["csrf"], "alice", True))
        code = self.authorize()
        with patch("glyph_oauth.time.time", return_value=10 ** 12):
            self.assert_oauth("invalid_grant", lambda: self.store.token(self.token_payload(code)))
        token = self.store.token(self.token_payload(code))
        with patch("glyph_oauth.time.time", return_value=10 ** 12):
            self.assert_oauth("invalid_token", lambda: self.store.bearer(token["access_token"]))
            self.assert_oauth("invalid_grant", lambda: self.store.token(self.refresh_payload(token["refresh_token"])))

    def test_personal_tokens_are_user_bound_revocable_and_never_stored_plaintext(self):
        personal = self.store.create_personal_token("alice", "My desktop Codex")
        code = self.authorize("bob")
        tokens = self.store.token(self.token_payload(code))
        self.assertEqual(self.store.bearer(personal["token"], "notes:write"), "alice")
        serialized = Path(self.store.path).read_bytes()
        for secret in [personal["token"], code, tokens["access_token"], tokens["refresh_token"]]:
            self.assertNotIn(secret.encode(), serialized)
        public = str(self.store.connections("alice"))
        self.assertNotIn(personal["token"], public)
        self.store.revoke("alice", personal["id"])
        self.assert_oauth("invalid_token", lambda: self.store.bearer(personal["token"]))

    def test_revoke_rejects_unbounded_or_non_string_connection_ids(self):
        for value in ({}, [], None, "", "x" * 257):
            with self.subTest(value=value):
                error = self.assert_oauth("invalid_request", lambda: self.store.revoke("alice", value))
                self.assertEqual(error.status, 400)

    def test_forget_user_erases_only_their_grants_and_pending_authorization(self):
        alice = self.store.token(self.token_payload(self.authorize("alice")))
        bob = self.store.token(self.token_payload(self.authorize("bob")))
        alice_personal = self.store.create_personal_token("alice", "Alice desktop")
        bob_personal = self.store.create_personal_token("bob", "Bob desktop")
        alice_code = self.authorize("alice")
        alice_pending = self.store.begin_authorize(self.query(), "alice")
        bob_pending = self.store.begin_authorize(self.query(), "bob")
        alice_connections = self.store.connections("alice")
        self.assertEqual(self.store.forget_user("alice"), len(alice_connections))
        self.assertEqual(self.store.connections("alice"), [])
        self.assert_oauth("invalid_token", lambda: self.store.bearer(alice["access_token"]))
        self.assert_oauth("invalid_token", lambda: self.store.bearer(alice_personal["token"]))
        self.assert_oauth("invalid_grant", lambda: self.store.token(self.refresh_payload(alice["refresh_token"])))
        self.assert_oauth("invalid_grant", lambda: self.store.token(self.token_payload(alice_code)))
        self.assert_oauth("invalid_request", lambda: self.store.consent(alice_pending["request_id"], alice_pending["csrf"], "alice", True))
        self.assertEqual(self.store.bearer(bob["access_token"]), "bob")
        self.assertEqual(self.store.bearer(bob_personal["token"]), "bob")
        self.assertEqual(self.store.token(self.refresh_payload(bob["refresh_token"]))["scope"], "notes:read notes:write")
        redirect = self.store.consent(bob_pending["request_id"], bob_pending["csrf"], "bob", True)
        bob_code = parse_qs(urlsplit(redirect).query)["code"][0]
        self.assertEqual(self.store.bearer(self.store.token(self.token_payload(bob_code))["access_token"]), "bob")
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM requests WHERE username = 'alice'").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM connections WHERE username = 'alice'").fetchone()[0], 0)
            for table in ("codes", "access_tokens", "refresh_tokens"):
                self.assertEqual(db.execute("SELECT count(*) FROM " + table + " WHERE connection_id NOT IN (SELECT id FROM connections)").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM clients WHERE id = ?", (self.client["client_id"],)).fetchone()[0], 1)
        self.assertEqual(self.store.forget_user("alice"), 0)


if __name__ == "__main__":
    unittest.main()
