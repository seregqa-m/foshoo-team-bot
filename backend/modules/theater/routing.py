"""Destinations come only from the superadmin's show–chat table."""
import re
from fastapi import HTTPException
from modules.calendar.classification import SHOW_ALIASES, event_name_text
from .models import TheaterShow, TheaterShowAlias
from .services import normalize_name


def show_aliases(db):
    shows = {s.id: s for s in db.query(TheaterShow).all()}
    aliases = {normalize_name(s.name): s for s in shows.values()}
    aliases.update({a.normalized_name: shows[a.show_id] for a in db.query(TheaterShowAlias).all() if a.show_id in shows})
    for short, full in SHOW_ALIASES.items():
        if normalize_name(full) in aliases:
            aliases[normalize_name(short)] = aliases[normalize_name(full)]
    return aliases


def match_show(title, aliases, *, exact=False):
    """Resolve a unique catalog show using an already loaded alias map."""
    key = normalize_name(title)
    if key in aliases:
        return aliases[key]
    if not exact:
        key = event_name_text(title)
        matches = {s.id: s for alias, s in aliases.items()
                   if re.search(r'(?<!\w)' + re.escape(alias) + r'(?!\w)', key)}
        if len(matches) == 1:
            return next(iter(matches.values()))
    return None


def resolve_show(db, title, *, exact=False):
    show = match_show(title, show_aliases(db), exact=exact)
    if show:
        return show
    raise HTTPException(409, f'Укажите спектакль из «Спектакли и чаты» в названии события: {title}')


def event_destination(db, event):
    try:
        show = saved_event_show(db, event) or resolve_show(db, event.title)
    except HTTPException as exc:
        raise ShowSelectionRequired() from exc
    require_poll_show(show)
    if not show.telegram_chat_id:
        raise HTTPException(409, f'Для «{show.name}» не указан ID чата в настройках')
    return show


class ShowSelectionRequired(HTTPException):
    def __init__(self):
        super().__init__(409, 'Не удалось определить спектакль. Выберите его для этой репетиции.')


def saved_event_show(db, event):
    # A renamed calendar event must be resolved again, not sent to an old show.
    if event.poll_show_id and event.poll_show_title == event.title:
        return db.get(TheaterShow, event.poll_show_id)
    return None


def select_event_show(db, event, show_id):
    show = db.get(TheaterShow, show_id)
    if not show:
        raise ShowSelectionRequired()
    require_poll_show(show)
    try:
        current = saved_event_show(db, event) or resolve_show(db, event.title)
    except HTTPException:
        current = None
    if current and current.id != show.id:
        raise HTTPException(409, f'Для репетиции уже определён спектакль «{current.name}». Обновите календарь.')
    if not show.telegram_chat_id:
        raise HTTPException(409, f'Для «{show.name}» не указан ID чата в настройках «Спектакли и чаты»')
    event.poll_show_id = show.id
    event.poll_show_title = event.title
    db.commit()


def campaign_destinations(db, names):
    destinations = {}
    for name in names:
        show = resolve_show(db, name, exact=True)
        require_poll_show(show)
        if not show.telegram_chat_id:
            raise HTTPException(409, f'Для «{show.name}» не указан ID чата в настройках')
        destinations.setdefault(show.telegram_chat_id, set()).add(show.name)
    return {chat: sorted(shows) for chat, shows in destinations.items()}


def require_poll_show(show):
    if show.calendar_only:
        raise HTTPException(409, f'«{show.name}» — календарный проект без опросов.')


def exclude_calendar_projects(source, aliases):
    """Keep calendar-only identities out of both catalog and legacy Sheets casts."""
    source['catalog'] = sorted({s.name for s in aliases.values() if not s.calendar_only})
    excluded = {key for key, show in aliases.items() if show.calendar_only}
    source['casts'] = source['casts'][:1] + [row for row in source['casts'][1:]
        if not row or normalize_name(str(row[0])) not in excluded]


def sheet_show_names(db, name):
    """Include earlier imported spellings after renaming a show in the app."""
    show = resolve_show(db, name, exact=True)
    return {normalize_name(show.name)} | {a.normalized_name for a in db.query(TheaterShowAlias).filter_by(show_id=show.id)}


def cast_usernames(db, names, client):
    from .services import normalize_name
    keys = set()
    for name in names:
        keys.update(sheet_show_names(db, name))
    source = client.get_planning_data()
    cast = {normalize_name(row[2]) for row in source['casts'][1:]
            if len(row) >= 3 and normalize_name(row[0]) in keys and row[2].strip()}
    return {username.lower() for username, actor in client.get_actor_mapping().items() if normalize_name(actor) in cast}


def poll_link(chat_id, message_id):
    if not chat_id or not message_id or not str(chat_id).startswith('-100'):
        return None
    return f'https://t.me/c/{str(chat_id)[4:]}/{message_id}'
