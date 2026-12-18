from sqlalchemy import BigInteger, Column, Integer, String, DateTime, Text, Boolean
from core.database import Base
from datetime import datetime


class GroupMessage(Base):
    """Public conversation only. No Telegram profiles or raw update payloads."""
    __tablename__ = "assistant_group_messages"

    chat_id = Column(BigInteger, primary_key=True)
    message_id = Column(BigInteger, primary_key=True)
    topic_id = Column(BigInteger, nullable=True)
    reply_to = Column(BigInteger, nullable=True)
    sent_at = Column(BigInteger, nullable=False)
    revision = Column(BigInteger, nullable=False)
    text = Column(Text, nullable=False)
    pinned = Column(Boolean, nullable=False, default=False)
    from_bot = Column(Boolean, nullable=False, default=False)


class AssistantActionLog(Base):
    """Audit trail для действий, выполненных ассистентом."""
    __tablename__ = "assistant_action_log"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, index=True)
    username = Column(String, nullable=True)
    tool_name = Column(String, index=True)
    args_json = Column(Text, nullable=True)
    result_json = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    success = Column(Boolean, default=True)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, index=True)


class AssistantExecution(Base):
    """Durable claim before external effects; an uncertain outcome is never retried."""
    __tablename__ = "assistant_executions"

    jti = Column(String, primary_key=True)
    user_id = Column(Integer, nullable=False)
    status = Column(String, nullable=False, default="running")
    result_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow)
