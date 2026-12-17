"""Prepared hosted ChatGPT-plan/Codex integration; unavailable by default.

Public SIWC documentation does not specify a hosted partner plan OAuth grant.
Consequently this module never guesses that grant, reads a Codex auth profile,
starts a process, or falls back to billable API inference. A future, trusted
server-side adapter must implement the contract below using the actual OpenAI
provisioning. An HTTP request cannot select or install an adapter.

Adapter contract (all methods execute in trusted server code):
  validate_hosted_configuration(config) -> True only after verifying the
    provisioned hosted grant, approved scopes, exact callback and per-user
    credential isolation. Codex shell, filesystem, computer and unrelated MCP
    tools must be disabled; only supplied Glyph tools may execute.
  authorization_url(transaction, config) -> OpenAI authorization URL.
  finish_signin(transaction, code, config) -> VerifiedProfile. MUST validate the
    ID-token signature, issuer, audience, expiry and nonce with a maintained
    OIDC library, verify the actually granted plan scopes, and store tokens in
    protected per-user runtime storage. A profile handle is not a bearer token.
  profile_status(user, handle) -> {connected, account, models}; manage refresh
    serially per profile. Models are a catalog, not proof of inference access.
  revoke(user, handle) -> revoke the profile, then delete protected credentials.
  stream_turn(user, handle, remote_thread_id, message, tools) -> events with
    kind thread_started/delta/tool_call/completed/failed/interrupted. A new
    thread must begin with thread_started containing its remote thread_id.
    completed MUST contain status=completed from Codex turn/completed.
  submit_tool_result(user, handle, remote_thread_id, call_id, result) -> None.

Tokens, provider profiles and RPC processes belong to the adapter, not browser
JavaScript. This module stores only opaque profile/thread handles and basic
verified account data. No production adapter is shipped until hosted access
and its exact contract have been provisioned and verified.
"""

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlunsplit


APPROVAL_URL = "https://developers.openai.com/siwc/request-client-id"
ISSUER = "https://auth.openai.com"
CALLBACK_PATH = "/auth/openai/callback"
IDENTITY_SCOPES = frozenset(("openid", "profile", "email"))
GLYPH_TOOLS = frozenset((
    "glyph_list_notes", "glyph_search_notes", "glyph_read_note",
    "glyph_create_note", "glyph_update_note",
))
_SAFE_USER = re.compile(r"^[a-z0-9_-]{3,20}$")
_SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,256}$")


class HostedUnavailable(Exception):
    """Error whose public description contains no credentials/provider output."""

    def __init__(self, description, code="hosted_unavailable", status=503):
        super().__init__(description)
        self.description = description
        self.code = self.error = code
        self.status = status

    def as_dict(self):
        return {"error": self.code, "error_description": self.description}


@dataclass(frozen=True)
class HostedConfiguration:
    client_id: str
    redirect_uri: str
    plan_scopes: tuple
    origin: str


@dataclass(frozen=True)
class VerifiedProfile:
    """Only an OIDC-verifying trusted adapter may create this result."""

    handle: str
    issuer: str
    subject: str
    audience: str
    nonce: str
    expires_at: float
    granted_scopes: tuple
    account: dict


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _origin(value):
    try:
        parsed = urlsplit(value)
        parsed.port
        loopback = parsed.hostname == "localhost"
        if not loopback and parsed.hostname:
            try:
                loopback = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError:
                pass
        if (not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")
                or "*" in value or any(c.isspace() for c in value)
                or not (parsed.scheme == "https" or (parsed.scheme == "http" and loopback))):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("Glyph chat requires an HTTPS origin or loopback HTTP origin") from None
    return urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


def _user(value):
    if not isinstance(value, str) or not _SAFE_USER.fullmatch(value):
        raise HostedUnavailable("Sign in to Glyph to continue.", "unauthorized", 401)
    return value


def _field(query, key):
    value = query.get(key)
    if isinstance(value, list):
        if len(value) != 1:
            raise HostedUnavailable("Sign-in callback is invalid.", "invalid_callback", 400)
        value = value[0]
    if value is not None and not isinstance(value, str):
        raise HostedUnavailable("Sign-in callback is invalid.", "invalid_callback", 400)
    return value


def _account(value):
    if not isinstance(value, dict):
        return {}
    # Never forward arbitrary provider data, particularly tokens, to a browser.
    return {k: v for k, v in value.items() if k in ("name", "email", "label")
            and isinstance(v, str) and len(v) <= 254 and not any(ord(c) < 32 for c in v)}


class HostedCodex:
    def __init__(self, users_root, origin, *, adapter=None, environ=None, now=None):
        self.origin = _origin(origin)
        self.adapter = adapter  # Trusted server injection only; no dynamic imports.
        self.environ = os.environ if environ is None else environ
        self.now = now or time.time
        self.lock = threading.RLock()
        self.busy = set()
        self.directory = Path(users_root) / ".glyph-chat"
        if self.directory.is_symlink():
            raise ValueError("Glyph chat state directory cannot be a symlink")
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.directory, 0o700)
        self.path = self.directory / "hosted.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Glyph chat state database cannot be a symlink")
        descriptor = os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600)
        os.close(descriptor)
        os.chmod(self.path, 0o600)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS transactions (
                    state_hash TEXT PRIMARY KEY, user TEXT NOT NULL,
                    browser_hash TEXT NOT NULL, nonce TEXT NOT NULL,
                    verifier TEXT NOT NULL, expires REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS profiles (
                    user TEXT PRIMARY KEY, handle TEXT NOT NULL,
                    issuer TEXT NOT NULL, subject TEXT NOT NULL,
                    account TEXT NOT NULL, generation TEXT NOT NULL,
                    UNIQUE(issuer, subject)
                );
                CREATE TABLE IF NOT EXISTS threads (
                    id TEXT PRIMARY KEY, user TEXT NOT NULL,
                    generation TEXT NOT NULL, remote_id TEXT
                );
            """)

    @contextmanager
    def _db(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def _configuration(self):
        env = self.environ
        requirements = []
        approved = env.get("GLYPH_CHATGPT_HOSTED_APPROVED") == "1"
        client_id = env.get("GLYPH_CHATGPT_CLIENT_ID", "")
        redirect = env.get("GLYPH_CHATGPT_REDIRECT_URI", "")
        scopes = tuple(env.get("GLYPH_CHATGPT_PLAN_SCOPES", "").split())
        if not approved:
            requirements.append("OpenAI approval for hosted ChatGPT plan usage is required.")
        if not _SAFE_ID.fullmatch(client_id) or client_id == "dynamic_agent_client":
            requirements.append("Provision Glyph's hosted OpenAI OAuth client ID.")
        if redirect != self.origin + CALLBACK_PATH:
            requirements.append("Register and configure the exact Glyph callback: " + self.origin + CALLBACK_PATH)
        if (not scopes or len(set(scopes)) != len(scopes) or len(" ".join(scopes)) > 1024
                or any(not _SAFE_ID.fullmatch(scope) for scope in scopes)
                or not IDENTITY_SCOPES.issubset(set(scopes))
                or not any(scope not in IDENTITY_SCOPES for scope in scopes)):
            requirements.append("Configure the plan scopes explicitly provisioned by OpenAI for Glyph; identity scopes alone do not enable chat.")
        config = HostedConfiguration(client_id, redirect, scopes, self.origin)
        if self.adapter is None:
            requirements.append("Install a verified hosted provider adapter for the provisioned grant, with per-user credentials and only Glyph tools enabled.")
        elif not requirements:
            try:
                verified = self.adapter.validate_hosted_configuration(config) is True
            except Exception:
                verified = False
            if not verified:
                requirements.append("The hosted provider adapter has not verified OpenAI's provisioned plan grant and safe execution settings.")
        return config, requirements, approved

    def _ready(self):
        config, requirements, _ = self._configuration()
        if requirements:
            raise HostedUnavailable("ChatGPT sign-in and chat are prepared but unavailable until hosted OpenAI access is provisioned and verified.")
        return config

    def _profile(self, user):
        with self._db() as db:
            return db.execute("SELECT * FROM profiles WHERE user=?", (user,)).fetchone()

    def status(self, user):
        user = _user(user)
        _, requirements, approved = self._configuration()
        connected, account, models = False, None, []
        profile = self._profile(user)
        if not requirements and profile:
            try:
                session = self.adapter.profile_status(user, profile["handle"])
                connected = session.get("connected") is True
                if connected:
                    account = _account(json.loads(profile["account"]))
                    models = [{"slug": m["slug"], "display_name": m["display_name"]}
                              for m in session.get("models", []) if isinstance(m, dict)
                              and isinstance(m.get("slug"), str) and _SAFE_ID.fullmatch(m["slug"])
                              and isinstance(m.get("display_name"), str) and len(m["display_name"]) <= 120]
            except Exception:
                connected = False
        return {
            "configured": not requirements, "approval_required": not approved,
            "connected": connected, "account": account, "models": models,
            "availability_message": ("ChatGPT plan chat is available." if connected else
                "Connect your ChatGPT account to use your approved plan." if not requirements else
                "ChatGPT plan chat is prepared. OpenAI hosted access and a verified provider are required before it can be used."),
            "pending_requirements": requirements, "approval_url": APPROVAL_URL,
            "signin_available": not requirements, "chat_available": not requirements and connected,
        }

    def signin(self, user, browser_session_id):
        user = _user(user)
        config = self._ready()
        if not isinstance(browser_session_id, str) or not 20 <= len(browser_session_id) <= 256:
            raise HostedUnavailable("The browser sign-in session is invalid.", "invalid_session", 400)
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        transaction = {"user": user, "state": state, "nonce": nonce, "verifier": verifier,
                       "challenge": challenge, "redirect_uri": config.redirect_uri}
        try:
            url = self.adapter.authorization_url(transaction, config)
            parsed = urlsplit(url)
            params = parse_qs(parsed.query, keep_blank_values=True)
            expected = {"client_id": config.client_id, "redirect_uri": config.redirect_uri,
                        "response_type": "code", "state": state, "nonce": nonce,
                        "code_challenge": challenge, "code_challenge_method": "S256",
                        "scope": " ".join(config.plan_scopes)}
            if (parsed.scheme != "https" or parsed.netloc != "auth.openai.com"
                    or parsed.path != "/api/accounts/authorize" or parsed.fragment
                    or any(params.get(key) != [value] for key, value in expected.items())
                    or any(key in params for key in ("access_token", "refresh_token", "id_token"))):
                raise ValueError
        except Exception:
            raise HostedUnavailable("The hosted provider sign-in configuration is invalid.") from None
        with self.lock, self._db() as db:
            db.execute("DELETE FROM transactions WHERE expires<=?", (self.now(),))
            db.execute("INSERT INTO transactions VALUES(?,?,?,?,?,?)",
                       (_hash(state), user, _hash(browser_session_id), nonce, verifier, self.now() + 600))
        return {"url": url, "txn": state}

    def callback(self, user, browser_session_id, query):
        user = _user(user)
        config = self._ready()
        if not isinstance(query, dict) or not isinstance(browser_session_id, str):
            raise HostedUnavailable("Sign-in callback is invalid.", "invalid_callback", 400)
        state = _field(query, "state")
        if not state or len(state) > 256:
            raise HostedUnavailable("Sign-in callback is invalid.", "invalid_callback", 400)
        # Consume atomically before exchanging any code; errors cannot replay it.
        with self.lock, self._db() as db:
            # The Python lock protects one instance; SQLite protects all workers.
            db.execute("BEGIN IMMEDIATE")
            txn = db.execute("SELECT * FROM transactions WHERE state_hash=?", (_hash(state),)).fetchone()
            if (not txn or txn["user"] != user or txn["expires"] <= self.now()
                    or not hmac.compare_digest(txn["browser_hash"], _hash(browser_session_id))):
                raise HostedUnavailable("Sign-in could not be verified. Start sign-in again.", "invalid_callback", 400)
            consumed = db.execute("DELETE FROM transactions WHERE state_hash=?", (_hash(state),))
            if consumed.rowcount != 1:
                raise HostedUnavailable("Sign-in could not be verified. Start sign-in again.", "invalid_callback", 400)
        code, error = _field(query, "code"), _field(query, "error")
        if error or not code or len(code) > 4096:
            raise HostedUnavailable("ChatGPT sign-in was not completed.", "signin_not_completed", 400)
        transaction = dict(txn)
        transaction.update({"state": state, "redirect_uri": config.redirect_uri})
        try:
            result = self.adapter.finish_signin(transaction, code, config)
            valid = (isinstance(result, VerifiedProfile) and result.issuer == ISSUER
                     and result.audience == config.client_id and result.expires_at > self.now()
                     and isinstance(result.subject, str) and 0 < len(result.subject) <= 256
                     and isinstance(result.nonce, str) and hmac.compare_digest(result.nonce, txn["nonce"])
                     and isinstance(result.handle, str) and bool(_SAFE_ID.fullmatch(result.handle))
                     and set(config.plan_scopes).issubset(set(result.granted_scopes)))
            if not valid:
                raise ValueError
        except Exception:
            raise HostedUnavailable("The ChatGPT identity or hosted plan permission could not be verified.", "invalid_grant", 400) from None
        try:
            with self.lock, self._db() as db:
                db.execute("BEGIN IMMEDIATE")
                previous = db.execute("SELECT handle FROM profiles WHERE user=?", (user,)).fetchone()
                conflict = db.execute("SELECT user FROM profiles WHERE issuer=? AND subject=? AND user<>?",
                                      (result.issuer, result.subject, user)).fetchone()
                if conflict:
                    raise HostedUnavailable("This ChatGPT account is linked to another Glyph account.", "account_already_linked", 409)
                db.execute("DELETE FROM threads WHERE user=?", (user,))
                # REPLACE could delete a different user through the unique
                # issuer/subject index. Only the authenticated user's row may change.
                db.execute("""INSERT INTO profiles VALUES(?,?,?,?,?,?)
                    ON CONFLICT(user) DO UPDATE SET handle=excluded.handle,
                        issuer=excluded.issuer, subject=excluded.subject,
                        account=excluded.account, generation=excluded.generation""",
                           (user, result.handle, result.issuer, result.subject,
                            json.dumps(_account(result.account)), secrets.token_hex(16)))
        except (HostedUnavailable, sqlite3.IntegrityError):
            # The adapter may have retained credentials before local linking
            # rejected the identity. Remove that unlinked profile as well.
            try:
                self.adapter.revoke(user, result.handle)
            except Exception:
                pass
            raise HostedUnavailable("This ChatGPT account could not be linked to this Glyph account.", "account_already_linked", 409) from None
        revoked = True
        if previous and previous["handle"] != result.handle:
            try:
                self.adapter.revoke(user, previous["handle"])
            except Exception:
                revoked = False
        return {"ok": True, "connected": True, "account": _account(result.account),
                "previous_revocation_confirmed": revoked}

    def disconnect(self, user):
        user = _user(user)
        with self.lock, self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            profile = db.execute("SELECT handle FROM profiles WHERE user=?", (user,)).fetchone()
            db.execute("DELETE FROM profiles WHERE user=?", (user,))
            db.execute("DELETE FROM threads WHERE user=?", (user,))
            db.execute("DELETE FROM transactions WHERE user=?", (user,))
        revoked = not profile
        if profile and self.adapter:
            try:
                self.adapter.revoke(user, profile["handle"])
                revoked = True
            except Exception:
                revoked = False
        return {"ok": True, "connected": False, "remote_revocation_confirmed": revoked}

    def chat(self, user, message, thread_id=None, tools=(), tool_runner=None):
        user = _user(user)
        self._ready()  # Runs now, before callers start an HTTP event stream.
        if not isinstance(message, str) or not message.strip() or len(message) > 32000:
            raise HostedUnavailable("Enter a message between 1 and 32000 characters.", "invalid_message", 400)
        if not isinstance(tools, (list, tuple)) or not callable(tool_runner):
            raise HostedUnavailable("Glyph note tools are not configured.")
        names = [tool.get("name") for tool in tools if isinstance(tool, dict)]
        if (len(names) != len(tools) or len(set(names)) != len(names)
                or not names or any(name not in GLYPH_TOOLS for name in names)):
            raise HostedUnavailable("Only approved Glyph note tools can run in chat.")
        profile = self._profile(user)
        if not profile or not self.status(user)["connected"]:
            raise HostedUnavailable("Connect your ChatGPT account first.", "chatgpt_not_connected", 409)
        with self.lock, self._db() as db:
            if thread_id is None:
                thread_id = secrets.token_urlsafe(24)
                db.execute("INSERT INTO threads VALUES(?,?,?,NULL)", (thread_id, user, profile["generation"]))
            elif not isinstance(thread_id, str) or len(thread_id) > 256:
                raise HostedUnavailable("The conversation is unavailable.", "invalid_thread", 404)
            thread = db.execute("SELECT * FROM threads WHERE id=? AND user=? AND generation=?",
                                (thread_id, user, profile["generation"])).fetchone()
            if not thread:
                raise HostedUnavailable("The conversation is unavailable.", "invalid_thread", 404)
        return self._stream_chat(user, message, thread, profile, tools, names, tool_runner)

    def _stream_chat(self, user, message, thread, profile, tools, names, runner):
        key = (user, thread["id"])
        with self.lock:
            if key in self.busy:
                raise HostedUnavailable("Wait for the current message to finish.", "thread_busy", 409)
            self.busy.add(key)
        remote = thread["remote_id"]
        seen_calls = set()
        try:
            yield {"kind": "thread", "data": {"thread_id": thread["id"]}}
            with self.lock:
                active = self._profile(user)
                if not active or active["generation"] != profile["generation"]:
                    raise HostedUnavailable("The ChatGPT connection changed. Connect again to continue.")
                events = self.adapter.stream_turn(user, profile["handle"], remote, message.strip(), tools)
            # Some adapters return a lazy generator. Verify before advancing it,
            # rather than after its next item has already started inference.
            events = iter(events)
            while True:
                with self.lock:
                    active = self._profile(user)
                    if not active or active["generation"] != profile["generation"]:
                        raise HostedUnavailable("The ChatGPT connection changed. Connect again to continue.")
                try:
                    event = next(events)
                except StopIteration:
                    break
                active = self._profile(user)
                if not active or active["generation"] != profile["generation"]:
                    raise HostedUnavailable("The ChatGPT connection changed. Connect again to continue.")
                kind = event.get("kind")
                if kind == "thread_started":
                    candidate = event.get("thread_id")
                    if remote or not isinstance(candidate, str) or not _SAFE_ID.fullmatch(candidate):
                        raise HostedUnavailable("The provider returned an invalid conversation.")
                    remote = candidate
                    with self._db() as db:
                        db.execute("UPDATE threads SET remote_id=? WHERE id=? AND user=?", (remote, thread["id"], user))
                elif not remote:
                    raise HostedUnavailable("The provider did not start a conversation.")
                elif kind == "delta" and isinstance(event.get("text"), str):
                    yield {"kind": "delta", "data": {"text": event["text"]}}
                elif kind == "tool_call":
                    name, call_id, arguments = event.get("name"), event.get("call_id"), event.get("arguments")
                    if (name not in names or not isinstance(call_id, str) or not _SAFE_ID.fullmatch(call_id)
                            or call_id in seen_calls or not isinstance(arguments, dict)):
                        raise HostedUnavailable("The provider requested an unavailable tool.")
                    seen_calls.add(call_id)
                    # User is always provided by the authenticated Glyph route;
                    # model arguments cannot select another credential profile.
                    with self.lock:
                        active = self._profile(user)
                        if not active or active["generation"] != profile["generation"]:
                            raise HostedUnavailable("The ChatGPT connection changed. Connect again to continue.")
                        result = runner(user, name, arguments)
                    self.adapter.submit_tool_result(user, profile["handle"], remote, call_id, result)
                    output = {"name": name, "completed": True}
                    # Only trusted GlyphTools results supply a saved-note link.
                    # Keep note content and arbitrary provider data out of this event.
                    if name in ("glyph_create_note", "glyph_update_note") and isinstance(result, dict):
                        note = {key: result[key] for key in ("id", "title", "revision", "url")
                                if isinstance(result.get(key), str) and len(result[key]) <= 2048}
                        if ("id" in note and "url" in note
                                and note["url"] == self.origin + "/#/n/" + note["id"]):
                            output["note"] = note
                    yield {"kind": "tool", "data": output}
                elif kind == "completed" and event.get("status") == "completed":
                    yield {"kind": "done", "data": {"thread_id": thread["id"], "status": "completed"}}
                    return
                else:
                    raise HostedUnavailable("The Codex turn did not complete. Retry your message.", "turn_failed", 502)
            raise HostedUnavailable("The Codex stream ended before completion. Retry your message.", "turn_incomplete", 502)
        except Exception as exc:
            if isinstance(exc, HostedUnavailable):
                payload = exc.as_dict()
            else:
                payload = {"error": "provider_failed", "error_description": "The Codex request could not complete. Retry your message."}
            yield {"kind": "error", "data": payload}
        finally:
            closer = getattr(locals().get("events"), "close", None)
            if callable(closer):
                try:
                    closer()
                except Exception:
                    pass
            with self.lock:
                self.busy.discard(key)
