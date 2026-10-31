"""对话式 Agent 的消息端点。

一轮对话 = 一次 Agent 循环：模型自己决定调哪些只读工具，循环结束后把
"用户问题 + AI 回答 + 工具调用摘要"落库。工具原始返回值不入库（太大且可重算）。

只读工具直接执行；非只读工具会让循环停在 ``needs_confirmation``，
本轮不会写任何文件——那道闸门由编排层把守，不靠模型自觉。
"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.agent.agent_tools import AgentToolContext, build_agent_tool_map
from app.agent.orchestrator import AgentLoop
from app.api.tasks import SessionDep, _iso_utc
from app.models.agent import MessageRow
from app.persistence.store import TaskStore
from model_gateway.types import Message

router = APIRouter(prefix="/api/v1", tags=["conversations"])

MAX_MESSAGE_CHARS = 4000
HISTORY_LIMIT = 40


class SendMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class MessageOut(BaseModel):
    id: str
    seq: int
    role: str
    content: str
    tool_traces: list[dict] | None = None
    stopped_reason: str | None = None
    created_at: str


class ConversationOut(BaseModel):
    conversation_id: str
    task_id: str
    messages: list[MessageOut]


class SendMessageOut(BaseModel):
    conversation_id: str
    user_message: MessageOut
    reply: MessageOut
    stopped_reason: str
    pending_tool: str | None = None


def _message_out(row: MessageRow) -> MessageOut:
    return MessageOut(
        id=row.id,
        seq=row.seq,
        role=row.role,
        content=row.content,
        tool_traces=row.tool_traces,
        stopped_reason=row.stopped_reason,
        created_at=_iso_utc(row.created_at) or "",
    )


def _history(rows: list[MessageRow]) -> list[Message]:
    """只回灌用户与助手的文本：工具原始结果不入库，其结论已在回复正文里。"""
    return [
        Message(role="user" if row.role == "user" else "assistant", content=row.content)
        for row in rows
        if row.role in {"user", "assistant"} and row.content.strip()
    ]


@router.get(
    "/tasks/{task_id}/messages",
    response_model=ConversationOut,
    summary="读取对话记录（按 seq 增量）",
)
def list_messages(task_id: str, session: SessionDep, after_seq: int = 0) -> ConversationOut:
    store = TaskStore(session)
    store.require_task(task_id)
    conversation = store.ensure_conversation(task_id)
    session.commit()

    rows = store.messages(conversation.id, after_seq=after_seq)
    return ConversationOut(
        conversation_id=conversation.id,
        task_id=task_id,
        messages=[_message_out(row) for row in rows],
    )


@router.post(
    "/tasks/{task_id}/messages",
    response_model=SendMessageOut,
    summary="发一条消息：Agent 自主调用只读工具后回答",
)
def send_message(
    task_id: str, payload: SendMessageIn, request: Request, session: SessionDep
) -> SendMessageOut:
    store = TaskStore(session)
    store.require_task(task_id)
    conversation = store.ensure_conversation(task_id)

    # 先把历史读出来再落用户消息，避免把本轮问题重复塞进上下文。
    history = _history(store.messages(conversation.id, limit=HISTORY_LIMIT))

    user_row = store.append_message(conversation.id, role="user", content=payload.content)
    # 先提交再调模型：模型可能跑几十秒，不能一直占着数据库锁；
    # 万一下游失败，用户这条消息也仍然在。
    session.commit()

    loop = AgentLoop(gateway=request.app.state.model_gateway, tools=build_agent_tool_map())
    context = AgentToolContext(session=session, store=store, task_id=task_id)
    turn = loop.run(context, history, user_message=payload.content, task_id=task_id)

    reply_row = store.append_message(
        conversation.id,
        role="assistant",
        content=turn.reply,
        tool_traces=[
            {
                "name": trace.name,
                "arguments": trace.arguments,
                "status": trace.status,
                "detail": trace.detail,
            }
            for trace in turn.tool_traces
        ],
        stopped_reason=turn.stopped_reason,
    )
    session.commit()

    return SendMessageOut(
        conversation_id=conversation.id,
        user_message=_message_out(user_row),
        reply=_message_out(reply_row),
        stopped_reason=turn.stopped_reason,
        pending_tool=turn.pending_tool,
    )


__all__ = [
    "ConversationOut",
    "MessageOut",
    "SendMessageIn",
    "SendMessageOut",
    "router",
]
