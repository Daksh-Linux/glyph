#!/usr/bin/env python3
"""glyph - terminal notebook server (standard library only).

Copyright (c) 2026 Daksh. Licensed under the MIT License - see LICENSE.
The optional ChatGPT plan integration uses PyJWT and cryptography.

Multi-user: anyone who signs up gets their own account and their own
private vault. Notes are stored as Obsidian-compatible markdown files
inside <user>'s vault folder, so the same notes open in Obsidian if that
folder is synced to another device (Syncthing / Obsidian Sync). Apple
Pencil sketches are kept as small JSON sidecars under vault/.glyph/ and
stay editable in glyph.

Run:
    python server.py

Configure with environment variables:
    GLYPH_PORT    port to listen on          (default: 8766)
    GLYPH_HOST    bind address               (default: 127.0.0.1)

Storage layout (both next to this file):
    users.json          {username: {salt, hash}}
    users/<username>/vault/            that user's markdown notes
    users/<username>/vault/.glyph/     that user's stroke sidecars
"""

import hashlib
import hmac
import io
import json
import math
import os
import re
import secrets
import shutil
import socket
import sys
import stat
import threading
import time
import tarfile
import traceback
import zipfile
from contextlib import ExitStack
from html import unescape
from html.parser import HTMLParser
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote, parse_qs
from glyph_connect import ConnectRoutes, safe_login_next
from glyph_workspace_routes import WorkspaceRoutes
from glyph_workspace_store import WorkspaceError

HERE = os.path.dirname(os.path.abspath(__file__))
USERS_ROOT = os.path.join(HERE, "users")
HOST = os.environ.get("GLYPH_HOST", "127.0.0.1")
PORT = int(os.environ.get("GLYPH_PORT", "8766"))
DEFAULT_EMPTY_NOTE_MINUTES = 24 * 60
EMPTY_NOTE_CHECK_INTERVAL = 5 * 60
EMPTY_NOTE_WAKE = threading.Event()
EMPTY_NOTE_CLEANUP_USERS = frozenset(
    name for name in os.environ.get("GLYPH_EMPTY_NOTE_CLEANUP_USERS", "").split(",")
    if re.fullmatch(r"[a-z0-9_-]{3,20}", name)
)

# --- accounts -------------------------------------------------------------
USERS_FILE = os.path.join(HERE, "users.json")
USERS_LOCK = threading.Lock()

USERNAME_RE = re.compile(r"^[a-z0-9_-]{3,20}$")
RESERVED_USERNAMES = {"api", "login", "signup", "static", "index", "assets"}

SESSION_COOKIE = "glyph_session"
SESSION_TTL = 60 * 60 * 24 * 30  # 30 days
PBKDF2_ITERATIONS = 200_000
MAX_BODY_SIZE = 2 * 1024 * 1024  # 2MB — plenty for a note or a form post; blocks someone
                                  # sending a huge Content-Length to exhaust memory/CPU
                                  # (e.g. a multi-GB "password" fed into PBKDF2) or bloat a vault
LOCKOUT_THRESHOLD = 8       # failed logins from one IP before it's locked out
LOCKOUT_SECONDS = 300
SIGNUP_MAX_PER_HOUR = 5     # signups from one IP per hour — this is an open-signup
                            # site with no email verification, so this is the main
                            # brake on someone scripting mass account creation
CONTACT_FILE = os.path.join(HERE, "contact_messages.jsonl")
CONTACT_MAX_PER_HOUR = 5    # contact form submissions from one IP per hour

# Everything below is in-memory only: sessions, failed-login counts, and
# signup counts all reset when the server restarts. That just means
# everyone has to log back in after a deploy — acceptable trade-off for
# staying dependency-free (no external session store).
SESSIONS = {}
SESSIONS_LOCK = threading.Lock()
FAILED = {}
FAILED_LOCK = threading.Lock()
SIGNUPS = {}
SIGNUPS_LOCK = threading.Lock()


def valid_username(name):
    return bool(USERNAME_RE.match(name or "")) and name not in RESERVED_USERNAMES


def _hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITERATIONS)
    return salt, digest


def load_users():
    if not os.path.exists(USERS_FILE):
        return {}
    with open(USERS_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_users(users):
    # write-then-rename so a crash/kill mid-write can never truncate/corrupt the one file
    # that holds every account's credentials — os.replace is atomic on POSIX
    tmp = USERS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(users, f)
    os.replace(tmp, USERS_FILE)


def user_vault(username):
    return os.path.join(USERS_ROOT, username, "vault")


def create_user(username, password):
    """Returns False if the username is already taken."""
    salt, digest = _hash_password(password)
    with USERS_LOCK:
        users = load_users()
        if username in users:
            return False
        users[username] = {"salt": salt.hex(), "hash": digest.hex()}
        save_users(users)
    vault = user_vault(username)
    os.makedirs(os.path.join(vault, ".glyph"), exist_ok=True)
    write_seed(vault)
    return True


def check_user_password(username, password):
    entry = load_users().get(username)
    if not entry:
        return False
    _, digest = _hash_password(password, bytes.fromhex(entry["salt"]))
    # compare_digest instead of == so a wrong guess can't be timed to leak how much of it matched
    return hmac.compare_digest(digest.hex(), entry["hash"])


def delete_user(username):
    """Remove Glyph data and local sessions; remove the local account."""
    # Connector grants outlive browser sessions and must be removed with app data.
    import glyph_connect
    service = glyph_connect.service_for(sys.modules[__name__])
    with service.work.store.lock:
        _delete_user_locked(username, service)


def _delete_user_locked(username, service):
    # Keep ownership transfer/create excluded until the account and sessions are removed.
    service.work.store.ensure_account_can_delete(username)
    service.work.store.forget_member(username)
    service.push.forget_user(username)
    service.assistant.clear_user(username)
    service.oauth.forget_user(username)
    service.chat.disconnect(username)
    service.plan.forget_user(username)
    with USERS_LOCK:
        users = load_users()
        users.pop(username, None)
        save_users(users)
    user_dir = os.path.join(USERS_ROOT, username)
    if os.path.isdir(user_dir):
        shutil.rmtree(user_dir, ignore_errors=True)
    with SESSIONS_LOCK:
        for token in [t for t, s in SESSIONS.items() if s["user"] == username]:
            del SESSIONS[token]
    drop_user_shares(username)


# --- sharing --------------------------------------------------------------
# A share lets another account open one of your notes. The note itself never
# moves: it stays a plain markdown file in the owner's vault, and a collaborator
# reads and writes it *through* the owner's vault. That keeps the "one folder of
# markdown per user, Obsidian-compatible" model completely intact — there is no
# second copy to keep in step and nothing to merge if a share is revoked.
#
# The rule taken straight from tab: an invite code is the only way in. Sharing
# is never addressed by username, because a username is not proof of anything —
# if you could share to a name, squatting a common one would harvest strangers'
# notes. You share a note, get a code, and hand that code to a person you chose.
SHARES_FILE = os.path.join(HERE, "shares.json")
SHARES_LOCK = threading.RLock()

ROLE_VIEWER = "viewer"
ROLE_EDITOR = "editor"
VALID_ROLES = (ROLE_VIEWER, ROLE_EDITOR)


def share_key(owner, note_id):
    """Canonical key for one shared note. '/' is safe: usernames are [a-z0-9_-]
    and note ids are hex, so neither can contain one and forge another's key."""
    return owner + "/" + note_id


def new_invite_code():
    # Unambiguous alphabet, same as tab's: no O/0 and no I/1/L, so a code read
    # aloud or copied off a screen comes back the way it left.
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(8))


def load_shares():
    try:
        with open(SHARES_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_shares(shares):
    tmp = SHARES_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(shares, f)
    os.replace(tmp, SHARES_FILE)


def get_share(owner, note_id):
    with SHARES_LOCK:
        return load_shares().get(share_key(owner, note_id))


def note_ancestors(vault, note_id, limit=64):
    """Every ancestor of a note, nearest first. Same upward walk as
    would_create_cycle(), with the same visited-set guard: a cycle in
    hand-edited frontmatter must not spin here forever."""
    out = []
    seen = {note_id}
    current = None
    path = find_path(vault, note_id)
    if path:
        try:
            current = parse(path, vault).get("parent")
        except OSError:
            current = None
    while current and current not in seen and len(out) < limit:
        out.append(current)
        seen.add(current)
        path = find_path(vault, current)
        if not path:
            break
        try:
            current = parse(path, vault).get("parent")
        except OSError:
            break
    return out


def _member_role(entry, username):
    member = (entry.get("members") or {}).get(username)
    if not member:
        return None
    role = member.get("role")
    return role if role in VALID_ROLES else ROLE_VIEWER


def share_access(username, owner, note_id):
    """The caller's role on someone else's note, or None.

    THE chokepoint. Every route that touches a note in a vault which is not the
    caller's own goes through here, and a None answer must become a 404 rather
    than a 403 — confirming that owner/note_id exists is itself a leak.

    A share marked `recursive` covers the whole subtree under that note — that's
    what makes a "project folder" work, since a folder in glyph is just a note
    with children. Access is therefore: a direct share on this note, or a
    recursive share on any ancestor of it. The nearest share wins, so a folder
    shared read-only can still contain one note explicitly shared for editing.
    """
    if username == owner:
        return "owner"
    entry = get_share(owner, note_id)
    if entry:
        role = _member_role(entry, username)
        if role:
            return role
    for ancestor in note_ancestors(user_vault(owner), note_id):
        parent_entry = get_share(owner, ancestor)
        if parent_entry and parent_entry.get("recursive"):
            role = _member_role(parent_entry, username)
            if role:
                return role
    return None


def share_root_for(username, owner, note_id):
    """Which shared note actually grants access here — the note itself if it's
    directly shared, otherwise the nearest recursive ancestor. Used to answer
    'which project does this belong to' without re-deriving the walk."""
    entry = get_share(owner, note_id)
    if entry and _member_role(entry, username):
        return note_id
    for ancestor in note_ancestors(user_vault(owner), note_id):
        parent_entry = get_share(owner, ancestor)
        if parent_entry and parent_entry.get("recursive") and _member_role(parent_entry, username):
            return ancestor
    return None


def create_share(owner, note_id, role=ROLE_EDITOR, recursive=False):
    """Starts sharing a note (or returns the share that already exists, so the
    owner tapping 'share' twice doesn't invalidate a code they already sent).

    recursive=True shares the note and everything filed under it — a project."""
    if role not in VALID_ROLES:
        role = ROLE_EDITOR
    key = share_key(owner, note_id)
    with SHARES_LOCK:
        shares = load_shares()
        entry = shares.get(key)
        if not entry:
            entry = {"owner": owner, "note": note_id, "code": new_invite_code(),
                     "role": role, "recursive": bool(recursive),
                     "created": int(time.time()), "members": {}}
            shares[key] = entry
        else:
            entry["role"] = role
            entry["recursive"] = bool(recursive)
        save_shares(shares)
        return entry


def redeem_code(username, code):
    """Joins the caller to whichever note carries this code.

    Returns the share entry, or None for a code that matches nothing. The owner
    redeeming their own code is a no-op rather than an error — they already have
    the note, and adding them as a member would shadow their ownership.
    """
    code = (code or "").strip().upper()
    if len(code) != 8:
        return None
    with SHARES_LOCK:
        shares = load_shares()
        for entry in shares.values():
            if entry.get("code") != code:
                continue
            if entry["owner"] == username:
                return entry
            members = entry.setdefault("members", {})
            if username not in members:
                members[username] = {"role": entry.get("role", ROLE_EDITOR),
                                     "joined": int(time.time())}
                save_shares(shares)
            return entry
    return None


def set_member_role(owner, note_id, username, role):
    if role not in VALID_ROLES:
        return False
    with SHARES_LOCK:
        shares = load_shares()
        entry = shares.get(share_key(owner, note_id))
        if not entry or username not in (entry.get("members") or {}):
            return False
        entry["members"][username]["role"] = role
        save_shares(shares)
        return True


def remove_member(owner, note_id, username):
    with SHARES_LOCK:
        shares = load_shares()
        entry = shares.get(share_key(owner, note_id))
        if not entry:
            return False
        if (entry.get("members") or {}).pop(username, None) is None:
            return False
        save_shares(shares)
        return True


def drop_share(owner, note_id):
    """Stops sharing entirely. Collaborators lose access on their next request —
    nothing of theirs is deleted, because the note was never in their vault."""
    with SHARES_LOCK:
        shares = load_shares()
        if shares.pop(share_key(owner, note_id), None) is None:
            return False
        save_shares(shares)
        return True


def drop_user_shares(username):
    """Called on account deletion: forget everything they owned (their vault is
    gone, so those shares point at nothing) and every membership they held."""
    with SHARES_LOCK:
        shares = load_shares()
        changed = False
        for key in [k for k, v in shares.items() if v.get("owner") == username]:
            del shares[key]
            changed = True
        for entry in shares.values():
            if (entry.get("members") or {}).pop(username, None) is not None:
                changed = True
        if changed:
            save_shares(shares)


def shared_with_user(username):
    """Note metadata for every note shared *with* this account, for the
    'shared with me' list. A share whose note has since been deleted is skipped
    rather than shown as a broken row."""
    out = []
    with SHARES_LOCK:
        shares = load_shares()
    for entry in shares.values():
        member = (entry.get("members") or {}).get(username)
        if not member:
            continue
        owner, note_id = entry["owner"], entry["note"]
        path = find_path(user_vault(owner), note_id)
        if not path:
            continue
        try:
            meta = parse(path, user_vault(owner))
        except OSError:
            continue
        out.append({"id": note_id, "owner": owner, "title": meta.get("title", "untitled"),
                    "updated": meta.get("updated", 0),
                    "role": member.get("role", ROLE_VIEWER),
                    "recursive": bool(entry.get("recursive"))})
    out.sort(key=lambda n: n.get("updated", 0), reverse=True)
    return out


def shared_children(username, owner, root_id):
    """Every note filed under a shared project folder, flat, each with its parent
    so the client can rebuild the tree. Only reachable when the caller already has
    access to root_id — the caller's role is checked by the route before this runs.

    Built by walking the owner's whole vault once and keeping the notes whose
    ancestor chain passes through root_id. That's the same 'scan the vault on
    demand' approach find_path()/backlinks() already use; vaults are small enough
    that an index would be a cache to invalidate for no measurable gain.
    """
    vault = user_vault(owner)
    out = []
    for meta in list_meta(vault):
        if meta.get("id") == root_id:
            continue
        if root_id in note_ancestors(vault, meta.get("id")):
            out.append({"id": meta.get("id"), "owner": owner,
                        "title": meta.get("title", "untitled"),
                        "updated": meta.get("updated", 0),
                        "parent": meta.get("parent"),
                        "pinned": bool(meta.get("pinned")),
                        "icon": meta.get("icon", "")})
    out.sort(key=lambda n: (n.get("title") or "").lower())
    return out


def new_session(username):
    connect = sys.modules.get('glyph_connect')
    store = connect._SERVICE.work.store if connect and connect._SERVICE else None
    with store.lock if store else USERS_LOCK:
        if username not in load_users():
            return None
        if store: store.signed_in(username)
        token = secrets.token_hex(32)
        with SESSIONS_LOCK:
            SESSIONS[token] = {"user": username, "expiry": time.time() + SESSION_TTL}
        return token


def session_user(token):
    if not token:
        return None
    with SESSIONS_LOCK:
        entry = SESSIONS.get(token)
        if not entry:
            return None
        if entry["expiry"] < time.time():
            del SESSIONS[token]
            return None
        return entry["user"]


def drop_session(token):
    with SESSIONS_LOCK:
        SESSIONS.pop(token, None)


def note_failure(ip):
    with FAILED_LOCK:
        count, _ = FAILED.get(ip, (0, 0))
        count += 1
        until = time.time() + LOCKOUT_SECONDS if count >= LOCKOUT_THRESHOLD else 0
        FAILED[ip] = (count, until)


def is_locked(ip):
    with FAILED_LOCK:
        count, until = FAILED.get(ip, (0, 0))
        if count >= LOCKOUT_THRESHOLD and time.time() < until:
            return True
        if until and time.time() >= until:
            FAILED.pop(ip, None)
        return False


def clear_failures(ip):
    with FAILED_LOCK:
        FAILED.pop(ip, None)


def is_signup_locked(ip):
    with SIGNUPS_LOCK:
        attempts = [t for t in SIGNUPS.get(ip, []) if time.time() - t < 3600]
        SIGNUPS[ip] = attempts
        return len(attempts) >= SIGNUP_MAX_PER_HOUR


def note_signup_attempt(ip):
    with SIGNUPS_LOCK:
        SIGNUPS.setdefault(ip, []).append(time.time())


# --- contact form ----------------------------------------------------------
CONTACTS = {}
CONTACTS_LOCK = threading.Lock()


def is_contact_locked(ip):
    with CONTACTS_LOCK:
        attempts = [t for t in CONTACTS.get(ip, []) if time.time() - t < 3600]
        CONTACTS[ip] = attempts
        return len(attempts) >= CONTACT_MAX_PER_HOUR


def note_contact_attempt(ip):
    with CONTACTS_LOCK:
        CONTACTS.setdefault(ip, []).append(time.time())


def save_contact_message(name, email, message, ip):
    # appended, never overwritten — read with: ssh ... cat contact_messages.jsonl
    entry = {
        "time": int(time.time()),
        "name": name[:200],
        "email": email[:200],
        "message": message[:4000],
        "ip": ip,
    }
    with CONTACTS_LOCK:
        with open(CONTACT_FILE, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


# --- notes ------------------------------------------------------------
# The closing `---` is followed by the blank separator line write_note() emits, so BOTH
# newlines have to be consumed here. Consuming only one left that separator sitting at the
# front of the body; the next save then wrote a fresh separator in front of it, so every
# save/load cycle grew the body by one leading blank line — without limit, since the editor
# saves back exactly what it last read. The two `\n?` are deliberately optional so notes
# authored elsewhere (Obsidian writes `---\n` with no blank line) still parse.
FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n?\n?", re.DOTALL)
UNSAFE_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
WIKILINK = re.compile(r"\[\[([^\]]+)\]\]")


def as_text(value, default=""):
    """Coerce one JSON field to a string.

    A request can legitimately parse to JSON and still carry a number, list or object
    where text belongs. Those used to travel all the way into write_note() and blow up
    inside ordinary string handling ("'int' object has no attribute 'strip'"), which the
    handler then returned to the caller as a 500 carrying the raw Python message. Numbers
    are stringified because that's an unambiguous intent; anything structural becomes the
    default rather than its repr, so a note body can never end up as "['a', 'b']"."""
    if isinstance(value, str):
        return value
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return str(value)
    return default


def _as_num(value, default=0):
    """Coerce one JSON field to a number, for comparisons that must not raise.

    Same reasoning as as_text(): a client sending a string, null or a list where
    a timestamp belongs is its bug, but it has to come back as ordinary
    behaviour rather than a 500 with a Python message in it."""
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, (int, float)):
        return value
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def extract_links(body):
    """[[Some Title]] -> ["Some Title", ...], in the order they appear."""
    return [m.strip() for m in WIKILINK.findall(body or "")]


def slugify(title):
    cleaned = UNSAFE_NAME.sub("", (title or "").strip()).strip(". ")
    return (cleaned or "untitled")[:80]


def sidecar(vault, note_id):
    safe = re.sub(r"[^A-Za-z0-9]", "", note_id)[:32] or "x"
    return os.path.join(vault, ".glyph", safe + ".json")


def parse(path, vault):
    """Read a markdown note. Title is the filename (Obsidian convention);
    id, updated, and parent come from YAML frontmatter when present."""
    with open(path, encoding="utf-8") as f:
        raw = f.read()
    note_id = None
    updated = None
    parent = None
    pinned = False
    icon = ""
    order = 0
    unused_since = None
    body = raw
    match = FRONTMATTER.match(raw)
    if match:
        body = raw[match.end():]
        for line in match.group(1).splitlines():
            if ":" in line:
                key, value = line.split(":", 1)
                key, value = key.strip(), value.strip()
                if key == "id":
                    note_id = value
                elif key == "updated":
                    try:
                        updated = int(float(value))
                    except ValueError:
                        pass
                elif key == "parent":
                    parent = value if value else None
                elif key == "unused_since":
                    unused_since = int(value) if re.fullmatch(r"[0-9]{1,12}", value) else 0
                elif key == "pinned":
                    pinned = value.lower() in ("true", "1", "yes")
                elif key == "icon":
                    icon = value[:8]  # a single emoji; capped so a hand-edited file can't bloat this
                elif key == "order":
                    try:
                        order = int(value)
                    except ValueError:
                        pass
    title = os.path.basename(path)[:-3]
    if not note_id:
        # adopt notes created in Obsidian: derive a stable id from the path
        rel = os.path.relpath(path, vault)
        note_id = hashlib.sha1(rel.encode("utf-8")).hexdigest()[:8]
    if updated is None:
        updated = int(os.path.getmtime(path))
    # Hash the source for legacy/imported notes too; new saves include a fresh nonce.
    return {"id": note_id, "title": title, "updated": updated, "body": body,
            "parent": parent, "pinned": pinned, "icon": icon, "order": order,
            "unused_since": unused_since,
            "revision": hashlib.sha256((title + "\0" + raw).encode("utf-8")).hexdigest()}


def md_files(vault):
    out = []
    for name in sorted(os.listdir(vault)):
        if name.endswith(".md") and not name.startswith("."):
            out.append(os.path.join(vault, name))
    return out


def find_path(vault, note_id):
    for path in md_files(vault):
        try:
            if parse(path, vault)["id"] == note_id:
                return path
        except OSError:
            continue
    return None


def backlinks(vault, note_id):
    """Two kinds of incoming references, Obsidian-style:
    - linked: notes whose body has a real [[link]] to this note's title
    - mentions: notes whose body contains the title as plain text but never
      linked it (skipped for very short titles — they'd match everything)."""
    target_path = find_path(vault, note_id)
    if not target_path:
        return {"linked": [], "mentions": []}
    target_title = os.path.basename(target_path)[:-3].lower()
    linked, mentions = [], []
    for path in md_files(vault):
        if path == target_path:
            continue
        try:
            note = parse(path, vault)
        except OSError:
            continue
        titles = {t.lower() for t in extract_links(note["body"])}
        if target_title in titles:
            linked.append({"id": note["id"], "title": note["title"]})
        elif len(target_title) >= 4 and target_title in note["body"].lower():
            mentions.append({"id": note["id"], "title": note["title"]})
    return {"linked": linked, "mentions": mentions}


def unique_name(vault, title, note_id):
    base = slugify(title)
    candidate = base + ".md"
    i = 2
    while True:
        path = os.path.join(vault, candidate)
        if not os.path.exists(path):
            return candidate
        try:
            if parse(path, vault)["id"] == note_id:
                return candidate  # this file already belongs to the note
        except OSError:
            pass
        candidate = "%s-%d.md" % (base, i)
        i += 1


def list_meta(vault):
    items = []
    for path in md_files(vault):
        try:
            note = parse(path, vault)
        except OSError:
            continue
        items.append({
            "id": note["id"],
            "title": note["title"],
            "updated": note["updated"],
            "hasInk": os.path.exists(sidecar(vault, note["id"])),
            "parent": note.get("parent"),
            "pinned": note.get("pinned", False),
            "icon": note.get("icon", ""),
            "order": note.get("order", 0),
        })
    items.sort(key=lambda x: x["updated"], reverse=True)
    return items


def search_notes(vault, query, limit=20):
    """Case-insensitive full-text search over every note's title + body.
    Returns a one-line snippet around the first body match so the palette
    can show WHY a note matched, not just that it did."""
    q = (query or "").strip().lower()
    if len(q) < 2:
        return []
    out = []
    for path in md_files(vault):
        try:
            note = parse(path, vault)
        except OSError:
            continue
        if q not in (note["title"] + "\n" + note["body"]).lower():
            continue
        snippet = ""
        for line in note["body"].splitlines():
            if q in line.lower():
                snippet = line.strip()
                pos = snippet.lower().find(q)
                if len(snippet) > 90:
                    start = max(0, pos - 30)
                    snippet = ("…" if start else "") + snippet[start:start + 90] + "…"
                break
        out.append({"id": note["id"], "title": note["title"], "snippet": snippet})
        if len(out) >= limit:
            break
    return out


def graph_data(vault):
    """Nodes = every note; links = resolved [[wiki-links]] between them (by title,
    same resolution rule as backlinks). Feeds the graph-view modal."""
    metas, bodies = [], {}
    for path in md_files(vault):
        try:
            note = parse(path, vault)
        except OSError:
            continue
        metas.append({"id": note["id"], "title": note["title"]})
        bodies[note["id"]] = note["body"]
    by_title = {m["title"].lower(): m["id"] for m in metas}
    links = []
    for m in metas:
        for t in extract_links(bodies[m["id"]]):
            tid = by_title.get(t.lower())
            if tid and tid != m["id"]:
                links.append({"source": m["id"], "target": tid})
    return {"nodes": metas, "links": links}


def vault_stats(vault):
    """Whole-vault numbers for the stats modal — notes, words, to-dos, ink, links."""
    notes = words = todos_total = todos_done = ink = links = 0
    for path in md_files(vault):
        try:
            note = parse(path, vault)
        except OSError:
            continue
        notes += 1
        body = note["body"]
        words += len(body.split())
        todos_total += len(re.findall(r"^\s*- \[[ xX]\]", body, re.M))
        todos_done += len(re.findall(r"^\s*- \[[xX]\]", body, re.M))
        links += len(extract_links(body))
        if os.path.exists(sidecar(vault, note["id"])):
            ink += 1
    return {"notes": notes, "words": words, "todosTotal": todos_total,
            "todosDone": todos_done, "ink": ink, "links": links,
            "trash": len(trash_files(vault))}


def export_zip(vault):
    """The whole vault (notes + ink sidecars) as one zip, built in memory.
    Notes are already plain markdown, so the export is Obsidian-ready as-is."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path in md_files(vault):
            z.write(path, os.path.basename(path))
        glyph_dir = os.path.join(vault, ".glyph")
        if os.path.isdir(glyph_dir):
            for name in sorted(os.listdir(glyph_dir)):
                if name.endswith(".json"):
                    z.write(os.path.join(glyph_dir, name), ".glyph/" + name)
        # images too, under the same relative path the notes reference them by, so the
        # unzipped folder opens in Obsidian with the pictures already wired up
        att = os.path.join(vault, ATTACH_DIRNAME)
        if os.path.isdir(att):
            for name in sorted(os.listdir(att)):
                if os.path.splitext(name)[1].lower() in IMAGE_TYPES:
                    z.write(os.path.join(att, name), ATTACH_DIRNAME + "/" + name)
    return buf.getvalue()


def read_note(vault, note_id):
    # under the same lock as write_note, so a note and its ink are always read as one
    # consistent pair rather than straddling a concurrent save
    with NOTE_LOCK:
        path = find_path(vault, note_id)
        if not path:
            return None
        note = parse(path, vault)
        strokes = []
        side = sidecar(vault, note["id"])
        if os.path.exists(side):
            try:
                with open(side, encoding="utf-8") as f:
                    strokes = json.load(f)
            except (OSError, ValueError):
                strokes = []
        note["strokes"] = strokes
        return note


def would_create_cycle(vault, note_id, parent_id):
    """True if note_id is already among parent_id's own ancestors — i.e. setting
    note_id's parent to parent_id would close a loop. Walks up via each note's stored
    parent, bounded by a visited set in case a cycle already exists in the data (e.g.
    hand-edited frontmatter from Obsidian)."""
    seen = set()
    current = parent_id
    while current and current not in seen:
        if current == note_id:
            return True
        seen.add(current)
        path = find_path(vault, current)
        current = parse(path, vault).get("parent") if path else None
    return False


# Notes are served by a ThreadingHTTPServer, so a GET (the client polls every 2s) really
# does run in parallel with a PUT. Every note write is therefore serialized and made atomic:
# a reader must only ever see the complete before-state or the complete after-state.
NOTE_LOCK = threading.RLock()


def _atomic_write(path, text):
    """Write via a temp file + os.replace (atomic on POSIX). A plain open(path, "w")
    truncates first, so a concurrent reader could observe an empty or half-written note."""
    # Exclusive, random files prevent a pre-existing .tmp symlink from redirecting a save.
    tmp = None
    owned = False
    try:
        tmp = os.path.join(os.path.dirname(path), ".glyph-save-" + secrets.token_hex(16))
        descriptor = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        owned = True
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            if os.path.isfile(path) and not os.path.islink(path):
                mode = stat.S_IMODE(os.stat(path, follow_symlinks=False).st_mode)
                if os.name == "nt":
                    os.chmod(tmp, mode)
                else:
                    os.fchmod(f.fileno(), mode)
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        if owned and tmp and os.path.exists(tmp):
            os.unlink(tmp)


def note_markdown(note_id, body, parent, pinned, icon, order, unused_since=None):
    header = "---\nid: %s\nupdated: %d\nrevision: %s\n" % (
        note_id, int(time.time()), secrets.token_hex(16))
    if parent:
        header += "parent: %s\n" % parent
    if pinned:
        header += "pinned: true\n"
    if icon:
        header += "icon: %s\n" % icon
    if order:
        header += "order: %d\n" % order
    if unused_since is not None:
        header += "unused_since: %d\n" % unused_since
    return header + "---\n\n" + (body or "")


def cleanup_settings_path(user):
    folder = os.path.join(USERS_ROOT, user)
    path = os.path.join(folder, "empty-note-cleanup.json")
    if not valid_username(user) or os.path.islink(folder) or os.path.islink(path):
        raise OSError("Invalid cleanup settings path")
    return path


def cleanup_settings_value(data):
    if not isinstance(data, dict) or type(data.get("enabled")) is not bool:
        raise ValueError("Choose whether auto-delete is on or off.")
    minutes = data.get("retention_minutes")
    if type(minutes) is not int or not 1 <= minutes <= 2**53 - 1:
        raise ValueError("Enter a positive whole number of minutes.")
    return {"enabled": data["enabled"], "retention_minutes": minutes}


def cleanup_settings(user):
    try:
        with open(cleanup_settings_path(user), encoding="utf-8") as f:
            return cleanup_settings_value(json.load(f))
    except FileNotFoundError:
        # Preserve the old per-account configuration until the owner saves a preference.
        return {"enabled": user in EMPTY_NOTE_CLEANUP_USERS, "retention_minutes": DEFAULT_EMPTY_NOTE_MINUTES}
    except ValueError as error:
        raise OSError("Unreadable cleanup settings") from error


def plain_empty_page(title, body, pinned, icon):
    return bool(re.fullmatch(r"untitled(?:-[0-9]+)?", title)) and not (body.strip() or pinned or icon)


def unused_start(note, path):
    if note["unused_since"] is not None:
        return note["unused_since"]
    # Older Glyph versions only stored the last save. An external edit can be newer.
    return max(note["updated"], int(os.path.getmtime(path)))


def write_note(vault, note_id, title, body, strokes, parent=None, pinned=False, icon="", order=0):
    """strokes=None means "leave the existing ink alone" — only an explicit list (including
    an empty one, i.e. the user pressed clear) is allowed to modify or erase the sidecar.
    order: manual position among siblings, set by dragging in the sidebar (see /api/notes/
    reorder). 0 is also the default for a note that's never been dragged, so within a group
    that's never been touched every note ties at 0 and the sidebar's own tiebreaker (recency)
    silently takes over — only a group that's actually been reordered gets distinct values."""
    with NOTE_LOCK:
        if parent and would_create_cycle(vault, note_id, parent):
            parent = None  # refuse to create/preserve a parent cycle — drop to root instead
        old = find_path(vault, note_id)
        name = unique_name(vault, title, note_id)
        path = os.path.join(vault, name)

        # ORDER MATTERS: the ink goes down first. The note file carries the `updated`
        # timestamp the client compares against, so if it landed first a reader could catch
        # the gap and see "newer note, older ink" — which is exactly how freshly drawn
        # strokes used to get thrown away by the next poll and then deleted for good.
        side = sidecar(vault, note_id)
        # Keep the page history while cleanup is off so enabling it later is safe.
        unused_since = 0
        if plain_empty_page(name[:-3], body or "", pinned, icon) and not strokes and not os.path.lexists(side):
            if not old:
                unused_since = math.ceil(time.time())
            else:
                prior = parse(old, vault)
                if (plain_empty_page(prior["title"], prior["body"], prior["pinned"], prior["icon"])
                        and prior["title"] == name[:-3] and prior["parent"] == parent and prior["order"] == order):
                    unused_since = unused_start(prior, old)
        if strokes is not None:
            if strokes:
                _atomic_write(side, json.dumps(strokes, separators=(",", ":")))
            elif os.path.exists(side):
                try:
                    os.remove(side)
                except OSError:
                    pass

        _atomic_write(path, note_markdown(note_id, body, parent, pinned, icon, order, unused_since))
        if old and os.path.abspath(old) != os.path.abspath(path) and os.path.exists(old):
            try:
                os.remove(old)  # title changed -> rename by removing the old file
            except OSError:
                pass
        if not old and unused_since:
            EMPTY_NOTE_WAKE.set()
        return parse(path, vault)


# --- trash ------------------------------------------------------------
# Deleting a note moves it to vault/.trash/ instead of unlinking it, like
# Notion's trash. md_files() never lists dot-directories, so trashed notes
# vanish from every listing/search/backlink automatically. Auto-purged
# after 30 days (checked lazily whenever the trash is listed).
TRASH_KEEP_DAYS = 30


def trash_dir(vault):
    d = os.path.join(vault, ".trash")
    os.makedirs(d, exist_ok=True)
    return d


def trash_files(vault):
    d = os.path.join(vault, ".trash")
    if not os.path.isdir(d):
        return []
    return [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.endswith(".md")]


PAGE_CARD_LINE = re.compile(r"^[ \t]*<page:([^>\n]+)>[ \t]*(?:\n|$)", re.MULTILINE)

def append_page_cards(note, ids):
    body = note["body"]
    existing = {m[1] for m in PAGE_CARD_LINE.finditer(body)}
    cards = ["<page:" + i + ">" for i in ids if i not in existing]
    if cards:
        note["body"] = "\n\n".join(([body] if body else []) + cards)


def move_selected_pages(vault, pages, paths, ids, data):
    selected = set(ids)
    action = data["action"]
    def has_selected_ancestor(i):
        seen = set()
        while i in pages:
            if i in selected:
                return True
            if i in seen:
                break
            seen.add(i)
            i = pages[i]["parent"]
        return False
    roots = [i for i in ids if not has_selected_ancestor(pages[i]["parent"])]
    if not roots:
        raise ValueError("These pages contain a parent cycle.")
    if action == "group":
        reveal, title = data.get("group"), data.get("title")
        if not isinstance(reveal, str) or not re.fullmatch(r"[a-f0-9]{32}", reveal):
            raise ValueError("Invalid group ID.")
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Enter a name for the group.")
        if reveal in pages:
            if all(pages[i]["parent"] == reveal for i in roots):
                return reveal
            raise ValueError("This group already exists. Reopen Group to try again.")
        parents = {pages[i]["parent"] for i in roots}
        parent = parents.pop() if len(parents) == 1 else None
        if parent not in pages:
            parent = None
        paths[reveal] = os.path.join(vault, unique_name(vault, title, reveal))
        pages[reveal] = dict(parent=parent, pinned=False, icon="", order=0, body="")
    else:
        reveal = data.get("parent")
        if reveal is not None and (not isinstance(reveal, str) or reveal not in pages or has_selected_ancestor(reveal)):
            raise ValueError("Choose a destination outside the selected pages.")
    moved = [i for i in roots if pages[i]["parent"] != reveal]
    old_cards = {}
    for i in moved:
        old_cards.setdefault(pages[i]["parent"], set()).add(i)
    for parent, children in old_cards.items():
        if parent in pages:
            pages[parent]["body"] = PAGE_CARD_LINE.sub(
                lambda m: "" if m[1] in children else m[0], pages[parent]["body"])
    if action == "group" and pages[reveal]["parent"] in pages:
        append_page_cards(pages[pages[reveal]["parent"]], [reveal])
    last = max((n["order"] for n in pages.values() if n["parent"] == reveal), default=0)
    for offset, i in enumerate(moved, 1):
        pages[i].update(parent=reveal, order=last + offset)
    if reveal and moved:
        append_page_cards(pages[reveal], moved)
    return reveal


def arrange_selected_pages(pages, selected, groups):
    if not isinstance(groups, list) or not groups:
        raise ValueError("Choose a placement.")
    for entry in groups:
        if not isinstance(entry, dict):
            raise ValueError("Invalid arrangement.")
        group = entry.get("ids")
        if not isinstance(group, list) or not group or not all(isinstance(i, str) and i in pages for i in group):
            raise ValueError("The page list changed. Reopen Arrange.")
        first = pages[group[0]]
        peers = {i for i, n in pages.items() if n["parent"] == first["parent"] and n["pinned"] == first["pinned"]}
        if len(group) != len(peers) or set(group) != peers or not peers.intersection(selected):
            raise ValueError("The page list changed. Reopen Arrange.")
        current = [pages[i]["order"] for i in group]
        if current != entry.get("previous") and current != list(range(1, len(group) + 1)):
            raise ValueError("The page order changed. Reopen Arrange.")
        for index, i in enumerate(group, 1):
            pages[i]["order"] = index


def trash_selected_files(user, vault, paths, ids, rollback):
    td = trash_dir(vault)
    for i in ids:
        path = paths[i]
        dest = os.path.join(td, os.path.basename(path))
        stem, suffix = os.path.splitext(dest)
        serial = 2
        while os.path.exists(dest):
            dest = f"{stem}-{serial}{suffix}"
            serial += 1
        os.replace(path, dest)
        rollback.callback(os.replace, dest, path)
        os.utime(dest, None)
        ink = sidecar(vault, i)
        if os.path.exists(ink):
            saved_ink = os.path.join(td, os.path.basename(ink))
            if os.path.exists(saved_ink):
                raise ValueError("Restore the previous copy from Trash before trashing this drawing.")
            os.replace(ink, saved_ink)
            rollback.callback(os.replace, saved_ink, ink)
    with SHARES_LOCK:
        shares = load_shares()
        keys = [share_key(user, i) for i in ids if share_key(user, i) in shares]
        if keys:
            for key in keys:
                del shares[key]
            save_shares(shares)


def organize_pages(user, data):
    """Plan changes against the current personal vault, then commit them as one batch."""
    ids, action = data.get("ids"), data.get("action")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, str) and i for i in ids):
        raise ValueError("Select at least one page.")
    ids = list(dict.fromkeys(ids))
    selected = set(ids)
    vault = user_vault(user)
    with NOTE_LOCK:
        paths, original = {}, {}
        for path in md_files(vault):
            note = parse(path, vault)
            paths[note["id"]], original[note["id"]] = path, note
        if not selected.issubset(original):
            raise ValueError("The page list changed. Refresh your selection.")
        pages = {i: dict(note) for i, note in original.items()}
        removed = set()
        reveal = None
        if action in ("group", "move"):
            reveal = move_selected_pages(vault, pages, paths, ids, data)
        elif action == "arrange":
            arrange_selected_pages(pages, selected, data.get("groups"))
        elif action in ("pin", "unpin"):
            for i in ids:
                pages[i]["pinned"] = action == "pin"
        elif action == "trash":
            removed = selected
            for i, note in pages.items():
                if i not in removed and "<page:" in note["body"]:
                    note["body"] = PAGE_CARD_LINE.sub(lambda m: "" if m[1] in removed else m[0], note["body"])
        else:
            raise ValueError("Unknown page action.")

        changed = []
        with ExitStack() as rollback:
            for i, note in pages.items():
                if i in removed or note == original.get(i):
                    continue
                path = paths[i]
                content = note_markdown(i, note["body"], note["parent"], note["pinned"], note["icon"], note["order"], 0)
                if i in original:
                    with open(path, encoding="utf-8") as f:
                        previous = f.read()
                    # Preserve extra Obsidian properties when changing Glyph metadata.
                    header = FRONTMATTER.match(previous)
                    if header:
                        managed = {"id", "updated", "revision", "parent", "pinned", "icon", "order", "unused_since"}
                        extra = [line for line in header[1].splitlines() if line.partition(":")[0] not in managed]
                        if extra:
                            content = content.replace("---\n", "---\n" + "\n".join(extra) + "\n", 1)
                    rollback.callback(_atomic_write, path, previous)
                else:
                    rollback.callback(lambda p: os.path.exists(p) and os.unlink(p), path)
                _atomic_write(path, content)
                saved = parse(path, vault)
                update = {key: saved[key] for key in ("id", "parent", "pinned", "order", "updated", "revision")}
                update["before"] = original[i]["revision"] if i in original else None
                if i in original and original[i]["body"] != note["body"]:
                    update["body"] = saved["body"]
                changed.append(update)
            if removed:
                trash_selected_files(user, vault, paths, ids, rollback)
            rollback.pop_all()
        return {"reveal": reveal, "removed": list(removed), "changed": changed}


def empty_page_schedule(user, now):
    """Return expired IDs and the next deadline under NOTE_LOCK and SHARES_LOCK."""
    settings = cleanup_settings(user)
    if not settings["enabled"]:
        return [], None
    retention = settings["retention_minutes"] * 60
    vault = user_vault(user)
    if not os.path.isdir(vault):
        return [], None
    if any(os.path.islink(p) for p in (os.path.dirname(vault), vault, os.path.join(vault, ".glyph"), os.path.join(vault, ".trash"))):
        return [], None
    paths = md_files(vault)
    if any(os.path.islink(path) or not os.path.isfile(path) for path in paths):
        return [], None
    parents, candidates = {}, []
    next_due = None
    for path in paths:
        note = parse(path, vault)
        note_id = note["id"]
        if note_id in parents:
            raise ValueError("Duplicate page IDs in personal vault; skipping empty-page cleanup")
        parents[note_id] = note["parent"]
        if plain_empty_page(note["title"], note["body"], note["pinned"], note["icon"]):
            since = unused_start(note, path)
            if since > 0 and not os.path.lexists(sidecar(vault, note_id)):
                due = since + retention
                if due <= now:
                    candidates.append(note_id)
                elif next_due is None or due < next_due:
                    next_due = due
    if not candidates:
        return [], next_due
    # Sharing status must be readable before an unattended removal.
    try:
        with open(SHARES_FILE, encoding="utf-8") as f:
            shares = json.load(f)
    except FileNotFoundError:
        shares = {}
    if not isinstance(shares, dict):
        raise ValueError("Invalid Glyph sharing registry")
    has_children = set(parents.values())
    def protected(note_id):
        if note_id in has_children or share_key(user, note_id) in shares:
            return True
        seen = {note_id}
        ancestor = parents.get(note_id)
        while ancestor:
            if ancestor in seen or shares.get(share_key(user, ancestor), {}).get("recursive"):
                return True
            seen.add(ancestor)
            ancestor = parents.get(ancestor)
        return False
    return [note_id for note_id in candidates if not protected(note_id)], next_due


def clean_empty_pages(user):
    with NOTE_LOCK, SHARES_LOCK:
        ids, next_due = empty_page_schedule(user, time.time())
        if ids:
            organize_pages(user, {"action": "trash", "ids": ids})
        return len(ids), next_due


def empty_page_worker(stop):
    while True:
        # Clear before reading the vaults so a change during a scan triggers another pass.
        EMPTY_NOTE_WAKE.clear()
        if stop.is_set():
            return
        next_check = time.time() + EMPTY_NOTE_CHECK_INTERVAL
        try:
            with os.scandir(USERS_ROOT) as entries:
                users = [e.name for e in entries if valid_username(e.name) and e.is_dir(follow_symlinks=False)]
        except OSError:
            traceback.print_exc()
            users = []
        for user in users:
            try:
                count, next_due = clean_empty_pages(user)
                if next_due is not None:
                    next_check = min(next_check, next_due)
                if count:
                    print(f"Glyph empty-page cleanup moved {count} page(s) to Trash.", flush=True)
            except Exception:
                traceback.print_exc()
        EMPTY_NOTE_WAKE.wait(max(0, next_check - time.time()))


def strip_page_card(vault, note_id):
    """Removes any <page:note_id> sub-page card from every OTHER note's body. Called right
    after a note is deleted so it doesn't linger elsewhere as a card reading "(deleted page)" —
    the card just disappears, the same as the note itself did."""
    marker = "<page:%s>" % note_id
    marker_line_re = re.compile(r"[ \t]*<page:%s>[ \t]*\n?" % re.escape(note_id))
    with NOTE_LOCK:
        for path in md_files(vault):
            try:
                note = parse(path, vault)
            except OSError:
                continue
            if marker not in note["body"]:
                continue
            new_body = marker_line_re.sub("", note["body"])
            new_body = re.sub(r"\n{3,}", "\n\n", new_body)  # collapse the gap the card left behind
            # strokes=None — this rewrite must never touch the note's own ink
            write_note(vault, note["id"], note["title"], new_body, None,
                       note.get("parent"), note.get("pinned", False), note.get("icon", ""), note.get("order", 0))


def delete_note(vault, note_id):
    path = find_path(vault, note_id)
    td = trash_dir(vault)
    if path and os.path.exists(path):
        dest = os.path.join(td, os.path.basename(path))
        base, i = os.path.basename(path)[:-3], 2
        while os.path.exists(dest):
            dest = os.path.join(td, "%s-%d.md" % (base, i))
            i += 1
        try:
            os.replace(path, dest)
            os.utime(dest, None)  # rename keeps the old mtime; touch it so the 30-day
                                  # purge clock starts at DELETION time, not creation time
        except OSError:
            pass
    side = sidecar(vault, note_id)
    if os.path.exists(side):
        try:
            os.replace(side, os.path.join(td, os.path.basename(side)))
        except OSError:
            pass
    strip_page_card(vault, note_id)


def purge_old_trash(vault):
    cutoff = time.time() - TRASH_KEEP_DAYS * 86400
    d = os.path.join(vault, ".trash")
    if not os.path.isdir(d):
        return
    for name in os.listdir(d):
        p = os.path.join(d, name)
        try:
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
        except OSError:
            pass


def list_trash(vault):
    purge_old_trash(vault)
    items = []
    for path in trash_files(vault):
        try:
            note = parse(path, vault)
        except OSError:
            continue
        items.append({"id": note["id"], "title": note["title"],
                      "deleted": int(os.path.getmtime(path))})
    items.sort(key=lambda x: x["deleted"], reverse=True)
    return items


def find_trash_path(vault, note_id):
    for path in trash_files(vault):
        try:
            if parse(path, vault)["id"] == note_id:
                return path
        except OSError:
            continue
    return None


def restore_note(vault, note_id):
    path = find_trash_path(vault, note_id)
    if not path:
        return None
    note = parse(path, vault)
    name = unique_name(vault, note["title"], note_id)  # a live note may have taken the title meanwhile
    if plain_empty_page(note["title"], note["body"], note["pinned"], note["icon"]):
        # Restoring an empty page is an explicit choice to keep it.
        with open(path, encoding="utf-8") as f:
            raw = f.read()
        header = FRONTMATTER.match(raw)
        if header:
            lines = [line for line in header[1].splitlines() if line.partition(":")[0].strip() != "unused_since"]
            raw = raw[:header.start(1)] + "\n".join([*lines, "unused_since: 0"]) + raw[header.end(1):]
        else:
            raw = note_markdown(note_id, note["body"], note["parent"], note["pinned"], note["icon"], note["order"], 0)
        _atomic_write(path, raw)
    os.replace(path, os.path.join(vault, name))
    trashed_side = os.path.join(vault, ".trash", os.path.basename(sidecar(vault, note_id)))
    if os.path.exists(trashed_side):
        try:
            os.replace(trashed_side, sidecar(vault, note_id))
        except OSError:
            pass
    return parse(os.path.join(vault, name), vault)


def purge_note(vault, note_id):
    """Delete forever — removes the note (and its ink) from the trash."""
    path = find_trash_path(vault, note_id)
    if path:
        try:
            os.remove(path)
        except OSError:
            pass
    trashed_side = os.path.join(vault, ".trash", os.path.basename(sidecar(vault, note_id)))
    if os.path.exists(trashed_side):
        try:
            os.remove(trashed_side)
        except OSError:
            pass


# --- image attachments ----------------------------------------------------
# Images live as real files in <vault>/attachments/ and are referenced from the note with
# ordinary markdown — ![](attachments/x.png) — so a vault opened in Obsidian shows the
# pictures too. The type is decided by sniffing the actual bytes, never by the filename:
# that stops anything that isn't really an image (html, svg, a script) from being stored
# and later served back from our own origin.
ATTACH_MAX_SIZE = 20 * 1024 * 1024  # pdfs run bigger than photos
ATTACH_DIRNAME = "attachments"
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp", ".pdf": "application/pdf"}


def sniff_attachment_ext(blob):
    """Magic-byte detection (imghdr was removed from the stdlib in 3.13). Returns an
    extension we're willing to store, or None. The bytes decide, never the filename."""
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if blob[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if blob[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return ".webp"
    if blob[:5] == b"%PDF-":
        return ".pdf"
    return None


def attach_dir(vault):
    d = os.path.join(vault, ATTACH_DIRNAME)
    os.makedirs(d, exist_ok=True)
    return d


def _atomic_write_bytes(path, blob):
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def save_attachment(vault, blob):
    ext = sniff_attachment_ext(blob)
    if not ext:
        raise ValueError("only images (png, jpg, gif, webp) and pdfs can be added")
    name = secrets.token_hex(8) + ext  # random name: no collisions, nothing user-controlled
    _atomic_write_bytes(os.path.join(attach_dir(vault), name), blob)
    return ATTACH_DIRNAME + "/" + name


def attachment_path(vault, name):
    """Resolve a requested attachment name safely — basename only, known extension only,
    and the result must still sit inside the user's own attachments directory."""
    safe = os.path.basename(name or "")
    ext = os.path.splitext(safe)[1].lower()
    if not safe or ext not in IMAGE_TYPES:
        return None
    d = attach_dir(vault)
    full = os.path.realpath(os.path.join(d, safe))
    if os.path.dirname(full) != os.path.realpath(d) or not os.path.isfile(full):
        return None
    return full


# --- google keep import --------------------------------------------------
# Takeout hands you a .zip (or .tgz) with one .json per Keep note (plus .html copies and
# attachments). The JSON is the good path — it keeps checklists, labels, pins and archive
# state as structured data instead of markup. Everything here is stdlib.
IMPORT_MAX_SIZE = 30 * 1024 * 1024  # a Keep export of text notes is tiny; images inflate it
IMPORT_MAX_NOTES = 2000             # a sane ceiling so one upload can't fill the disk


def looks_preformatted(text):
    """Same rule the editor's paste path uses: column-aligned content (Keep's hand-made
    tables, pasted spreadsheets) must keep its spacing instead of being re-parsed as lists."""
    lines = [l for l in (text or "").replace("\r", "").split("\n") if l.strip()]
    if len(lines) < 2:
        return False
    hits = sum(1 for l in lines
               if re.match(r"^\s+\S", l) or "\t" in l or re.search(r"\S {3,}\S", l))
    return hits / len(lines) >= 0.4


def escape_md_line(line):
    """Backslash-escape the leading markdown markers so a line stays literal text forever.
    Mirrors escapeMdLine() in index.html — the editor hides these backslashes when rendering."""
    line = re.sub(r"^(\s*)(\d+)\.", r"\1\2\\.", line)
    line = re.sub(r"^(\s*)(-{3,})(\s*)$", r"\1\\\2\3", line)
    line = re.sub(r"^(\s*)([-*+])(\s)", r"\1\\\2\3", line)
    line = re.sub(r"^(\s*)(#{1,6}\s)", r"\1\\\2", line)
    line = re.sub(r"^(\s*)>", r"\1\\>", line)
    line = re.sub(r"^(\s*)(```)", r"\1\\\2", line)
    line = re.sub(r"^(\s*)\|", r"\1\\|", line)
    return line


def tagify(label):
    """'Shopping List' -> '#shopping-list' — glyph renders #tags as tappable chips."""
    slug = re.sub(r"[^\w/-]+", "-", (label or "").strip().lower()).strip("-")
    return "#" + slug if slug else ""


def keep_json_to_note(data, images=None):
    """One Keep Takeout JSON object -> (title, markdown body, pinned).
    `images` maps an attachment filename to the vault path it was saved at, so Keep photos
    come across as real pictures rather than a note of their name."""
    title = (data.get("title") or "").strip()
    parts = []

    text = (data.get("textContent") or "").rstrip()
    if text.strip():
        if looks_preformatted(text):
            parts.append("\n".join(escape_md_line(l) for l in text.split("\n")))
        else:
            parts.append(text)

    # Keep checklists map straight onto markdown to-dos, ticks included
    items = data.get("listContent") or []
    if items:
        if parts:
            parts.append("")
        for item in items:
            mark = "x" if item.get("isChecked") else " "
            parts.append("- [%s] %s" % (mark, (item.get("text") or "").strip()))

    # attachments: embed the real picture when the archive carried it, otherwise name it so
    # nothing disappears silently (the file is still in the user's Takeout download)
    atts = [a.get("filePath") for a in (data.get("attachments") or []) if a.get("filePath")]
    if atts:
        parts.append("")
        for f in atts:
            base = os.path.basename(f)
            saved = (images or {}).get(base)
            parts.append("![](%s)" % saved if saved else "*keep attachment: %s*" % base)

    tags = [tagify(l.get("name")) for l in (data.get("labels") or []) if l.get("name")]
    if data.get("isArchived"):
        tags.append("#archived")
    tags = [t for t in tags if t]
    if tags:
        parts.append("")
        parts.append(" ".join(tags))

    body = "\n".join(parts).strip()
    if not title:
        # untitled Keep notes are common — take the first real line, same as glyph's own
        # "title comes from the first line" rule
        first = next((l for l in body.splitlines() if l.strip()), "")
        title = re.sub(r"^[\\\s#>*+-]*(\[[ xX]\])?\s*", "", first).strip()[:60] or "keep note"
    return title, body, bool(data.get("isPinned"))


class _KeepHTML(HTMLParser):
    """Fallback for exports that only contain .html. Takeout wraps each note in
    div.title / div.content, with <br> for line breaks and checkbox <input>s for lists."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.title = []
        self.content = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class", "")
        if tag == "div" and "title" in cls:
            self.stack.append("title")
        elif tag == "div" and ("content" in cls or "listitem" in cls):
            self.stack.append("content")
        elif tag == "br":
            if self.stack:
                self.content.append("\n")
        elif tag == "input" and a.get("type") == "checkbox":
            self.content.append("\n- [%s] " % ("x" if "checked" in a else " "))

    def handle_endtag(self, tag):
        if tag == "div" and self.stack:
            self.stack.pop()

    def handle_data(self, data):
        if not self.stack:
            return
        if self.stack[-1] == "title":
            self.title.append(data)
        else:
            self.content.append(data)


def keep_html_to_note(raw):
    p = _KeepHTML()
    try:
        p.feed(raw)
    except Exception:  # noqa: BLE001 - malformed export shouldn't abort the whole import
        return None
    title = unescape(" ".join("".join(p.title).split()))
    body = "\n".join(l.rstrip() for l in "".join(p.content).splitlines())
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if not body and not title:
        return None
    if not title:
        title = (body.splitlines() or ["keep note"])[0][:60]
    return title, body, False


def _import_members(blob):
    """Yields (name, bytes) for every file in a .zip or .tgz Takeout archive."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(blob))
    except zipfile.BadZipFile:
        zf = None
    if zf:
        for info in zf.infolist():
            if info.is_dir() or info.file_size > 4 * 1024 * 1024:
                continue
            try:
                yield info.filename, zf.read(info)
            except Exception:  # noqa: BLE001
                continue
        return
    with tarfile.open(fileobj=io.BytesIO(blob)) as tf:  # raises if it's neither format
        for member in tf.getmembers():
            if not member.isfile() or member.size > 4 * 1024 * 1024:
                continue
            f = tf.extractfile(member)
            if f:
                yield member.name, f.read()


def import_keep_archive(vault, blob, parent_id=None):
    """Creates one glyph note per Keep note. Returns a summary dict."""
    members = list(_import_members(blob))
    # A full Takeout can contain Photos, Drive, Mail... Restrict to the Keep folder when
    # there is one; otherwise accept a bare export, but then every file has to actually look
    # like a Keep note (see below) so a random .zip can't import junk.
    scoped = [(n, r) for n, r in members
              if "/keep/" in n.lower() or n.lower().startswith("keep/")]
    in_keep_folder = bool(scoped)
    if in_keep_folder:
        members = scoped

    json_notes, html_notes, txt_notes = [], [], []
    images = {}  # keep attachment filename -> saved vault path
    for name, raw in members:
        low = name.lower()
        base = os.path.basename(low)
        if base.startswith(".") or base in ("labels.txt", "archive_browser.html"):
            continue  # Keep's own metadata files, not notes
        if sniff_attachment_ext(raw):
            # a photo attached to a Keep note — store it so the note can show it
            try:
                images[os.path.basename(name)] = save_attachment(vault, raw)
            except (ValueError, OSError):
                pass
            continue
        if low.endswith(".json"):
            json_notes.append((name, raw))
        elif low.endswith(".html"):
            html_notes.append((name, raw))
        elif low.endswith(".txt") and in_keep_folder:
            txt_notes.append((name, raw))  # older exports; only trusted inside a Keep folder

    parsed, skipped, errors = [], 0, []

    def is_keep_note(d):
        return isinstance(d, dict) and any(k in d for k in ("textContent", "listContent")) \
            and any(k in d for k in ("isTrashed", "isPinned", "isArchived", "color", "title"))

    for name, raw in json_notes:
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            errors.append(os.path.basename(name))
            continue
        if not is_keep_note(data):
            continue  # settings/labels files live in the same folder
        if data.get("isTrashed"):
            skipped += 1
            continue
        parsed.append(keep_json_to_note(data, images))

    # only fall back to the html/txt copies when the export had no json at all — Takeout
    # ships both, and importing each note twice is worse than importing it once
    if not parsed:
        for name, raw in html_notes:
            html = raw.decode("utf-8", "replace")
            # outside a Keep folder, only accept files carrying Keep's own note markup
            if not in_keep_folder and 'class="note"' not in html:
                continue
            got = keep_html_to_note(html)
            if got:
                parsed.append(got)
        if not parsed:
            for name, raw in txt_notes:
                text = raw.decode("utf-8", "replace").strip()
                if not text:
                    continue
                title = os.path.splitext(os.path.basename(name))[0][:60] or "keep note"
                if looks_preformatted(text):
                    text = "\n".join(escape_md_line(l) for l in text.split("\n"))
                parsed.append((title, text, False))

    if not parsed and not skipped:
        raise ValueError("no google keep notes found in that file — make sure it's the "
                         "Takeout .zip with Keep selected")

    imported = 0
    for title, body, pinned in parsed[:IMPORT_MAX_NOTES]:
        note_id = secrets.token_hex(4)
        try:
            write_note(vault, note_id, title, body, [], parent_id, pinned)
            imported += 1
        except OSError as err:
            errors.append("%s (%s)" % (title[:30], err))
    return {
        "imported": imported,
        "skippedTrashed": skipped,
        "tooMany": max(0, len(parsed) - IMPORT_MAX_NOTES),
        "errors": errors[:5],
    }


SEED = """\
# readme — how to use glyph

welcome! glyph is a notebook that's plain markdown underneath, drawable on
top, and lives in your own private vault. this note is the manual — it's
just a note, so edit it, draw on it, or delete it whenever you like.

> [!tip] the three things worth learning first
> type `/` at the start of any line for the block menu · tap **+** for a
> new note or a template · search everything with the bar up top (Ctrl-K)

## where everything is

- **top bar** — menu (opens the sidebar), the search bar (notes, commands,
  and full-text search inside every note), insert/draw switches, + new
  note, theme toggle, log out
- **sidebar** (☰ on a phone) — search, **+ new note**, ☀ today's daily
  note, your pinned notes, the note tree, and at the bottom: templates,
  trash, export vault, graph view, open file, and **help** — the full
  guide to everything, searchable
- **⋯ next to any note** — open, add a note inside, pin, duplicate,
  move, copy link, download, delete
- **bar above the keyboard** — every block type, bold/italic, indent,
  move block up/down, undo/redo. it floats on top of the phone keyboard
- **status bar** (bottom) — current mode, note name, to-do progress,
  sync state

## writing

type markdown and it becomes real formatting as you go:

- `# ` through `###### `  headings
- `- ` bullets · `1. ` numbered · `- [ ] ` to-dos
- `> ` quote · `> [!tip] ` callout · `---` divider
- three backticks for a code block (language label + copy button included)

or type `/` on an empty line and pick from the menu instead — on a phone
the menu floats above the keyboard, and you can drag it by its grip to
wherever you want it (double-tap the grip to reset).

- [ ] this is a to-do — the status bar is counting it right now
- [ ] tables move like a spreadsheet: Tab next cell, Enter next row

**images and pdfs**: paste a screenshot, drag a file in, tap the ▣ button
in the bar above the keyboard, or use sidebar → open file. on a phone the
picker offers your camera, photo library and files. a pdf displays right
in the note — pictures, fonts and layout and all — with S/M/L height and
an "open" button for full screen. images get S / M / full width. × removes
either from the note.

select text and a floating toolbar appears: **bold**, *italic*,
~~strike~~, `code`, ==highlight==, or turn the selection into a [[link]].
paste a URL over selected text and it becomes a link. `:fire:` becomes 🔥.
Shift-Enter makes a line break inside the same paragraph.

undo is real everywhere — Ctrl/Cmd-Z for text, the same keys (or the
toolbar buttons) for pen strokes while drawing.

## drawing

touch the page with an apple pencil and you're instantly drawing — same
page as your text, no separate screen. fingers still scroll. in the draw
toolbar: three colour slots, three sizes, a translucent marker, an
eraser, undo/redo/clear, and **done** to go back to typing. pen-only is
on by default so your resting palm never draws.

**hold** a colour slot to swap it for any of the fifteen palette
colours, and tap **+** to add another slot (up to eight).

tap **select** and circle some writing with the pencil to lasso it, then
drag it anywhere, stretch it by the grip on the bottom-right corner,
highlight it, recolor it, duplicate it, or delete it.

## linking & finding

- type `[[` to link to another note — pick from the popup as you type
- backlinks and unlinked mentions appear at the bottom of the linked note
- `#tags` are tappable — one tap searches that tag everywhere
- the search bar looks **inside** every note, with a snippet of the match
- **graph view** (sidebar) draws your whole vault as a map — tap a dot
- pin notes ★, nest notes inside notes, drag blocks by the ⋮⋮ handle

## planners & templates

tap **+** and pick: **monthly tracker** (this month's name, a quote of
the month, and a table with every date already filled down the first
column — name the other columns yourself), daily planner, weekly planner, money planner, habit
tracker, monthly calendar (a real calendar for this month), project
tracker, travel planner, reading list, meal planner, workout log, study
notes, weekly review — or save any note of yours as a template ("save
note as template" in the search bar).

## everything in the search bar

type what you want into the search bar — it's also the command menu:
undo · redo · zen mode · print / save as PDF · note info · vault stats ·
outline · random note · copy link · duplicate · move note · check all
to-dos · small text · narrow page · spellcheck · sort sidebar · trash ·
export — if glyph can do it, it's in there.

## coming from google keep?

sidebar → **import from keep**. press "open google takeout" — it opens
with Keep already ticked, so you just press **create export**. google
emails you a .zip; come back and pick it. your notes, checklists — ticks
included — labels, and pinned notes all come across into one "google
keep" folder. keep's trash is skipped, and lined-up text keeps its
spacing. copy-paste works too.

## your data is yours

notes are plain markdown files. point Obsidian or Syncthing at your vault
folder and everything opens there too. download any note as .md or the
whole vault as .zip from the sidebar. deleted notes wait in trash for 30
days. no lock-in and no analytics. optional Codex connections can read and
write your notes after you grant access; open the Codex panel to connect or
revoke a client. see privacy & terms for how connected clients handle data.

press ? — or open sidebar → help — for the searchable guide to every
feature and shortcut. start typing, or touch the page with a pencil.
"""


def write_seed(vault):
    if not md_files(vault):
        write_note(vault, "readme00", "readme", SEED, [])


class Handler(WorkspaceRoutes, ConnectRoutes, BaseHTTPRequestHandler):
    server_version = "glyph/1.0"

    def log_message(self, *args):
        pass  # keep the console quiet

    def _json(self, obj, code=200, headers=None):
        payload = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        for key, value in (headers or []):
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(payload)

    def _read_body(self):
        """Always returns a dict, whatever actually arrived.

        Every caller reaches straight for data.get(...), but `null`, `[1,2]` and `"text"`
        are all valid JSON bodies that parse to something without a .get — which raised
        an AttributeError deep in the handler. On the note route that surfaced as a 500;
        on the login route it escaped the handler entirely and dropped the connection
        with no response at all."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return {}
        raw = self.rfile.read(length) if length else b""
        try:
            parsed = json.loads(raw or b"{}")
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _read_raw(self):
        """Raw bytes, for the archive upload — it isn't JSON."""
        length = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(length) if length else b""

    # How much of an over-sized upload to read and throw away before answering. Replying
    # while the client is still sending leaves it writing into a closed socket, so it sees
    # a broken pipe instead of the 413 — "file too large" turned into a generic network
    # error in the UI. Draining first lets the client finish its send and actually read the
    # response; the cap keeps that from becoming a way to make the server read forever.
    DRAIN_LIMIT = 8 * 1024 * 1024
    DRAIN_CHUNK = 64 * 1024

    def _reject_oversized(self, limit=None):
        """Checked before reading any request body — protocol_version defaults to HTTP/1.0
        here (one connection per request), so there's no keep-alive state to corrupt."""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > (limit or MAX_BODY_SIZE):
            remaining = min(length, self.DRAIN_LIMIT)
            try:
                while remaining > 0:
                    chunk = self.rfile.read(min(self.DRAIN_CHUNK, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass  # client gave up mid-send; the 413 below is best-effort anyway
            self._json({"error": "file too large"}, 413)
            return True
        return False

    def _redirect(self, location):
        self.send_response(302)
        self.send_header("Location", location)
        self.end_headers()

    def _session_token(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        cookie = SimpleCookie()
        cookie.load(raw)
        morsel = cookie.get(SESSION_COOKIE)
        return morsel.value if morsel else None

    def _current_user(self):
        user = session_user(self._session_token())
        return user

    def _set_cookie_header(self, token):
        return ("Set-Cookie", "%s=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" %
                (SESSION_COOKIE, token, SESSION_TTL))

    def _clear_cookie_header(self):
        return ("Set-Cookie", "%s=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0" % SESSION_COOKIE)

    def _auth_headers(self, username, token):
        headers = [self._set_cookie_header(token)]
        return headers

    def _logout_headers(self):
        service = self._connect_service()
        user = self._current_user()
        if user:
            service.assistant.clear(service.csrf(user, self.headers.get("Cookie", "")))
        headers = [self._clear_cookie_header()]
        return headers

    def _serve_index(self):
        path = os.path.join(HERE, "index.html")
        try:
            with open(path, "rb") as f:
                data = f.read()
            ctype = "text/html; charset=utf-8"
        except OSError:
            data = b"index.html was not found next to server.py"
            ctype = "text/plain; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")  # never cache HTML — always fetch fresh
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _serve_auth_page(self, filename, mode):
        # login.html renders both the login and signup forms; the __MODE__
        # marker tells its JS which copy/fields to show.
        path = os.path.join(HERE, filename)
        try:
            with open(path, encoding="utf-8") as f:
                html = f.read()
        except OSError:
            html = "<p>%s was not found next to server.py</p>" % filename
        html = html.replace("__MODE__", mode)
        data = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _serve_static(self, url_path):
        # Only public assets belong here. Accounts, notes, shares, and source
        # files must never be readable through the static-file handler.
        safe = url_path[1:] if url_path.startswith("/") else url_path
        allowed = {"legal.html", "contact.html", "manifest.json", "sw.js",
                   "icons/192.png", "icons/512.png", "codex.js", "codex.css", "cookies.js", "cookies.css",
                   "workspaces.js", "workspaces.css", "workspace_views.js", "workspace_settings.js", "chatgpt.js", "glyph-source.zip",
                   "glyph_shell.css", "glyph_app_bridge.js", "glyph_shell.js", "glyph_diary.js", "glyph_notifications.js", "glyph_team.js", "glyph_planner.js", "glyph_planner.css"}
        if safe not in allowed:
            return self._json({"error": "not found"}, 404)
        full = os.path.normpath(os.path.join(os.path.realpath(HERE), safe))
        # Reject symlinked files and directories that could redirect a public
        # asset to private storage.
        if os.path.realpath(full) != full or not os.path.isfile(full):
            return self._json({"error": "not found"}, 404)
        ext = os.path.splitext(full)[1].lower()
        ctypes = {
            ".json": "application/json; charset=utf-8",
            ".js":   "text/javascript; charset=utf-8",
            ".css":  "text/css; charset=utf-8",
            ".html": "text/html; charset=utf-8",
            ".png":  "image/png",
            ".svg":  "image/svg+xml",
            ".ico":  "image/x-icon",
            ".zip":  "application/zip",
        }
        ctype = ctypes.get(ext, "application/octet-stream")
        with open(full, "rb") as f:
            data = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        if self.path.partition("?")[0] not in ('/', '/index.html', '/login'):
            self.send_error(501, "HEAD is supported on entry routes only")
            return
        self.do_GET()

    def do_GET(self):
        path = urlparse(self.path).path
        user = self._current_user()
        if self._handle_workspace(path, user):
            return
        if self._handle_connect_get(path, user):
            return

        if path == "/login":
            if user:
                return self._redirect(safe_login_next(self.path))
            return self._serve_auth_page("login.html", "login")
        if path == "/signup":
            if user:
                return self._redirect(safe_login_next(self.path))
            return self._serve_auth_page("login.html", "signup")
        if path in ("/legal", "/privacy", "/terms"):
            # public on purpose — has to be readable before someone signs up, not gated behind login
            return self._serve_static("legal.html")
        if path == "/contact":
            # public on purpose — same reasoning as /legal
            return self._serve_static("contact.html")
        if path in ("/manifest.json", "/sw.js", "/codex.js", "/codex.css", "/cookies.js", "/cookies.css", "/workspaces.js", "/workspaces.css", "/workspace_views.js", "/workspace_settings.js", "/chatgpt.js", "/glyph-source.zip", "/glyph_shell.css", "/glyph_app_bridge.js", "/glyph_shell.js", "/glyph_diary.js", "/glyph_notifications.js", "/glyph_team.js", "/glyph_planner.js", "/glyph_planner.css") or path.startswith("/icons/"):
            # public on purpose — favicons and the PWA manifest have to load on /login too,
            # before anyone has a session. sw.js MUST be public: a logged-out device with a
            # broken cached service worker can only heal itself by fetching the fixed one,
            # and it can't log in through a broken worker. Nothing private in any of these.
            return self._serve_static(path)
        if path in ("/", "/index.html"):
            if not user:
                return self._redirect("/login")
            return self._serve_index()
        if not user:
            return self._json({"error": "unauthorized"}, 401)
        if path == "/api/me":
            return self._json({"username": user, "shared_account": False})
        if path == "/api/settings/empty-notes":
            try:
                settings = cleanup_settings(user)
            except OSError:
                return self._json({"error": "Could not read auto-delete settings."}, 500)
            return self._json(settings, headers=[("Cache-Control", "no-store")])
        if path == "/api/notes":
            with NOTE_LOCK:
                listing = list_meta(user_vault(user))
            return self._json(listing)
        if path == "/api/search":
            q = parse_qs(urlparse(self.path).query).get("q", [""])[0]
            return self._json(search_notes(user_vault(user), q))
        if path == "/api/trash":
            with NOTE_LOCK:
                listing = list_trash(user_vault(user))
            return self._json(listing)
        if path == "/api/graph":
            return self._json(graph_data(user_vault(user)))
        if path == "/api/stats":
            return self._json(vault_stats(user_vault(user)))
        if path == "/api/shared":
            return self._json({"notes": shared_with_user(user)})
        # everything filed under a shared project folder
        match = re.match(r"^/api/shared/([^/]+)/([^/]+)/children$", path)
        if match:
            owner, note_id = unquote(match.group(1)), unquote(match.group(2))
            role = share_access(user, owner, note_id)
            if not role:
                return self._json({"error": "not found"}, 404)
            return self._json({"notes": shared_children(user, owner, note_id), "role": role})

        match = re.match(r"^/api/shared/([^/]+)/([^/]+)$", path)
        if match:
            owner, note_id = unquote(match.group(1)), unquote(match.group(2))
            role = share_access(user, owner, note_id)
            if not role:
                # 404, never 403: a 403 would confirm that owner/note_id exists
                return self._json({"error": "not found"}, 404)
            note = read_note(user_vault(owner), note_id)
            if not note:
                return self._json({"error": "not found"}, 404)
            note["owner"] = owner
            note["role"] = role
            return self._json(note)
        match = re.match(r"^/api/notes/([^/]+)/share$", path)
        if match:
            note_id = unquote(match.group(1))
            # only the owner can see who a note is shared with, so this reads
            # from the caller's OWN vault — a non-owner simply has no such note
            if not find_path(user_vault(user), note_id):
                return self._json({"error": "not found"}, 404)
            entry = get_share(user, note_id)
            if not entry:
                return self._json({"shared": False})
            return self._json({"shared": True, "code": entry["code"],
                               "role": entry.get("role", ROLE_EDITOR),
                               "recursive": bool(entry.get("recursive")),
                               "members": [{"username": name, "role": m.get("role", ROLE_VIEWER)}
                                           for name, m in sorted((entry.get("members") or {}).items())]})
        match = re.match(r"^/api/file/(.+)$", path)
        if match:
            full = attachment_path(user_vault(user), unquote(match.group(1)))
            if not full:
                return self._json({"error": "not found"}, 404)
            ext = os.path.splitext(full)[1].lower()
            with open(full, "rb") as f:
                data = f.read()
            self.send_response(200)
            self.send_header("Content-Type", IMAGE_TYPES[ext])
            self.send_header("Content-Length", str(len(data)))
            # nosniff so a browser can never reinterpret a stored file as something executable
            self.send_header("X-Content-Type-Options", "nosniff")
            if ext == ".pdf":
                # inline so the browser's own viewer renders it (images, fonts, layout and
                # all) instead of downloading; the filename is random, hence the generic one
                self.send_header("Content-Disposition", 'inline; filename="document.pdf"')
            else:
                # images can never legitimately pull anything, so lock them right down
                self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")  # names are random
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            return
        if path == "/api/export.zip":
            data = export_zip(user_vault(user))
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Disposition", 'attachment; filename="glyph-notes.zip"')
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            return
        match = re.match(r"^/api/notes/([^/]+)/backlinks$", path)
        if match:
            return self._json(backlinks(user_vault(user), unquote(match.group(1))))
        match = re.match(r"^/api/notes/([^/]+)$", path)
        if match:
            note = read_note(user_vault(user), unquote(match.group(1)))
            return self._json(note) if note else self._json({"error": "not found"}, 404)
        # All public assets have explicit routes above; unknown paths are not files.
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path
        if self._handle_workspace(path, self._current_user()):
            return
        ip = self.client_address[0]

        # image upload — raw bytes, its own size ceiling (checked before the 2MB API cap)
        if path == "/api/upload":
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            if self._reject_oversized(ATTACH_MAX_SIZE):
                return
            blob = self._read_raw()
            if not blob:
                return self._json({"error": "no image received"}, 400)
            try:
                rel = save_attachment(user_vault(user), blob)
            except ValueError as err:
                return self._json({"error": str(err)}, 400)
            except OSError as err:
                return self._json({"error": "couldn't save image: %s" % err}, 500)
            return self._json({"path": rel})

        # the Keep import uploads an archive, so it gets its own (much larger) size ceiling —
        # checked before the generic 2MB limit below would reject it
        if path == "/api/import/keep":
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            if self._reject_oversized(IMPORT_MAX_SIZE):
                return
            blob = self._read_raw()
            if not blob:
                return self._json({"error": "no file received"}, 400)
            parent_id = parse_qs(urlparse(self.path).query).get("parent", [None])[0]
            try:
                summary = import_keep_archive(user_vault(user), blob, parent_id)
            except (zipfile.BadZipFile, tarfile.TarError):
                return self._json({"error": "that doesn't look like a Takeout .zip or .tgz"}, 400)
            except ValueError as err:  # nothing Keep-shaped inside — tell them plainly
                return self._json({"error": str(err)}, 400)
            except Exception as err:  # noqa: BLE001 - report, don't 500 silently
                return self._json({"error": "import failed: %s" % err}, 500)
            return self._json(summary)

        if self._reject_oversized():
            return
        if self._handle_connect_post(path):
            return

        if path == "/api/settings/empty-notes":
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            if self.headers.get_content_type() != "application/json":
                return self._json({"error": "Expected JSON."}, 415)
            data = self._read_body()
            try:
                updated = cleanup_settings_value(data)
                previous = cleanup_settings_value(data.get("previous"))
                with NOTE_LOCK:
                    current = cleanup_settings(user)
                    if current != previous and current != updated:
                        return self._json({"error": "Settings changed on another device.", "current": current}, 409)
                    _atomic_write(cleanup_settings_path(user), json.dumps(updated))
                    EMPTY_NOTE_WAKE.set()
            except ValueError as error:
                return self._json({"error": str(error)}, 400)
            except OSError:
                return self._json({"error": "Could not save auto-delete settings."}, 500)
            return self._json(updated)

        if path == "/api/auth/signup":
            if is_signup_locked(ip):
                return self._json({"error": "too many accounts created from this network, try again later"}, 429)
            data = self._read_body()
            username = (data.get("username") or "").strip().lower()
            password = data.get("password") or ""
            if not valid_username(username):
                return self._json({"error": "username must be 3-20 characters: lowercase letters, numbers, - or _"}, 400)
            if len(password) < 8:
                return self._json({"error": "password must be at least 8 characters"}, 400)
            note_signup_attempt(ip)
            if not create_user(username, password):
                return self._json({"error": "that username is already taken"}, 400)
            token = new_session(username)
            if not token: return self._json({"error": "Sign in again."}, 401)
            return self._json({"ok": True}, headers=self._auth_headers(username, token))

        if path == "/api/auth/login":
            if is_locked(ip):
                return self._json({"error": "too many attempts, try again in a few minutes"}, 429)
            data = self._read_body()
            username = (data.get("username") or "").strip().lower()
            password = data.get("password") or ""
            if check_user_password(username, password):
                clear_failures(ip)
                token = new_session(username)
                if not token: return self._json({"error": "Sign in again."}, 401)
                return self._json({"ok": True}, headers=self._auth_headers(username, token))
            note_failure(ip)
            time.sleep(1)  # slow down brute-force guessing
            return self._json({"error": "wrong username or password"}, 401)

        if path == "/api/auth/logout":
            current_user = self._current_user()
            if current_user:
                service = self._connect_service()
                service.assistant.clear(service.csrf(current_user, self.headers.get("Cookie", "")))
                service.push.logout(current_user, self.headers.get("Cookie", ""))
            drop_session(self._session_token())
            return self._json({"ok": True}, headers=self._logout_headers())

        # restoring from trash needs a session, unlike the public auth/contact routes above
        match = re.match(r"^/api/trash/([^/]+)/restore$", path)
        if match:
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            with NOTE_LOCK:
                note = restore_note(user_vault(user), unquote(match.group(1)))
            return self._json(note) if note else self._json({"error": "not found"}, 404)

        # start sharing one of your own notes and get its invite code back
        match = re.match(r"^/api/notes/([^/]+)/share$", path)
        if match:
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            note_id = unquote(match.group(1))
            # resolved against the caller's own vault, so there is no way to
            # start sharing a note that isn't yours
            body = self._read_body()
            role = as_text(body.get("role")) or ROLE_EDITOR
            with NOTE_LOCK:
                if not find_path(user_vault(user), note_id):
                    return self._json({"error": "not found"}, 404)
                entry = create_share(user, note_id, role, bool(body.get("recursive")))
            return self._json({"shared": True, "code": entry["code"],
                               "role": entry.get("role", ROLE_EDITOR),
                               "recursive": bool(entry.get("recursive"))})

        # create a note INSIDE somebody else's shared project folder. The new note is
        # written to the OWNER's vault under the shared parent, so it is covered by the
        # same recursive share and everyone in the project sees it. Editor only —
        # a viewer being able to add notes would make "read-only" meaningless.
        match = re.match(r"^/api/shared/([^/]+)/([^/]+)/new$", path)
        if match:
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            owner, parent_id = unquote(match.group(1)), unquote(match.group(2))
            role = share_access(user, owner, parent_id)
            if not role:
                return self._json({"error": "not found"}, 404)
            if role == ROLE_VIEWER:
                return self._json({"error": "you have read-only access to this project"}, 403)
            # The parent must be inside a RECURSIVE share, otherwise a single shared note
            # would become a way to write brand-new files into someone's vault.
            root = share_root_for(user, owner, parent_id)
            if role != "owner":
                entry = get_share(owner, root) if root else None
                if not entry or not entry.get("recursive"):
                    return self._json({"error": "this note isn't a shared project"}, 403)
            body = self._read_body()
            vault = user_vault(owner)
            note = write_note(vault, secrets.token_hex(4),
                              as_text(body.get("title"), "untitled"),
                              as_text(body.get("body"), ""),
                              [], parent_id, False, "", 0)
            note["owner"] = owner
            note["role"] = role
            return self._json(note)

        # redeem someone's invite code — the only way into a shared note
        if path == "/api/shared/join":
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            entry = redeem_code(user, as_text(self._read_body().get("code")))
            if not entry:
                return self._json({"error": "no note with that code"}, 404)
            return self._json({"owner": entry["owner"], "id": entry["note"],
                               "role": share_access(user, entry["owner"], entry["note"])})

        # sidebar drag-and-drop: one call both reorders and (if the parent differs from what a
        # note already has) reparents — the same list of ids IS the new sibling order, so there's
        # nothing extra to compute. "ids" should be every child of "parent" in their new order;
        # a dragged-in note that wasn't already a child of "parent" gets moved there as a result.
        if path == "/api/notes/organize":
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            if self.headers.get_content_type() != "application/json":
                return self._json({"error": "Expected JSON."}, 415)
            try:
                result = organize_pages(user, self._read_body())
            except ValueError as error:
                return self._json({"error": str(error)}, 400)
            except OSError:
                traceback.print_exc()
                return self._json({"error": "Could not finish organizing the pages."}, 500)
            return self._json(result)

        if path == "/api/notes/reorder":
            user = self._current_user()
            if not user:
                return self._json({"error": "unauthorized"}, 401)
            data = self._read_body()
            parent = data.get("parent") or None
            ids = data.get("ids")
            if not isinstance(ids, list) or not ids:
                return self._json({"error": "ids must be a non-empty list"}, 400)
            vault = user_vault(user)
            for idx, note_id in enumerate(ids[:500]):  # 500: same generous-but-bounded cap as elsewhere
                if not isinstance(note_id, str):
                    continue
                with NOTE_LOCK:
                    p = find_path(vault, note_id)
                    if not p:
                        continue
                    try:
                        note = parse(p, vault)
                    except OSError:
                        continue
                    write_note(vault, note["id"], note["title"], note["body"], None,
                               parent, note.get("pinned", False), note.get("icon", ""), idx)
            return self._json({"ok": True})

        if path == "/api/contact":
            if is_contact_locked(ip):
                return self._json({"error": "too many messages sent, try again later"}, 429)
            data = self._read_body()
            name = (data.get("name") or "").strip()
            email = (data.get("email") or "").strip()
            message = (data.get("message") or "").strip()
            if not message:
                return self._json({"error": "message can't be empty"}, 400)
            if len(message) > 4000:
                return self._json({"error": "message is too long"}, 400)
            note_contact_attempt(ip)
            save_contact_message(name, email, message, ip)
            return self._json({"ok": True})

        self._json({"error": "not found"}, 404)

    def do_PUT(self):
        if self._handle_workspace(urlparse(self.path).path, self._current_user()):
            return
        if self._reject_oversized():
            return
        user = self._current_user()
        if not user:
            return self._json({"error": "unauthorized"}, 401)
        path = urlparse(self.path).path

        # saving a note that belongs to somebody else, through their vault
        match = re.match(r"^/api/shared/([^/]+)/([^/]+)$", path)
        if match:
            owner, note_id = unquote(match.group(1)), unquote(match.group(2))
            role = share_access(user, owner, note_id)
            if not role:
                return self._json({"error": "not found"}, 404)
            if role == ROLE_VIEWER:
                return self._json({"error": "you have read-only access to this note"}, 403)
            try:
                data = self._read_body()
                vault = user_vault(owner)
                with NOTE_LOCK:
                    current = read_note(vault, note_id)
                    if not current:
                        return self._json({"error": "not found"}, 404)
                    # Compare and write under the same lock. Missing/old clients fail closed.
                    if data.get("base_revision") != current["revision"]:
                        return self._json({"error": "conflict", "note": current}, 409)
                    strokes = data.get("strokes")
                    if strokes is not None and not isinstance(strokes, list):
                        return self._json({"error": "strokes must be a list"}, 400)
                    # A collaborator edits the text and the ink, nothing else.
                    # parent/pinned/order are the OWNER's filing of their own
                    # vault, so they're carried over from what's on disk instead
                    # of being taken from the request.
                    note = write_note(
                        vault, note_id,
                        as_text(data.get("title"), current.get("title") or "untitled"),
                        as_text(data.get("body"), ""),
                        strokes,
                        current.get("parent"),
                        bool(current.get("pinned")),
                        as_text(current.get("icon"))[:8],
                        current.get("order", 0),
                    )
                note["owner"] = owner
                note["role"] = role
                return self._json(note)
            except Exception:  # noqa: BLE001 - never leak the internal message
                traceback.print_exc()
                return self._json({"error": "could not save that note"}, 500)

        match = re.match(r"^/api/notes/([^/]+)$", path)
        if not match:
            return self._json({"error": "not found"}, 404)
        try:
            data = self._read_body()
            vault = user_vault(user)
            note_id = unquote(match.group(1))
            with NOTE_LOCK:
                current = read_note(vault, note_id)
                expected = current["revision"] if current else None
                if data.get("base_revision") != expected:
                    return self._json({"error": "conflict", "note": current}, 409)
                # same "omit it, keep what's there" rule as strokes: an ordinary save (typing,
                # renaming, pinning…) doesn't know or care about drag order, and must not reset it
                # to 0 just because it left the field out.
                order = data.get("order")
                if order is None:
                    existing = find_path(vault, note_id)
                    try:
                        order = parse(existing, vault).get("order", 0) if existing else 0
                    except OSError:
                        order = 0
                else:
                    try:
                        order = int(order)
                    except (TypeError, ValueError):
                        order = 0
                # Every text field goes through as_text(): a client sending a number or a
                # list here is a bug on its side, but it must come back as a 400, never as a
                # 500 with a Python exception string in it.
                strokes = data.get("strokes")
                if strokes is not None and not isinstance(strokes, list):
                    return self._json({"error": "strokes must be a list"}, 400)
                note = write_note(
                    vault,
                    note_id,
                    as_text(data.get("title"), "untitled"),
                    as_text(data.get("body"), ""),
                    # a request that omits "strokes" entirely preserves the ink already on disk.
                    # Only an explicit list can change or clear it, so no client-side slip can
                    # ever silently wipe a drawing.
                    strokes,
                    as_text(data.get("parent")) or None,
                    bool(data.get("pinned")),
                    as_text(data.get("icon"))[:8],
                    order,
                )
            self._json(note)
        except Exception:  # noqa: BLE001 - never leak the internal message
            # The text of an unexpected exception can name paths and internals, so it goes
            # to the log the operator can read, not to whoever sent the request.
            traceback.print_exc()
            self._json({"error": "could not save that note"}, 500)

    def do_DELETE(self):
        if self._handle_workspace(urlparse(self.path).path, self._current_user()):
            return
        user = self._current_user()
        if not user:
            return self._json({"error": "unauthorized"}, 401)
        path = urlparse(self.path).path

        if path == "/api/auth/account":
            data = self._read_body()
            password = data.get("password") or ""
            # re-check the password even though there's already a valid session — this is
            # an irreversible action (deletes every note), so it gets its own confirmation
            if not check_user_password(user, password):
                time.sleep(1)  # same brute-force slowdown as login
                return self._json({"error": "wrong password"}, 401)
            try:
                delete_user(user)
            except WorkspaceError as error:
                return self._json({"error": str(error)}, error.status)
            return self._json({"ok": True}, headers=self._logout_headers())

        match = re.match(r"^/api/trash/([^/]+)$", path)
        if match:
            # "delete forever" — removes from the trash, no way back after this
            with NOTE_LOCK:
                purge_note(user_vault(user), unquote(match.group(1)))
            self.send_response(204)
            self.end_headers()
            return

        # owner removes one collaborator from one of their notes
        match = re.match(r"^/api/notes/([^/]+)/share/([^/]+)$", path)
        if match:
            note_id, member = unquote(match.group(1)), unquote(match.group(2))
            if not find_path(user_vault(user), note_id):
                return self._json({"error": "not found"}, 404)
            remove_member(user, note_id, member)
            self.send_response(204)
            self.end_headers()
            return

        # owner stops sharing a note altogether
        match = re.match(r"^/api/notes/([^/]+)/share$", path)
        if match:
            note_id = unquote(match.group(1))
            if not find_path(user_vault(user), note_id):
                return self._json({"error": "not found"}, 404)
            drop_share(user, note_id)
            self.send_response(204)
            self.end_headers()
            return

        # a collaborator removing themselves from someone else's note. Deliberately
        # NOT the owner's route: an owner hitting this would otherwise "leave" a note
        # they own and silently keep it shared with everyone else.
        match = re.match(r"^/api/shared/([^/]+)/([^/]+)$", path)
        if match:
            owner, note_id = unquote(match.group(1)), unquote(match.group(2))
            if owner == user or not share_access(user, owner, note_id):
                return self._json({"error": "not found"}, 404)
            remove_member(owner, note_id, user)
            self.send_response(204)
            self.end_headers()
            return

        match = re.match(r"^/api/notes/([^/]+)$", path)
        if not match:
            return self._json({"error": "not found"}, 404)
        note_id = unquote(match.group(1))
        with NOTE_LOCK:
            delete_note(user_vault(user), note_id)
            # A trashed note's share must not come back if the note is restored.
            drop_share(user, note_id)
        self.send_response(204)
        self.end_headers()


def lan_ip():
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.connect(("8.8.8.8", 80))  # no packets sent; just picks the route
        ip = sock.getsockname()[0]
        sock.close()
        return ip
    except OSError:
        return "127.0.0.1"


def main():
    os.makedirs(USERS_ROOT, exist_ok=True)
    # Start persisted note checks even when nobody opens a browser after restart.
    from glyph_connect import service_for
    service_for(sys.modules[__name__])
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    stop_cleanup = threading.Event()
    threading.Thread(target=empty_page_worker, args=(stop_cleanup,), name="glyph-empty-pages", daemon=True).start()
    ip = lan_ip()
    print("")
    print("  glyph notebook")
    print("  users : %s" % USERS_ROOT)
    print("  local : http://%s:%d" % (ip, PORT))
    print("  open that URL in a browser on any device on your network")
    print("  ctrl-c to stop")
    print("")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n  bye")
        httpd.shutdown()
    finally:
        stop_cleanup.set()
        EMPTY_NOTE_WAKE.set()


if __name__ == "__main__":
    main()
