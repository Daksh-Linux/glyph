"""Validated workspace records and a bounded formula interpreter (never eval)."""
import ast
from datetime import date
from decimal import Decimal, InvalidOperation
import json
import re
import time

from glyph_workspace_store import WorkspaceError, text


FIELD_TYPES = ("text", "number", "currency", "date", "checkbox", "status", "person", "record", "formula")
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,47}$")
DEFAULT_STATUSES = ["To do", "In progress", "Done"]
PROPERTIES = {
    "project": {"title", "body"},
    "list": {"title", "project_id", "statuses"},
    "task": {"title", "body", "list_id", "parent_task", "status", "priority", "assignee",
             "start_date", "due_date", "labels", "checklist"},
    "tracker": {"title", "fields", "project_id"},
    "record": {"title", "tracker_id", "values"},
    "doc": {"title", "body", "strokes", "project_id"},
    "channel": {"title", "participants"},
    "message": {"body", "channel_id"},
    "comment": {"body", "task_id"},
    "view": {"title", "view_type", "list_id", "tracker_id", "filters", "sort"},
}


def decimal(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise WorkspaceError("Use a finite number.")
    try:
        result = Decimal(str(value))
        if not result.is_finite() or abs(result) > Decimal("1e30"):
            raise InvalidOperation
        return result
    except InvalidOperation:
        raise WorkspaceError("Use a finite number up to 1e30.")


def field_schema(fields):
    if not isinstance(fields, list) or not 1 <= len(fields) <= 64:
        raise WorkspaceError("Add between 1 and 64 tracker fields.")
    result, seen = [], set()
    for item in fields:
        if not isinstance(item, dict):
            raise WorkspaceError("Each field needs a name and type.")
        key = item.get("id")
        if not isinstance(key, str) or not KEY_RE.fullmatch(key) or key in seen:
            raise WorkspaceError("Field IDs must be unique letters, numbers, or underscores.")
        kind = item.get("type", "text")
        if kind not in FIELD_TYPES:
            raise WorkspaceError("Unknown field type.")
        field = {"id": key, "label": text(item.get("label", key), "field label", 80), "type": kind}
        if kind == "status":
            options = item.get("options", DEFAULT_STATUSES)
            if not isinstance(options, list) or not 1 <= len(options) <= 32:
                raise WorkspaceError("A status field needs 1 to 32 options.")
            field["options"] = list(dict.fromkeys(text(v, "status", 80) for v in options))
        if kind == "currency":
            currency = item.get("currency", "USD")
            if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
                raise WorkspaceError("Use a three-letter currency code.")
            field["currency"] = currency
        if kind == "formula":
            field["formula"] = text(item.get("formula", ""), "formula", 500)
        result.append(field)
        seen.add(key)
    return result


def audience_for(store, db, item):
    """Use the same inherited privacy boundary for reads and activity events."""
    if item["kind"] == "channel":
        return item.get("participants") or None
    if item["kind"] == "message":
        return audience_for(store, db, store.get(db, item["channel_id"], "channel"))
    if item["kind"] == "file" and item.get("attached_to"):
        return audience_for(store, db, store.get(db, item["attached_to"]))
    return None


def visible(store, db, item, user):
    try:
        audience = audience_for(store, db, item)
        return not audience or user in audience
    except WorkspaceError:
        return False


def readable(store, db, entity, user, kind=None):
    item = store.get(db, entity, kind)
    if not visible(store, db, item, user):
        raise WorkspaceError("Not found.", 404)
    return item


def validate(store, db, workspace, user, kind, data, current=None):
    if kind not in PROPERTIES or not isinstance(data, dict):
        raise WorkspaceError("Choose a supported record type and object.")
    extra = set(data) - PROPERTIES[kind] - {"base_revision"}
    if extra:
        raise WorkspaceError("Unknown properties: " + ", ".join(sorted(extra)))
    payload = {k: v for k, v in (current or {}).items() if k in PROPERTIES[kind]}
    payload.update({k: v for k, v in data.items() if k != "base_revision"})
    if "title" in PROPERTIES[kind]:
        payload["title"] = text(payload.get("title", "Untitled"), "title")
    if "body" in PROPERTIES[kind]:
        payload["body"] = text(payload.get("body", ""), "content", 500000, empty=True)
    if kind in ("message", "comment") and not payload["body"].strip():
        raise WorkspaceError("Write a message first.")
    for name, target_kind in (("project_id", "project"), ("list_id", "list"),
                              ("tracker_id", "tracker"), ("channel_id", "channel"),
                              ("task_id", "task"), ("parent_task", "task")):
        if name in payload and payload[name]:
            readable(store, db, payload[name], user, target_kind)
        elif name in payload:
            payload[name] = None
    required = {"task": "list_id", "record": "tracker_id", "message": "channel_id", "comment": "task_id"}
    if kind in required and not payload.get(required[kind]):
        raise WorkspaceError("Choose a " + required[kind].replace("_id", "") + ".")
    if current:
        for field in ("list_id", "tracker_id", "channel_id", "task_id"):
            if field in current and payload.get(field) != current.get(field):
                raise WorkspaceError("The parent of an existing record cannot be changed.")
    if kind == "list":
        statuses = payload.get("statuses", DEFAULT_STATUSES)
        if not isinstance(statuses, list) or not 1 <= len(statuses) <= 32:
            raise WorkspaceError("A list needs 1 to 32 statuses.")
        payload["statuses"] = list(dict.fromkeys(text(v, "status", 80) for v in statuses))
        if current:
            for row in db.execute("SELECT payload FROM ws.entities WHERE kind='task' AND parent=? AND deleted=0", (current["id"],)):
                if json.loads(row["payload"]).get("status") not in payload["statuses"]:
                    raise WorkspaceError("Move tasks out of a status before removing it.")
    if kind == "task":
        task_list = store.get(db, payload["list_id"], "list")
        payload.setdefault("status", task_list["statuses"][0])
        if payload["status"] not in task_list["statuses"]:
            raise WorkspaceError("Choose a status from this task list.")
        payload.setdefault("priority", "normal")
        if payload["priority"] not in ("low", "normal", "high", "urgent"):
            raise WorkspaceError("Choose a valid priority.")
        assignee = payload.get("assignee") or None
        if assignee and not db.execute("SELECT 1 FROM members WHERE workspace=? AND username=?", (workspace, assignee)).fetchone():
            raise WorkspaceError("Assign tasks to a workspace member.")
        payload["assignee"] = assignee
        for field in ("start_date", "due_date"):
            value = payload.get(field) or None
            if value:
                try:
                    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                        raise ValueError
                except ValueError:
                    raise WorkspaceError("Use dates in YYYY-MM-DD format.")
            payload[field] = value
        if payload["start_date"] and payload["due_date"] and payload["start_date"] > payload["due_date"]:
            raise WorkspaceError("The due date cannot be before the start date.")
        labels = payload.get("labels", [])
        if not isinstance(labels, list) or len(labels) > 40:
            raise WorkspaceError("Use at most 40 labels.")
        payload["labels"] = list(dict.fromkeys(text(v, "label", 80) for v in labels))
        checklist = payload.get("checklist", [])
        if not isinstance(checklist, list) or len(checklist) > 200:
            raise WorkspaceError("Use at most 200 checklist items.")
        cleaned = []
        for entry in checklist:
            if not isinstance(entry, dict) or not isinstance(entry.get("done", False), bool):
                raise WorkspaceError("Use valid checklist items.")
            cleaned.append({"text": text(entry.get("text"), "checklist item", 500), "done": entry.get("done", False)})
        payload["checklist"] = cleaned
        parent = payload.get("parent_task")
        seen = {current["id"]} if current else set()
        while parent:
            if parent in seen or len(seen) > 32:
                raise WorkspaceError("Subtasks cannot contain cycles or exceed 32 levels.")
            seen.add(parent)
            ancestor = store.get(db, parent, "task")
            if ancestor.get("list_id") != payload["list_id"]:
                raise WorkspaceError("Keep subtasks in the same list.")
            parent = ancestor.get("parent_task")
    if kind == "tracker":
        payload["fields"] = field_schema(payload.get("fields", [{"id": "Name", "label": "Name", "type": "text"}]))
        if current:
            old = {f["id"]: f for f in current["fields"]}
            new = {f["id"]: f for f in payload["fields"]}
            has_records = db.execute("SELECT 1 FROM ws.entities WHERE kind='record' AND parent=? AND deleted=0 LIMIT 1", (current["id"],)).fetchone()
            if has_records and any(k not in new or new[k] != v for k, v in old.items()):
                raise WorkspaceError("Fields with existing records are preserved. Add a new field or export before restructuring.")
    if kind == "record":
        tracker = store.get(db, payload["tracker_id"], "tracker")
        values = payload.get("values", {})
        if not isinstance(values, dict) or set(values) - {f["id"] for f in tracker["fields"]}:
            raise WorkspaceError("Values must use this tracker's fields.")
        result = {}
        for field in tracker["fields"]:
            key, value, field_type = field["id"], values.get(field["id"]), field["type"]
            if field_type == "formula":
                continue
            if value is None or value == "":
                result[key] = None
            elif field_type == "number":
                result[key] = str(decimal(value))
            elif field_type == "currency":
                if not isinstance(value, dict) or set(value) != {"amount", "currency"} or not isinstance(value["currency"], str) or not re.fullmatch(r"[A-Z]{3}", value["currency"]):
                    raise WorkspaceError("Money needs an amount and three-letter currency code.")
                result[key] = {"amount": str(decimal(value["amount"])), "currency": value["currency"]}
            elif field_type == "checkbox":
                if not isinstance(value, bool):
                    raise WorkspaceError("Checkbox values must be true or false.")
                result[key] = value
            elif field_type == "status":
                if value not in field["options"]:
                    raise WorkspaceError("Choose a configured status.")
                result[key] = value
            elif field_type == "person":
                if not isinstance(value, str) or not db.execute("SELECT 1 FROM members WHERE workspace=? AND username=?", (workspace, value)).fetchone():
                    raise WorkspaceError("Choose a workspace member.")
                result[key] = value
            elif field_type == "record":
                readable(store, db, value, user, "record")
                result[key] = value
            elif field_type == "date":
                try:
                    if not isinstance(value, str) or date.fromisoformat(value).isoformat() != value:
                        raise ValueError
                except ValueError:
                    raise WorkspaceError("Use a YYYY-MM-DD date.")
                result[key] = value
            else:
                result[key] = text(value, "field value", 10000, empty=True)
        payload["values"] = result
    if kind == "doc":
        strokes = payload.get("strokes", [])
        if not isinstance(strokes, list) or len(json.dumps(strokes)) > 1000000:
            raise WorkspaceError("Document ink is too large.")
        payload["strokes"] = strokes
    if kind == "channel":
        participants = payload.get("participants", [])
        if not isinstance(participants, list) or (participants and (len(participants) != 2 or len(set(participants)) != 2 or user not in participants)):
            raise WorkspaceError("A direct message needs you and one other member.")
        for member in participants:
            if not isinstance(member, str) or not db.execute("SELECT 1 FROM members WHERE workspace=? AND username=?", (workspace, member)).fetchone():
                raise WorkspaceError("Choose an existing workspace member.")
        payload["participants"] = sorted(participants)
        if current and payload["participants"] != current.get("participants", []):
            raise WorkspaceError("Direct-message participants cannot be changed.")
    if kind == "view":
        if payload.get("view_type") not in ("list", "board", "table", "calendar"):
            raise WorkspaceError("Choose a supported view.")
        filters, sort = payload.get("filters", {}), payload.get("sort", "updated")
        if not isinstance(filters, dict) or set(filters) - {"query", "status", "assignee", "priority"} or any(not isinstance(v, str) or len(v) > 240 for v in filters.values()):
            raise WorkspaceError("Use valid view filters.")
        if sort not in ("title", "updated", "due_date", "priority"):
            raise WorkspaceError("Choose a supported sort order.")
        payload.update(filters=filters, sort=sort)
    return payload


def save(store, user, workspace, kind, data, entity=None):
    with store.access(user, workspace, write=True) as (db, _):
        current = readable(store, db, entity, user, kind) if entity else None
        if current and kind in ("message", "comment") and current.get("author") != user:
            raise WorkspaceError("Only the author can edit this message.", 403)
        if current and (type(data.get("base_revision")) is not int or data["base_revision"] != current["revision"]):
            raise WorkspaceError("This record changed. Your edit has not overwritten it.", 409, current)
        payload = validate(store, db, workspace, user, kind, data, current)
        if kind in ("message", "comment"):
            payload["author"] = user
        parent_key = {"list": "project_id", "task": "list_id", "tracker": "project_id", "record": "tracker_id",
                      "doc": "project_id", "message": "channel_id", "comment": "task_id"}.get(kind)
        payload["parent"] = payload.get(parent_key) if parent_key else None
        if current:
            db.execute("UPDATE ws.entities SET payload=?,parent=?,revision=revision+1,updated=? WHERE id=?",
                       (json.dumps(payload), payload["parent"], int(time.time() * 1000), entity))
            result = store.get(db, entity)
        else:
            result = store.insert(db, kind, payload, user)
        audience = audience_for(store, db, result)
        store.event(db, user, "updated" if current else "created", result["id"],
                    result.get("title", kind.capitalize()), audience)
        targets = re.findall(r"(?<![\w@])@([a-z0-9_-]{3,20})\b", payload.get("body", ""))
        if kind == "task" and payload.get("assignee") and (not current or current.get("assignee") != payload["assignee"]):
            targets.append(payload["assignee"])
        if audience:
            targets = [v for v in targets if v in audience] + audience
        targets = [recipient for recipient in targets if visible(store, db, result, recipient)]
        store.notify(db, workspace, user, result["id"], user + ": " + result.get("title", payload.get("body", kind))[:200], targets)
        return result


def archive(store, user, workspace, entity, revision):
    with store.access(user, workspace, write=True) as (db, _):
        current = readable(store, db, entity, user)
        if current["kind"] in ("message", "comment") and current.get("author") != user:
            raise WorkspaceError("Only the author can delete this message.", 403)
        if type(revision) is not int or revision != current["revision"]:
            raise WorkspaceError("Reload this record before deleting it.", 409, current)
        if db.execute("SELECT 1 FROM ws.entities WHERE parent=? AND deleted=0 LIMIT 1", (entity,)).fetchone():
            raise WorkspaceError("Remove the contained records first.", 409)
        if current["kind"] == "task" and any(json.loads(r[0]).get("parent_task") == entity for r in db.execute(
                "SELECT payload FROM ws.entities WHERE kind='task' AND deleted=0")):
            raise WorkspaceError("Remove the subtasks first.", 409)
        audience = audience_for(store, db, current)
        db.execute("UPDATE ws.entities SET deleted=1,revision=revision+1 WHERE id=?", (entity,))
        store.event(db, user, "deleted", entity, current.get("title", current["kind"]), audience)


def formula(expression, values):
    """Arithmetic over [Field] references, plus SUM/MIN/MAX/ROUND; no Python execution."""
    try:
        references, currencies = {}, set()
        def replace(match):
            name = "field_" + str(len(references))
            value = values.get(match.group(1))
            if isinstance(value, dict):
                currencies.add(value.get("currency"))
                value = value.get("amount")
            references[name] = decimal(0 if value in (None, "") else value)
            return name
        source = re.sub(r"\[([A-Za-z][A-Za-z0-9_]*)\]", replace, expression.lstrip("="))
        if len(currencies) > 1:
            raise ValueError("Currency conversion is not supported")
        tree = ast.parse(source, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 100:
            raise ValueError
        def calculate(node, depth=0):
            if depth > 20:
                raise ValueError
            if isinstance(node, ast.Expression): return calculate(node.body, depth + 1)
            if isinstance(node, ast.Constant): return decimal(node.value)
            if isinstance(node, ast.Name) and node.id in references: return references[node.id]
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
                value = calculate(node.operand, depth + 1)
                return value if isinstance(node.op, ast.UAdd) else -value
            if isinstance(node, ast.BinOp):
                left, right = calculate(node.left, depth + 1), calculate(node.right, depth + 1)
                operations = {ast.Add: lambda: left + right, ast.Sub: lambda: left - right,
                              ast.Mult: lambda: left * right, ast.Div: lambda: left / right}
                if type(node.op) in operations:
                    return decimal(str(operations[type(node.op)]()))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
                args = [calculate(arg, depth + 1) for arg in node.args]
                if node.func.id == "SUM": return sum(args, Decimal(0))
                if node.func.id == "MIN" and args: return min(args)
                if node.func.id == "MAX" and args: return max(args)
                if node.func.id == "ROUND" and 1 <= len(args) <= 2:
                    places = int(args[1]) if len(args) == 2 else 0
                    if abs(places) <= 12: return round(args[0], places)
            raise ValueError
        return {"value": str(calculate(tree))}
    except (WorkspaceError, ValueError, TypeError, SyntaxError, ArithmeticError, RecursionError):
        return {"error": "Check formula and field values"}
