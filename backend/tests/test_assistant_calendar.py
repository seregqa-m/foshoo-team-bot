"""Calendar naming in the private assistant and direct Telegram replies."""
import json
import os
import unittest
from datetime import timedelta
from unittest.mock import AsyncMock, patch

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
    from modules.assistant.services import AssistantService, CALENDAR_NAMING, GROUP_DIRECT, SYSTEM_PROMPT_TEMPLATE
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
            ctx = build_context(self.db)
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
