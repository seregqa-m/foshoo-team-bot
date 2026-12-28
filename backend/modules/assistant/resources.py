"""Resource selection for private Mini App chats. URLs stay on the server until delivery."""
import logging
import re
from urllib.parse import urlsplit

from links_router import load_links
from .tools import Tool

logger = logging.getLogger(__name__)

_GUEST_LIST = re.compile(r"\b(?:спис(?:ок|к[аиу]|ков)\s+(?:гостей|на вход|приглаш[её]нных)|гостев\w+\s+спис\w+)\b", re.I)


def guest_link_request(message: str) -> bool:
    return bool(_GUEST_LIST.search(message) and re.search(r"\b(?:ссылк\w*|линк\w*|где|скинь|пришли|открой)\b", message, re.I))


def resource_catalog(can_finance: bool) -> list[dict]:
    try:
        blocks = load_links(can_finance=can_finance)["blocks"]
        return [
            {"label": item["label"], "url": item["url"]}
            for block in blocks for item in block["items"]
            if urlsplit(item["url"]).scheme in ("http", "https") and urlsplit(item["url"]).hostname
        ]
    except (OSError, ValueError, TypeError, KeyError):
        logger.warning("Cannot load assistant resource catalog")
        return []


def guest_links(catalog: list[dict]) -> list[dict]:
    return [item for item in catalog if _GUEST_LIST.search(item["label"])]


def resource_tool(catalog: list[dict]) -> Tool:
    # Each choice resolves against the same filtered snapshot used for the schema.
    labels = [item["label"] for item in catalog]

    def select(db, args, ctx):
        requested = args.get("labels")
        if not isinstance(requested, list):
            return []
        return [item for item in catalog if item["label"] in requested]

    return Tool(
        name="get_resource_links",
        description="Показать ссылки из раздела «Ресурсы».",
        schema={"type": "function", "function": {
            "name": "get_resource_links",
            "description": "Показать выбранные ссылки из «Ресурсов» прямо в чате. Выбери точные названия.",
            "parameters": {"type": "object", "properties": {
                "labels": {"type": "array", "items": {"type": "string", "enum": labels}, "minItems": 1},
            }, "required": ["labels"], "additionalProperties": False},
        }},
        handler=select,
        safety_level="read",
    )
