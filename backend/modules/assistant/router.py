"""
FastAPI router для AI-ассистента.

Фаза 4: /chat может вернуть pending_action с action_token; /execute проверяет
токен и вызывает handler. /hints — набор ротирующихся chip-подсказок.
"""
from __future__ import annotations

import logging
import random
import time
from typing import Any, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from config import ASSISTANT_ENABLED
from core.database import get_db

from .llm_client import LLMConfigurationError, LLMProviderError
from .services import AssistantService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/assistant", tags=["assistant"])


# Простой per-user throttle: не чаще 1 chat-запроса раз в N секунд.
# In-memory, обнуляется при рестарте — этого хватает против случайного
# спам-клика; агрессивный DoS — не наша модель угроз (внутренний бот).
_LAST_REQUEST_AT: dict[int, float] = {}
_MIN_INTERVAL_SECONDS = 2.0


def _throttle(user_id: int) -> None:
    now = time.time()
    prev = _LAST_REQUEST_AT.get(user_id, 0.0)
    if now - prev < _MIN_INTERVAL_SECONDS:
        raise HTTPException(
            status_code=429,
            detail="Не так быстро — подожди пару секунд",
        )
    _LAST_REQUEST_AT[user_id] = now


MEMBER_HINTS = [
    "Когда следующее занятие?",
    "Пришли ссылку на афишу на сайте",
    "Кто в составе спектакля?",
    "Что умеет это приложение?",
    "Где посмотреть афишу?",
    "Как отметить свободные даты?",
    "Какие спектакли в этом месяце?",
]
FINANCE_HINTS = [
    "Что у нас с копилкой?",
    "Вчера потратил 500 на реквизит",
    "Добавь 3000 на костюмы для Урода",
    "Как записать доход от продажи билетов?",
    "Как посмотреть свои траты?",
]
ADMIN_HINTS = [
    "Перенеси репетицию с воскресенья на пятницу 20:00",
    "Добавь репетицию [Цианистый Калий] в субботу 19:00-22:00",
    "Кто ещё не отметил свободные даты?",
    "Какие сейчас настройки авто-опросов?",
    "Как поменять состав спектакля?",
]


class HistoryItem(BaseModel):
    role: str  # "user" | "assistant"
    content: str


class ChatRequest(BaseModel):
    user_id: int
    username: str = ""
    session_id: Optional[str] = None
    message: str = Field(..., min_length=1, max_length=2000)
    history: List[HistoryItem] = Field(default_factory=list)


class PendingActionOut(BaseModel):
    action_token: str
    tool_name: str
    preview: dict[str, Any]


class ResourceLink(BaseModel):
    label: str
    url: str


class ChatResponse(BaseModel):
    reply: str
    resource_links: Optional[List[ResourceLink]] = None
    session_id: Optional[str] = None
    pending_action: Optional[PendingActionOut] = None
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None


class ExecuteRequest(BaseModel):
    user_id: int
    action_token: str


class ExecuteResponse(BaseModel):
    success: bool
    result: dict[str, Any] = Field(default_factory=dict)
    message: str = ""


@router.get("/hints")
async def get_hints(request: Request):
    pool = list(MEMBER_HINTS)
    if request.state.can_finance:
        pool.extend(FINANCE_HINTS)
    if request.state.is_admin:
        pool.extend(ADMIN_HINTS)
    return {"hints": random.sample(pool, k=4)}


@router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest, http_request: Request, db: Session = Depends(get_db)):
    if not ASSISTANT_ENABLED:
        raise HTTPException(status_code=503, detail="Ассистент отключён")

    _throttle(request.user_id)

    try:
        service = AssistantService(db)
    except LLMConfigurationError as e:
        raise HTTPException(status_code=503, detail=str(e))

    try:
        result = await service.chat(
            user_id=request.user_id,
            username=request.username or "",
            message=request.message,
            history=[h.dict() for h in request.history],
            is_admin=http_request.state.is_admin,
            can_finance=http_request.state.can_finance,
        )
    except LLMConfigurationError as e:
        raise HTTPException(status_code=503, detail=str(e))
    except LLMProviderError as e:
        logger.error(f"LLM provider error: {e}")
        raise HTTPException(status_code=502, detail="Ассистент не смог подготовить ответ. Попробуй ещё раз.")

    pending = None
    if result.pending_action:
        pending = PendingActionOut(
            action_token=result.pending_action.action_token,
            tool_name=result.pending_action.tool_name,
            preview=result.pending_action.preview,
        )
    return ChatResponse(
        reply=result.reply,
        resource_links=result.resource_links,
        session_id=request.session_id,
        pending_action=pending,
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
    )


@router.post("/execute", response_model=ExecuteResponse)
async def execute(request: ExecuteRequest, http_request: Request, db: Session = Depends(get_db)):
    """Выполнить отложенное действие по action_token, полученному от /chat."""
    if not ASSISTANT_ENABLED:
        raise HTTPException(status_code=503, detail="Ассистент отключён")

    service = AssistantService(db)
    try:
        result = await service.execute_pending(user_id=request.user_id, action_token=request.action_token, is_admin=http_request.state.is_admin)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"execute failed: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))
    success = bool(result.get("success"))
    return ExecuteResponse(success=success, result=result.get("result") or {},
                           message="Готово" if success else "Не все события обновлены. Проверь результат по датам.")
