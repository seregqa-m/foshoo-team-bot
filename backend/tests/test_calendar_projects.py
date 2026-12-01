"""Calendar-only projects share subscriptions, never casts, polls or affiche slots."""
import copy
import os
import unittest
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

with patch.dict(os.environ, {'BOT_TOKEN': '123456:offline-test-token', 'DATABASE_URL': 'sqlite://'}, clear=True), patch('dotenv.load_dotenv'):
    import main
    from core.database import Base
    from core.time import local_now
    from modules.admin.services import bootstrap_superadmin
    from modules.assistant.context import build_context
    from modules.assistant.services import AssistantService
    from modules.calendar import subscriptions as sub
    from modules.calendar.classification import classify_event, is_rehearsal
    from modules.calendar.models import CalendarEvent, CalendarSubscription
    from modules.calendar.router import get_events
    from modules.calendar.watcher import naming_problem
    from modules.planning.repertoire_source import load_snapshot
    from modules.polling.delivery import publish_event
    from modules.polling.models import Poll
    from modules.theater.models import TheaterShow, TheaterShowAlias
    from modules.theater.routing import campaign_destinations, select_event_show, show_aliases
    from modules.theater.services import import_shows, set_show
from fastapi import HTTPException
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool


class CalendarProjectTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)
        bootstrap_superadmin(self.db, 42)
        import_shows(self.db, 42, ['Урод'])
        import_shows(self.db, 42, ['Вдовы'], calendar_only=True)
        self.show = self.db.query(TheaterShow).filter_by(name='Урод').one()
        self.project = self.db.query(TheaterShow).filter_by(name='Вдовы').one()
        self.day = local_now().replace(hour=19, minute=0, second=0, microsecond=0) + timedelta(days=2)

    def event(self, title, **kwargs):
        event = CalendarEvent(title=title, start_time=self.day, end_time=self.day + timedelta(hours=2), **kwargs)
        self.db.add(event)
        self.db.commit()
        return event

    def links(self, names):
        plan = sub.selected_plan(self.db, names)
        return sub.rebuild_links(self.db, plan['fingerprint'], show_names=names, base_url='https://example.org')

    def test_explicit_project_subscription_preserves_old_links_and_follows_calendar(self):
        self.event('Урод [Реп]')
        project_event = self.event('ВДОВЫ')
        self.event('Вдовы', is_cancelled=True)
        self.event('Вдова')
        with patch.object(sub, 'read_roster', side_effect=AssertionError('No Sheets for explicit selection')):
            old = self.links(['Урод'])['calendar_links'][0]
            mixed = self.links(['Урод', 'Вдовы'])['calendar_links'][0]
            solo = self.links(['вдовы'])['calendar_links'][0]
            self.assertEqual(self.links(['Вдовы', 'Урод'])['calendar_links'][0], mixed)
            self.assertEqual(self.links(['Урод'])['calendar_links'][0], old)
        self.assertEqual(sub.build_feed(self.db, self.db.get(CalendarSubscription, old['id'])).count('BEGIN:VEVENT'), 1)
        self.assertEqual(sub.build_feed(self.db, self.db.get(CalendarSubscription, mixed['id'])).count('BEGIN:VEVENT'), 2)
        row = self.db.get(CalendarSubscription, solo['id'])
        original = sub.build_feed(self.db, row)
        self.assertEqual(original.count('BEGIN:VEVENT'), 1)
        project_event.start_time += timedelta(days=1)
        project_event.end_time += timedelta(days=1)
        self.db.commit()
        moved = sub.build_feed(self.db, row)
        self.assertNotEqual(original, moved)
        self.assertIn(f'UID:calendar-event-{project_event.id}@foshoo', moved)
        project_event.is_cancelled = True
        self.db.commit()
        self.assertNotIn('BEGIN:VEVENT', sub.build_feed(self.db, row))

    async def test_assistant_confirmation_accepts_mixed_selection_without_roles(self):
        service = AssistantService(self.db)
        service.llm = AsyncMock()
        service.llm.chat.return_value = SimpleNamespace(input_tokens=0, output_tokens=0, text='', tool_calls=[
            SimpleNamespace(name='rebuild_calendar_links', arguments={'show_names': ['Урод', 'Вдовы']}, id='call1')])
        with patch('modules.assistant.services._build_system_prompt', return_value='test'), \
                patch.object(sub, 'public_base_url', return_value='https://example.org'), \
                patch.object(sub, 'read_roster', side_effect=AssertionError('No roles required')):
            prepared = await service.chat(user_id=42, message='Сделай календарь Урод + Вдовы', is_admin=True)
            self.assertIsNotNone(prepared.pending_action)
            self.assertEqual(self.db.query(CalendarSubscription).count(), 0)
            token = prepared.pending_action.action_token
            result = await service.execute_pending(user_id=42, action_token=token, is_admin=True)
            self.assertEqual(set(result['result']['calendar_links'][0]['show_ids']), {self.show.id, self.project.id})
            await service.execute_pending(user_id=42, action_token=token, is_admin=True)
            self.assertEqual(self.db.query(CalendarSubscription).count(), 1)

    def test_context_exposes_projects_separately_from_poll_shows(self):
        with patch('modules.assistant.context._sheets_client', return_value=None):
            context = build_context(self.db, user_id=42)
        self.assertEqual(context['shows'], ['Урод'])
        self.assertEqual(context['calendar_projects'], ['Вдовы'])

    def test_legacy_tags_stay_projects_and_watcher_requests_canonical_name(self):
        aliases = show_aliases(self.db)
        for title in ('Вдовы', 'ВДОВЫ', 'Вдовы [Реп]', 'Репетиция [Вдовы]', 'Вдовы [Спект]'):
            with self.subTest(title=title):
                self.assertEqual(classify_event(title, aliases)['event_type'], 'project')
                self.assertFalse(is_rehearsal(title, aliases))
        self.assertIsNone(naming_problem('ВДОВЫ', aliases))
        self.assertIn('«Вдовы»', naming_problem('Вдовы [Реп]', aliases))
        self.assertIsNone(classify_event('Вдова', aliases)['event_type'])
        self.event('Вдовы')
        result = get_events(db=self.db)['events'][0]
        self.assertEqual(result['event_type'], 'project')
        self.assertEqual(result['show_id'], self.project.id)
        self.assertIsNone(result['color_group_id'])

    async def test_projects_cannot_be_polled_even_with_legacy_tag_or_manual_selection(self):
        bot = AsyncMock()
        event = self.event('Вдовы [Реп]')
        with self.assertRaises(HTTPException):
            await publish_event(self.db, bot, event, 42, show_id=self.show.id)
        with self.assertRaises(HTTPException):
            campaign_destinations(self.db, ['Вдовы'])
        regular = self.event('Новая репетиция [Реп]')
        with self.assertRaises(HTTPException):
            select_event_show(self.db, regular, self.project.id)
        self.assertEqual(self.db.query(Poll).count(), 0)
        bot.send_poll.assert_not_called()
        from modules.availability.router import get_next_month_events
        self.assertEqual([e['id'] for e in get_next_month_events(self.db, self.day.strftime('%Y-%m'))['events']], [regular.id])

    def test_planning_excludes_project_but_preserves_its_time_conflict(self):
        event = self.event('Вдовы [Реп]')
        client = MagicMock(spreadsheet_id='projects-test')
        source = {'casts': [['Спектакль', 'Роль', 'Актёр'], ['Урод', 'Летте', 'Анна'],
                            ['Вдовы', 'Участник', 'Анна']],
                  'schedule': [['Актёр'], [''], ['Анна']]}
        client.get_planning_data.side_effect = lambda: copy.deepcopy(source)
        client.get_actor_mapping.return_value = {'anna': 'Анна'}
        result = load_snapshot(self.db, client, self.day.strftime('%Y-%m'), fresh=True)
        self.assertEqual([s['name'] for s in result['shows']], ['Урод'])
        self.assertEqual(result['fixed'], [])
        slot = next(s for s in result['slots'] if s['date'] == self.day.date().isoformat())
        self.assertEqual([e['event_id'] for e in slot['calendar_events']], [event.id])
        self.assertEqual(slot['shows'][0]['rehearsals'], [])
        self.assertEqual(slot['blocked'], '')  # Time intersection, not a whole-day show.
        plan = sub.combination_plan(self.db, {**source, 'troupe': [['Имя'], ['Анна']]})
        self.assertEqual(plan['groups'][0]['show_ids'], [self.show.id])

    def test_background_schedule_sync_does_not_add_project_columns(self):
        self.event('Вдовы')
        self.event('Вдовы [Реп]')
        with patch('config.GOOGLE_SHEETS_ID', 'test'), patch('main.os.path.exists', return_value=True), \
                patch('sheets_client.SheetsClient') as factory:
            factory.return_value.get_show_names.return_value = ['Урод']
            main._ensure_schedule_columns(self.db)
            factory.return_value.ensure_schedule_columns.assert_not_called()
            self.event('Урод [Реп]')
            main._ensure_schedule_columns(self.db)
            entries = factory.return_value.ensure_schedule_columns.call_args.args[0]
            self.assertEqual([title for _, title in entries], ['Урод [Реп]'])

    def test_import_and_rename_preserve_type_and_subscription_identity(self):
        link = self.links(['Вдовы'])['calendar_links'][0]
        self.assertEqual(import_shows(self.db, 42, ['Вдовы']), 0)
        with self.assertRaises(HTTPException):
            set_show(self.db, 42, self.project.id, 'Вдовы', -1001, 0)
        updated = set_show(self.db, 42, self.project.id, 'Вдовы — проект', None, 0)
        self.assertTrue(updated.calendar_only)
        self.assertEqual(self.links(['Вдовы'])['calendar_links'][0]['url'], link['url'])
        self.assertEqual(self.links(['Вдовы — проект'])['calendar_links'][0]['url'], link['url'])

    def test_old_manual_poll_destination_does_not_override_project_subscription(self):
        event = self.event('Вдовы [Реп]', poll_show_id=self.show.id, poll_show_title='Вдовы [Реп]')
        project_link = self.links(['Вдовы'])['calendar_links'][0]
        show_link = self.links(['Урод'])['calendar_links'][0]
        self.assertIn('BEGIN:VEVENT', sub.build_feed(self.db, self.db.get(CalendarSubscription, project_link['id'])))
        self.assertNotIn('BEGIN:VEVENT', sub.build_feed(self.db, self.db.get(CalendarSubscription, show_link['id'])))
        result = get_events(db=self.db)['events'][0]
        self.assertEqual(result['show_name'], 'Вдовы')
        self.assertIsNone(result['poll_show_name'])
        self.assertEqual(event.poll_show_id, self.show.id)  # Historical publication choice survives.


class CalendarProjectMigrationTests(unittest.TestCase):
    def test_legacy_migration_registers_widows_once_and_preserves_existing_show(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO theater_shows (name, normalized_name, revision) VALUES ('Урод', 'урод', 7)"))
            conn.execute(text('ALTER TABLE theater_shows DROP COLUMN calendar_only'))
        with patch('main.engine', engine):
            main.run_migrations()
            with Session(engine) as db:
                project = db.query(TheaterShow).filter_by(name='Вдовы').one()
                self.assertTrue(project.calendar_only)
                self.assertIsNone(project.telegram_chat_id)
                project.name, project.normalized_name = 'Вдовы — проект', 'вдовы — проект'
                db.commit()
            main.run_migrations()
        with Session(engine) as db:
            self.assertEqual(db.query(TheaterShow).count(), 2)
            show = db.query(TheaterShow).filter_by(name='Урод').one()
            self.assertFalse(show.calendar_only)
            self.assertEqual(show.revision, 7)

    def test_legacy_migration_never_repurposes_an_existing_alias(self):
        engine = create_engine('sqlite://')
        self.addCleanup(engine.dispose)
        Base.metadata.create_all(engine)
        with Session(engine) as db:
            show = TheaterShow(name='Другой спектакль', normalized_name='другой спектакль')
            db.add(show)
            db.flush()
            db.add(TheaterShowAlias(normalized_name='вдовы', show_id=show.id))
            db.commit()
        with engine.begin() as conn:
            conn.execute(text('ALTER TABLE theater_shows DROP COLUMN calendar_only'))
        with patch('main.engine', engine):
            main.run_migrations()
        with Session(engine) as db:
            self.assertEqual(db.query(TheaterShow).count(), 1)
            self.assertFalse(db.query(TheaterShow).one().calendar_only)
