"""Read-only, chat-scoped context for the shared assistant."""
import re
from datetime import datetime
from itertools import islice

from babel.dates import format_date
from sqlalchemy.orm import load_only

from core.time import LOCAL_TZ, local_now
from modules.calendar.classification import is_rehearsal
from modules.calendar.models import CalendarEvent
from modules.theater.routing import match_show, saved_event_show, show_aliases

from .models import GroupMessage


def _rehearsals(db, aliases, chat_id, now):
    events = db.query(CalendarEvent).options(load_only(
        CalendarEvent.title, CalendarEvent.poll_show_id, CalendarEvent.poll_show_title,
        CalendarEvent.start_time, CalendarEvent.end_time, CalendarEvent.location, CalendarEvent.is_all_day,
    )).filter(
        CalendarEvent.start_time >= now, CalendarEvent.is_cancelled.is_(False),
    ).order_by(CalendarEvent.start_time, CalendarEvent.id)
    result = []
    for event in events:
        if not is_rehearsal(event.title, aliases):
            continue
        show = saved_event_show(db, event) or match_show(event.title, aliases)
        if not show or show.calendar_only or show.telegram_chat_id != chat_id:
            continue
        result.append({
            "number": len(result) + 1,
            "show": show.name,
            "date": format_date(event.start_time, "EEEE, d MMMM y", locale="ru_RU"),
            "start": None if event.is_all_day else event.start_time.strftime("%H:%M"),
            "end": None if event.is_all_day or not event.end_time else event.end_time.strftime("%H:%M"),
            "location": event.location,
        })
    return result


_UNSUITABLE_INTRO = re.compile(
    r"[\d@]|https?://|t\.me/|www\.|\b(?:отмен\w*|перенос\w*|перен[её]с\w*|"
    r"сегодня|завтра|послезавтра|вчера|вместо|зал[аеу]?|REHEARSAL|SKIP)\b",
    re.IGNORECASE,
)


def schedule_reply(selection, rehearsals):
    """Free text is optional and cannot replace the selected calendar entry."""
    selection, _, intro = selection.partition("\n")
    intro = intro.strip()
    if len(intro) > 160 or len(intro.splitlines()) > 1 or _UNSUITABLE_INTRO.search(intro):
        intro = ""
    for event in rehearsals:
        if selection.strip() == f"REHEARSAL {event['number']}":
            reply = f"Репетиция «{event['show']}» — {event['date']}"
            if event["start"] and event["end"]:
                reply += f", с {event['start']} до {event['end']}"
            elif event["start"]:
                reply += f", в {event['start']}"
            else:
                reply += ", время не указано"
            if event["location"]:
                reply += f"\n📍 {event['location']}"
            return f"{intro}\n{reply}" if intro else reply
    return ""


def build_group_context(db, chat_id, message_id):
    aliases = show_aliases(db)
    shows = sorted({show.name for show in aliases.values()
                    if show.telegram_chat_id == chat_id and not show.calendar_only})
    if not shows:
        return None
    question = db.get(GroupMessage, (chat_id, message_id)) if message_id else None
    if not question:
        return None
    now = local_now()
    rows = db.query(GroupMessage).filter(
        GroupMessage.chat_id == chat_id,
        GroupMessage.topic_id == question.topic_id,
        GroupMessage.message_id < question.message_id,
    ).order_by(GroupMessage.message_id.desc()).all()
    # Keep a sample of the group's voice even when long announcements fill the budget.
    participants = (row.message_id for row in rows if not row.from_bot and not row.pinned)
    recent = set(islice(participants, 8))

    def priority(row):
        return (row.message_id != question.reply_to, row.message_id not in recent, not row.pinned)

    budget = 24000
    history = []
    for row in sorted(rows, key=priority):
        if budget <= 0:
            break
        text = row.text[:min(budget, 1500 if row.pinned or row.message_id == question.reply_to else 350)]
        history.append({
            "id": row.message_id, "reply_to": row.reply_to, "pinned": row.pinned,
            "time": datetime.fromtimestamp(row.sent_at, LOCAL_TZ).strftime("%d.%m.%Y %H:%M"),
            "bot": row.from_bot, "text": text,
        })
        budget -= len(text)
    return {
        "now": now.isoformat(timespec="minutes"), "shows": shows,
        "rehearsals": _rehearsals(db, aliases, chat_id, now),
        "history": sorted(history, key=lambda item: item["id"]),
        "reply_to": question.reply_to,
    }
