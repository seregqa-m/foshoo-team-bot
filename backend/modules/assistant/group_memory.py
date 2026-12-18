"""Small persistent conversation window, scoped to a mapped Telegram group."""
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert

from core.database import SessionLocal
from modules.theater.models import TheaterShow

from .models import GroupMessage


HISTORY_SIZE = 200


def _trim(db, chat_id):
    ordinary = (GroupMessage.chat_id == chat_id, GroupMessage.pinned.is_(False))
    overflow = select(GroupMessage.message_id).where(*ordinary).order_by(
        GroupMessage.message_id.desc()
    ).offset(HISTORY_SIZE)
    db.execute(delete(GroupMessage).where(
        *ordinary, GroupMessage.message_id.in_(overflow)
    ).execution_options(synchronize_session=False))


def _store(db, message, bot_id, *, pinned=False):
    if not message.message_id or not getattr(message, "date", None):
        return
    text = message.text or message.caption or (message.poll.question if message.poll else None)
    if not text:
        text = f"[{message.content_type.value}]"
    parent = message.reply_to_message
    values = dict(
        chat_id=message.chat.id, message_id=message.message_id, text=text,
        topic_id=message.message_thread_id if message.is_topic_message else None,
        reply_to=parent.message_id if parent and parent.chat.id == message.chat.id else None,
        sent_at=int(message.date.timestamp()), revision=message.edit_date or int(message.date.timestamp()),
        from_bot=bool(message.from_user and message.from_user.id == bot_id),
        pinned=pinned,
    )
    # A pin snapshot can lack reply metadata or predate an edit. A regular
    # delivery or edit must never implicitly unpin an existing message.
    changes = {key: values[key] for key in ("text", "revision", "from_bot", "topic_id")}
    if values["reply_to"] is not None:
        changes["reply_to"] = values["reply_to"]
    db.execute(insert(GroupMessage).values(**values).on_conflict_do_update(
        index_elements=["chat_id", "message_id"], set_=changes,
        where=GroupMessage.revision <= values["revision"],
    ))
    if pinned:
        db.query(GroupMessage).filter_by(chat_id=message.chat.id, message_id=message.message_id).update(
            {"pinned": True}, synchronize_session=False
        )


def mapped(db, chat_id):
    return db.query(TheaterShow.id).filter_by(telegram_chat_id=chat_id, calendar_only=False).first() is not None


def remember(message, bot_id):
    if message.chat.type not in ("group", "supergroup"):
        return
    chat_id = message.chat.id
    with SessionLocal() as db:
        if not mapped(db, chat_id):
            return
        pin = message.pinned_message
        if pin:
            if pin.chat.id == chat_id and hasattr(pin, "text"):
                _store(db, pin, bot_id, pinned=True)
        else:
            _store(db, message, bot_id)
        _trim(db, chat_id)
        db.commit()
        return True


def refresh_pin(chat_id, pin, bot_id):
    """getChat gives only the newest pinned message by send date."""
    if pin and (pin.chat.id != chat_id or not pin.message_id):
        return
    with SessionLocal() as db:
        if not mapped(db, chat_id):
            return
        obsolete = db.query(GroupMessage).filter_by(chat_id=chat_id, pinned=True)
        if pin:
            _store(db, pin, bot_id, pinned=True)
            # Older pins may still be active. A different newest pin does
            # not imply that they were removed.
            obsolete = obsolete.filter(GroupMessage.sent_at > int(pin.date.timestamp()))
        obsolete.update({"pinned": False}, synchronize_session=False)
        _trim(db, chat_id)
        db.commit()


def mark_pinned(chat_id, message_id):
    """Pins made by the bot itself need not generate an incoming update."""
    with SessionLocal() as db:
        if mapped(db, chat_id):
            db.query(GroupMessage).filter_by(chat_id=chat_id, message_id=message_id).update({"pinned": True})
            db.commit()


def still_current(message, directly_addressed):
    with SessionLocal() as db:
        row = db.get(GroupMessage, (message.chat.id, message.message_id))
        if not row or row.text != message.text or not mapped(db, message.chat.id):
            return False
        # A participant may have answered while the model was thinking.
        replies = db.query(GroupMessage.message_id).filter_by(chat_id=row.chat_id, reply_to=row.message_id)
        if directly_addressed:
            replies = replies.filter_by(from_bot=True)
        return replies.first() is None
