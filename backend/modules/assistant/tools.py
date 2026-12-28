"""
Реестр tools для function calling ассистента.

Каждый tool = JSON Schema (для LLM) + async handler + safety_level.

- safety_level="read"    — исполняется сразу, результат возвращается модели
                           в tool-turn'е, диалог продолжается автоматически.
- safety_level="confirm" — НЕ исполняется. Бэк формирует action_token (JWT)
                           и preview, фронт показывает карточку, пользователь
                           жмёт [Выполнить] → POST /api/assistant/execute.

Групповые изменения календаря ограничены событиями из подтверждённой карточки.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Awaitable, Callable, Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session

from config import GOOGLE_CALENDAR_ID
from core.time import local_now
from modules.assistant.context import title_details
from modules.calendar.google_client import GoogleCalendarClient
from modules.calendar.models import CalendarEvent
from modules.calendar.services import CalendarService
from modules.theater.routing import show_aliases
from . import calendar_changes

logger = logging.getLogger(__name__)


ToolHandler = Callable[[Session, dict[str, Any], dict[str, Any]], Awaitable[dict[str, Any]]]
# сигнатура: (db, args_from_llm, user_context) -> result_dict


@dataclass
class Tool:
    name: str
    description: str
    schema: dict
    handler: ToolHandler
    safety_level: str = "confirm"  # "read" | "confirm"
    preview_builder: Optional[Callable[[dict], dict]] = None  # обязателен для confirm
    # Optional read-only preparation of concrete arguments before confirmation.
    prepare: Optional[Callable[[Session, dict, dict], dict]] = None


# ----------------------- FINANCE ----------------------- #

def _finance_preview(args: dict) -> dict:
    amt = args.get("amount")
    what = args.get("what") or "—"
    project = args.get("project") or "—"
    exp_type = args.get("expense_type")
    who = args.get("who") or ""
    date_str = args.get("date") or "сегодня"
    lines = [
        f"Сумма: {amt} ₽",
        f"На что: {what}",
        f"Проект: {project}",
    ]
    if exp_type:
        lines.append(f"Тип: {exp_type}")
    if who:
        lines.append(f"Кто: {who}")
    lines.append(f"Дата: {date_str}")
    return {"title": "Добавить расход" if exp_type else "Добавить доход", "lines": lines, "warnings": []}


async def _add_expense_handler(db: Session, args: dict, ctx: dict) -> dict:
    from finance_router import (  # noqa: локальный импорт чтобы не тянуть при старте
        EXPENSE_TYPES,
        ExpenseRequest,
        PROJECTS,
        add_expense as add_expense_ep,
    )
    project = args.get("project")
    if project not in PROJECTS:
        raise HTTPException(status_code=400, detail=f"Неизвестный проект: {project}")
    exp_type = args.get("expense_type")
    if exp_type not in EXPENSE_TYPES:
        raise HTTPException(status_code=400, detail=f"Неизвестный тип расхода: {exp_type}")

    username = ctx.get("username") or ""
    who = args.get("who") or ""

    req = ExpenseRequest(
        project=project,
        amount=str(args.get("amount", "")),
        what=str(args.get("what", "")).strip(),
        expense_type=exp_type,
        comment=str(args.get("comment", "")).strip(),
        username=username,
        who=who,
        date=str(args.get("date", "")).strip(),
    )
    return await asyncio.to_thread(add_expense_ep, req, db)


async def _add_income_handler(db: Session, args: dict, ctx: dict) -> dict:
    from finance_router import IncomeRequest, PROJECTS, add_income as add_income_ep
    project = args.get("project")
    if project not in PROJECTS:
        raise HTTPException(status_code=400, detail=f"Неизвестный проект: {project}")

    req = IncomeRequest(
        project=project,
        amount=str(args.get("amount", "")),
        what=str(args.get("what", "")).strip(),
        comment=str(args.get("comment", "")).strip(),
        date=str(args.get("date", "")).strip(),
    )
    return await asyncio.to_thread(add_income_ep, req, db)


ADD_EXPENSE = Tool(
    name="add_expense",
    description=(
        "Добавить расход в копилку. Используй, когда пользователь описывает "
        "разовую трату («потратил X на Y»). Проект и тип расхода бери из "
        "справочников в CONTEXT.projects и CONTEXT.expense_types."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "add_expense",
            "description": (
                "Добавить строку расхода в Google Sheets и БД. Всегда требует "
                "подтверждения пользователем."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "integer", "description": "Сумма в рублях, целое положительное"},
                    "what": {"type": "string", "description": "На что потрачено (2-6 слов)"},
                    "project": {"type": "string", "description": "Проект из CONTEXT.projects"},
                    "expense_type": {"type": "string", "description": "Тип расхода из CONTEXT.expense_types"},
                    "who": {"type": "string", "description": "Кто потратил (полное имя актёра). Если не указано — можно оставить пусто, бэк подставит из username."},
                    "comment": {"type": "string", "description": "Опциональный комментарий"},
                    "date": {"type": "string", "description": "Дата DD.MM.YYYY. Если сегодня — оставь пустой строкой."},
                },
                "required": ["amount", "what", "project", "expense_type"],
            },
        },
    },
    handler=_add_expense_handler,
    preview_builder=_finance_preview,
    safety_level="confirm",
)

ADD_INCOME = Tool(
    name="add_income",
    description=(
        "Добавить доход в копилку. Используй когда пользователь описывает "
        "поступление денег («получили X от Y», «продали билеты на N»)."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "add_income",
            "description": "Добавить строку дохода в Google Sheets и БД. Всегда требует подтверждения.",
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "integer", "description": "Сумма в рублях, целое положительное"},
                    "what": {"type": "string", "description": "Источник (2-6 слов)"},
                    "project": {"type": "string", "description": "Проект из CONTEXT.projects"},
                    "comment": {"type": "string", "description": "Опциональный комментарий"},
                    "date": {"type": "string", "description": "Дата DD.MM.YYYY. Пусто = сегодня."},
                },
                "required": ["amount", "what", "project"],
            },
        },
    },
    handler=_add_income_handler,
    safety_level="confirm",
    preview_builder=lambda args: {
        "title": "Добавить доход",
        "lines": [
            f"Сумма: {args.get('amount')} ₽",
            f"Источник: {args.get('what') or '—'}",
            f"Проект: {args.get('project') or '—'}",
            f"Дата: {args.get('date') or 'сегодня'}",
        ],
        "warnings": [],
    },
)


# ----------------------- CALENDAR ----------------------- #

EVENT_TITLE_HELP = (
    "Для показа достаточно названия из каталога без метки. Для репетиции — «Название [Реп]», "
    "для внешнего показа — «Название [Спект]». Проект «Только календарь» — без меток."
)


def _prepare_event(db: Session, args: dict, ctx: dict) -> dict:
    """Derive preview details from the catalog, never from model-supplied metadata."""
    prepared = dict(args)
    prepared.pop("_naming", None)
    if args.get("title") is not None:
        if not isinstance(args["title"], str):
            raise HTTPException(400, "Укажите название строкой")
        prepared["_naming"] = title_details(args["title"], show_aliases(db))
    return prepared


def _event_naming_preview(args: dict, preview: dict) -> dict:
    naming = args.get("_naming")
    if naming:
        kind = {"performance": "Показ", "rehearsal": "Репетиция", "project": "Календарный проект"}
        preview["lines"].append("В календаре: " + kind.get(naming["event_type"], "Прочее"))
        if naming["naming_problem"]:
            preview["warnings"].append(naming["naming_problem"])
    return preview


def _event_preview(args: dict) -> dict:
    title = args.get("title") or "—"
    start = args.get("start_time") or "—"
    end = args.get("end_time") or "—"
    loc = args.get("location")
    lines = [f"Название: {title}", f"Начало: {start}", f"Конец: {end}"]
    if loc:
        lines.append(f"Место: {loc}")
    return _event_naming_preview(args, {"title": "Создать событие", "lines": lines, "warnings": []})


def _prepare_event_update(db: Session, args: dict, ctx: dict) -> dict:
    prepared = _prepare_event(db, args, ctx)
    prepared.pop("_current_event", None)
    event_id = args.get("event_id")
    if isinstance(event_id, int):
        event = db.get(CalendarEvent, event_id)
        if event and event.start_time:
            prepared["_current_event"] = f"{event.title} · {event.start_time:%d.%m.%Y %H:%M}"
    return prepared


def _event_update_preview(args: dict) -> dict:
    ev_id = args.get("event_id")
    changes = []
    for k, label in (
        ("title", "Название"),
        ("start_time", "Начало"),
        ("end_time", "Конец"),
        ("location", "Место"),
        ("description", "Описание"),
    ):
        v = args.get(k)
        if v:
            changes.append(f"{label} → {v}")
    return _event_naming_preview(args, {
        "title": f"Обновить событие #{ev_id}",
        "lines": ([args["_current_event"]] if args.get("_current_event") else []) + (changes or ["без изменений"]),
        "warnings": ["Изменение попадёт в Google Calendar всех участников"],
    })


def _google_client() -> Optional[GoogleCalendarClient]:
    from config import GOOGLE_CALENDAR_JSON
    import os
    if not (os.path.exists(GOOGLE_CALENDAR_JSON) and GOOGLE_CALENDAR_ID):
        return None
    try:
        return GoogleCalendarClient(GOOGLE_CALENDAR_JSON)
    except Exception as e:
        logger.error(f"GoogleCalendarClient init failed: {e}")
        return None


def _create_event_handler(db: Session, args: dict, ctx: dict) -> dict:
    gc = _google_client()
    if not gc:
        raise HTTPException(status_code=503, detail="Google Calendar не настроен")
    try:
        start = datetime.fromisoformat(str(args["start_time"]))
        end = datetime.fromisoformat(str(args["end_time"]))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Неверный формат даты: {e}")

    service = CalendarService(db, gc)
    return service.create_event(
        calendar_id=GOOGLE_CALENDAR_ID,
        title=str(args["title"]),
        start_time=start,
        end_time=end,
        location=str(args.get("location") or ""),
        description=str(args.get("description") or ""),
    )


def _update_event_handler(db: Session, args: dict, ctx: dict) -> dict:
    gc = _google_client()
    if not gc:
        raise HTTPException(status_code=503, detail="Google Calendar не настроен")
    event_id = args.get("event_id")
    if not event_id:
        raise HTTPException(status_code=400, detail="event_id обязателен")

    start = None
    end = None
    try:
        if args.get("start_time"):
            start = datetime.fromisoformat(str(args["start_time"]))
        if args.get("end_time"):
            end = datetime.fromisoformat(str(args["end_time"]))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Неверный формат даты: {e}")

    service = CalendarService(db, gc)
    return service.update_event(
        calendar_id=GOOGLE_CALENDAR_ID,
        event_id=int(event_id),
        title=args.get("title"),
        start_time=start,
        end_time=end,
        location=args.get("location"),
        description=args.get("description"),
    )


CREATE_EVENT = Tool(
    name="create_event",
    description=(
        "Создать новое событие в Google Calendar. Используй когда пользователь "
        "просит добавить репетицию/спектакль/лабу. Всегда требуй уточнения даты, "
        "времени начала и конца, если не сказано явно."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "create_event",
            "description": "Создать событие в календаре. Требует подтверждения.",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": EVENT_TITLE_HELP},
                    "start_time": {"type": "string", "description": "ISO 8601 (например 2026-07-20T19:00:00)"},
                    "end_time": {"type": "string", "description": "ISO 8601"},
                    "location": {"type": "string", "description": "Место, опционально"},
                    "description": {"type": "string", "description": "Описание, опционально"},
                },
                "required": ["title", "start_time", "end_time"],
            },
        },
    },
    handler=_create_event_handler,
    prepare=_prepare_event,
    preview_builder=_event_preview,
    safety_level="confirm",
)

UPDATE_EVENT = Tool(
    name="update_event",
    description=(
        "Обновить существующее событие. Используй для «перенеси занятие», "
        "«поменяй место», «сдвинь на час позже». event_id ищи в "
        "CONTEXT.upcoming_events по совпадению названия/даты. Передавай "
        "ТОЛЬКО те поля, которые меняются."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "update_event",
            "description": "Изменить строго одно событие. Для нескольких или всех сразу используй update_events.",
            "parameters": {
                "type": "object",
                "properties": {
                    "event_id": {"type": "integer", "description": "ID события из контекста или результата календарного инструмента"},
                    "title": {"type": "string", "description": EVENT_TITLE_HELP},
                    "start_time": {"type": "string", "description": "ISO 8601"},
                    "end_time": {"type": "string", "description": "ISO 8601"},
                    "location": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["event_id"],
            },
        },
    },
    handler=_update_event_handler,
    prepare=_prepare_event_update,
    preview_builder=_event_update_preview,
    safety_level="confirm",
)


def _update_events_handler(db, args, ctx):
    gc = _google_client()
    if not gc:
        raise HTTPException(503, "Google Calendar не настроен")
    return calendar_changes.execute(CalendarService(db, gc), GOOGLE_CALENDAR_ID, args["plans"])


UPDATE_EVENTS = Tool(
    name="update_events",
    description="Изменить несколько событий календаря с одним подтверждением.",
    schema={"type": "function", "function": {
        "name": "update_events",
        "description": (
            "Одна карточка для всех изменений. Для всех будущих репетиций спектакля передай show_name, "
            "event_type=rehearsal и общие изменения, например shift_minutes=30. Даты ограничивай только "
            "по запросу. Для конкретных событий передай только updates со всеми event_id и их изменениями."
        ),
        "parameters": calendar_changes.PARAMETERS,
    }},
    handler=_update_events_handler, prepare=calendar_changes.prepare, preview_builder=calendar_changes.preview,
)


# ----------------------- READ TOOLS ----------------------- #
# Исполняются немедленно, результат идёт обратно в модель tool-turn'ом.

def _search_expenses_handler(db: Session, args: dict, ctx: dict) -> dict:
    from modules.finance.models import ExpenseLog
    from sqlalchemy import or_, func as sqlfunc
    q = (args.get("query") or "").strip().lower()
    days_back = int(args.get("days_back") or 90)
    project = (args.get("project") or "").strip()
    who = (args.get("who") or "").strip()  # оригинальный регистр — SQLite LOWER() не работает с кириллицей
    limit = min(int(args.get("limit") or 50), 50)

    cutoff_iso = (date.today() - timedelta(days=days_back)).isoformat()
    query = db.query(ExpenseLog).filter(ExpenseLog.date >= cutoff_iso)
    if project:
        query = query.filter(ExpenseLog.project == project)
    if who:
        query = query.filter(ExpenseLog.who.like(f"%{who}%"))
    if q:
        query = query.filter(or_(
            sqlfunc.lower(ExpenseLog.what).like(f"%{q}%"),
            sqlfunc.lower(ExpenseLog.comment).like(f"%{q}%"),
        ))
    rows = query.order_by(ExpenseLog.date.desc(), ExpenseLog.id.desc()).limit(limit).all()
    total = sum(float(r.amount) for r in rows)
    return {
        "count": len(rows),
        "total_amount": int(total),
        "expenses": [
            {
                "date": r.date,
                "amount": r.amount,
                "what": r.what,
                "project": r.project,
                "type": r.expense_type,
                "who": r.who,
                "comment": r.comment or "",
            }
            for r in rows
        ],
    }


SEARCH_EXPENSES = Tool(
    name="search_expenses",
    description=(
        "Найти расходы в истории. Используй, когда пользователь спрашивает "
        "«сколько мы тратили на X», «покажи все траты за апрель», «расходы "
        "проекта Урод». В CONTEXT.recent_expenses только 10 последних — эта "
        "функция для более глубокой истории."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "search_expenses",
            "description": "Поиск в истории расходов. Возвращает до 50 совпадений.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Подстрока для поиска по 'что' и комментарию. Пусто = не фильтровать."},
                    "days_back": {"type": "integer", "description": "Глубина в днях от сегодня. По умолчанию 90."},
                    "project": {"type": "string", "description": "Проект из CONTEXT.projects. Пусто = все."},
                    "who": {"type": "string", "description": "Имя актёра (подстрока). Используй для вопросов 'сколько потратил я/Маша/...'"},
                    "limit": {"type": "integer", "description": "Максимум строк, до 50. По умолчанию 50."},
                },
                "required": [],
            },
        },
    },
    handler=_search_expenses_handler,
    safety_level="read",
)


def _search_income_handler(db: Session, args: dict, ctx: dict) -> dict:
    from modules.finance.models import IncomeLog
    from sqlalchemy import func as sqlfunc
    q = (args.get("query") or "").strip().lower()
    days_back = int(args.get("days_back") or 90)
    project = (args.get("project") or "").strip()
    limit = min(int(args.get("limit") or 50), 50)

    cutoff_iso = (date.today() - timedelta(days=days_back)).isoformat()
    query = db.query(IncomeLog).filter(IncomeLog.date >= cutoff_iso)
    if project:
        query = query.filter(IncomeLog.project == project)
    if q:
        query = query.filter(
            sqlfunc.lower(IncomeLog.what).like(f"%{q}%")
        )
    rows = query.order_by(IncomeLog.date.desc(), IncomeLog.id.desc()).limit(limit).all()
    total = sum(float(r.amount) for r in rows)
    return {
        "count": len(rows),
        "total_amount": int(total),
        "incomes": [
            {
                "date": r.date,
                "amount": r.amount,
                "what": r.what,
                "project": r.project,
                "comment": r.comment or "",
            }
            for r in rows
        ],
    }


SEARCH_INCOME = Tool(
    name="search_income",
    description=(
        "Найти доходы в истории. Используй, когда пользователь спрашивает "
        "«сколько мы заработали», «доходы за апрель», «поступления по проекту». "
        "В CONTEXT.recent_incomes только 5 последних — эта функция для более "
        "глубокой истории."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "search_income",
            "description": "Поиск в истории доходов. Возвращает до 50 совпадений с total_amount.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Подстрока для поиска по полю 'что'. Пусто = не фильтровать."},
                    "days_back": {"type": "integer", "description": "Глубина в днях от сегодня. По умолчанию 90."},
                    "project": {"type": "string", "description": "Проект из CONTEXT.projects. Пусто = все."},
                    "limit": {"type": "integer", "description": "Максимум строк, до 50. По умолчанию 50."},
                },
                "required": [],
            },
        },
    },
    handler=_search_income_handler,
    safety_level="read",
)


def _check_calendar_names(db: Session, args: dict, ctx: dict) -> dict:
    """Check titles without advancing the watcher's state or sending alerts."""
    aliases = show_aliases(db)
    # Cloud.ru may send null for an omitted optional field. An empty string
    # is different: it is an actual title that fails the naming check.
    title = args.get("title")
    if title is not None:
        if not isinstance(title, str):
            raise HTTPException(400, "Укажите название строкой")
        return {"title": title, **title_details(title, aliases)}

    events = db.query(CalendarEvent.id, CalendarEvent.title, CalendarEvent.start_time,
                      CalendarEvent.recurring_event_id).filter(
        CalendarEvent.is_cancelled.is_(False), CalendarEvent.end_time > local_now(),
    ).order_by(CalendarEvent.start_time, CalendarEvent.id).all()
    issues = []
    by_title = {}
    for event in events:
        if event.title not in by_title:
            by_title[event.title] = title_details(event.title, aliases)
        details = by_title[event.title]
        if details["naming_problem"]:
            issues.append({"id": event.id, "title": event.title, "start": event.start_time.isoformat(),
                           "recurring": bool(event.recurring_event_id), **details})
    return {"checked": len(events), "issues": issues}


CHECK_CALENDAR_NAMES = Tool(
    name="check_calendar_names",
    description="Проверить название или все актуальные события по правилам календаря.",
    schema={"type": "function", "function": {
        "name": "check_calendar_names",
        "description": "Проверка нейминга по каталогу. Без title проверяет все текущие и будущие события в базе. Ничего не меняет.",
        "parameters": {"type": "object", "properties": {
            "title": {"type": "string", "description": "Одно название как есть, даже без меток. Для проверки всего расписания опусти."},
        }, "additionalProperties": False},
    }},
    handler=_check_calendar_names,
    safety_level="read",
)


def _get_events_in_range_handler(db: Session, args: dict, ctx: dict) -> dict:
    from_iso = args.get("from_date")
    to_iso = args.get("to_date")
    title_q = (args.get("title_contains") or "").strip().lower()
    if not from_iso or not to_iso:
        raise HTTPException(status_code=400, detail="from_date и to_date обязательны (YYYY-MM-DD)")
    try:
        start = datetime.fromisoformat(from_iso)
        end = datetime.fromisoformat(to_iso) + timedelta(days=1)
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Неверный формат даты: {e}")

    q = db.query(CalendarEvent).filter(
        CalendarEvent.start_time >= start,
        CalendarEvent.start_time < end,
        CalendarEvent.is_cancelled == False,  # noqa
    )
    q = q.order_by(CalendarEvent.start_time, CalendarEvent.id)
    if title_q:
        # SQLite lower() only handles ASCII by default.
        from itertools import islice
        rows = list(islice((e for e in q.yield_per(100) if title_q in (e.title or "").lower()), 101))
    else:
        rows = q.limit(101).all()
    aliases = show_aliases(db)
    return {
        "count": min(len(rows), 100),
        "truncated": len(rows) > 100,
        "events": [
            {
                "id": e.id,
                "title": e.title,
                **title_details(e.title, aliases),
                "recurring": bool(e.recurring_event_id),
                "all_day": bool(e.is_all_day),
                "start": e.start_time.isoformat(),
                "end": e.end_time.isoformat() if e.end_time else None,
                "location": e.location,
            }
            for e in rows[:100]
        ],
    }


GET_EVENTS_IN_RANGE = Tool(
    name="get_events_in_range",
    description=(
        "Получить события календаря в произвольном диапазоне дат. Используй, "
        "когда пользователь спрашивает про события вне 14-дневного окна "
        "CONTEXT.upcoming_events («что было в апреле», «покажи все репетиции "
        "Урода за месяц»)."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "get_events_in_range",
            "description": "События за диапазон дат. До 100 штук.",
            "parameters": {
                "type": "object",
                "properties": {
                    "from_date": {"type": "string", "description": "YYYY-MM-DD включительно"},
                    "to_date": {"type": "string", "description": "YYYY-MM-DD включительно"},
                    "title_contains": {"type": "string", "description": "Подстрока в названии. Пусто = все."},
                },
                "required": ["from_date", "to_date"],
            },
        },
    },
    handler=_get_events_in_range_handler,
    safety_level="read",
)


def _get_show_cast_handler(db: Session, args: dict, ctx: dict) -> dict:
    from config import GOOGLE_CALENDAR_JSON, GOOGLE_SHEETS_ID
    import os
    show_name = (args.get("show_name") or "").strip()
    if not show_name:
        raise HTTPException(status_code=400, detail="show_name обязателен")
    if not (GOOGLE_SHEETS_ID and os.path.exists(GOOGLE_CALENDAR_JSON)):
        return {"show": show_name, "cast": [], "error": "Google Sheets не настроен"}
    try:
        from sheets_client import SheetsClient
        sc = SheetsClient(GOOGLE_CALENDAR_JSON, GOOGLE_SHEETS_ID)
        cast = sc.get_show_cast(show_name)
        return {"show": show_name, "cast": cast, "count": len(cast)}
    except Exception as e:
        logger.error(f"get_show_cast failed: {e}")
        return {"show": show_name, "cast": [], "error": str(e)[:200]}


GET_SHOW_CAST = Tool(
    name="get_show_cast",
    description=(
        "Получить состав конкретного спектакля из Google Sheets. Названия "
        "спектаклей — в CONTEXT.cast_names. Используй, когда спрашивают «кто "
        "играет в X», «состав Урода»."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "get_show_cast",
            "description": "Список актёров, задействованных в спектакле.",
            "parameters": {
                "type": "object",
                "properties": {
                    "show_name": {"type": "string", "description": "Точное название спектакля из CONTEXT.cast_names"},
                },
                "required": ["show_name"],
            },
        },
    },
    handler=_get_show_cast_handler,
    safety_level="read",
)


# ----------------------- POLLS & SETTINGS (write) ----------------------- #

async def _create_attendance_poll_handler(db: Session, args: dict, ctx: dict) -> dict:
    from modules.calendar.router import launch_poll_for_event
    event_id = int(args.get("event_id") or 0)
    if not event_id:
        raise HTTPException(status_code=400, detail="event_id обязателен")
    try:
        return await launch_poll_for_event(event_id=event_id, user_id=ctx.get("user_id"), db=db)
    except HTTPException as exc:
        if isinstance(exc.detail, dict) and exc.detail.get('code') == 'show_required':
            raise HTTPException(409, 'Не удалось определить спектакль. Откройте эту репетицию в календаре '
                                'и нажмите «Опрос», чтобы выбрать спектакль из списка.') from exc
        raise


CREATE_ATTENDANCE_POLL = Tool(
    name="create_attendance_poll",
    description=(
        "Запустить в Telegram-группе опрос посещаемости на событие. Используй "
        "когда пользователь просит: «запусти опрос на субботу», «опроси группу "
        "про репетицию». Event_id ищи в CONTEXT.upcoming_events. Один активный "
        "опрос на событие."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "create_attendance_poll",
            "description": "Создать опрос посещаемости на событие. Требует подтверждения.",
            "parameters": {
                "type": "object",
                "properties": {
                    "event_id": {"type": "integer", "description": "ID события из CONTEXT.upcoming_events[i].id"},
                },
                "required": ["event_id"],
            },
        },
    },
    handler=_create_attendance_poll_handler,
    safety_level="confirm",
    preview_builder=lambda args: {
        "title": "Запустить опрос посещаемости",
        "lines": [f"Событие #{args.get('event_id')} — уточни ниже что там за занятие"],
        "warnings": ["Опрос уйдёт всем в Telegram-группу"],
    },
)


async def _stop_poll_handler(db: Session, args: dict, ctx: dict) -> dict:
    from modules.polling.router import stop_poll as stop_poll_ep
    poll_id = int(args.get("poll_id") or 0)
    if not poll_id:
        raise HTTPException(status_code=400, detail="poll_id обязателен")
    return await stop_poll_ep(poll_id=poll_id, db=db)


STOP_POLL = Tool(
    name="stop_poll",
    description=(
        "Остановить активный опрос посещаемости. Poll_id ищи в "
        "CONTEXT.active_polls."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "stop_poll",
            "description": "Остановить опрос в Telegram и пометить неактивным. Требует подтверждения.",
            "parameters": {
                "type": "object",
                "properties": {
                    "poll_id": {"type": "integer", "description": "ID опроса из CONTEXT.active_polls[i].id"},
                },
                "required": ["poll_id"],
            },
        },
    },
    handler=_stop_poll_handler,
    safety_level="confirm",
    preview_builder=lambda args: {
        "title": f"Остановить опрос #{args.get('poll_id')}",
        "lines": ["Опрос закроется в Telegram и станет неактивным"],
        "warnings": [],
    },
)


async def _create_availability_campaign_handler(db: Session, args: dict, ctx: dict) -> dict:
    from modules.availability.router import CreateCampaignRequest, create_campaign
    show_names = args.get("show_names") or []
    event_ids = args.get("event_ids") or []
    if not show_names or not event_ids:
        raise HTTPException(status_code=400, detail="show_names и event_ids обязательны")
    req = CreateCampaignRequest(show_names=list(show_names), event_ids=[int(x) for x in event_ids])
    return await create_campaign(req=req, db=db)


CREATE_AVAILABILITY_CAMPAIGN = Tool(
    name="create_availability_campaign",
    description=(
        "Запустить опрос о свободных датах на выбранный месяц. "
        "show_names — список спектаклей из CONTEXT.shows_with_chat. "
        "Для дат репетиций получи события через get_events_in_range за выбранный месяц. "
        "Ответы на дату общие со всеми опросами. Опросы отправятся в настроенные чаты выбранных спектаклей; история сохраняется."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "create_availability_campaign",
            "description": "Создать опрос о свободных датах. Требует подтверждения.",
            "parameters": {
                "type": "object",
                "properties": {
                    "show_names": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Список названий спектаклей из CONTEXT.shows_with_chat",
                    },
                    "event_ids": {
                        "type": "array",
                        "items": {"type": "integer"},
                        "description": "ID событий одного месяца; одинаковые даты объединяются.",
                    },
                },
                "required": ["show_names", "event_ids"],
            },
        },
    },
    handler=_create_availability_campaign_handler,
    safety_level="confirm",
    preview_builder=lambda args: {
        "title": "Новый опрос",
        "lines": [
            f"Спектакли: {', '.join(args.get('show_names') or [])}",
            f"Дат: {len(args.get('event_ids') or [])}",
        ],
        "warnings": [
            "Опросы уйдут в чаты выбранных спектаклей из настроек (по 9 дат и «Ни одна из дат»)",
            "Ответы на даты общие для всех спектаклей",
        ],
    },
)


async def _ping_non_voters_handler(db: Session, args: dict, ctx: dict) -> dict:
    from modules.availability.router import ping_non_voters as ping_ep
    campaign_id = args.get('campaign_id')
    if type(campaign_id) is not int or campaign_id <= 0:
        raise HTTPException(400, 'Выберите опрос для пинга')
    chat_id = args.get('chat_id')
    if type(chat_id) is not int or chat_id >= 0:
        raise HTTPException(400, 'Выберите чат для пинга')
    return await ping_ep(db=db, campaign_id=campaign_id, chat_id=chat_id)


PING_NON_VOTERS = Tool(
    name="ping_non_voters",
    description=(
        "Опубликовать в чатах выбранных спектаклей теги тех, кто ещё не ответил на даты кампании. "
        "Ответы из других опросов и чатов тоже учитываются. "
        "campaign_id выбирает опрос из CONTEXT.availability_campaign.recent_blocks, chat_id — один его чат."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "ping_non_voters",
            "description": "Пинг одного чата выбранного опроса из CONTEXT.availability_campaign.recent_blocks. Требует подтверждения.",
            "parameters": {"type": "object", "properties": {
                "campaign_id": {"type": "integer", "minimum": 1, "description": "ID выбранного опроса"},
                "chat_id": {"type": "integer", "description": "ID одного чата из chats выбранного опроса"},
            }, "required": ["campaign_id", "chat_id"]},
        },
    },
    handler=_ping_non_voters_handler,
    safety_level="confirm",
    preview_builder=lambda args: {
        "title": "Напомнить неответившим в чатах спектаклей",
        "lines": [f"Опрос №{args.get('campaign_id', '—')}", f"Чат: {args.get('chat_id', '—')}"],
        "warnings": ["Напоминание уйдёт только в выбранный чат"],
    },
)


async def _update_settings_handler(db: Session, args: dict, ctx: dict) -> dict:
    from config import ADMIN_ID
    from modules.notifications.router import (
        UpdateSettingsRequest,
        update_notification_settings,
    )
    payload = {k: v for k, v in args.items() if k in {
        "poll_reminders_enabled",
        "reminder_days_before",
        "reminder_time",
    } and v is not None}
    if not payload:
        raise HTTPException(status_code=400, detail="Нечего обновлять")
    req = UpdateSettingsRequest(**payload)
    return await update_notification_settings(request=req, user_id=ADMIN_ID, db=db)


UPDATE_SETTINGS = Tool(
    name="update_settings",
    description=(
        "Обновить глобальные настройки приложения. Передавай ТОЛЬКО те поля, "
        "которые меняются. Спектакль определяется отдельно для каждого события."
    ),
    schema={
        "type": "function",
        "function": {
            "name": "update_settings",
            "description": "Изменить общие настройки автоопросов. Требует подтверждения.",
            "parameters": {
                "type": "object",
                "properties": {
                    "poll_reminders_enabled": {"type": "boolean", "description": "Вкл/выкл авто-опросы посещаемости"},
                    "reminder_days_before": {"type": "integer", "description": "За сколько дней до события создавать опрос (1-7)"},
                    "reminder_time": {"type": "string", "description": "Время создания опроса, формат HH:MM (МСК)"},
                },
                "required": [],
            },
        },
    },
    handler=_update_settings_handler,
    safety_level="confirm",
    preview_builder=lambda args: {
        "title": "Обновить настройки",
        "lines": [f"{k} → {v}" for k, v in args.items() if v is not None] or ["без изменений"],
        "warnings": ["Настройки применяются к автоопросам во всех настроенных чатах спектаклей"],
    },
)


# ----------------------- REGISTRY ----------------------- #

def _upload_afisha_handler(db: Session, args: dict, ctx: dict) -> dict:
    # Загрузка файла происходит на фронте напрямую в /api/afisha/upload.
    # Этот путь не должен вызываться через /execute.
    return {"message": "Загрузи файл через карточку выше"}


UPLOAD_AFISHA = Tool(
    name="upload_afisha",
    description="Открыть форму загрузки новой афиши на сайт foshoo-theatre.ru. "
                "Текущая афиша станет архивной. Вызывай когда пользователь просит обновить, загрузить или заменить афишу.",
    schema={
        "type": "function",
        "function": {
            "name": "upload_afisha",
            "description": "Открыть форму загрузки новой афиши на сайт.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    handler=_upload_afisha_handler,
    safety_level="confirm",
    preview_builder=lambda args: {
        "title": "Обновить афишу на сайте",
        "lines": [
            "Текущая афиша (afisha-new) станет архивной (afisha-old).",
            "Выбери файл с новой афишей — изображение или PDF.",
        ],
        "warnings": [],
    },
)


def _prepare_calendar_links(db, args, ctx):
    from modules.calendar.subscriptions import prepare_links
    return prepare_links(db, args.get('show_names'))


def _rebuild_calendar_links(db, args, ctx):
    from modules.calendar.subscriptions import rebuild_links
    if not args.get('fingerprint'):
        raise HTTPException(409, 'Запросите пересборку ссылок заново, чтобы проверить текущие составы.')
    return rebuild_links(db, args['fingerprint'], show_names=args.get('show_names'))


REBUILD_CALENDAR_LINKS = Tool(
    name='rebuild_calendar_links',
    description='Создать общую подписку на выбранные спектакли и календарные проекты (CONTEXT.calendar_projects, например Вдовы). Проектам не нужны роли или опросы. Без выбора — пересобрать реальные комбинации из составов Google Sheets.',
    schema={'type': 'function', 'function': {
        'name': 'rebuild_calendar_links',
        'description': 'Сформировать общую ссылку на заданные спектакли и календарные проекты. Без show_names — пересобрать ссылки на все реальные комбинации составов из таблицы. Требует подтверждения администратора; участникам вход не нужен.',
        'parameters': {'type': 'object', 'properties': {
            'show_names': {'type': 'array', 'items': {'type': 'string'}, 'minItems': 1, 'maxItems': 100,
                           'description': 'Названия явно выбранных спектаклей (CONTEXT.shows) и/или календарных проектов (CONTEXT.calendar_projects). Для всех реальных комбинаций из таблицы опусти параметр.'},
        }, 'required': [], 'additionalProperties': False},
    }},
    handler=_rebuild_calendar_links,
    prepare=_prepare_calendar_links,
    safety_level='confirm',
    preview_builder=lambda args: {
        'title': 'Создать общую календарную ссылку' if args.get('show_names') else 'Пересобрать общие календарные ссылки',
        'lines': [' + '.join(group['shows']) for group in args['groups']],
        'warnings': ['Любой обладатель ссылки увидит расписание выбранных спектаклей и проектов без входа.',
                     'Ссылки для прежних наборов сохранятся. Новые наборы получат новые ссылки. В чаты ничего не отправится.'],
    },
)


TOOLS: dict[str, Tool] = {
    t.name: t for t in [
        # write, требуют confirm
        ADD_EXPENSE, ADD_INCOME, CREATE_EVENT, UPDATE_EVENT, UPDATE_EVENTS,
        CREATE_ATTENDANCE_POLL, STOP_POLL, CREATE_AVAILABILITY_CAMPAIGN,
        PING_NON_VOTERS, UPDATE_SETTINGS, UPLOAD_AFISHA, REBUILD_CALENDAR_LINKS,
        # read, исполняются сразу
        SEARCH_EXPENSES, SEARCH_INCOME, GET_EVENTS_IN_RANGE, CHECK_CALENDAR_NAMES, GET_SHOW_CAST,
    ]
}


def get_tool_schemas() -> list[dict]:
    """Список tool-schemas в формате, который принимает OpenAI-совместимый API."""
    return [t.schema for t in TOOLS.values()]


def get_tool(name: str) -> Optional[Tool]:
    return TOOLS.get(name)
