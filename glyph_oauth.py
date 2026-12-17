"""Local OAuth 2.1 state for the authenticated Glyph MCP resource.

Glyph's session authentication supplies ``user`` to consent and management
methods. OAuth inputs never select or authenticate a Glyph username. No client
metadata or redirect URL is fetched. Codes and bearer credentials are persisted
only as SHA-256 hashes; callers receive plaintext credentials once.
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
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit, urlunsplit


SCOPES = ("notes:read", "notes:write", "workspaces:read", "workspaces:write")
DEFAULT_SCOPE = "notes:read notes:write"
ACCESS_TTL = 3600
REFRESH_TTL = 30 * 24 * 3600
CODE_TTL = 300
CONSENT_TTL = 600
_CHALLENGE = re.compile(r"^[A-Za-z0-9_-]{43,128}$")
_VERIFIER = re.compile(r"^[A-Za-z0-9._~-]{43,128}$")


class OAuthError(Exception):
    """A protocol error safe for a JSON response (never includes credentials)."""

    def __init__(self, code, description, status=400):
        super().__init__(description)
        self.code = code
        self.error = code
        self.description = description
        self.status = status

    def as_dict(self):
        return {"error": self.code, "error_description": self.description}


def _hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _random(prefix=""):
    return prefix + secrets.token_urlsafe(32)


def _field(payload, name, default=None):
    value = payload.get(name, default)
    # parse_qs is convenient for the stdlib HTTP server. Accept exactly one
    # occurrence, and reject ambiguous duplicate protocol parameters.
    if isinstance(value, list):
        if len(value) != 1:
            raise OAuthError("invalid_request", "Duplicate " + name + " parameter.")
        value = value[0]
    if value is not None and not isinstance(value, str):
        raise OAuthError("invalid_request", "Invalid " + name + " parameter.")
    return value


def _scopes(value):
    if not isinstance(value, str) or len(value) > 256:
        raise OAuthError("invalid_scope", "Request a supported Glyph permission.")
    requested = value.split()
    if not requested or any(scope not in SCOPES for scope in requested):
        raise OAuthError("invalid_scope", "Request a supported Glyph permission.")
    return " ".join(scope for scope in SCOPES if scope in requested)


def _name(value, default):
    if value is None:
        value = default
    if not isinstance(value, str) or not value.strip() or len(value) > 120:
        raise OAuthError("invalid_client_metadata", "Use a name between 1 and 120 characters.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise OAuthError("invalid_client_metadata", "The name contains invalid characters.")
    return value.strip()


def _user(value):
    if not isinstance(value, str) or not value or len(value) > 200:
        raise OAuthError("access_denied", "Sign in to Glyph to continue.", 401)
    return value


def _valid_redirect(uri):
    if not isinstance(uri, str) or len(uri) > 2048 or not uri:
        return False
    if "*" in uri or "#" in uri or any(char.isspace() or ord(char) < 32 for char in uri):
        return False
    try:
        parsed = urlsplit(uri)
        # Accessing port rejects malformed or out-of-range ports.
        parsed.port
        if not parsed.hostname or parsed.username is not None or parsed.password is not None:
            return False
        if parsed.scheme == "https":
            return True
        if parsed.scheme != "http":
            return False
        if parsed.hostname == "localhost":
            return True
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


class OAuthStore:
    def __init__(self, users_root, origin):
        parsed = urlsplit(origin)
        if not _valid_redirect(origin) or parsed.path not in ("", "/") or parsed.query:
            raise ValueError("OAuth origin must be an HTTPS origin or loopback HTTP origin")
        self.origin = urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))
        self.resource = self.origin + "/mcp"
        self.directory = Path(users_root) / ".glyph-connect"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.directory.is_symlink():
            raise ValueError("OAuth state directory cannot be a symlink")
        os.chmod(self.directory, 0o700)
        self.path = self.directory / "oauth.sqlite3"
        if self.path.is_symlink():
            raise ValueError("OAuth state database cannot be a symlink")
        try:
            descriptor = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(descriptor)
        except FileExistsError:
            pass
        os.chmod(self.path, 0o600)
        with self._db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS clients (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL,
                    redirect_uris TEXT NOT NULL, created INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS requests (
                    hash TEXT PRIMARY KEY, csrf_hash TEXT NOT NULL,
                    username TEXT NOT NULL, client_id TEXT NOT NULL,
                    redirect_uri TEXT NOT NULL, resource TEXT NOT NULL,
                    challenge TEXT NOT NULL, scopes TEXT NOT NULL,
                    state TEXT, expires INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS connections (
                    id TEXT PRIMARY KEY, username TEXT NOT NULL,
                    client_id TEXT, name TEXT NOT NULL, scopes TEXT NOT NULL,
                    created INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS codes (
                    hash TEXT PRIMARY KEY, connection_id TEXT NOT NULL,
                    client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL,
                    resource TEXT NOT NULL, challenge TEXT NOT NULL,
                    expires INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS access_tokens (
                    hash TEXT PRIMARY KEY, connection_id TEXT NOT NULL,
                    resource TEXT NOT NULL, scopes TEXT NOT NULL, expires INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS refresh_tokens (
                    hash TEXT PRIMARY KEY, connection_id TEXT NOT NULL,
                    client_id TEXT NOT NULL, resource TEXT NOT NULL,
                    scopes TEXT NOT NULL, expires INTEGER NOT NULL,
                    used INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS connections_user ON connections(username);
                CREATE INDEX IF NOT EXISTS access_connection ON access_tokens(connection_id);
                CREATE INDEX IF NOT EXISTS refresh_connection ON refresh_tokens(connection_id);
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

    def metadata(self):
        return {
            "issuer": self.origin,
            "authorization_endpoint": self.origin + "/oauth/authorize",
            "token_endpoint": self.origin + "/oauth/token",
            "registration_endpoint": self.origin + "/oauth/register",
            "scopes_supported": list(SCOPES),
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
        }

    def resource_metadata(self):
        return {
            "resource": self.resource,
            "authorization_servers": [self.origin],
            "scopes_supported": list(SCOPES),
            "bearer_methods_supported": ["header"],
            "resource_name": "Glyph notes",
        }

    def register(self, payload, ip=None):
        if not isinstance(payload, dict):
            raise OAuthError("invalid_client_metadata", "Provide a JSON client registration.")
        redirects = payload.get("redirect_uris")
        if not isinstance(redirects, list) or not 1 <= len(redirects) <= 10 or not all(_valid_redirect(uri) for uri in redirects):
            raise OAuthError("invalid_redirect_uri", "Use HTTPS or loopback HTTP redirect URIs without fragments or wildcards.")
        redirects = list(dict.fromkeys(redirects))
        if payload.get("token_endpoint_auth_method", "none") != "none":
            raise OAuthError("invalid_client_metadata", "Glyph supports public clients using PKCE.")
        grants = payload.get("grant_types", ["authorization_code", "refresh_token"])
        if not isinstance(grants, list) or not grants or any(value not in ("authorization_code", "refresh_token") for value in grants):
            raise OAuthError("invalid_client_metadata", "Unsupported grant type.")
        responses = payload.get("response_types", ["code"])
        if responses != ["code"]:
            raise OAuthError("invalid_client_metadata", "Glyph supports the authorization code response.")
        name = _name(payload.get("client_name"), "Codex connection")
        client_id, now = _random("glyph_client_"), int(time.time())
        with self._db() as db:
            db.execute("INSERT INTO clients VALUES (?, ?, ?, ?)", (client_id, name, json.dumps(redirects), now))
        return {
            "client_id": client_id,
            "client_id_issued_at": now,
            "client_name": name,
            "redirect_uris": redirects,
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }

    def begin_authorize(self, query, user):
        user = _user(user)
        if not isinstance(query, dict):
            raise OAuthError("invalid_request", "Provide authorization parameters.")
        if _field(query, "response_type") != "code":
            raise OAuthError("unsupported_response_type", "Use the authorization code flow.")
        client_id = _field(query, "client_id")
        redirect = _field(query, "redirect_uri")
        with self._db() as db:
            client = db.execute("SELECT * FROM clients WHERE id = ?", (client_id,)).fetchone()
        if not client:
            raise OAuthError("invalid_client", "Register the client before connecting.")
        if redirect not in json.loads(client["redirect_uris"]):
            raise OAuthError("invalid_request", "The redirect URI must exactly match a registered URI.")
        resource = _field(query, "resource")
        if resource != self.resource:
            raise OAuthError("invalid_target", "This authorization is only for the Glyph MCP resource.")
        challenge = _field(query, "code_challenge")
        if _field(query, "code_challenge_method") != "S256" or not challenge or not _CHALLENGE.fullmatch(challenge):
            raise OAuthError("invalid_request", "Use a valid S256 PKCE challenge.")
        scope = _scopes(_field(query, "scope", DEFAULT_SCOPE))
        state = _field(query, "state")
        if state is not None and len(state) > 2048:
            raise OAuthError("invalid_request", "The state parameter is too long.")
        request_id, csrf = _random("glyph_req_"), _random()
        with self._db() as db:
            db.execute("INSERT INTO requests VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
                       (_hash(request_id), _hash(csrf), user, client_id, redirect, resource, challenge, scope, state, int(time.time()) + CONSENT_TTL))
        return {"request_id": request_id, "csrf": csrf, "client_name": client["name"], "scope": scope,
                "redirect_uri": redirect, "resource": resource}

    def _redirect(self, request, values):
        parsed = urlsplit(request["redirect_uri"])
        parameters = {**values, "iss": self.origin}
        if request["state"] is not None:
            parameters["state"] = request["state"]
        query = parsed.query + ("&" if parsed.query else "") + urlencode(parameters)
        return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, ""))

    def consent(self, request_id, csrf, user, allow):
        user = _user(user)
        if not isinstance(request_id, str) or not isinstance(csrf, str) or not isinstance(allow, bool):
            raise OAuthError("invalid_request", "Invalid consent request.")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            request = db.execute("SELECT * FROM requests WHERE hash = ?", (_hash(request_id),)).fetchone()
            if not request or request["used"] or request["expires"] <= int(time.time()):
                raise OAuthError("invalid_request", "This consent request has expired or was already used.")
            if request["username"] != user or not hmac.compare_digest(request["csrf_hash"], _hash(csrf)):
                raise OAuthError("access_denied", "The consent request does not match this Glyph session.", 403)
            db.execute("UPDATE requests SET used = 1 WHERE hash = ?", (_hash(request_id),))
            if not allow:
                return self._redirect(request, {"error": "access_denied"})
            client = db.execute("SELECT * FROM clients WHERE id = ?", (request["client_id"],)).fetchone()
            connection_id, code, now = _random("glyph_conn_"), _random("glyph_code_"), int(time.time())
            db.execute("INSERT INTO connections VALUES (?, ?, ?, ?, ?, ?, 0)",
                       (connection_id, user, request["client_id"], client["name"], request["scopes"], now))
            db.execute("INSERT INTO codes VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                       (_hash(code), connection_id, request["client_id"], request["redirect_uri"], request["resource"], request["challenge"], now + CODE_TTL))
        return self._redirect(request, {"code": code})

    def _issue_tokens(self, db, connection_id, client_id, scopes, refresh_expiry=None):
        access, refresh, now = _random("glyph_at_"), _random("glyph_rt_"), int(time.time())
        db.execute("INSERT INTO access_tokens VALUES (?, ?, ?, ?, ?)",
                   (_hash(access), connection_id, self.resource, scopes, now + ACCESS_TTL))
        db.execute("INSERT INTO refresh_tokens VALUES (?, ?, ?, ?, ?, ?, 0)",
                   (_hash(refresh), connection_id, client_id, self.resource, scopes, refresh_expiry or now + REFRESH_TTL))
        return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_TTL,
                "refresh_token": refresh, "scope": scopes}

    def token(self, payload):
        if not isinstance(payload, dict):
            raise OAuthError("invalid_request", "Provide token request parameters.")
        grant = _field(payload, "grant_type")
        if grant not in ("authorization_code", "refresh_token"):
            raise OAuthError("unsupported_grant_type", "Unsupported token grant.")
        if _field(payload, "resource") != self.resource:
            raise OAuthError("invalid_target", "This token is only for the Glyph MCP resource.")
        client_id = _field(payload, "client_id")
        if not client_id:
            raise OAuthError("invalid_client", "Provide the registered client ID.")
        now = int(time.time())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if grant == "authorization_code":
                code = _field(payload, "code", "") or ""
                row = db.execute("SELECT * FROM codes WHERE hash = ?", (_hash(code),)).fetchone()
                if not row or row["used"] or row["expires"] <= now:
                    raise OAuthError("invalid_grant", "The authorization code is invalid or expired.")
                verifier = _field(payload, "code_verifier", "") or ""
                challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii", errors="replace")).digest()).rstrip(b"=").decode("ascii")
                if row["client_id"] != client_id or row["redirect_uri"] != _field(payload, "redirect_uri") or row["resource"] != self.resource:
                    raise OAuthError("invalid_grant", "The authorization code does not match this request.")
                if not _VERIFIER.fullmatch(verifier) or not hmac.compare_digest(row["challenge"], challenge):
                    raise OAuthError("invalid_grant", "The PKCE verifier does not match.")
                connection = db.execute("SELECT * FROM connections WHERE id = ? AND revoked = 0", (row["connection_id"],)).fetchone()
                if not connection:
                    raise OAuthError("invalid_grant", "This Glyph connection was revoked.")
                db.execute("UPDATE codes SET used = 1 WHERE hash = ?", (_hash(code),))
                return self._issue_tokens(db, row["connection_id"], client_id, connection["scopes"])
            refresh = _field(payload, "refresh_token", "") or ""
            row = db.execute("SELECT * FROM refresh_tokens WHERE hash = ?", (_hash(refresh),)).fetchone()
            if not row or row["client_id"] != client_id or row["resource"] != self.resource:
                raise OAuthError("invalid_grant", "The refresh token is invalid.")
            if row["used"]:
                # A replay invalidates the whole token family. Commit revocation
                # before raising, otherwise the context manager would roll it back.
                db.execute("UPDATE connections SET revoked = 1 WHERE id = ?", (row["connection_id"],))
                db.commit()
                raise OAuthError("invalid_grant", "The refresh token was already used; reconnect Glyph.")
            if row["expires"] <= now:
                raise OAuthError("invalid_grant", "The refresh token has expired.")
            connection = db.execute("SELECT * FROM connections WHERE id = ? AND revoked = 0", (row["connection_id"],)).fetchone()
            if not connection:
                raise OAuthError("invalid_grant", "This Glyph connection was revoked.")
            scope = _scopes(_field(payload, "scope", row["scopes"]))
            if not set(scope.split()).issubset(row["scopes"].split()):
                raise OAuthError("invalid_scope", "A refresh cannot add permissions.")
            db.execute("UPDATE refresh_tokens SET used = 1 WHERE hash = ?", (_hash(refresh),))
            return self._issue_tokens(db, row["connection_id"], client_id, scope, row["expires"])

    def bearer(self, token, scope="notes:read"):
        if not isinstance(token, str) or not token or len(token) > 512:
            raise OAuthError("invalid_token", "A valid Glyph access token is required.", 401)
        with self._db() as db:
            row = db.execute("""SELECT t.*, c.username, c.revoked FROM access_tokens t
                JOIN connections c ON c.id = t.connection_id WHERE t.hash = ?""", (_hash(token),)).fetchone()
        if not row or row["revoked"] or row["expires"] <= int(time.time()) or row["resource"] != self.resource:
            raise OAuthError("invalid_token", "The Glyph access token is invalid, expired, or revoked.", 401)
        if scope and (scope not in SCOPES or scope not in row["scopes"].split()):
            raise OAuthError("insufficient_scope", "This connection does not have the required permission.", 403)
        return row["username"]

    def connections(self, user):
        user = _user(user)
        with self._db() as db:
            rows = db.execute("SELECT id, name, scopes, created FROM connections WHERE username = ? AND revoked = 0 ORDER BY created DESC, id", (user,)).fetchall()
        return [{"id": row["id"], "name": row["name"], "scopes": row["scopes"].split(), "created": row["created"]} for row in rows]

    def revoke(self, user, connection_id):
        user = _user(user)
        if not isinstance(connection_id, str) or not connection_id or len(connection_id) > 256:
            raise OAuthError("invalid_request", "Choose a valid connection to revoke.")
        with self._db() as db:
            result = db.execute("UPDATE connections SET revoked = 1 WHERE id = ? AND username = ? AND revoked = 0", (connection_id, user))
        return bool(result.rowcount)

    def forget_user(self, user):
        """Erase a deleted user's grant records atomically; retain shared clients.

        Returns the number of removed connections. The registered public client
        belongs to the OAuth client and may still be used by other Glyph users.
        """
        user = _user(user)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM requests WHERE username = ?", (user,))
            for table in ("codes", "access_tokens", "refresh_tokens"):
                db.execute("DELETE FROM " + table + " WHERE connection_id IN "
                           "(SELECT id FROM connections WHERE username = ?)", (user,))
            result = db.execute("DELETE FROM connections WHERE username = ?", (user,))
        return result.rowcount

    def connection_for_token(self, token):
        self.bearer(token, scope=None)
        with self._db() as db:
            row = db.execute("SELECT connection_id FROM access_tokens WHERE hash=?", (_hash(token),)).fetchone()
        return row[0]

    def connection_for_code(self, user, code):
        with self._db() as db:
            row = db.execute("""SELECT c.id FROM connections c JOIN codes a ON a.connection_id=c.id
                WHERE a.hash=? AND c.username=? AND c.revoked=0""", (_hash(code), user)).fetchone()
        if not row:
            raise OAuthError("invalid_grant", "Connection not found.")
        return row[0]

    def create_personal_token(self, user, name, scopes=None):
        user, name = _user(user), _name(name, "Codex")
        scope = _scopes(scopes) if scopes is not None else DEFAULT_SCOPE
        connection_id, token, now = _random("glyph_conn_"), _random("glyph_at_"), int(time.time())
        expires = now + REFRESH_TTL
        with self._db() as db:
            db.execute("INSERT INTO connections VALUES (?, ?, NULL, ?, ?, ?, 0)", (connection_id, user, name, scope, now))
            db.execute("INSERT INTO access_tokens VALUES (?, ?, ?, ?, ?)", (_hash(token), connection_id, self.resource, scope, expires))
        return {"id": connection_id, "token": token, "expires_at": expires}
