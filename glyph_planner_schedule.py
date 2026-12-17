"""Deterministic, timezone-aware availability and task placement."""
from datetime import date, datetime, time, timedelta
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from glyph_workspace_store import WorkspaceError


DEFAULTS = {"timezone": "UTC", "work_start": "09:00", "work_end": "17:00",
            "focus_start": "09:00", "focus_end": "12:00", "workdays": [0, 1, 2, 3, 4, 5, 6],
            "visible_days": [0, 1, 2, 3, 4, 5, 6], "break_minutes": 10, "buffer_minutes": 5,
            "default_minutes": 30, "daily_minutes": 360, "goals": "", "goal_priorities": [], "snap_minutes": 15}
PRIORITIES = {"urgent": 0, "high": 1, "normal": 2, "low": 3}


def planning_priority(task):
    goal = task.get("goal") or {}
    values = [task.get("priority", "normal")]
    if goal.get("active"):
        values.append(goal["priority"])
    return min(values, key=lambda value: PRIORITIES.get(value, 2))


def planning_deadline(task):
    goal = task.get("goal") or {}
    values = [task.get("due_date")]
    if goal.get("active"):
        values.append(goal.get("due_date"))
    return min((value for value in values if value), default=None)


def eligible_tasks(tasks, events, workspace, days, reschedule, now):
    approved = {event["task_id"]: event for event in events if event["kind"] == "planner" and event["workspace"] == workspace}
    result = []
    for task in tasks:
        old = approved.get(task["id"])
        if task.get("completed", False) or old and (not reschedule or old["completed"] or old["start"] < now < old["end"] or old["start"] >= days[-1]["end"]):
            continue
        result.append(task)
    return result


def zone(value):
    if not isinstance(value, str) or len(value) > 100:
        raise WorkspaceError("Choose an IANA time zone, such as America/Los_Angeles.")
    try:
        return ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise WorkspaceError("Choose a valid IANA time zone.") from None


def day(value):
    try:
        result = date.fromisoformat(value)
        if not 2000 <= result.year <= 2100 or result.isoformat() != value:
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise WorkspaceError("Choose a date between 2000 and 2100.") from None


def minutes(value):
    try:
        parsed = time.fromisoformat(value)
        if parsed.second or parsed.microsecond or parsed.tzinfo or parsed.strftime("%H:%M") != value:
            raise ValueError
        return parsed.hour * 60 + parsed.minute
    except (ValueError, TypeError):
        raise WorkspaceError("Use a local time in HH:MM format.") from None


def preferences(data):
    if not isinstance(data, dict) or set(data) - set(DEFAULTS):
        raise WorkspaceError("Invalid planner preferences.")
    result = dict(DEFAULTS, **data)
    zone(result["timezone"])
    start, end, focus, focus_end = [minutes(result[key]) for key in
                                   ("work_start", "work_end", "focus_start", "focus_end")]
    if not start <= focus < focus_end <= end or start >= end:
        raise WorkspaceError("Working hours must contain the focus period, within one day.")
    for key in ("workdays", "visible_days"):
        values = result[key]
        if not isinstance(values, list) or not values or len(values) > 7 or any(type(v) is not int or not 0 <= v <= 6 for v in values):
            raise WorkspaceError("Choose at least one valid day.")
        result[key] = sorted(set(values))
    for key, low, high in (("break_minutes", 0, 60), ("buffer_minutes", 0, 60),
                           ("default_minutes", 5, 480), ("daily_minutes", 15, 720)):
        if type(result[key]) is not int or not low <= result[key] <= high:
            raise WorkspaceError("Invalid " + key.replace("_", " ") + ".")
    if type(result["snap_minutes"]) is not int or result["snap_minutes"] not in (5, 10, 15, 30):
        raise WorkspaceError("Choose a snap interval of 5, 10, 15 or 30 minutes.")
    if not isinstance(result["goals"], str) or len(result["goals"]) > 2000:
        raise WorkspaceError("Keep planning goals within 2000 characters.")
    goals = result["goal_priorities"]
    if not isinstance(goals, list) or len(goals) > 30:
        raise WorkspaceError("Use up to 30 personal goals.")
    checked, seen = [], set()
    for goal in goals:
        if not isinstance(goal, dict) or set(goal) != {"id", "title", "priority", "due_date", "active"}:
            raise WorkspaceError("Invalid personal goal.")
        key, title = goal["id"], goal["title"]
        if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9-]{16,64}", key) or key in seen:
            raise WorkspaceError("Use unique personal goal identifiers.")
        if not isinstance(title, str) or not title.strip() or len(title) > 160 or (not isinstance(goal["priority"], str) or goal["priority"] not in PRIORITIES) or type(goal["active"]) is not bool:
            raise WorkspaceError("Invalid goal title, priority or status.")
        if goal["due_date"] is not None:
            day(goal["due_date"])
        seen.add(key);checked.append(dict(goal, title=title.strip()))
    result["goal_priorities"] = checked
    return result


def local_stamp(value, timezone_name):
    """Reject nonexistent or ambiguous wall times unless an explicit offset disambiguates."""
    tz = zone(timezone_name)
    try:
        parsed = datetime.fromisoformat(value)
        if parsed.second or parsed.microsecond or not 2000 <= parsed.year <= 2101:
            raise ValueError
        if parsed.tzinfo:
            local = parsed.astimezone(tz)
            if local.replace(tzinfo=None) != parsed.replace(tzinfo=None) or local.utcoffset() != parsed.utcoffset():
                raise ValueError
            return parsed.timestamp()
        options = {parsed.replace(tzinfo=tz, fold=fold).timestamp() for fold in (0, 1)
                   if datetime.fromtimestamp(parsed.replace(tzinfo=tz, fold=fold).timestamp(), tz).replace(tzinfo=None) == parsed}
        if len(options) != 1:
            raise WorkspaceError("This local time is skipped or repeated by daylight saving; choose another time or include its UTC offset.")
        return options.pop()
    except (ValueError, TypeError, OverflowError):
        raise WorkspaceError("Use a valid local date and time for the selected time zone.") from None


def stamp(day_value, clock, timezone_name):
    return local_stamp(day_value.isoformat() + "T" + clock, timezone_name)


def working_stamp(date_value, clock, timezone_name):
    minutes(clock)
    tz = zone(timezone_name)
    local = datetime.combine(date_value, time.fromisoformat(clock))
    for _ in range(181):
        value = local.replace(tzinfo=tz, fold=0).timestamp()
        if datetime.fromtimestamp(value, tz).replace(tzinfo=None) == local:
            return value
        local += timedelta(minutes=1)
    raise WorkspaceError("Working hours cross an unsupported time-zone transition.")


def recurring_stamp(local, tz, fold):
    values = [local.replace(tzinfo=tz, fold=value).timestamp() for value in (0, 1)]
    valid = [value for value in values if datetime.fromtimestamp(value, tz).replace(tzinfo=None) == local]
    if valid:
        return values[fold] if values[fold] in valid else valid[0]
    forward = [value for value in values if datetime.fromtimestamp(value, tz).replace(tzinfo=None) > local]
    if not forward:
        raise WorkspaceError("This recurring time cannot be resolved safely.")
    return min(forward)


def boundary(date_value, timezone_name):
    tz = zone(timezone_name)
    midnight = datetime.combine(date_value, time())
    candidates = [midnight.replace(tzinfo=tz, fold=fold).timestamp() for fold in (0, 1)]
    valid = [value for value in candidates if datetime.fromtimestamp(value, tz).date() == date_value]
    if not valid:
        raise WorkspaceError("This civil date does not exist in the selected time zone.")
    # Midnight gaps normalize forward to the first real instant; folds choose the earlier one.
    return min(valid, key=lambda value: (datetime.fromtimestamp(value, tz).replace(tzinfo=None), value))


def period(selected, view, prefs):
    selected = day(selected)
    if view not in ("day", "week"):
        raise WorkspaceError("Choose Day or Week view.")
    first = selected if view == "day" else selected - timedelta(days=selected.weekday())
    dates = [first + timedelta(days=i) for i in range(1 if view == "day" else 7)]
    return [{"date": item.isoformat(), "weekday": item.weekday(),
             "start": boundary(item, prefs["timezone"]),
             "end": boundary(item + timedelta(days=1), prefs["timezone"])} for item in dates]


def occurrences(events, days):
    first, last = days[0]["start"], days[-1]["end"]
    result = []
    for event in events:
        rule = event.get("recurrence")
        if not rule:
            if event["start"] < last and event["end"] > first:
                result.append(dict(event, instance_id=event["id"]))
            continue
        tz = zone(event["timezone"])
        original = datetime.fromtimestamp(event["start"], tz)
        ending = datetime.fromtimestamp(event["end"], tz)
        step = 1 if rule["frequency"] == "daily" else 7
        low = datetime.fromtimestamp(first, tz).date()
        span = max(1, (ending.date() - original.date()).days + 1)
        index = max(0, ((low - original.date()).days - span) // step)
        until = day(rule["until"]) if rule.get("until") else date(2100, 12, 31)
        while True:
            current = original.date() + timedelta(days=index * step)
            if current > until or current > datetime.fromtimestamp(last, tz).date() or rule.get("count") and index >= rule["count"]:
                break
            if index == 0:
                start, end = event["start"], event["end"]
            elif event["all_day"]:
                start = boundary(current, event["timezone"])
                end = boundary(current + (ending.date() - original.date()), event["timezone"])
            else:
                # Recurrence keeps wall-clock times. Folds retain the original fold;
                # gaps normalize forward, conservatively reserving the shifted commitment.
                start_local = datetime.combine(current, original.time().replace(tzinfo=None))
                end_local = datetime.combine(current + (ending.date() - original.date()), ending.time().replace(tzinfo=None))
                start = recurring_stamp(start_local, tz, original.fold)
                end = recurring_stamp(end_local, tz, ending.fold)
            if end <= start:
                end = start + event["end"] - event["start"]
            if start < last and end > first:
                result.append(dict(event, start=start, end=end, instance_id=event["id"] + "@" + current.isoformat()))
            index += 1
        if len(result) > 2000:
            raise WorkspaceError("There are too many commitments in this period.", 413)
    return result


def gap(event, prefs):
    return 60 * (prefs["buffer_minutes"] + (prefs["break_minutes"] if event["kind"] == "planner" else 0))


def occupancy(events, days, prefs):
    padding = 60 * (prefs["buffer_minutes"] + prefs["break_minutes"])
    return occurrences(events, [dict(days[0], start=days[0]["start"]-padding),
                                dict(days[-1], end=days[-1]["end"]+padding)])


def available(start, end, occupied, prefs):
    candidate = {"kind": "planner"}
    return all(not (start < event["end"] + gap(event, prefs) and end + gap(candidate, prefs) > event["start"])
               for event in occupied)


def task_window(task, date_value, prefs):
    date_key = date_value.isoformat()
    return date_value.weekday() in prefs["workdays"] and (not task.get("start_date") or task["start_date"] <= date_key) and (
        not planning_deadline(task) or date_key <= planning_deadline(task))


def place(tasks, events, days, prefs, workspace, reschedule=False, estimates=None, now=0):
    occupied = occupancy(events, days, prefs)
    changes, unscheduled = [], []
    estimates = estimates or {}
    ordered = sorted(eligible_tasks(tasks, events, workspace, days, reschedule, now), key=lambda item: (planning_deadline(item) or "9999", PRIORITIES.get(planning_priority(item), 2),
                                             estimates.get(item["id"], {}).get("rank", 50), item["id"]))
    for task in ordered:
        existing = [event for event in events if event["kind"] == "planner" and event["workspace"] == workspace and event["task_id"] == task["id"]]
        old = existing[0] if existing else None
        if old and (not reschedule or old["completed"] or old["start"] < now < old["end"] or old["start"] >= days[-1]["end"]):
            continue
        candidates = [event for event in occupied if not old or event["id"] != old["id"]]
        duration = int((old["end"]-old["start"])/60) if old else task.get("duration_minutes") or estimates.get(task["id"], {}).get("minutes", prefs["default_minutes"])
        found = None
        for info in days:
            current = day(info["date"])
            if not task_window(task, current, prefs):
                continue
            used = sum(max(0, min(event["end"], info["end"]) - max(event["start"], info["start"])) / 60
                       for event in candidates if event["kind"] == "planner" and event["start"] < info["end"] and event["end"] > info["start"])
            if used + duration > prefs["daily_minutes"]:
                continue
            lower = max(working_stamp(current, prefs["work_start"], prefs["timezone"]), now)
            upper = working_stamp(current, prefs["work_end"], prefs["timezone"])
            slots = list(range(math.ceil(lower / 300) * 300, int(upper - duration * 60) + 1, 300))
            if planning_priority(task) in ("urgent", "high"):
                focus = working_stamp(current, prefs["focus_start"], prefs["timezone"])
                focus_end = working_stamp(current, prefs["focus_end"], prefs["timezone"])
                slots.sort(key=lambda value: (not (focus <= value and value + duration * 60 <= focus_end), value))
            for start in slots:
                end = start + duration * 60
                if available(start, end, candidates, prefs):
                    found = {"id": old["id"] if old else "task-" + workspace + "-" + task["id"], "workspace": workspace,
                             "task_id": task["id"], "title": task["title"], "start": start, "end": end,
                             "kind": "planner", "timezone": prefs["timezone"], "completed": False,
                             "all_day": False, "recurrence": None}
                    break
            if found:
                break
        if found:
            occupied = candidates + [found]
            if not old or (old["start"], old["end"]) != (found["start"], found["end"]):
                reason = "Scheduled before its deadline within your working hours." if planning_deadline(task) else "Fits your working hours and daily capacity."
                selected_day = datetime.fromtimestamp(found["start"], zone(prefs["timezone"])).date()
                if planning_priority(task) in ("urgent", "high") and working_stamp(selected_day, prefs["focus_start"], prefs["timezone"]) <= found["start"] < found["end"] <= working_stamp(selected_day, prefs["focus_end"], prefs["timezone"]):
                    reason = "High-priority work placed in your configured focus period. " + reason
                if old:
                    reason = "Rescheduled incomplete work using current availability. " + reason
                changes.append({"id": found["id"], "action": "move" if old else "add", "event": found,
                                "previous": old, "reason": reason,
                                "project": task.get("project", "")})
        else:
            reason = "No free slot fits its duration, deadline, breaks, and daily capacity."
            if planning_deadline(task) and planning_deadline(task) < days[0]["date"]:
                reason = "Its task or goal deadline is before the selected period; update the deadline before planning it."
            elif planning_deadline(task) and task.get("start_date") and task["start_date"] > planning_deadline(task):
                reason = "Its start date is after its task or goal deadline."
            elif duration > prefs["daily_minutes"]:
                reason = "Its duration exceeds your configured daily task capacity."
            elif task.get("start_date") and task["start_date"] > days[-1]["date"]:
                reason = "Its start date is after the selected period."
            elif not any(info["weekday"] in prefs["workdays"] for info in days):
                reason = "The selected period has no configured working days."
            elif days[-1]["end"] <= now:
                reason = "The selected period is in the past."
            if old:
                reason += " Its approved block is preserved."
            unscheduled.append({"id": task["id"], "title": task["title"], "minutes": duration, "reason": reason})
    return changes, unscheduled
