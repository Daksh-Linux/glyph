"""HTTP adapter for the workspace service; uses existing session and CSRF helpers."""
import re
import shutil
import sqlite3
from urllib.parse import parse_qs, unquote, urlparse

from glyph_oauth import OAuthError
from glyph_workspace_store import WorkspaceError
from glyph_workspace_records import save, archive
from glyph_workspaces import FILE_LIMIT
from glyph_plan_routes import PlanRoutes
from glyph_diary import DiaryRoutes
from glyph_planner_routes import PlannerRoutes


class WorkspaceRoutes(PlanRoutes, DiaryRoutes, PlannerRoutes):
    def _workspace_response(self, data, status=200):
        self._json(data, status, [("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff")])

    def _workspace_binary(self, data, mime, filename, inline=False):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        from urllib.parse import quote
        self.send_header("Content-Disposition", ("inline" if inline else "attachment") + "; filename*=UTF-8''" + quote(filename, safe=""))
        if isinstance(data, bytes):
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        else:
            try:
                data.seek(0, 2)
                self.send_header("Content-Length", str(data.tell()))
                data.seek(0)
                self.end_headers()
                shutil.copyfileobj(data, self.wfile, 65536)
            finally:
                data.close()

    def _handle_workspace(self, path, user):
        if self._handle_planner(path, user): return True
        if self._handle_diary(path, user): return True
        if self._handle_plan(path, user): return True
        if path not in ("/api/workspaces", "/api/notifications", "/api/notifications/read", "/api/push", "/api/push/state", "/api/push/test") and not path.startswith("/api/workspaces/"):
            return False
        try:
            if not user:
                raise WorkspaceError("Sign in to Glyph first.", 401)
            service = self._connect_service()
            work, method = service.work, self.command
            session = service.csrf(user, self.headers.get("Cookie", ""))
            data = {}
            query = parse_qs(urlparse(self.path).query)
            upload = bool(re.fullmatch(r"/api/workspaces/[a-f0-9]{32}/files", path) and method == "POST")
            if method != "GET":
                self._connect_browser(user, {"csrf": self.headers.get("X-Glyph-CSRF", "")})
                if not upload:
                    data = self._connect_body()
            if path == '/api/push' and method == 'GET':
                result = service.push.status()
            elif path == '/api/push' and method == 'POST':
                result = service.push.subscribe(user, self.headers.get('Cookie', ''), data)
            elif path == '/api/push' and method == 'DELETE':
                result = service.push.remove(user, data)
            elif path == '/api/push/state' and method == 'POST':
                result = service.push.state(user, self.headers.get('Cookie', ''), data)
            elif path == '/api/push/test' and method == 'POST':
                if not service.rate('push-test', user, 6):
                    raise WorkspaceError('Wait before sending another test alert.', 429)
                result = service.push.test(user, data)
            elif path in ('/api/push', '/api/push/state', '/api/push/test'):
                raise WorkspaceError('Method not allowed.', 405)
            elif path == '/api/notifications' and method == 'GET':
                result = work.notification_feed(user)
            elif path == '/api/notifications/read' and method == 'POST':
                result = work.read_all_notifications(user) if data.get('all') is True else work.read_notification(user, data.get('workspace'), data.get('id'))
            elif path in ('/api/notifications', '/api/notifications/read'):
                raise WorkspaceError('Method not allowed.', 405)
            elif path == "/api/workspaces":
                if method == "GET":
                    result = {"workspaces": work.store.list(user), "csrf": session, "username": user}
                elif method == "POST":
                    result = work.store.create(user, data.get("title"))
                else:
                    raise WorkspaceError("Method not allowed.", 405)
            elif path == "/api/workspaces/join" and method == "POST":
                result = work.store.join(user, data.get("code"))
            elif path == "/api/workspaces/assistant/config":
                if method == "GET": result = service.assistant.status(user, session)
                elif method == "POST": result = service.assistant.configure(user, session, data)
                elif method == "DELETE":
                    service.assistant.clear(session)
                    result = {"ok": True}
                else: raise WorkspaceError("Method not allowed.", 405)
            elif path == "/api/workspaces/connections":
                connections = service.oauth.connections(user)
                if method == "GET":
                    result = {"connections": [dict(c, workspaces=work.connector_grants(user, c["id"])) for c in connections]}
                elif method == "POST":
                    connection = next((c for c in connections if c["id"] == data.get("connection")), None)
                    if not connection or not any(v.startswith("workspaces:") for v in connection["scopes"]):
                        raise WorkspaceError("Reconnect ChatGPT with workspace permissions before selecting workspaces.", 409)
                    result = {"workspaces": work.connector_grants(user, connection["id"], data.get("workspaces"))}
                else: raise WorkspaceError("Method not allowed.", 405)
            elif path == "/api/workspaces/connections/token" and method == "POST":
                selected = data.get("workspaces")
                if not isinstance(selected, list) or not selected:
                    raise WorkspaceError("Select at least one workspace.")
                for chosen in selected:
                    with work.store.access(user, chosen):
                        pass
                if not isinstance(data.get("write", False), bool):
                    raise WorkspaceError("Choose whether to allow changes.")
                scopes = "workspaces:read" + (" workspaces:write" if data.get("write") else "")
                result = service.oauth.create_personal_token(user, data.get("name", "Workspace connection"), scopes)
                work.connector_grants(user, result["id"], selected)
            else:
                match = re.fullmatch(r"/api/workspaces/([a-f0-9]{32})(?:/(.*))?", path)
                if not match:
                    raise WorkspaceError("Not found.", 404)
                workspace, tail = match[1], match[2] or ""
                result = self._workspace_dispatch(service, user, session, workspace, tail, method, query, data, upload)
                if result is None:
                    return True
            self._workspace_response(result, 201 if method == "POST" and path == "/api/workspaces" else 200)
        except (WorkspaceError, OAuthError) as error:
            status = getattr(error, "status", 400)
            payload = {"error": str(error)}
            current = getattr(error, "current", None)
            if current:
                payload.update(current=current, note=current)
            self._workspace_response(payload, status)
        except (ValueError, TypeError, KeyError):
            self._workspace_response({"error": "Provide valid workspace request data."}, 400)
        except (OSError, sqlite3.Error):
            self._workspace_response({"error": "Workspace storage is temporarily unavailable."}, 500)
        return True

    def _workspace_dispatch(self, service, user, session, workspace, tail, method, query, data, upload):
        work = service.work
        if tail == "" and method == "PUT":
            return work.store.configure(user, workspace, data)
        if tail == "" and method == "DELETE":
            return work.store.delete(user, workspace, data.get("base_revision"))
        if tail == "state" and method == "GET":
            return work.state(user, workspace, query.get("cursor", [""])[0])
        if tail == "events" and method == "GET":
            cursor = int(query.get("cursor", ["0"])[0])
            if cursor < 0: raise WorkspaceError("Use a valid event cursor.")
            return work.events(user, workspace, cursor)
        if tail == "search" and method == "GET":
            return work.search(user, workspace, query.get("q", [""])[0])
        if tail == "notifications" and method == "GET":
            return work.notifications(user, workspace)
        if tail == "read" and method == "POST":
            return work.mark_read(user, workspace, data)
        if tail == "invites":
            if method == "GET": return work.invitations(user, workspace)
            if method == "POST": return work.store.invite(user, workspace, data.get("role", "member"))
        if tail.startswith("invites/") and method == "DELETE":
            return work.revoke_invitation(user, workspace, tail.split("/", 1)[1])
        if tail.startswith("members/") and method == "PUT":
            work.store.membership(user, workspace, unquote(tail.split("/", 1)[1]), data.get("role"))
            return {"ok": True}
        if tail == "entities" and method == "POST":
            return save(work.store, user, workspace, data.get("kind"), data.get("data"))
        entity = re.fullmatch(r"entities/([a-f0-9]{32})", tail)
        if entity:
            if method == "GET": return work.get(user, workspace, entity[1])
            if method == "PUT":
                current = work.get(user, workspace, entity[1])
                return save(work.store, user, workspace, current["kind"], data, entity[1])
            if method == "DELETE":
                archive(work.store, user, workspace, entity[1], data.get("base_revision"))
                return {"ok": True}
        document = re.fullmatch(r"documents/([a-f0-9]{32})(/export)?", tail)
        if document:
            if method == "GET" and document[2]:
                doc = work.document(user, workspace, document[1])
                self._workspace_binary(doc["body"].encode(), "text/markdown; charset=utf-8", doc["title"][:100] + ".md")
                return None
            if method == "GET": return work.document(user, workspace, document[1])
            if method == "PUT": return work.save_document(user, workspace, document[1], data)
        if tail == "files" and upload:
            if self.headers.get("Transfer-Encoding"):
                raise WorkspaceError("Use a bounded upload.")
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= FILE_LIMIT:
                self.close_connection = True
                raise WorkspaceError("Choose a file up to 25 MB.", 413)
            # Authenticate and authorize before reading a potentially large body.
            with work.store.access(user, workspace, write=True):
                pass
            self.connection.settimeout(60)
            blob = self.rfile.read(length)
            if len(blob) != length: raise WorkspaceError("Upload was interrupted.")
            return work.upload(user, workspace, query.get("name", [""])[0], blob, query.get("entity", [None])[0])
        file_match = re.fullmatch(r"files/([a-f0-9]{32})", tail)
        if file_match and method == "GET":
            info, blob = work.file(user, workspace, file_match[1])
            mime = "application/octet-stream"
            if query.get("inline") == ["1"]:
                if blob.startswith(b'\x89PNG\r\n\x1a\n'): mime = 'image/png'
                elif blob.startswith(b'\xff\xd8\xff'): mime = 'image/jpeg'
                elif blob.startswith((b'GIF87a',b'GIF89a')): mime = 'image/gif'
                elif blob[:4] == b'RIFF' and blob[8:12] == b'WEBP': mime = 'image/webp'
                elif blob.startswith(b'%PDF-'): mime = 'application/pdf'
            self._workspace_binary(blob, mime, info["name"], mime != "application/octet-stream")
            return None
        tracker = re.fullmatch(r"trackers/([a-f0-9]{32})/(export|import)", tail)
        if tracker:
            if tracker[2] == "export" and method == "GET":
                self._workspace_binary(work.csv_export(user, workspace, tracker[1]), "text/csv; charset=utf-8", "tracker.csv")
                return None
            if tracker[2] == "import" and method == "POST": return work.csv_import(user, workspace, tracker[1], data.get("csv"))
        if tail == "export" and method == "GET":
            self._workspace_binary(work.export(user, workspace), "application/zip", "glyph-workspace.zip")
            return None
        if tail == "assistant" and method == "POST":
            return service.assistant.ask(user, session, workspace, data.get("message"))
        if tail == "assistant/apply" and method == "POST":
            return service.assistant.apply(user, session, workspace, data.get("token"))
        raise WorkspaceError("Not found.", 404)
