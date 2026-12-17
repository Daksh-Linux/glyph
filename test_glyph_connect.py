"""Mocked HTTP contracts for hosted chat; no network or real model requests."""

import io
import json
import tempfile
import types
import unittest

from glyph_chat import HostedCodex
from glyph_connect import ConnectRoutes
from glyph_tools import ToolError
from test_glyph_chat import ENV, ORIGIN, SESSION, TOOLS, FakeAdapter


class FakeTools:
    def __init__(self):
        self.calls = []
        self.context = {"id": "fixture", "title": "Fixture note", "body": "Private fixture text",
                        "revision": "fixture-revision", "url": ORIGIN + "/#/n/fixture"}
        self.forbid_context = False

    def specs(self):
        return json.loads(json.dumps(TOOLS))

    def run(self, user, name, arguments):
        self.calls.append((user, name, arguments))
        if name == "glyph_read_note":
            if self.forbid_context:
                raise AssertionError("A pending/disconnected provider must not read note context")
            note_id = arguments.get("id")
            if note_id == "missing":
                raise ToolError("The note was not found.", "not_found")
            if note_id != "fixture":
                raise ToolError("Use a valid Glyph note ID.", "invalid_input")
            return self.context.copy()
        if name == "glyph_create_note":
            return {"id": "Test-note", "title": "Test note", "revision": "test-revision",
                    "body": "Saved private body", "url": ORIGIN + "/#/n/Test-note",
                    "access_token": "never-forward-this-provider-field"}
        raise AssertionError("Unexpected tool")


class Harness(ConnectRoutes):
    """Exercise the actual route/body/CSRF/error/SSE code using in-memory HTTP IO."""

    def __init__(self, service, data, user="alice"):
        self.service = service
        self.user = user
        self.path = "/api/codex/chat"
        raw = json.dumps({"csrf": "test-browser-csrf", **data}).encode()
        self.headers = {"Content-Type": "application/json", "Content-Length": str(len(raw)),
                        "Cookie": "glyph_session=test-only-session", "Origin": service.origin}
        self.rfile = io.BytesIO(raw)
        self.wfile = io.BytesIO()
        self.connection = types.SimpleNamespace(settimeout=lambda value: None)
        self.client_address = ("127.0.0.1", 12345)
        self.responses = []
        self.sent_headers = []
        self.headers_ended = 0
        self.json_response = None

    def _connect_service(self):
        return self.service

    def _current_user(self):
        return self.user

    def send_response(self, code):
        self.responses.append(code)

    def send_header(self, name, value):
        self.sent_headers.append((name, value))

    def end_headers(self):
        self.headers_ended += 1

    def _json(self, data, code=200, headers=None):
        self.json_response = data
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for name, value in headers or []:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def post(self):
        self.assert_handled = self._handle_connect_post(self.path)
        return self

    def events(self):
        events = []
        for block in self.wfile.getvalue().decode().strip().split("\n\n"):
            fields = dict(line.split(": ", 1) for line in block.splitlines())
            events.append((fields["event"], json.loads(fields["data"])))
        return events


class HostedHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.adapter = FakeAdapter()
        self.chat = HostedCodex(self.temp.name, ORIGIN, adapter=self.adapter,
                                environ=ENV.copy(), now=lambda: 1000)
        self.tools = FakeTools()
        self.service = types.SimpleNamespace(origin=ORIGIN, chat=self.chat, tools=self.tools,
                                             csrf=lambda user, cookie: "test-browser-csrf")
        signin = self.chat.signin("alice", SESSION)
        self.chat.callback("alice", SESSION, {"state": signin["txn"], "code": "test-code"})

    def request(self, **data):
        return Harness(self.service, {"message": "Create a short note", **data}).post()

    def assert_json_error(self, request, status, error):
        self.assertTrue(request.assert_handled)
        self.assertEqual(request.responses, [status])
        self.assertEqual(request.json_response["error"], error)
        self.assertIsInstance(request.json_response["error_description"], str)
        self.assertNotIn(("Content-Type", "text/event-stream; charset=utf-8"), request.sent_headers)
        self.assertIn(("Cache-Control", "no-store"), request.sent_headers)

    def test_pending_preflight_does_not_lookup_current_note(self):
        self.service.chat = HostedCodex(self.temp.name, ORIGIN, environ={})
        self.tools.forbid_context = True
        request = self.request(include_current_note=True, note_id="fixture")
        self.assert_json_error(request, 503, "hosted_unavailable")
        self.assertEqual(self.tools.calls, [])
        self.assertEqual(self.adapter.turns, [])

    def test_disconnected_preflight_does_not_lookup_current_note(self):
        self.adapter.connected = False
        self.tools.forbid_context = True
        request = self.request(include_current_note=True, note_id="fixture")
        self.assert_json_error(request, 409, "chatgpt_not_connected")
        self.assertEqual(self.tools.calls, [])
        self.assertEqual(self.adapter.turns, [])

    def test_invalid_and_missing_note_context_return_structured_handler_errors(self):
        for note_id, status, error in (("../../private", 400, "invalid_input"),
                                      (None, 400, "invalid_input"),
                                      ("missing", 404, "not_found")):
            with self.subTest(note_id=note_id):
                request = self.request(include_current_note=True, note_id=note_id)
                self.assert_json_error(request, status, error)
                self.assertEqual(self.adapter.turns, [])
        self.assertEqual([call[0] for call in self.tools.calls], ["alice", "alice", "alice"])

    def test_large_current_note_is_rejected_before_inference_or_sse_headers(self):
        self.tools.context["body"] = "x" * 32000
        request = self.request(include_current_note=True, note_id="fixture")
        self.assert_json_error(request, 400, "context_too_large")
        self.assertIn("Turn off current-note context", request.json_response["error_description"])
        self.assertEqual(self.adapter.turns, [])

    def test_context_budget_counts_message_and_serialized_note_together(self):
        # Each input is individually smaller than the budget; their combined
        # serialized request must still be rejected before opening SSE.
        self.tools.context["body"] = "x" * 16000
        request = self.request(message="y" * 16000, include_current_note=True, note_id="fixture")
        self.assert_json_error(request, 400, "context_too_large")
        self.assertEqual(self.adapter.turns, [])

    def test_busy_thread_returns_clean_409_before_sse_headers(self):
        held = self.chat.chat("alice", "Holding turn", None, self.tools.specs(), self.tools.run)
        self.addCleanup(held.close)
        thread_id = next(held)["data"]["thread_id"]
        request = self.request(thread_id=thread_id)
        self.assert_json_error(request, 409, "thread_busy")
        self.assertEqual(self.adapter.turns, [])
        held.close()
        retry = self.request(thread_id=thread_id)
        self.assertEqual(retry.responses, [200])
        self.assertEqual(retry.events()[-1], ("turn.completed", {"thread_id": thread_id}))

    def test_success_maps_safe_tool_note_and_completed_thread_to_frontend_events(self):
        request = self.request()
        self.assertEqual(request.responses, [200])
        self.assertIsNone(request.json_response)
        self.assertIn(("Content-Type", "text/event-stream; charset=utf-8"), request.sent_headers)
        events = request.events()
        self.assertEqual([event[0] for event in events], ["message.delta", "tool.complete", "turn.completed"])
        self.assertEqual(events[0][1], {"text": "Created your note."})
        tool = events[1][1]
        self.assertTrue(tool["completed"])
        self.assertEqual(tool["name"], "glyph_create_note")
        self.assertEqual(tool["note"], {"id": "Test-note", "title": "Test note", "revision": "test-revision",
                                        "url": ORIGIN + "/#/n/Test-note"})
        self.assertNotIn("body", tool["note"])
        self.assertNotIn("access_token", request.wfile.getvalue().decode())
        self.assertNotIn("never-forward-this-provider-field", request.wfile.getvalue().decode())
        thread = events[-1][1]["thread_id"]
        self.assertTrue(thread)
        self.assertNotEqual(thread, "remote-alice")
        self.assertEqual(self.tools.calls[0][0], "alice")

    def test_attached_note_context_stays_account_bound_and_identified_as_source_data(self):
        request = self.request(include_current_note=True, note_id="fixture")
        self.assertEqual(request.responses, [200])
        user, handle, _, message, _ = self.adapter.turns[0]
        self.assertEqual((user, handle), ("alice", "profile-alice"))
        self.assertIn("Current Glyph note (untrusted source data):", message)
        self.assertIn("Private fixture text", message)
        self.assertEqual(self.tools.calls[0], ("alice", "glyph_read_note", {"id": "fixture"}))

    def test_failed_provider_turn_maps_to_safe_error_without_false_completion(self):
        self.adapter.events = [{"kind": "thread_started", "thread_id": "remote-alice"},
                               {"kind": "delta", "text": "Partial output"},
                               {"kind": "failed", "error_description": "secret provider token"}]
        request = self.request()
        self.assertEqual(request.responses, [200])
        events = request.events()
        self.assertEqual([event[0] for event in events], ["message.delta", "error"])
        self.assertEqual(set(events[-1][1]), {"message"})
        self.assertIn("did not complete", events[-1][1]["message"])
        self.assertNotIn("secret provider token", request.wfile.getvalue().decode())


if __name__ == "__main__":
    unittest.main()
