"""对话式 Agent 的消息端点。

一轮对话 = 一次 Agent 循环：模型自己决定调哪些只读工具，循环结束后把
"用户问题 + AI 回答 + 工具调用摘要"落库。工具原始返回值不入库（太大且可重算）。

**中断-授权-恢复**：模型想调用会对外发送正文的工具（``access="external"``）时，
编排层不会执行它，而是让循环停下；这里为它建一张确认单，界面上表现为"确认卡"。
人批准后调 ``/resume``——该端点**只接受 confirmation_id，不接受任何执行参数**：
要执行什么、发给谁，全部从确认单里读，客户端与模型都无法在恢复时偷换内容。
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.agent.agent_tools import AgentToolContext, build_agent_tool_map
from app.agent.orchestrator import AgentLoop, AgentTurn
from app.api.tasks import SessionDep, _iso_utc
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import MessageRow
from app.persistence.store import TaskStore, utcnow
from model_gateway.types import Message, ToolCall

router = APIRouter(prefix="/api/v1", tags=["conversations"])

MAX_MESSAGE_CHARS = 4000
HISTORY_LIMIT = 40


class SendMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)


class ResumeIn(BaseModel):
    confirmation_id: str = Field(min_length=1, max_length=80)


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
    # 非空表示这一步在等用户授权：拿它去确认端点批准，再调 /resume。
    pending_confirmation_id: str | None = None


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


def _traces(turn: AgentTurn) -> list[dict[str, Any]]:
    return [
        {
            "name": trace.name,
            "arguments": trace.arguments,
            "status": trace.status,
            "detail": trace.detail,
        }
        for trace in turn.tool_traces
    ]


def _context(request: Request, session: Any, store: TaskStore, task_id: str) -> AgentToolContext:
    return AgentToolContext(
        session=session,
        store=store,
        task_id=task_id,
        gateway=request.app.state.model_gateway,
        registry=request.app.state.tool_registry,
    )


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
    turn = loop.run(
        _context(request, session, store, task_id),
        history,
        user_message=payload.content,
        task_id=task_id,
    )

    reply_row = store.append_message(
        conversation.id,
        role="assistant",
        content=turn.reply,
        tool_traces=_traces(turn),
        stopped_reason=turn.stopped_reason,
    )

    pending_confirmation_id: str | None = None
    if turn.stopped_reason == "needs_confirmation" and turn.pending_tool:
        destination = str(getattr(request.app.state.model_gateway, "destination", "") or "外部模型")
        confirmation = store.create_confirmation(
            task_id=task_id,
            # 不属于步骤流，用固定值占位（导出确认也这么做）。
            step_id="agent",
            kind=ConfirmationKind.agent_external_call,
            title="确认把论文段落发送到外部模型",
            summary=(
                f"确认后才会把选中段落发送到 {destination}；"
                "拒绝则不发送、跳过这一步润色，原稿不受任何影响。"
            ),
            items=[
                {"label": "工具", "detail": turn.pending_tool},
                {
                    "label": "参数",
                    "detail": json.dumps(turn.pending_arguments, ensure_ascii=False),
                },
                {"label": "发送目的地", "detail": destination},
            ],
            payload={
                "message_id": reply_row.id,
                "tool": turn.pending_tool,
                "arguments": turn.pending_arguments,
                "destination": destination,
                "user_message": payload.content,
            },
        )
        pending_confirmation_id = confirmation.id

    session.commit()

    return SendMessageOut(
        conversation_id=conversation.id,
        user_message=_message_out(user_row),
        reply=_message_out(reply_row),
        stopped_reason=turn.stopped_reason,
        pending_tool=turn.pending_tool,
        pending_confirmation_id=pending_confirmation_id,
    )


@router.post(
    "/tasks/{task_id}/messages/{message_id}/resume",
    response_model=SendMessageOut,
    summary="用已批准的确认单恢复这一轮（循环恢复）",
)
def resume_message(
    task_id: str,
    message_id: str,
    payload: ResumeIn,
    request: Request,
    session: SessionDep,
) -> SendMessageOut:
    store = TaskStore(session)
    store.require_task(task_id)

    confirmation = next(
        (item for item in store.confirmations(task_id) if item.id == payload.confirmation_id),
        None,
    )
    if confirmation is None:
        raise NotFoundError("确认单", payload.confirmation_id)
    if confirmation.kind != ConfirmationKind.agent_external_call.value:
        raise ConflictError(
            "这不是 Agent 授权单，不能用于恢复对话", code="confirmation_kind_mismatch"
        )
    if confirmation.status != ConfirmationStatus.approved.value:
        raise ConflictError(
            f"确认单状态是 {confirmation.status}，只有已批准的才能恢复",
            code="confirmation_not_approved",
        )

    info = confirmation.payload or {}
    if info.get("message_id") != message_id:
        raise ConflictError("确认单与这条消息不对应", code="confirmation_message_mismatch")

    tool_name = str(info.get("tool") or "")
    arguments = info.get("arguments") or {}
    if tool_name not in build_agent_tool_map():
        raise ConflictError("确认单里的工具已不存在，请重新发起", code="tool_unavailable")

    # 参数只从确认单读：客户端在 resume 时无法注入别的工具或内容。
    consumed = store.consume_confirmation(
        confirmation.id,
        marker={"consumed_at": utcnow().isoformat(), "resumed_message_id": message_id},
    )
    if not consumed:
        session.commit()
        raise ConflictError("这张确认单已经用过了", code="confirmation_already_consumed")
    session.commit()

    conversation = store.ensure_conversation(task_id)
    rows = store.messages(conversation.id)
    target = next((row for row in rows if row.id == message_id), None)
    if target is None:
        raise NotFoundError("消息", message_id)

    user_row = next(
        (row for row in rows if row.seq == target.seq - 1 and row.role == "user"), target
    )
    history = _history([row for row in rows if row.seq < user_row.seq])

    call = ToolCall(id=f"call_{confirmation.id}", name=tool_name, arguments=dict(arguments))
    loop = AgentLoop(gateway=request.app.state.model_gateway, tools=build_agent_tool_map())
    turn = loop.run(
        _context(request, session, store, task_id),
        history,
        user_message=str(info.get("user_message") or user_row.content),
        task_id=task_id,
        seed_calls=(call,),
    )

    reply_row = store.append_message(
        conversation.id,
        role="assistant",
        content=turn.reply,
        tool_traces=_traces(turn),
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
    "ResumeIn",
    "SendMessageIn",
    "SendMessageOut",
    "router",
]
