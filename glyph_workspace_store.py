"""Workspace persistence and membership. Python standard library only.

The registry owns membership; each workspace has its own SQLite file. Attaching
that file to a registry transaction makes permission checks and writes atomic.
All data lives below users/, which Glyph's release tooling already excludes.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import shutil
from contextlib import contextmanager, closing


ROLES = ("owner", "admin", "member", "viewer")
EDITORS = ("owner", "admin", "member")
KINDS = ("project", "list", "task", "tracker", "record", "doc", "channel",
         "message", "comment", "view", "file")
ID_RE = re.compile(r"^[a-f0-9]{32}$")


class WorkspaceError(Exception):
    def __init__(self, message, status=400, current=None):
        super().__init__(message)
        self.status, self.current = status, current


def uid():
    return secrets.token_hex(16)


def identifier(value):
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise WorkspaceError("Not found.", 404)
    return value


def text(value, label, maximum=240, empty=False):
    if not isinstance(value, str) or len(value) > maximum or (not empty and not value.strip()):
        raise WorkspaceError("Provide valid " + label + ".")
    return value.strip() if maximum < 1000 else value


def safe_directory(path):
    path = Path(path)
    if path.is_symlink() or path.resolve() != path.absolute():
        raise WorkspaceError("Workspace storage must not contain symbolic links.", 500)
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def safe_database(path):
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise WorkspaceError("Workspace database is not a private regular file.", 500)
    fd = os.open(path, os.O_CREAT | os.O_WRONLY, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)


def unpack(row):
    return dict(json.loads(row["payload"]), id=row["id"], kind=row["kind"],
                revision=row["revision"], created=row["created"], updated=row["updated"])


class WorkspaceStore:
    def __init__(self, users_root):
        self.root = safe_directory(Path(users_root) / ".glyph-work")
        self.registry = self.root / "registry.sqlite3"
        safe_database(self.registry)
        self.lock = threading.RLock()
        self.deleted_accounts = set()
        with self.connection() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, owner TEXT NOT NULL,
                    created INTEGER NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                    archived INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS members (
                    workspace TEXT NOT NULL REFERENCES workspaces(id),
                    username TEXT NOT NULL, role TEXT NOT NULL,
                    PRIMARY KEY(workspace,username));
                CREATE INDEX IF NOT EXISTS member_user ON members(username);
                CREATE TABLE IF NOT EXISTS invites (
                    hash TEXT PRIMARY KEY, workspace TEXT NOT NULL REFERENCES workspaces(id),
                    role TEXT NOT NULL, expires INTEGER NOT NULL, created_by TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS grants (
                    connection TEXT NOT NULL, username TEXT NOT NULL,
                    workspace TEXT NOT NULL REFERENCES workspaces(id),
                    PRIMARY KEY(connection,workspace));
            """)

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.registry, timeout=15)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def database_path(self, workspace):
        return self.root / identifier(workspace) / "workspace.sqlite3"

    @contextmanager
    def access(self, user, workspace, write=False, roles=None, archived=False):
        identifier(workspace)
        with self.lock, self.connection() as db:
            # Reads also hold a registry transaction until their result is assembled,
            # so revocation cannot race a subsequent database read or file download.
            db.execute("BEGIN IMMEDIATE")
            self.require_account(user)
            row = db.execute("""SELECT w.*,m.role FROM workspaces w JOIN members m
                ON m.workspace=w.id WHERE w.id=? AND m.username=?""", (workspace, user)).fetchone()
            if not row or row["archived"] == 2 or (row["archived"] and not (archived and row["role"] == "owner")):
                raise WorkspaceError("Not found.", 404)
            allowed = roles if roles is not None else (EDITORS if write else ROLES)
            if row["role"] not in allowed:
                raise WorkspaceError("This role cannot make that change.", 403)
            path = self.database_path(workspace)
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                raise WorkspaceError("Workspace storage is unavailable.", 500)
            db.execute("ATTACH DATABASE ? AS ws", (str(path),))
            yield db, dict(row)

    def list(self, user):
        with self.lock, self.connection() as db:
            rows = db.execute("""SELECT w.*,m.role FROM workspaces w JOIN members m
                ON w.id=m.workspace WHERE m.username=?
                AND (w.archived=0 OR m.role='owner') ORDER BY w.created,w.id""", (user,))
            return [dict(r) for r in rows]

    def create(self, user, title):
        title = text(title, "workspace name")
        workspace, now = uid(), int(time.time() * 1000)
        folder = safe_directory(self.root / workspace)
        safe_directory(folder / "files")
        path = folder / "workspace.sqlite3"
        safe_database(path)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("""
                CREATE TABLE entities (
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, parent TEXT,
                    payload TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1,
                    created INTEGER NOT NULL, updated INTEGER NOT NULL,
                    deleted INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX entity_kind ON entities(kind,deleted,updated,id);
                CREATE INDEX entity_parent ON entities(parent,deleted);
                CREATE TABLE events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL,
                    action TEXT NOT NULL, entity TEXT, title TEXT NOT NULL,
                    audience TEXT, created INTEGER NOT NULL);
                CREATE TABLE notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT NOT NULL,
                    entity TEXT, message TEXT NOT NULL, created INTEGER NOT NULL,
                    seen INTEGER NOT NULL DEFAULT 0);
                CREATE INDEX notification_user ON notifications(username,seen,id);
                CREATE TABLE reads (
                    username TEXT NOT NULL, channel TEXT NOT NULL, cursor INTEGER NOT NULL,
                    PRIMARY KEY(username,channel));
            """)
        with self.lock, self.connection() as db:
            self.require_account(user)
            db.execute("INSERT INTO workspaces(id,title,owner,created) VALUES (?,?,?,?)",
                       (workspace, title, user, now))
            db.execute("INSERT INTO members VALUES (?,?,?)", (workspace, user, "owner"))
        with self.access(user, workspace, write=True) as (db, _):
            self.insert(db, "channel", {"title": "General", "participants": []}, user)
        return next(w for w in self.list(user) if w["id"] == workspace)

    def members(self, db, workspace):
        return [dict(r) for r in db.execute(
            "SELECT username,role FROM members WHERE workspace=? ORDER BY username", (workspace,))]

    def invite(self, user, workspace, role):
        if role not in ("admin", "member", "viewer"):
            raise WorkspaceError("Choose an invitation role.")
        with self.access(user, workspace, roles=("owner", "admin")) as (db, current):
            if role == "admin" and current["role"] != "owner":
                raise WorkspaceError("Only the owner can invite an admin.", 403)
            code = secrets.token_urlsafe(24)
            expires = int(time.time()) + 7 * 86400
            db.execute("INSERT INTO invites VALUES (?,?,?,?,?)", (
                hashlib.sha256(code.encode()).hexdigest(), workspace, role, expires, user))
            return {"code": code, "expires": expires}

    def join(self, user, code):
        code = text(code, "invitation code", 128)
        digest = hashlib.sha256(code.encode()).hexdigest()
        with self.lock, self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            self.require_account(user)
            row = db.execute("""SELECT i.* FROM invites i JOIN workspaces w ON i.workspace=w.id
                WHERE i.hash=? AND i.expires>? AND w.archived=0""", (digest, int(time.time()))).fetchone()
            if not row:
                raise WorkspaceError("Invitation is invalid, expired, or already used.", 404)
            db.execute("INSERT OR IGNORE INTO members VALUES (?,?,?)", (row["workspace"], user, row["role"]))
            db.execute("DELETE FROM invites WHERE hash=?", (digest,))
            return {"id": row["workspace"]}

    def membership(self, user, workspace, target, role):
        with self.access(user, workspace, roles=("owner", "admin")) as (db, current):
            member = db.execute("SELECT role FROM members WHERE workspace=? AND username=?",
                                (workspace, target)).fetchone()
            if not member:
                raise WorkspaceError("Member not found.", 404)
            if member["role"] == "owner" or (current["role"] != "owner" and
                    (member["role"] == "admin" or role == "admin")):
                raise WorkspaceError("Only the owner can manage admins; transfer ownership separately.", 403)
            if role is None:
                db.execute("DELETE FROM members WHERE workspace=? AND username=?", (workspace, target))
                db.execute("DELETE FROM grants WHERE workspace=? AND username=?", (workspace, target))
            elif role in ("admin", "member", "viewer"):
                db.execute("UPDATE members SET role=? WHERE workspace=? AND username=?", (role, workspace, target))
            else:
                raise WorkspaceError("Choose a valid role.")
            self.event(db, user, "membership", None, "Updated membership for " + target)

    def configure(self, user, workspace, data):
        with self.access(user, workspace, roles=("owner", "admin"), archived=True) as (db, current):
            if type(data.get("base_revision")) is not int or data["base_revision"] != current["revision"]:
                raise WorkspaceError("Workspace changed. Reload before saving.", 409, current)
            title = text(data.get("title", current["title"]), "workspace name")
            owner = data.get("owner", current["owner"])
            archived = data.get("archived", bool(current["archived"]))
            if not isinstance(archived, bool):
                raise WorkspaceError("Archived must be true or false.")
            if (owner != current["owner"] or archived != bool(current["archived"])) and current["role"] != "owner":
                raise WorkspaceError("Only the owner can transfer or archive a workspace.", 403)
            if owner != current["owner"]:
                if not db.execute("SELECT 1 FROM members WHERE workspace=? AND username=?", (workspace, owner)).fetchone():
                    raise WorkspaceError("Transfer to an existing member.")
                db.execute("UPDATE members SET role='admin' WHERE workspace=? AND username=?", (workspace, current["owner"]))
                db.execute("UPDATE members SET role='owner' WHERE workspace=? AND username=?", (workspace, owner))
            db.execute("UPDATE workspaces SET title=?,owner=?,archived=?,revision=revision+1 WHERE id=?",
                       (title, owner, int(archived), workspace))
            self.event(db, user, "workspace", None, "Updated workspace settings")
        return {"ok": True}

    def ensure_account_can_delete(self, user):
        with self.lock, self.connection() as db:
            if db.execute("SELECT 1 FROM workspaces WHERE owner=? LIMIT 1", (user,)).fetchone():
                raise WorkspaceError("Transfer your owned workspaces before deleting your Glyph account.", 409)

    def delete(self, user, workspace, revision):
        with self.lock:
            self.require_account(user)
            folder = self.root / identifier(workspace)
            if folder.is_symlink() or folder.resolve().parent != self.root.resolve():
                raise WorkspaceError("Workspace storage is unavailable.", 500)
            with self.connection() as db:
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT w.*,m.role FROM workspaces w JOIN members m ON m.workspace=w.id WHERE w.id=? AND m.username=?", (workspace,user)).fetchone()
                if not current: raise WorkspaceError("Not found.",404)
                if current["role"] != "owner": raise WorkspaceError("Only the owner can delete a workspace.",403)
                if type(revision) is not int or revision != current["revision"]:
                    raise WorkspaceError("Workspace changed. Reload before deleting.",409,dict(current))
                if current["archived"] != 2:
                    db.execute("UPDATE workspaces SET archived=2,revision=revision+1 WHERE id=?",(workspace,))
            # The durable tombstone blocks access and preserves owner-authorized retries,
            # even if cleanup removes only part of the directory before failing.
            try:
                if folder.exists(): shutil.rmtree(folder)
            except OSError:
                raise WorkspaceError("Deletion was interrupted. Retry from the workspace home to finish cleanup.",503)
            with self.connection() as db:
                db.execute("DELETE FROM invites WHERE workspace=?", (workspace,))
                db.execute("DELETE FROM grants WHERE workspace=?", (workspace,))
                db.execute("DELETE FROM members WHERE workspace=?", (workspace,))
                db.execute("DELETE FROM workspaces WHERE id=?", (workspace,))
        return {"ok": True}

    def forget_member(self, user):
        with self.lock, self.connection() as db:
            self.ensure_account_can_delete(user)
            self.deleted_accounts.add(user)
            db.execute("DELETE FROM members WHERE username=?", (user,))
            db.execute("DELETE FROM grants WHERE username=?", (user,))
            db.execute("DELETE FROM invites WHERE created_by=?", (user,))

    def require_account(self, user):
        if user in self.deleted_accounts:
            raise WorkspaceError("Sign in again before creating new Glyph data.", 401)

    def signed_in(self, user):
        with self.lock:
            self.deleted_accounts.discard(user)

    @staticmethod
    def insert(db, kind, payload, actor):
        entity, now = uid(), int(time.time() * 1000)
        db.execute("INSERT INTO ws.entities(id,kind,parent,payload,created,updated) VALUES (?,?,?,?,?,?)",
                   (entity, kind, payload.get("parent"), json.dumps(payload), now, now))
        return unpack(db.execute("SELECT * FROM ws.entities WHERE id=?", (entity,)).fetchone())

    @staticmethod
    def get(db, entity, kind=None):
        identifier(entity)
        row = db.execute("SELECT * FROM ws.entities WHERE id=? AND deleted=0", (entity,)).fetchone()
        if not row or (kind and row["kind"] != kind):
            raise WorkspaceError("Not found.", 404)
        return unpack(row)

    @staticmethod
    def event(db, user, action, entity, title, audience=None):
        now = int(time.time() * 1000)
        cursor = db.execute("INSERT INTO ws.events(actor,action,entity,title,audience,created) VALUES (?,?,?,?,?,?)",
                            (user, action, entity, title[:240], json.dumps(audience) if audience else None, now))
        return cursor.lastrowid

    @staticmethod
    def notify(db, workspace, actor, entity, message, targets):
        now = int(time.time() * 1000)
        for recipient in set(targets) - {actor}:
            if db.execute("SELECT 1 FROM members WHERE workspace=? AND username=?", (workspace, recipient)).fetchone():
                db.execute("INSERT INTO ws.notifications(username,entity,message,created) VALUES (?,?,?,?)",
                           (recipient, entity, message[:500], now))
