"""One reviewed, immutable set of calendar occurrence edits per request."""
from datetime import date, datetime, timedelta
import logging

from fastapi import HTTPException
from googleapiclient.errors import HttpError

from core.time import as_local, local_now
from modules.calendar.classification import classify_event
from modules.calendar.models import CalendarEvent
from modules.theater.routing import match_show, show_aliases
from .context import title_details

logger = logging.getLogger(__name__)

TEXT_FIELDS = {"title": "Название", "location": "Место", "description": "Описание"}
CHANGE_FIELDS = {
    **{field: {"type": "string"} for field in TEXT_FIELDS},
    "shift_minutes": {"type": "integer", "description": "Сдвиг начала и конца в минутах, раньше — отрицательный."},
    "start_time": {"type": "string", "description": "ЧЧ:ММ для каждой даты или ISO 8601 для отдельного события."},
    "end_time": {"type": "string", "description": "ЧЧ:ММ для каждой даты или ISO 8601 для отдельного события."},
}
PARAMETERS = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "show_name": {"type": "string", "description": "Точное имя из каталога для всех будущих событий этого типа."},
        "event_type": {"type": "string", "enum": ["rehearsal", "performance"]},
        "from_date": {"type": "string", "description": "YYYY-MM-DD, включительно, только если задано."},
        "to_date": {"type": "string", "description": "YYYY-MM-DD, включительно, только если задано."},
        **CHANGE_FIELDS,
        "updates": {"type": "array", "description": "Для отдельных событий вместо отбора по спектаклю.",
                    "minItems": 1, "items": {"type": "object", "additionalProperties": False,
                    "required": ["event_id"], "properties": {"event_id": {"type": "integer"}, **CHANGE_FIELDS}}},
    },
}


def _targets(db, args, aliases, now):
    if "updates" in args:
        updates = args["updates"]
        if set(args) != {"updates"} or not isinstance(updates, list) or not updates:
            raise ValueError
        seen = set()
        for item in updates:
            if not isinstance(item, dict):
                raise ValueError
            key = item.get("event_id")
            if type(key) is not int or key in seen or not 0 < key < 2**63:
                raise ValueError
            seen.add(key)
            yield db.get(CalendarEvent, key), {k: v for k, v in item.items() if k != "event_id"}
        return

    name, kind = args.get("show_name"), args.get("event_type")
    if not isinstance(name, str) or kind not in ("rehearsal", "performance"):
        raise ValueError
    show = match_show(name, aliases, exact=True)
    if not show or show.calendar_only:
        raise HTTPException(400, "Уточни название спектакля из каталога.")
    first = date.fromisoformat(args["from_date"]) if "from_date" in args else date.min
    last = date.fromisoformat(args["to_date"]) if "to_date" in args else date.max
    if first > last:
        raise ValueError
    changes = {k: v for k, v in args.items() if k not in ("show_name", "event_type", "from_date", "to_date")}
    rows = db.query(CalendarEvent).filter(
        CalendarEvent.is_cancelled.is_(False), CalendarEvent.start_time >= now,
    ).order_by(CalendarEvent.start_time, CalendarEvent.id)
    for row in rows:
        if (first <= row.start_time.date() <= last and match_show(row.title, aliases) == show
                and classify_event(row.title, aliases)["event_type"] == kind):
            yield row, changes


def _new_time(value, current, individual):
    if individual and "T" in value:
        return as_local(datetime.fromisoformat(value))
    return datetime.combine(current.date(), datetime.strptime(value, "%H:%M").time(), tzinfo=current.tzinfo)


def _plan(row, changes, individual, now):
    if not row or row.is_cancelled or not row.google_event_id or not row.start_time or not row.end_time:
        raise HTTPException(409, "Одно из событий недоступно. Обнови календарь и повтори запрос.")
    if row.start_time < now:
        raise HTTPException(409, "В подборке есть уже начавшееся событие. Уточни будущие даты.")
    if not changes or changes.keys() - CHANGE_FIELDS.keys():
        raise ValueError
    start, end = row.start_time, row.end_time
    if "shift_minutes" in changes:
        if type(changes["shift_minutes"]) is not int or "start_time" in changes or "end_time" in changes:
            raise ValueError
        delta = timedelta(minutes=changes["shift_minutes"])
        start, end = start + delta, end + delta
    else:
        if "start_time" in changes:
            start = _new_time(changes["start_time"], start, individual)
        if "end_time" in changes:
            end = _new_time(changes["end_time"], end, individual)
    if end <= start or start < now or (row.is_all_day and (start != row.start_time or end != row.end_time)):
        raise HTTPException(400, "Проверь время каждой даты. Нужен будущий интервал с окончанием позже начала.")
    before = {"id": row.google_event_id, "title": row.title or "", "all_day": bool(row.is_all_day),
              "start_time": row.start_time.isoformat(), "end_time": row.end_time.isoformat()}
    patch = {}
    for field in TEXT_FIELDS:
        if field in changes:
            value = changes[field]
            if not isinstance(value, str) or (field == "title" and not value.strip()):
                raise ValueError
            before[field] = getattr(row, field) or ""
            if value != before[field]:
                patch[field] = value
    for field, value in (("start_time", start), ("end_time", end)):
        if value != getattr(row, field):
            patch[field] = value.isoformat()
    return {"event_id": row.id, "before": before, "patch": patch}


def prepare(db, args, ctx):
    now, aliases = local_now(), show_aliases(db)
    try:
        plans = [_plan(row, changes, "updates" in args, now)
                 for row, changes in _targets(db, args, aliases, now)]
    except (ValueError, TypeError, OverflowError):
        raise HTTPException(400, "Уточни, какие события и как изменить. Для сдвига укажи число минут.") from None
    if not plans:
        raise HTTPException(404, "В синхронизированном календаре нет подходящих будущих событий.")
    plans = [plan for plan in plans if plan["patch"]]
    if not plans:
        raise HTTPException(400, "У выбранных событий уже стоят эти значения.")
    plans.sort(key=lambda plan: plan["before"]["start_time"])
    warnings = []
    for plan in plans:
        if "title" in plan["patch"]:
            issue = title_details(plan["patch"]["title"], aliases)["naming_problem"]
            if issue and issue not in warnings:
                warnings.append(issue)
    return {"plans": plans, "warnings": warnings}


def _interval(values, original_date=None):
    start, end = (datetime.fromisoformat(values[key]) for key in ("start_time", "end_time"))
    if values["all_day"]:
        return f"{start:%d.%m.%Y} · весь день"
    prefix = "" if original_date == start.date() else f"{start:%d.%m.%Y} · "
    finish = end.strftime("%H:%M" if end.date() == start.date() else "%d.%m.%Y %H:%M")
    return f"{prefix}{start:%H:%M}–{finish}"


def _line(plan):
    before, patch = plan["before"], plan["patch"]
    text = f'{before["title"]} · {_interval(before)}'
    if "start_time" in patch or "end_time" in patch:
        text += " → " + _interval({**before, **patch}, datetime.fromisoformat(before["start_time"]).date())
    for key, label in TEXT_FIELDS.items():
        if key in patch:
            text += f' · {label}: {before[key] or "—"} → {patch[key] or "—"}'
    return text


def preview(args):
    plans = args["plans"]
    return {"title": f"Изменить события ({len(plans)})", "lines": [_line(p) for p in plans],
            "warnings": [*args["warnings"], "Изменения попадут в общий Google Календарь."]}


def execute(service, calendar_id, plans):
    # The outer AssistantExecution claim covers the entire request, including
    # uncertain remote writes. Never reselect dates or recalculate a shift here.
    results = []
    for plan in plans:
        before = plan["before"]
        item = {"event_id": plan["event_id"], "label": f'{before["title"]} · {_interval(before)}'}
        results.append(item)
        patch = dict(plan["patch"])
        for key in ("start_time", "end_time"):
            if key in patch:
                patch[key] = datetime.fromisoformat(patch[key])
        try:
            original = datetime.fromisoformat(before["start_time"])
            if min(original, patch.get("start_time", original)) < local_now():
                raise HTTPException(409, "Время уже прошло")
            service.update_event(calendar_id, plan["event_id"], expected_event=before, **patch)
            item["status"] = "updated"
        except HTTPException:
            service.db.rollback()
            item["status"] = "conflict"
        except Exception as exc:
            service.db.rollback()
            logger.warning("Calendar edit %s failed (%s)", plan["event_id"], type(exc).__name__)
            item["status"] = "failed" if isinstance(exc, HttpError) and 400 <= exc.resp.status < 500 else "uncertain"
    return {"events": results, "updated": sum(item["status"] == "updated" for item in results)}
