"""Read daily cast answers and review a locally edited repertoire draft."""
from collections import Counter
from datetime import date, datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy.orm import Session

from core.database import get_db
from core.time import local_now, as_local
from .repertoire import DraftEntry, RepertoireProblem
from .repertoire_source import get_rules
from .repertoire_search import draft_variant
from .services import match_roles, norm
from modules.attendance.roster import attendance_totals
from modules.theater.routing import show_aliases

router = APIRouter()


def daily_problem(source, rules, entries=()):
    # Monthly quantities are goals for a manual draft, not a reason to hide
    # a show or its answers. All other date/cast/time constraints still apply.
    probe = rules.model_copy(deep=True)
    fixed = Counter(e['key'] for e in source['fixed'] if e['date'].startswith(source['month']))
    for rule in probe.shows:
        rule.count = fixed[rule.key] + 1
    probe.pins = []
    return RepertoireProblem(source, probe, local_now().date(),
                             start_times={(e.day.isoformat(), e.key): e.start_time for e in entries if e.start_time})


@router.get('/repertoire/day')
def day_choices(month: str, day: date, db: Session = Depends(get_db)):
    from .repertoire_router import valid_month, snapshot
    valid_month(month)
    if day.strftime('%Y-%m') != month:
        raise HTTPException(422, 'Дата должна принадлежать выбранному месяцу')
    source = snapshot(db, month)
    rules, revision, _ = get_rules(db, month, source['shows'])
    problem = daily_problem(source, rules)
    shows = []
    slot = next((s for s in source['slots'] if s['date'] == day.isoformat()), None)
    chats = {show.name: show.telegram_chat_id for show in show_aliases(db).values()}
    pin = next((p for p in rules.pins if p.day == day), None)
    for diagnostic in problem.diagnostics:
        cell = next((d for d in diagnostic['dates'] if d['date'] == day.isoformat()), None)
        if cell is None:
            continue
        actors = {norm(a['name']): a for r in cell['roles'] for a in r['actors']}
        votes = Counter(a['vote'] for a in actors.values())
        answer_roles = [{**r, 'actors': [{**a, 'status': a['vote']} for a in r['actors']]} for r in cell['roles']]
        reason = cell['reason']
        if pin and pin.key != diagnostic['key']:
            reason = 'На эту дату закреплён другой спектакль. Сначала снимите закрепление.'
        planning_cell = next(c for c in slot['shows'] if c['key'] == diagnostic['key'])
        planning_cell = {**planning_cell, 'attendance': attendance_totals(db, chats.get(diagnostic['name']), day)}
        shows.append({**cell, 'planning_cell': planning_cell, 'key': diagnostic['key'], 'name': diagnostic['name'], 'reason': reason,
                      'covered': len(match_roles(answer_roles, ('yes',))), 'total': len(cell['roles']),
                      'votes': {'yes': votes['yes'], 'no': votes['no'], 'unknown': votes['unknown'],
                                'unanswered': votes['unanswered'], 'other': votes['unknown'] + votes['unanswered']}})
    return {'month': month, 'day': day.isoformat(), 'fingerprint': source['fingerprint'],
            'revision': revision, 'shows': shows,
            'planning_slot': {k: slot[k] for k in ('date', 'label', 'assigned_show')} if slot else None}


class DraftRequest(BaseModel):
    month: str
    entries: list[DraftEntry] = Field(max_length=31)
    expected_fingerprint: str
    expected_revision: int = Field(ge=0)

    @model_validator(mode='after')
    def unique_dates(self):
        if len({e.day for e in self.entries}) != len(self.entries):
            raise ValueError('На дату можно поставить только один спектакль')
        return self


@router.post('/repertoire/draft')
def review_draft(req: DraftRequest, db: Session = Depends(get_db)):
    from .repertoire_router import valid_month, snapshot
    valid_month(req.month)
    source = snapshot(db, req.month)
    rules, revision, _ = get_rules(db, req.month, source['shows'])
    if source['fingerprint'] != req.expected_fingerprint or revision != req.expected_revision:
        raise HTTPException(409, 'Ответы, календарь или параметры изменились. Обновите план и повторите замену.')
    from .repertoire_publication import assert_no_publication
    assert_no_publication(db, req.month)
    from .models import RepertoireAffiche
    if db.get(RepertoireAffiche, req.month):
        raise HTTPException(409, 'Афиша месяца закреплена. Сначала снимите закрепление.')
    # Local drafts may predate a calendar assignment or a move from Sheets to
    # the catalog. The calendar owns the time. Locked snapshots still go
    # through strict review_entries() so a later calendar move is reported.
    fixed = {(e['date'], e['key']) for e in source['fixed'] if e['date'].startswith(req.month)}
    aliases = show_aliases(db) if any(e.key.startswith('sheet:') for e in req.entries) else {}
    pending = []
    for entry in req.entries:
        day = entry.day.isoformat()
        show = aliases.get(norm(entry.key[6:])) if entry.key.startswith('sheet:') else None
        if (day, entry.key) in fixed or (show and (day, f'catalog:{show.id}') in fixed):
            continue
        pending.append(entry)
    return {**review_entries(source, rules, pending), 'fingerprint': source['fingerprint'], 'revision': revision}


def review_entries(source, rules, entries):
    month = source['month']
    probe = daily_problem(source, rules, entries)
    pairs = {(e.day.isoformat(), e.key) for e in entries}
    fixed = {(e['date'], e['key']) for e in source['fixed'] if e['date'].startswith(month)}
    if any((p.day.isoformat(), p.key) not in pairs | fixed for p in rules.pins):
        raise HTTPException(409, 'Замена меняет закреплённые даты. Сначала снимите соответствующее закрепление.')
    selected = []
    for entry in sorted(entries, key=lambda e: e.day):
        day = entry.day.isoformat()
        if entry.day.strftime('%Y-%m') != month:
            raise HTTPException(422, 'Все даты должны принадлежать выбранному месяцу')
        if (day, entry.key) in fixed:
            existing = next(e for e in source['fixed'] if (e['date'], e['key']) == (day, entry.key))
            existing_time = as_local(datetime.fromisoformat(existing['start_time'])).strftime('%H:%M') if existing.get('start_time') else None
            if entry.start_time and entry.start_time != existing_time:
                raise HTTPException(409, f'{day}: показ уже внесён в календарь. Измените его время в основном календаре.')
            # A draft show may have been assigned since the previous review.
            # Keep it once as a fixed event instead of losing the rest of the draft.
            continue
        cell = probe.options.get(day, {}).get(entry.key)
        if cell is None:
            reason = next((d['reason'] for show in probe.diagnostics if show['key'] == entry.key
                           for d in show['dates'] if d['date'] == day), None)
            raise HTTPException(409, f'{day}: {reason or "спектакль недоступен"}')
        selected.append((day, entry.key, cell))
    problem = RepertoireProblem(source, rules, local_now().date())
    result = draft_variant(problem, selected)
    if result['status'] == 'invalid':
        raise HTTPException(409, 'С этими датами не собирается состав без запрещённой нагрузки. Выберите другой спектакль или измените правило нагрузки.')
    return result
