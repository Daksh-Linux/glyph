"""Workspace application service: records, feeds, files and portable exports."""
import csv
import hashlib
import io
import json
import os
import re
import tempfile
import time
import zipfile

from glyph_workspace_store import WorkspaceStore, WorkspaceError, identifier, text, uid, unpack
from glyph_workspace_records import readable, visible, validate, save, formula, audience_for


FILE_LIMIT = 25 * 1024 * 1024


class WorkspaceService:
    def __init__(self, api):
        self.api = api
        self.store = WorkspaceStore(api.USERS_ROOT)

    def state(self, user, workspace, cursor="", limit=200):
        if cursor:
            identifier(cursor)
        with self.store.access(user, workspace) as (db, meta):
            rows = db.execute("SELECT * FROM ws.entities WHERE deleted=0 AND id>? ORDER BY id LIMIT ?",
                              (cursor, limit + 1)).fetchall()
            entities = []
            for row in rows[:limit]:
                item = unpack(row)
                if visible(self.store, db, item, user):
                    if item["kind"] == "doc":
                        item.pop("body", None)
                        item.pop("strokes", None)
                    if item["kind"] == "record":
                        tracker = self.store.get(db, item["tracker_id"], "tracker")
                        item["computed"] = {f["id"]: formula(f["formula"], item["values"])
                                            for f in tracker["fields"] if f["type"] == "formula"}
                    if item["kind"] == "channel":
                        marker = db.execute("SELECT cursor FROM ws.reads WHERE username=? AND channel=?", (user, item["id"])).fetchone()
                        last_read = marker[0] if marker else 0
                        item["unread"] = db.execute("""SELECT COUNT(*) FROM ws.entities
                            WHERE kind='message' AND parent=? AND created>? AND deleted=0
                            AND json_extract(payload,'$.author')!=?""", (item["id"], last_read, user)).fetchone()[0]
                    entities.append(item)
            event_cursor = db.execute("SELECT COALESCE(MAX(id),0) FROM ws.events").fetchone()[0]
            return {"workspace": meta, "members": self.store.members(db, workspace), "entities": entities,
                    "cursor": rows[min(len(rows), limit) - 1]["id"] if rows else cursor,
                    "has_more": len(rows) > limit, "event_cursor": event_cursor}

    def get(self, user, workspace, entity):
        with self.store.access(user, workspace) as (db, meta):
            return readable(self.store, db, entity, user)

    def document(self, user, workspace, entity):
        with self.store.access(user, workspace) as (db, meta):
            doc = readable(self.store, db, entity, user, "doc")
            return dict(doc, owner="workspace_" + workspace,
                        role="viewer" if meta["role"] == "viewer" else "editor")

    def save_document(self, user, workspace, entity, data):
        allowed = {"title", "body", "strokes", "base_revision"}
        if set(data) - allowed:
            raise WorkspaceError("Unknown document properties.")
        try:
            save(self.store, user, workspace, "doc", data, entity)
        except WorkspaceError as error:
            if error.status == 409:
                error.current = self.document(user, workspace, entity)
            raise
        return self.document(user, workspace, entity)

    def events(self, user, workspace, cursor):
        with self.store.access(user, workspace) as (db, _):
            rows = db.execute("SELECT * FROM ws.events WHERE id>? ORDER BY id LIMIT 300", (cursor,)).fetchall()
            result = [dict(row) for row in rows if row["audience"] is None or user in json.loads(row["audience"])]
            for item in result:
                item.pop("audience", None)
            return {"events": result, "cursor": rows[-1]["id"] if rows else cursor,
                    "unread": db.execute("SELECT COUNT(*) FROM ws.notifications WHERE username=? AND seen=0", (user,)).fetchone()[0]}

    def notifications(self, user, workspace):
        with self.store.access(user, workspace) as (db, _):
            rows = db.execute("SELECT * FROM ws.notifications WHERE username=? ORDER BY id DESC LIMIT 200", (user,)).fetchall()
            visible_rows = []
            for row in rows:
                try:
                    item = readable(self.store, db, row['entity'], user)
                except WorkspaceError as error:
                    if error.status == 404:
                        continue
                    raise
                visible_rows.append(dict(row, kind=item['kind'], parent=item.get('channel_id') or item.get('task_id') or ''))
            return {"notifications": visible_rows}

    def notification_feed(self, user):
        items = []
        for workspace in self.store.list(user):
            if workspace['archived']:
                continue
            try:
                rows = self.notifications(user, workspace['id'])['notifications']
            except WorkspaceError as error:
                if error.status == 404:
                    continue
                raise
            items.extend(dict(row, workspace=workspace['id'], workspace_title=workspace['title']) for row in rows)
        items.sort(key=lambda row: (bool(row['seen']), -row['created'], row['workspace'], -row['id']))
        return {'username': user, 'notifications': items[:100], 'unread': sum(not row['seen'] for row in items), 'has_more': len(items) > 100}

    def read_all_notifications(self, user):
        for workspace in self.store.list(user):
            if workspace['archived']:
                continue
            try:
                self.mark_read(user, workspace['id'], {'notifications': True})
            except WorkspaceError as error:
                if error.status != 404:
                    raise
        return {'ok': True}

    def read_notification(self, user, workspace, notification):
        if type(notification) is not int or not 0 < notification < 2**63:
            raise WorkspaceError('Choose a notification.')
        with self.store.access(user, workspace) as (db, _):
            row = db.execute('SELECT entity FROM ws.notifications WHERE id=? AND username=?', (notification, user)).fetchone()
            if not row:
                raise WorkspaceError('Not found.', 404)
            readable(self.store, db, row['entity'], user)
            db.execute('UPDATE ws.notifications SET seen=1 WHERE id=? AND username=?', (notification, user))
        return {'ok': True}

    def mark_read(self, user, workspace, data):
        with self.store.access(user, workspace) as (db, _):
            if data.get("channel_id"):
                channel = readable(self.store, db, data["channel_id"], user, "channel")
                now = int(time.time() * 1000)
                db.execute("INSERT INTO ws.reads VALUES (?,?,?) ON CONFLICT(username,channel) DO UPDATE SET cursor=excluded.cursor",
                           (user, channel["id"], now))
            if data.get("notifications") is True:
                db.execute("UPDATE ws.notifications SET seen=1 WHERE username=?", (user,))
            return {"ok": True}

    def search(self, user, workspace, query):
        query = text(query, "search text", 240)
        with self.store.access(user, workspace) as (db, _):
            results = []
            for row in db.execute("SELECT * FROM ws.entities WHERE deleted=0 AND payload LIKE ? ORDER BY updated DESC", ("%" + query + "%",)):
                item = unpack(row)
                if visible(self.store, db, item, user):
                    results.append({"id": item["id"], "kind": item["kind"], "title": item.get("title", item["kind"].capitalize()),
                                    "snippet": item.get("body", "")[:200], "parent": item.get("parent")})
                if len(results) == 100:
                    break
            return {"results": results}

    def invitations(self, user, workspace):
        with self.store.access(user, workspace, roles=("owner", "admin")) as (db, _):
            return {"invitations": [dict(row) for row in db.execute(
                "SELECT hash AS id,role,expires,created_by FROM invites WHERE workspace=? AND expires>?", (workspace, int(time.time())))]}

    def revoke_invitation(self, user, workspace, invitation):
        with self.store.access(user, workspace, roles=("owner", "admin")) as (db, _):
            db.execute("DELETE FROM invites WHERE workspace=? AND hash=?", (workspace, invitation))
            return {"ok": True}

    def upload(self, user, workspace, name, blob, attached_to=None):
        name = text(name, "filename", 200)
        if not blob or len(blob) > FILE_LIMIT or any(v in name for v in ("/", "\\", "\r", "\n", "\0")):
            raise WorkspaceError("Choose a file up to 25 MB with a plain filename.")
        with self.store.access(user, workspace, write=True) as (db, _):
            if attached_to:
                parent = readable(self.store, db, attached_to, user)
                if parent["kind"] not in ("project", "list", "task", "tracker", "record", "doc", "channel", "message", "comment"):
                    raise WorkspaceError("Attach files to a document, conversation, or work record.")
            file_id = uid()
            payload = {"title": name, "name": name, "size": len(blob), "sha256": hashlib.sha256(blob).hexdigest(),
                       "attached_to": attached_to, "storage": file_id, "parent": attached_to}
            path = self.store.root / workspace / "files" / file_id
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            try:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(blob)
                result = self.store.insert(db, "file", payload, user)
                audience = audience_for(self.store, db, result)
                self.store.event(db, user, "uploaded", result["id"], name, audience)
            except Exception:
                path.unlink(missing_ok=True)
                raise
            return result

    def file(self, user, workspace, entity):
        with self.store.access(user, workspace) as (db, _):
            item = readable(self.store, db, entity, user, "file")
            path = self.store.root / workspace / "files" / identifier(item["storage"])
            if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
                raise WorkspaceError("File not found.", 404)
            return item, path.read_bytes()

    def csv_export(self, user, workspace, tracker_id):
        with self.store.access(user, workspace) as (db, _):
            tracker = readable(self.store, db, tracker_id, user, "tracker")
            output = io.StringIO(newline="")
            writer = csv.writer(output)
            fields = tracker["fields"]
            writer.writerow([f["id"] for f in fields])
            for row in db.execute("SELECT * FROM ws.entities WHERE kind='record' AND parent=? AND deleted=0 ORDER BY created,id", (tracker_id,)):
                values, cells = unpack(row)["values"], []
                for field in fields:
                    value = formula(field["formula"], values).get("value", "#ERROR") if field["type"] == "formula" else values.get(field["id"], "")
                    if isinstance(value, (dict, bool)):
                        value = json.dumps(value)
                    if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
                        # Exported CSV is safe to open in spreadsheet software.
                        value = "'" + value
                    cells.append(value)
                writer.writerow(cells)
            return output.getvalue().encode("utf-8-sig")

    def csv_import(self, user, workspace, tracker_id, source):
        source = text(source, "CSV content", 1500000)
        try:
            reader = csv.DictReader(io.StringIO(source.lstrip("\ufeff"), newline=""))
            with self.store.access(user, workspace, write=True) as (db, _):
                tracker = readable(self.store, db, tracker_id, user, "tracker")
                fields = {f["id"]: f for f in tracker["fields"]}
                if not reader.fieldnames or len(set(reader.fieldnames)) != len(reader.fieldnames) or set(reader.fieldnames) - set(fields):
                    raise WorkspaceError("CSV headings must be unique tracker field IDs.")
                count = 0
                for line, row in enumerate(reader, 2):
                    if None in row or any(v is None for v in row.values()):
                        raise WorkspaceError("CSV row " + str(line) + " has the wrong number of cells.")
                    values = {}
                    for key, value in row.items():
                        field = fields[key]
                        if field["type"] == "formula": continue
                        if value.startswith("'") and len(value) > 1 and value[1] in "=+-@\t\r": value = value[1:]
                        if value == "": value = None
                        elif field["type"] == "checkbox":
                            if value.lower() not in ("true", "false"): raise WorkspaceError("Checkbox cells must be true or false.")
                            value = value.lower() == "true"
                        elif field["type"] == "currency":
                            value = json.loads(value) if value.startswith("{") else {"amount": value, "currency": field["currency"]}
                        values[key] = value
                    title = next((v for v in values.values() if isinstance(v, str) and v), "Record")[:240]
                    payload = validate(self.store, db, workspace, user, "record", {"title": title, "tracker_id": tracker_id, "values": values})
                    payload["parent"] = tracker_id
                    self.store.insert(db, "record", payload, user)
                    count += 1
                self.store.event(db, user, "imported", tracker_id, "Imported " + str(count) + " records")
                return {"imported": count}
        except (csv.Error, json.JSONDecodeError):
            raise WorkspaceError("Provide valid CSV and money values.")

    def export(self, user, workspace):
        output = tempfile.SpooledTemporaryFile(max_size=16 * 1024 * 1024)
        try:
            with self.store.access(user, workspace) as (db, meta), zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive_file:
                items = [unpack(r) for r in db.execute("SELECT * FROM ws.entities WHERE deleted=0 ORDER BY created,id")]
                items = [item for item in items if visible(self.store, db, item, user)]
                archive_file.writestr("workspace.json", json.dumps({"format": 1, "workspace": meta,
                    "members": self.store.members(db, workspace), "entities": items}, ensure_ascii=False, indent=2))
                for item in items:
                    if item["kind"] == "doc":
                        body = item.get("body", "")
                        body = re.sub(r"workspace/" + workspace + r"/([a-f0-9]{32})/", r"../files/\1/", body)
                        archive_file.writestr("documents/" + item["id"] + ".md", body)
                    elif item["kind"] == "file":
                        path = self.store.root / workspace / "files" / identifier(item["storage"])
                        if not path.is_file() or path.is_symlink() or path.stat().st_nlink != 1:
                            raise WorkspaceError("An attachment is unavailable; export was not completed.", 409)
                        archive_file.write(path, "files/" + item["id"] + "/" + item["name"])
            output.seek(0)
            return output
        except Exception:
            output.close()
            raise

    def connector_grants(self, user, connection, workspaces=None):
        with self.store.lock, self.store.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            if workspaces is not None:
                if not isinstance(workspaces, list) or len(workspaces) > 100:
                    raise WorkspaceError("Choose workspace IDs.")
                for workspace in workspaces:
                    identifier(workspace)
                    if not db.execute("SELECT 1 FROM members WHERE workspace=? AND username=?", (workspace, user)).fetchone():
                        raise WorkspaceError("Workspace not found.", 404)
                db.execute("DELETE FROM grants WHERE username=? AND connection=?", (user, connection))
                db.executemany("INSERT INTO grants VALUES (?,?,?)", [(connection, user, w) for w in set(workspaces)])
            return [r[0] for r in db.execute("SELECT workspace FROM grants WHERE username=? AND connection=?", (user, connection))]

    def check_grant(self, user, connection, workspace):
        if workspace not in self.connector_grants(user, connection):
            raise WorkspaceError("Select this workspace in Glyph's connection settings first.", 403)
