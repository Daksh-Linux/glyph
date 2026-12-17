"""Zero-network tests of the prepared hosted contract, never model inference."""

import json
import os
import tempfile
import contextlib
import concurrent.futures
import threading
import time
import unittest
from urllib.parse import urlencode

from glyph_chat import HostedCodex, HostedUnavailable, VerifiedProfile


ORIGIN = "https://glyph.example"
SESSION = "browser-session-is-an-opaque-random-value"
ENV = {
    "GLYPH_CHATGPT_HOSTED_APPROVED": "1",
    "GLYPH_CHATGPT_CLIENT_ID": "oaiapp_test",
    "GLYPH_CHATGPT_REDIRECT_URI": ORIGIN + "/auth/openai/callback",
    # A test-only invented scope, never a claimed OpenAI partner grant.
    "GLYPH_CHATGPT_PLAN_SCOPES": "openid profile email test.partner.inference",
}
TOOLS = [{"name": "glyph_create_note", "description": "Create a Glyph note",
          "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}}}]


class FakeAdapter:
    """Trusted test injection. It cannot execute a process or make a request."""

    def __init__(self):
        self.exchanges = []
        self.revoked = []
        self.turns = []
        self.tool_results = []
        self.override = {}
        self.events = None
        self.verified_config = True
        self.connected = True

    def validate_hosted_configuration(self, config):
        return self.verified_config

    def authorization_url(self, transaction, config):
        return "https://auth.openai.com/api/accounts/authorize?" + urlencode({
            "client_id": config.client_id, "redirect_uri": config.redirect_uri,
            "response_type": "code", "state": transaction["state"],
            "nonce": transaction["nonce"], "code_challenge": transaction["challenge"],
            "code_challenge_method": "S256", "scope": " ".join(config.plan_scopes),
        })

    def finish_signin(self, txn, code, config):
        self.exchanges.append((txn["user"], code))
        values = {"handle": "profile-" + txn["user"], "issuer": "https://auth.openai.com",
                  "subject": "subject-" + txn["user"], "audience": config.client_id,
                  "nonce": txn["nonce"], "expires_at": 2000,
                  "granted_scopes": config.plan_scopes,
                  "account": {"name": txn["user"], "email": txn["user"] + "@example.com",
                              "access_token": "must-never-reach-browser"}}
        values.update(self.override)
        return VerifiedProfile(**values)

    def profile_status(self, user, handle):
        return {"connected": self.connected, "models": [
            {"slug": "test-model", "display_name": "Test model"},
            {"slug": "test-secret", "display_name": "Another test model", "token": "private"},
        ]}

    def revoke(self, user, handle):
        self.revoked.append((user, handle))

    def stream_turn(self, user, handle, remote_thread_id, message, tools):
        self.turns.append((user, handle, remote_thread_id, message, tools))
        if self.events is not None:
            yield from self.events
            return
        if remote_thread_id is None:
            yield {"kind": "thread_started", "thread_id": "remote-" + user}
        yield {"kind": "delta", "text": "Created your note."}
        yield {"kind": "tool_call", "call_id": "call-1", "name": "glyph_create_note",
               "arguments": {"title": "Test note"}}
        yield {"kind": "completed", "status": "completed"}

    def submit_tool_result(self, user, handle, remote_thread_id, call_id, result):
        self.tool_results.append((user, handle, remote_thread_id, call_id, result))


class HostedChatTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = FakeAdapter()
        self.clock = [1000]
        self.chat = HostedCodex(self.temp.name, ORIGIN, adapter=self.adapter,
                                environ=ENV.copy(), now=lambda: self.clock[0])
        self.runs = []

    def runner(self, user, name, arguments):
        self.runs.append((user, name, arguments))
        return {"ok": True, "id": "Test-note", "title": "Test note", "revision": "test-revision",
                "body": "private note content", "url": ORIGIN + "/#/n/Test-note"}

    def connect(self, user="alice", session=SESSION):
        signin = self.chat.signin(user, session)
        return self.chat.callback(user, session, {"state": signin["txn"], "code": "test-code"})

    def stream(self, user="alice", thread_id=None):
        return list(self.chat.chat(user, "Make me a note", thread_id, TOOLS, self.runner))

    def test_default_is_prepared_and_cannot_start_any_runtime(self):
        default = HostedCodex(self.temp.name, ORIGIN, environ={})
        status = default.status("alice")
        self.assertFalse(status["configured"])
        self.assertTrue(status["approval_required"])
        self.assertFalse(status["connected"])
        self.assertEqual(status["models"], [])
        self.assertIn("request-client-id", status["approval_url"])
        self.assertGreaterEqual(len(status["pending_requirements"]), 5)
        with self.assertRaises(HostedUnavailable):
            default.signin("alice", SESSION)
        with self.assertRaises(HostedUnavailable):
            default.callback("alice", SESSION, {})
        with self.assertRaises(HostedUnavailable):
            default.chat("alice", "hello", None, TOOLS, self.runner)

    def test_all_environment_flags_still_require_verified_adapter(self):
        flags = HostedCodex(self.temp.name, ORIGIN, environ=ENV.copy())
        self.assertFalse(flags.status("alice")["configured"])
        self.assertIn("verified hosted provider adapter", flags.status("alice")["pending_requirements"][0])
        self.adapter.verified_config = False
        self.assertFalse(self.chat.status("alice")["configured"])

    def test_configuration_never_accepts_identity_only_or_dynamic_client(self):
        for key, value in (("GLYPH_CHATGPT_HOSTED_APPROVED", "true"),
                           ("GLYPH_CHATGPT_CLIENT_ID", "dynamic_agent_client"),
                           ("GLYPH_CHATGPT_REDIRECT_URI", "https://other.example/callback"),
                           ("GLYPH_CHATGPT_PLAN_SCOPES", "openid profile email")):
            with self.subTest(key=key):
                env = ENV.copy()
                env[key] = value
                chat = HostedCodex(self.temp.name, ORIGIN, adapter=self.adapter, environ=env)
                self.assertFalse(chat.status("alice")["configured"])

    def test_valid_callback_is_bound_to_authenticated_glyph_user(self):
        result = self.connect()
        self.assertTrue(result["connected"])
        self.assertNotIn("access_token", result["account"])
        status = self.chat.status("alice")
        self.assertTrue(status["connected"])
        self.assertTrue(status["chat_available"])
        self.assertEqual(status["account"]["name"], "alice")
        self.assertFalse(self.chat.status("bob")["connected"])
        self.assertNotIn("token", status["models"][1])

    def test_wrong_user_or_browser_cannot_redeem_callback(self):
        state = self.chat.signin("alice", SESSION)["txn"]
        for user, session in (("bob", SESSION), ("alice", SESSION + "wrong")):
            with self.subTest(user=user):
                with self.assertRaises(HostedUnavailable):
                    self.chat.callback(user, session, {"state": state, "code": "test-code"})
        self.assertEqual(self.adapter.exchanges, [])
        self.chat.callback("alice", SESSION, {"state": state, "code": "test-code"})

    def test_callbacks_are_single_use_even_if_provider_rejects_grant(self):
        state = self.chat.signin("alice", SESSION)["txn"]
        self.adapter.override["granted_scopes"] = ("openid", "profile", "email")
        for _ in range(2):
            with self.assertRaises(HostedUnavailable):
                self.chat.callback("alice", SESSION, {"state": state, "code": "test-code"})
        self.assertEqual(len(self.adapter.exchanges), 1)
        self.assertFalse(self.chat.status("alice")["connected"])

    def slow_read(self, app, sql_prefix):
        """Widen a real SQLite SELECT/write race without bypassing its locks."""
        original = app._db
        @contextlib.contextmanager
        def database():
            with original() as db:
                class Proxy:
                    def execute(self, sql, parameters=()):
                        cursor = db.execute(sql, parameters)
                        if sql.startswith(sql_prefix):
                            row = cursor.fetchone()
                            time.sleep(0.03)
                            class Cursor:
                                def fetchone(self):
                                    return row
                            return Cursor()
                        return cursor
                yield Proxy()
        app._db = database

    def test_callback_consumption_is_atomic_across_server_instances(self):
        second = HostedCodex(self.temp.name, ORIGIN, adapter=self.adapter,
                             environ=ENV.copy(), now=lambda: self.clock[0])
        state = self.chat.signin("alice", SESSION)["txn"]
        for app in (self.chat, second):
            self.slow_read(app, "SELECT * FROM transactions WHERE state_hash=")
        barrier = threading.Barrier(2)
        def redeem(app):
            barrier.wait(timeout=3)
            try:
                app.callback("alice", SESSION, {"state": state, "code": "test-code"})
                return "connected"
            except HostedUnavailable as error:
                return error.code
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = list(pool.map(redeem, (self.chat, second)))
        self.assertCountEqual(results, ["connected", "invalid_callback"])
        self.assertEqual(self.adapter.exchanges, [("alice", "test-code")])

    def test_identity_link_is_atomic_across_server_instances(self):
        second = HostedCodex(self.temp.name, ORIGIN, adapter=self.adapter,
                             environ=ENV.copy(), now=lambda: self.clock[0])
        apps = [(self.chat, "alice"), (second, "bob")]
        states = {user: app.signin(user, SESSION)["txn"] for app, user in apps}
        for app, _ in apps:
            self.slow_read(app, "SELECT user FROM profiles WHERE issuer=")
        self.adapter.override = {"subject": "same-verified-chatgpt-identity"}
        original = self.adapter.finish_signin
        barrier = threading.Barrier(2)
        def finish(*args):
            result = original(*args)
            barrier.wait(timeout=3)
            return result
        self.adapter.finish_signin = finish
        def redeem(pair):
            app, user = pair
            try:
                app.callback(user, SESSION, {"state": states[user], "code": "test-code"})
                return user, "connected"
            except HostedUnavailable as error:
                return user, error.code
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            results = dict(pool.map(redeem, apps))
        self.assertCountEqual(results.values(), ["connected", "account_already_linked"])
        for user, outcome in results.items():
            self.assertEqual(self.chat.status(user)["connected"], outcome == "connected")
        rejected = next(user for user, outcome in results.items() if outcome != "connected")
        self.assertIn((rejected, "profile-" + rejected), self.adapter.revoked)

    def test_missing_state_duplicates_error_and_expiry_are_rejected(self):
        for scenario in ("missing", "duplicates", "declined", "expired"):
            with self.subTest(scenario=scenario):
                self.clock[0] = 1000
                state = self.chat.signin("alice", SESSION)["txn"]
                query = {"state": state, "code": "test-code"}
                if scenario == "missing":
                    query.pop("state")
                elif scenario == "duplicates":
                    query["state"] = [state, state]
                elif scenario == "declined":
                    query["error"] = "access_denied"
                else:
                    self.clock[0] = 1601
                with self.assertRaises(HostedUnavailable):
                    self.chat.callback("alice", SESSION, query)
        self.assertEqual(self.adapter.exchanges, [])

    def test_verified_profile_claims_must_match_transaction(self):
        for override in ({"issuer": "https://attacker.example"}, {"audience": "other-client"},
                         {"nonce": "wrong"}, {"expires_at": 999}, {"subject": ""},
                         {"handle": "../../owner/.codex/auth.json"}):
            with self.subTest(override=override):
                self.adapter.override = override
                with self.assertRaises(HostedUnavailable):
                    self.connect()
                self.assertFalse(self.chat.status("alice")["connected"])

    def test_one_chatgpt_identity_cannot_silently_link_two_glyph_accounts(self):
        self.connect()
        self.adapter.override = {"subject": "subject-alice"}
        with self.assertRaises(HostedUnavailable) as error:
            self.connect("bob")
        self.assertEqual(error.exception.code, "account_already_linked")
        self.assertTrue(self.chat.status("alice")["connected"])
        self.assertFalse(self.chat.status("bob")["connected"])

    def test_provider_authorization_url_must_preserve_pkce_and_trusted_host(self):
        self.adapter.authorization_url = lambda txn, config: "https://attacker.example/?state=" + txn["state"]
        with self.assertRaises(HostedUnavailable):
            self.chat.signin("alice", SESSION)

    def test_chat_tools_execute_as_current_user_and_success_requires_completion(self):
        self.connect()
        events = self.stream()
        self.assertEqual([e["kind"] for e in events], ["thread", "delta", "tool", "done"])
        self.assertEqual(self.runs[0][0], "alice")
        self.assertEqual(self.adapter.turns[0][:3], ("alice", "profile-alice", None))
        self.assertEqual(self.adapter.tool_results[0][:3], ("alice", "profile-alice", "remote-alice"))
        self.assertEqual(events[-1]["data"]["status"], "completed")
        note = events[2]["data"]["note"]
        self.assertEqual(note["url"], ORIGIN + "/#/n/Test-note")
        self.assertNotIn("body", note)
        self.stream(thread_id=events[-1]["data"]["thread_id"])
        self.assertEqual(self.adapter.turns[-1][2], "remote-alice")

    def test_threads_and_profiles_are_isolated_per_user(self):
        self.connect("alice")
        self.connect("bob")
        alice_events = self.stream("alice")
        thread_id = alice_events[0]["data"]["thread_id"]
        with self.assertRaises(HostedUnavailable) as error:
            self.chat.chat("bob", "Read Alice", thread_id, TOOLS, self.runner)
        self.assertEqual(error.exception.status, 404)
        self.stream("bob")
        self.assertEqual(self.adapter.turns[-1][:2], ("bob", "profile-bob"))

    def test_forbidden_or_duplicate_tool_never_reaches_provider(self):
        self.connect()
        for tools in ([{"name": "shell"}], TOOLS + TOOLS, []):
            with self.subTest(tools=tools):
                with self.assertRaises(HostedUnavailable):
                    self.chat.chat("alice", "hello", None, tools, self.runner)
        self.assertEqual(self.adapter.turns, [])

    def test_model_cannot_execute_an_unsupplied_tool_or_repeat_a_call(self):
        self.connect()
        first = {"kind": "thread_started", "thread_id": "remote-alice"}
        forbidden = {"kind": "tool_call", "name": "exec_command", "call_id": "c1", "arguments": {}}
        self.adapter.events = [first, forbidden]
        self.assertEqual(self.stream()[-1]["kind"], "error")
        self.assertEqual(self.runs, [])
        valid = {"kind": "tool_call", "name": "glyph_create_note", "call_id": "c1", "arguments": {}}
        self.adapter.events = [first, valid, valid]
        self.assertEqual(self.stream()[-1]["kind"], "error")
        self.assertEqual(len(self.runs), 1)

    def test_partial_failed_and_interrupted_turns_never_claim_completion(self):
        self.connect()
        for terminal in (None, {"kind": "completed", "status": "failed"},
                         {"kind": "failed"}, {"kind": "interrupted"}):
            with self.subTest(terminal=terminal):
                self.adapter.events = [{"kind": "thread_started", "thread_id": "remote-alice"},
                                       {"kind": "delta", "text": "Partial text"}]
                if terminal:
                    self.adapter.events.append(terminal)
                events = self.stream()
                self.assertEqual(events[-1]["kind"], "error")
                self.assertNotIn("done", [e["kind"] for e in events])

    def test_disconnect_revokes_only_current_user_and_stops_inflight_tools(self):
        self.connect("alice")
        self.connect("bob")
        stream = self.chat.chat("alice", "hello", None, TOOLS, self.runner)
        next(stream)
        self.chat.disconnect("alice")
        remainder = list(stream)
        self.assertEqual(remainder[-1]["kind"], "error")
        self.assertEqual(self.runs, [])
        self.assertEqual(self.adapter.turns, [])
        self.assertEqual(self.adapter.revoked, [("alice", "profile-alice")])
        self.assertTrue(self.chat.status("bob")["connected"])
        self.assertFalse(self.chat.status("alice")["connected"])

    def test_missing_adapter_cannot_claim_remote_revocation(self):
        self.connect("alice")
        disconnected = HostedCodex(self.temp.name, ORIGIN, environ=ENV.copy())
        result = disconnected.disconnect("alice")
        self.assertFalse(result["remote_revocation_confirmed"])
        self.assertFalse(self.chat.status("alice")["connected"])
        self.assertEqual(self.adapter.revoked, [])

    def test_closing_stream_closes_provider_iterator(self):
        self.connect("alice")
        closed = []
        def stream(*args):
            try:
                yield {"kind": "thread_started", "thread_id": "remote-alice"}
                yield {"kind": "delta", "text": "partial"}
                yield {"kind": "completed", "status": "completed"}
            finally:
                closed.append(True)
        self.adapter.stream_turn = stream
        events = self.chat.chat("alice", "hello", None, TOOLS, self.runner)
        self.assertEqual(next(events)["kind"], "thread")
        self.assertEqual(next(events)["kind"], "delta")
        events.close()
        self.assertEqual(closed, [True])

    def test_provider_errors_cannot_leak_tokens_in_sse(self):
        self.connect()
        def broken(*args):
            raise RuntimeError("secret-access-token-value")
        self.adapter.stream_turn = broken
        payload = json.dumps(self.stream())
        self.assertNotIn("secret-access-token-value", payload)
        self.assertIn("provider_failed", payload)

    def test_store_is_private_and_cannot_use_symlink(self):
        self.assertEqual(os.stat(self.chat.directory).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(self.chat.path).st_mode & 0o777, 0o600)
        with tempfile.TemporaryDirectory() as other:
            os.symlink(self.chat.directory, os.path.join(other, ".glyph-chat"))
            with self.assertRaises(ValueError):
                HostedCodex(other, ORIGIN)


if __name__ == "__main__":
    unittest.main()
