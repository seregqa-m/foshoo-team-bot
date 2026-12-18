"""Telegram routing for rehearsal questions. The shared assistant generates the reply."""
import asyncio
import logging
import re
import time

from aiogram.types import Message

from core.database import SessionLocal

from . import group_memory
from .services import AssistantService

logger = logging.getLogger(__name__)

_REHEARSAL = re.compile(r"\b(?:репетиц\w*|репетир\w*|реп(?:а|ы|у|е|ой|ах|ам)?)\b")
_QUESTION = re.compile(r"\b(?:когда|где|во сколько|до скольки|какого числа|какой день|будет ли|есть ли|в каком зале)\b")
_DATE = re.compile(r"\b(?:сегодня|завтра|послезавтра|ближайш\w*|следующ\w*|понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье)\b")
_busy = set()
_last_request = {}
_next_pin_check = {}


async def reply_mode(message, bot):
    if (not message.text or len(message.text) > 2000 or not message.from_user
            or message.from_user.is_bot or message.sender_chat or message.forward_origin
            or message.text.startswith("/")):
        return None
    parent = message.reply_to_message
    if (parent and parent.chat.id == message.chat.id and parent.from_user
            and parent.from_user.id == bot.id):
        return "direct"
    mentions = [e for e in message.entities or () if e.type in ("mention", "text_mention")]
    if mentions:
        for entity in mentions:
            if entity.type == "text_mention" and entity.user and entity.user.id == bot.id:
                return "direct"
            if entity.type == "mention":
                try:
                    username = (await bot.me()).username
                except Exception:
                    return None
                if username and entity.extract_from(message.text).casefold() == "@" + username.casefold():
                    return "direct"
        return None
    text = " ".join(message.text.casefold().split())
    if _REHEARSAL.search(text) and (_QUESTION.search(text) or ("?" in text and _DATE.search(text))):
        return "schedule"
    return None


async def record(message, bot, *, incoming=False):
    if message.chat.type not in ("group", "supergroup"):
        return
    try:
        mapped = await asyncio.to_thread(group_memory.remember, message, bot.id)
        chat_id = message.chat.id
        if not mapped or not incoming:
            return
        now = time.monotonic()
        if message.pinned_message:
            # A service update is fresher than an in-flight getChat request.
            _next_pin_check.pop(chat_id, None)
            return
        if now >= _next_pin_check.get(chat_id, 0):
            deadline = now + 300
            _next_pin_check[chat_id] = deadline
            chat = await bot.get_chat(chat_id, request_timeout=5)
            if chat.id == chat_id and _next_pin_check.get(chat_id) == deadline:
                await asyncio.to_thread(group_memory.refresh_pin, chat_id, chat.pinned_message, bot.id)
    except Exception as exc:
        # Never turn a delivered poll or a command into a failed operation.
        logger.warning("Group memory unavailable (%s)", type(exc).__name__)


async def record_pin(chat_id, message_id):
    _next_pin_check.pop(chat_id, None)
    try:
        await asyncio.to_thread(group_memory.mark_pinned, chat_id, message_id)
    except Exception as exc:
        logger.warning("Group pin unavailable (%s)", type(exc).__name__)


async def answer(message: Message, *, directly_addressed: bool):
    chat_id = message.chat.id
    now = time.monotonic()
    if chat_id in _busy or now - _last_request.get(chat_id, -10) < 2:
        return
    _busy.add(chat_id)
    _last_request[chat_id] = now
    try:
        with SessionLocal() as db:
            result = await AssistantService(db).chat(
                user_id=message.from_user.id, message=message.text,
                group_chat_id=chat_id, group_message_id=message.message_id,
                directly_addressed=directly_addressed,
            )
        if not result.reply or result.pending_action:
            return
        if not await asyncio.to_thread(group_memory.still_current, message, directly_addressed):
            return
        await message.reply(result.reply, parse_mode=None, disable_web_page_preview=True,
                            allow_sending_without_reply=False)
    except Exception as exc:
        logger.warning("Group answer unavailable (%s)", type(exc).__name__)
    finally:
        _busy.discard(chat_id)
