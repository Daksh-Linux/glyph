"""Authenticated planner routes; drafts never become calendar events implicitly."""
import logging
import sqlite3
from urllib.parse import parse_qs, urlparse

from glyph_workspace_store import WorkspaceError
from glyph_oauth import OAuthError


class PlannerRoutes:
    def _handle_planner(self, path, user):
        if path != "/api/planner" and not path.startswith("/api/planner/"):
            return False
        try:
            if not user:
                raise WorkspaceError("Sign in to Glyph first.", 401)
            service = self._connect_service()
            if self.command == "GET":
                data = {key: values[0] for key, values in parse_qs(urlparse(self.path).query).items()}
            else:
                self._connect_browser(user, {"csrf": self.headers.get("X-Glyph-CSRF", "")})
                if self._reject_oversized(32768):
                    return True
                data = self._connect_body()
            workspace = data.get("workspace", "personal")
            session = service.csrf(user, self.headers.get("Cookie", ""))
            planner = service.planner
            if path == "/api/planner" and self.command == "GET":
                result = planner.state(user, session, workspace, data.get("date"), data.get("view", "week"), data.get("draft_id"))
            elif self.command == "POST":
                if path == "/api/planner/generate":
                    if not service.rate("planner", user, 60):
                        raise WorkspaceError("Wait before generating another plan.", 429)
                    result = planner.generate(user, session, workspace, data)
                elif path == "/api/planner/tasks":
                    result = planner.save_task(user, workspace, data)
                elif path == "/api/planner/preferences":
                    result = planner.save_preferences(user, workspace, data)
                elif path == "/api/planner/commitments":
                    result = planner.commitment(user, workspace, data)
                elif path == "/api/planner/draft":
                    result = planner.edit(user, session, workspace, data)
                elif path == "/api/planner/undo":
                    result = planner.undo(user, session, workspace, data)
                elif path == "/api/planner/move":
                    result = planner.move(user, session, workspace, data)
                elif path == "/api/planner/remove":
                    result = planner.remove(user, session, workspace, data)
                elif path == "/api/planner/reject":
                    result = planner.reject(user, session, workspace, data)
                elif path == "/api/planner/approve":
                    result = planner.approve(user, session, workspace, data)
                else:
                    raise WorkspaceError("Planner route not found.", 404)
            else:
                raise WorkspaceError("Method not allowed.", 405)
            self._workspace_response(result)
        except WorkspaceError as error:
            self._workspace_response({"error": str(error)}, error.status)
        except OAuthError as error:
            self._workspace_response({"error": error.description}, error.status)
        except (ValueError, TypeError, KeyError, OverflowError):
            self._workspace_response({"error": "Invalid planner request. No calendar changes were saved."}, 400)
        except (OSError, sqlite3.Error):
            logging.exception("Glyph planner storage request failed")
            self._workspace_response({"error": "The planner could not save this request. Refresh and retry; approval retries are safe."}, 503)
        return True
