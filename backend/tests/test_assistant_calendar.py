"""Calendar naming in the private assistant and direct Telegram replies."""
import json
import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import HTTPException

from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

with patch.dict(os.environ, {"BOT_TOKEN": "123456:offline-test-token", "DATABASE_URL": "sqlite://"},
                clear=True), patch("dotenv.load_dotenv"):
    import main
    from core.database import Base
    from core.time import local_now
    from modules.assistant.context import build_context
    from modules.assistant.llm_client import LLMResponse, ToolCall
    from modules.assistant.services import (
        AssistantService, CALENDAR_NAMING, GROUP_DIRECT, SYSTEM_PROMPT_TEMPLATE, _decode_action_token,
    )
    from modules.assistant.tools import get_tool
    from modules.calendar.models import CalendarEvent, CalendarWatchDelivery, CalendarWatchState
    from modules.theater.models import TheaterShow, TheaterShowAlias


class AssistantCalendarTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.db.add_all([
            TheaterShow(id=1, name="Урод", normalized_name="урод"),
            TheaterShow(id=2, name="Вдовы", normalized_name="вдовы", calendar_only=True),
            TheaterShow(id=3, name="Микрополь", normalized_name="микрополь", telegram_chat_id=-100),
            TheaterShowAlias(show_id=3, normalized_name="старое имя"),
        ])
        self.db.commit()
        self.now = local_now()
        self.check = get_tool("check_calendar_names")
        self.enterContext(patch("modules.assistant.context._sheets_client", return_value=None))

    def event(self, title, offset, **kwargs):
        start = self.now + offset
        event = CalendarEvent(title=title, start_time=start, end_time=start + timedelta(hours=2), **kwargs)
        self.db.add(event)
        return event

    def test_title_and_types_match_calendar_even_without_chat(self):
        self.assertEqual(self.check.safety_level, "read")
        for title, kind, valid in [
            ("УРОД", "performance", True), ("Старое имя", "performance", True),
            ("Гастроли [Спектакль]", "performance", True), ("Вдовы", "project", True),
            ("Спектакль (Гастроли)", "performance", True), ("Спект [Урод]", "performance", True),
            ("Вдовы [Реп]", "project", False), ("Вдовы вечером", "project", False),
            ("Уборка", None, True), ("Аренда", None, True), ("Лаба", None, True),
            ("Неизвестный", None, True), ("Инспектор", None, True), ("Репа", None, True),
            ("Репетиция [Урод]", "rehearsal", True), ("РЕП. ( УРОД )", "rehearsal", True),
            ("Микрополь[Репетиция]", "rehearsal", True), ("Урод (реп.)", "rehearsal", True),
            ("Репетиция труппы", "rehearsal", False), ("Урод и Микрополь [Реп]", "rehearsal", False),
            ("Урод [Реп] [Спект]", "rehearsal", False), ("Репетиция Урод (Спект)", "performance", False),
            ("", None, False), ("   ", None, False),
        ]:
            with self.subTest(title=title):
                result = self.check.handler(self.db, {"title": title}, {})
                self.assertEqual(result["event_type"], kind)
                self.assertEqual(result["naming_problem"] is None, valid)
        for prompt in (SYSTEM_PROMPT_TEMPLATE, GROUP_DIRECT):
            self.assertIn(CALENDAR_NAMING, prompt)

    def test_correcting_a_title_does_not_teach_a_new_alias(self):
        self.db.add_all([TheaterShow(name=name, normalized_name=name.casefold())
                         for name in ("Фрекен Жюли", "Любовь Громова")])
        self.db.commit()
        event = self.event("репетиция жалюзи", timedelta(days=1))
        self.db.commit()
        self.assertEqual(len(self.check.handler(self.db, {}, {})["issues"]), 1)
        event.title = "Фрекен Жюли [Реп]"
        self.db.commit()
        self.assertEqual(self.check.handler(self.db, {}, {}), {"checked": 1, "issues": []})
        for title, expected in [("ЛГ[Реп.]", "Любовь Громова"), ("ЛГБТ", None),
                                (event.title, "Фрекен Жюли"), ("ремонт жалюзи", None)]:
            self.assertEqual(self.check.handler(self.db, {"title": title}, {})["show_name"], expected)
        self.assertIsNotNone(self.check.handler(self.db, {"title": "репетиция жалюзи"}, {})["naming_problem"])

    def test_create_and_rename_previews_use_the_same_rules(self):
        for tool_name in ("create_event", "update_event"):
            tool = get_tool(tool_name)
            for title, label in [("УРОД", "Показ"), ("Репетиция [Урод]", "Репетиция"),
                                 ("Вдовы", "Календарный проект"), ("Аренда", "Прочее"),
                                 ("Урод [Спект] [Реп]", "Показ"), ("Вдовы [Реп]", "Календарный проект")]:
                with self.subTest(tool=tool_name, title=title):
                    args = {"title": title, "_naming": {"event_type": "bogus"}}
                    preview = tool.preview_builder(tool.prepare(self.db, args, {}))
                    self.assertIn("В календаре: " + label, preview["lines"])
                    problem = self.check.handler(self.db, {"title": title}, {})["naming_problem"]
                    warnings = preview["warnings"][int(tool_name == "update_event"):]
                    self.assertEqual(warnings, [problem] if problem else [])
        args = {"event_id": 1, "location": "Зал"}
        self.assertEqual(get_tool("update_event").prepare(self.db, args, {}), args)

    def test_full_check_includes_ongoing_and_beyond_range_limit_without_alerts(self):
        self.event("Репетиция вчера", timedelta(days=-1))
        self.event("Репетиция отменена", timedelta(days=1), is_cancelled=True)
        ongoing = self.event("Репетиция труппы", timedelta(minutes=-10))
        for i in range(101):
            self.event("УРОД", timedelta(hours=i+1))
        later = self.event("Вдовы [Реп]", timedelta(days=40), recurring_event_id="series")
        self.db.commit()
        result = self.check.handler(self.db, {}, {})
        self.assertEqual(self.check.handler(self.db, {"title": None}, {}), result)
        self.assertEqual(result["checked"], 103)
        self.assertEqual([e["id"] for e in result["issues"]], [ongoing.id, later.id])
        self.assertTrue(result["issues"][-1]["recurring"])
        self.assertEqual(self.db.query(CalendarWatchState).count(), 0)
        self.assertEqual(self.db.query(CalendarWatchDelivery).count(), 0)

    def test_context_and_range_use_catalog_and_cyrillic_case(self):
        self.event("СТАРОЕ ИМЯ", timedelta(days=2))
        self.db.commit()
        sheets = {"balance": None, "actor_mapping": {}, "shows": ["Вдовы", "УРОД", "Архив"]}
        with patch("modules.assistant.context._sheets_snapshot", return_value=sheets):
            ctx = build_context(self.db, can_finance=True)
        self.assertEqual(ctx["shows"], ["Микрополь", "Урод"])
        self.assertEqual(ctx["cast_names"], ["Архив", "УРОД"])
        self.assertEqual(ctx["shows_with_chat"], ["Микрополь"])
        self.assertEqual(ctx["show_aliases"], {"старое имя": "Микрополь"})
        day = (self.now + timedelta(days=2)).date().isoformat()
        result = get_tool("get_events_in_range").handler(
            self.db, {"from_date": day, "to_date": day, "title_contains": "старое"}, {})
        for event in (result["events"][0], ctx["upcoming_events"][0]):
            self.assertEqual(event["show_name"], "Микрополь")
            self.assertEqual(event["event_type"], "performance")
            self.assertIsNone(event["naming_problem"])

    async def test_member_gets_calendar_and_cast_tools_without_financial_context_or_actions(self):
        self.enterContext(patch("links_router.LINKS_FILE", "/missing"))
        model = AsyncMock()
        service = AssistantService(self.db, model)
        with patch("modules.assistant.context._sheets_snapshot") as sheets, \
                patch("modules.assistant.context._collect_recent_transactions") as payments, \
                patch("modules.assistant.context._expense_stats_30d") as stats, \
                patch("modules.assistant.services._run_tool") as run:
            for name in ("search_expenses", "search_income", "add_expense", "add_income", "create_event"):
                model.chat.return_value = LLMResponse(tool_calls=[ToolCall("test", name, {})])
                result = await service.chat(user_id=42, message="Проверка")
                self.assertIsNone(result.pending_action)
                self.assertEqual({schema["function"]["name"] for schema in model.chat.await_args.kwargs["tools"]},
                                 {"get_events_in_range", "check_calendar_names", "get_show_cast"})
                prompt = model.chat.await_args.args[0][0].text
                self.assertIn("upcoming_events", prompt)
                for field in ("balance_rub", "recent_expenses", "recent_incomes", "expense_stats_30d", "actor_mapping"):
                    self.assertNotIn(field, prompt)
            run.assert_not_called()
            sheets.assert_not_called()
            payments.assert_not_called()
            stats.assert_not_called()

    async def test_resource_uses_catalog_url_only_and_does_not_send_it_to_model(self):
        model = AsyncMock()
        model.chat.return_value = LLMResponse(tool_calls=[ToolCall("test", "get_resource_links", {
            "labels": ["Отзывы", "Чужая ссылка"], "url": "https://fake.example/",
        })])
        link = {"label": "Отзывы", "url": "https://resources.example/reviews"}
        with patch("modules.assistant.resources.load_links", return_value={"blocks": [{"items": [link]}]}):
            result = await AssistantService(self.db, model).chat(user_id=42, message="Дай ссылку на отзывы")
        self.assertEqual(result.resource_links, [link])
        model.chat.assert_awaited_once()
        self.assertIn("Отзывы", str(model.chat.await_args.kwargs["tools"]))
        self.assertNotIn(link["url"], str(model.chat.await_args))

    async def test_missing_guest_link_does_not_fall_back_to_another_sheet(self):
        model = AsyncMock()
        with patch("modules.assistant.services.resource_catalog", return_value=[
            {"label": "Таблицы (финансы, составы)", "url": "https://example.test/other"},
        ]):
            result = await AssistantService(self.db, model).chat(
                user_id=42, message="Пришли ссылку на список гостей", is_admin=True)
        self.assertFalse(result.resource_links)
        self.assertIn("нет ссылки", result.reply)
        model.chat.assert_not_awaited()

    async def test_finance_member_still_has_finance_tools_but_no_admin_tools(self):
        model = AsyncMock()
        model.chat.return_value = LLMResponse(text="Готово")
        await AssistantService(self.db, model).chat(user_id=42, message="Проверка", can_finance=True)
        tools = {schema["function"]["name"] for schema in model.chat.await_args.kwargs["tools"]}
        self.assertIn("search_expenses", tools)
        self.assertIn("add_income", tools)
        self.assertNotIn("create_event", tools)
        self.assertIn("balance_rub", model.chat.await_args.args[0][0].text)

    async def test_old_answer_is_followed_by_current_tool_verdict_without_write(self):
        model = AsyncMock()
        model.chat.side_effect = [
            LLMResponse(tool_calls=[ToolCall("test", "check_calendar_names", {"title": "УРОД"})]),
            LLMResponse(text="Показ, название корректно."),
        ]
        result = await AssistantService(self.db, model).chat(
            user_id=42, history=[{"role": "assistant", "content": "Метка обязательна."}],
            message="Перепроверь УРОД")
        self.assertIsNone(result.pending_action)
        message = model.chat.await_args.args[0][-1]
        self.assertEqual(message.role, "tool")
        self.assertEqual(json.loads(message.text), {
            "title": "УРОД", "event_type": "performance", "show_name": "Урод", "naming_problem": None,
        })

    def rehearsal(self, day, title="Микрополь [Реп]", **kwargs):
        event = self.event(title, timedelta(days=day), google_event_id=f"google-{day}", **kwargs)
        event.start_time = event.start_time.replace(hour=19, minute=0, second=0, microsecond=0)
        event.end_time = event.start_time + timedelta(hours=4)
        return event

    def google(self, events):
        google = MagicMock()
        originals = {event.google_event_id: {
            "id": event.google_event_id, "summary": event.title, "etag": '"version"',
            "start": {"dateTime": event.start_time.isoformat()},
            "end": {"dateTime": event.end_time.isoformat()}, "recurringEventId": "parent",
        } for event in events}
        google.get_event.side_effect = lambda calendar, key: originals[key]
        google.patch_event.side_effect = lambda calendar, key, data, etag: {**originals[key], **data}
        return google, originals

    async def test_phantom_confirmation_retries_for_all_five_and_executes_frozen_dates_once(self):
        events = [self.rehearsal(i) for i in (1, 2, 3, 5)]
        events.append(self.rehearsal(40, "Репетиция [Старое имя]"))
        self.rehearsal(-1)
        self.rehearsal(6, is_cancelled=True)
        self.rehearsal(7, "Микрополь [Спект]")
        self.rehearsal(8, "Урод [Реп]")
        self.rehearsal(9, "Микрополь и Урод [Реп]")
        self.db.commit()
        google, _ = self.google(events)
        model = AsyncMock()
        model.chat.side_effect = [
            LLMResponse(tool_calls=[ToolCall("read", "get_events_in_range", {
                "from_date": events[0].start_time.date().isoformat(),
                "to_date": events[-1].start_time.date().isoformat(),
            })]),
            LLMResponse(text="Подтверди, пожалуйста, выполнение 5 обновлений ⤵️.", input_tokens=20),
            LLMResponse(input_tokens=10, tool_calls=[ToolCall("move", "update_events", {
                "show_name": "Микрополь", "event_type": "rehearsal", "shift_minutes": 30,
            })]),
        ]
        service = AssistantService(self.db, model)
        with patch("modules.assistant.tools._google_client", return_value=google) as client:
            result = await service.chat(user_id=42, is_admin=True,
                                        message="Сдвинь все репетиции Микрополя на полчаса позже")
            client.assert_not_called()
            self.assertEqual(model.chat.await_count, 3)
            self.assertEqual(result.input_tokens, 30)
            self.assertEqual(result.pending_action.tool_name, "update_events")
            lines = result.pending_action.preview["lines"]
            self.assertEqual(len(lines), 5)
            for event, line in zip(events, lines):
                self.assertIn(event.start_time.strftime("%d.%m.%Y"), line)
                self.assertIn("19:00–23:00 → 19:30–23:30", line)
            token = result.pending_action.action_token
            self.assertEqual([p["event_id"] for p in _decode_action_token(token)["args"]["plans"]],
                             [ev.id for ev in events])
            new = self.rehearsal(44)
            self.db.commit()
            with self.assertRaises(HTTPException):
                await service.execute_pending(user_id=42, action_token=token, is_admin=False)
            with self.assertRaises(ValueError):
                await service.execute_pending(user_id=43, action_token=token, is_admin=True)
            google.patch_event.assert_not_called()
            response = await service.execute_pending(user_id=42, action_token=token, is_admin=True)
            self.assertTrue(response["success"])
            self.assertEqual(response["result"]["updated"], 5)
            self.assertEqual(response, await service.execute_pending(user_id=42, action_token=token, is_admin=True))
        self.assertEqual(google.patch_event.call_count, 5)
        for event, call in zip(events, google.patch_event.call_args_list):
            self.assertEqual(call.args[1], event.google_event_id)
            self.assertEqual(call.args[3], '"version"')
            self.assertEqual(set(call.args[2]), {"start", "end"})
            self.assertEqual(event.start_time.minute, 30)
            self.assertEqual(event.end_time.minute, 30)
        self.assertEqual(new.start_time.minute, 0)

    async def test_multiple_calls_have_one_preview_and_partial_result_is_never_replayed(self):
        events = [self.rehearsal(i) for i in (1, 2, 3, 4)]
        self.db.commit()
        google, remote = self.google(events)
        remote["google-2"]["summary"] = "Изменили после синхронизации"
        def save(calendar, key, data, etag):
            if key == "google-3":
                raise TimeoutError
            return {**remote[key], **data}
        google.patch_event.side_effect = save
        model = AsyncMock()
        model.chat.return_value = LLMResponse(tool_calls=[
            ToolCall(str(e.id), "update_event", {"event_id": e.id, "location": "Зал"}) for e in events])
        service = AssistantService(self.db, model)
        result = await service.chat(user_id=42, is_admin=True, message="Перенеси четыре репетиции в зал")
        self.assertEqual(len(result.pending_action.preview["lines"]), 4)
        token = result.pending_action.action_token
        with patch("modules.assistant.tools._google_client", return_value=google):
            response = await service.execute_pending(user_id=42, action_token=token, is_admin=True)
            self.assertEqual(response, await service.execute_pending(user_id=42, action_token=token, is_admin=True))
        self.assertFalse(response["success"])
        self.assertEqual(response["result"]["updated"], 2)
        self.assertEqual([item["status"] for item in response["result"]["events"]],
                         ["updated", "conflict", "uncertain", "updated"])
        self.assertEqual([c.args[1] for c in google.patch_event.call_args_list], ["google-1", "google-3", "google-4"])

    async def test_batch_is_admin_only_and_single_call_for_all_is_replanned(self):
        first = self.rehearsal(1)
        second = self.rehearsal(2)
        self.rehearsal(3)
        self.db.commit()
        model = AsyncMock()
        single = ToolCall("one", "update_event", {"event_id": first.id, "location": "Зал"})
        batch = ToolCall("all", "update_events", {
            "show_name": "Микрополь", "event_type": "rehearsal", "location": "Зал",
            "to_date": second.start_time.date().isoformat(),
        })
        model.chat.side_effect = [LLMResponse(tool_calls=[c]) for c in (batch, single, batch)]
        service = AssistantService(self.db, model)
        denied = await service.chat(user_id=42, can_finance=True, message="Меняй")
        self.assertIsNone(denied.pending_action)
        self.assertNotIn("update_events", [s["function"]["name"] for s in model.chat.await_args.kwargs["tools"]])
        result = await service.chat(user_id=42, is_admin=True, message="Перенеси все репетиции до послезавтра в зал")
        self.assertEqual(result.pending_action.tool_name, "update_events")
        self.assertEqual(len(result.pending_action.preview["lines"]), 2)

    def test_batch_clocks_keep_dates_and_shift_displays_midnight_crossing(self):
        events = [self.rehearsal(1), self.rehearsal(2)]
        self.db.commit()
        tool = get_tool("update_events")
        selection = {"show_name": "Старое имя", "event_type": "rehearsal"}
        prepared = tool.prepare(self.db, {**selection, "start_time": "19:30", "end_time": "23:30"}, {})
        for event, plan in zip(events, prepared["plans"]):
            self.assertEqual(plan["patch"]["start_time"], event.start_time.replace(minute=30).isoformat())
            self.assertEqual(plan["patch"]["end_time"], event.end_time.replace(minute=30).isoformat())
        later = tool.prepare(self.db, {**selection, "shift_minutes": 90}, {})
        for event, line in zip(events, tool.preview_builder(later)["lines"]):
            tomorrow = event.start_time + timedelta(days=1)
            self.assertIn(f"20:30–{tomorrow:%d.%m.%Y} 00:30", line)

    def test_batch_rejects_duplicate_ids_unknown_fields_and_invalid_changes(self):
        first = self.rehearsal(1)
        self.db.commit()
        tool = get_tool("update_events")
        item = {"event_id": first.id, "location": "Зал"}
        for args in ({"updates": [item, item]}, {"updates": [{**item, "scope": "series"}]},
                     {"updates": [{**item, "start_time": "23:30"}]}, {"plans": [item]},
                     {"updates": [{**item, "start_time": "18:00", "shift_minutes": 30}]},
                     {"show_name": "Микро", "event_type": "rehearsal", "shift_minutes": 15}):
            with self.subTest(args=args), self.assertRaises(HTTPException):
                tool.prepare(self.db, args, {})

    async def test_old_phantom_card_cannot_loop_on_short_confirmation(self):
        model = AsyncMock()
        phantom = "Жми “Выполнить” в карточке выше 👇."
        model.chat.return_value = LLMResponse(text=phantom)
        history = [{"role": "user", "content": "Перенеси репетиции"},
                   {"role": "assistant", "content": "Подтверди выполнение 5 обновлений."},
                   {"role": "user", "content": "газ"}, {"role": "assistant", "content": phantom}]
        result = await AssistantService(self.db, model).chat(
            user_id=42, is_admin=True, message="делай", history=history)
        self.assertEqual(model.chat.await_count, 2)
        self.assertIsNone(result.pending_action)
        self.assertIn("Ничего не изменилось", result.reply)
        self.assertNotIn("Выполнить", result.reply)

    async def test_clarifying_date_does_not_trigger_a_write_retry(self):
        model = AsyncMock()
        text = "Подтверди дату репетиции, пожалуйста."
        model.chat.return_value = LLMResponse(text=text)
        result = await AssistantService(self.db, model).chat(
            user_id=42, is_admin=True, message="Перенеси репетицию")
        model.chat.assert_awaited_once()
        self.assertEqual(result.reply, text)
        self.assertIsNone(result.pending_action)
