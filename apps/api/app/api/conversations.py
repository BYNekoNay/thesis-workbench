"""对话式 Agent 的消息端点。

一轮对话 = 一次 Agent 循环：模型自己决定调哪些只读工具，循环结束后把
"用户问题 + AI 回答 + 工具调用摘要"落库。工具原始返回值不入库（太大且可重算）。

**中断-授权-恢复**：模型想调用会写任务记录/文件或对外发送正文的工具
（``access="write"`` / ``"external"``）时，编排层不会执行它，而是让循环停下；
这里为它建一张确认单，界面上表现为"确认卡"。
人批准后调 ``/resume``——该端点**只接受 confirmation_id，不接受任何执行参数**：
要执行什么、发给谁，全部从确认单里读，客户端与模型都无法在恢复时偷换内容。
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.agent.agent_tools import AgentToolContext, build_agent_tool_map
from app.agent.orchestrator import AgentLoop, AgentTurn
from app.api.tasks import SessionDep, _iso_utc
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import MessageRow, TaskRow
from app.persistence.store import TaskStore, utcnow
from model_gateway.types import Message, ToolCall
from rule_engine import get_preset_rule_pack

router = APIRouter(prefix="/api/v1", tags=["conversations"])

MAX_MESSAGE_CHARS = 4000
HISTORY_LIMIT = 40

# 写类工具的授权卡文案：标题与说明要能让人看懂"批准之后会发生什么"。
_WRITE_PENDING_COPY: dict[str, tuple[str, str]] = {
    "extract_rules_from_template": (
        "确认从模板提取格式规则",
        "确认后才会读取学校模板并生成草稿规则包；草稿不参与审计，模板与原稿都不会被修改。",
    ),
    "confirm_rules": (
        "确认规则包",
        "确认后这批规则会被当作学校要求参与格式审计；如果条目里有模板笔误，请先拒绝并在对话里说明。",
    ),
    "use_standard_rules": (
        "确认使用内置标准格式",
        "确认后会用国标基线（A4、页边距、正文宋体 12pt）参与格式审计。"
        "这是通用标准，不是你们学校的具体规定；有学校模板时建议上传后再提取。",
    ),
    "fix_typography_issues": (
        "确认按规则包修排版",
        "确认后会按已确认的规则包修改页边距、正文字号/中文字体、固定行距和各级标题字号，"
        "写入新的派生副本；之前的编号/结构修复会保留，原稿不变。",
    ),
    "propose_edits": (
        "确认记录修改提案",
        "确认后才会把修改提案写入任务记录，不改原稿；若任务开启「自动应用修改」，"
        "本轮会直接写入新的派生副本。拒绝则不记录提案、不写任何文件。",
    ),
    "fix_structure_issues": (
        "确认生成标题修复提案",
        "确认后才会检查标题并生成修复提案（补空格、删空标题、补全编号并套用标题样式、"
        "章内编号重排）；若任务开启「自动应用修改」，本轮会直接写入新的派生副本，原稿不变。"
        "拒绝则不检查、不写任何文件。",
    ),
    "fix_numbering_issues": (
        "确认生成编号修复提案",
        "确认后才会检查图表/公式题注、参考文献与正文引用并生成修复提案；"
        "若任务开启「自动应用修改」，本轮会直接写入新的派生副本，原稿不变。"
        "拒绝则不检查、不写任何文件。",
    ),
}

# 会产生修改提案、并可能在自动应用开启时写派生副本的写类工具。
_EDIT_WRITE_TOOLS = frozenset({"propose_edits", "fix_structure_issues", "fix_numbering_issues"})


class SendMessageIn(BaseModel):
    content: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)

    @field_validator("content")
    @classmethod
    def _reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("消息内容不能为空")
        return stripped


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
    # 同一轮有多个写/外发工具时，每个调用各有一张确认单；第一个与 pending_confirmation_id 相同。
    pending_confirmation_ids: list[str] = Field(default_factory=list)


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
        artifact_store=request.app.state.artifact_store,
        storage=request.app.state.artifact_store,
        max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
        settings=request.app.state.settings,
    )


def _rule_preview(store: TaskStore, task_id: str) -> list[dict[str, Any]]:
    """授权卡里列出当前规则包的前几条，让人能在点头前看见要确认什么。"""
    row = store.current_rule_pack(task_id)
    if row is None:
        return []
    rules = (row.content or {}).get("rules") or []
    return [
        {
            "label": str(item.get("path", "")),
            "detail": f"{item.get('value')}（{item.get('status')}）",
        }
        for item in rules[:10]
    ]


def _preset_preview(name: str) -> list[dict[str, Any]]:
    """标准格式授权卡：直接列出将要生效的默认取值。"""
    preset = get_preset_rule_pack(name)
    if preset is None:
        return []
    return [
        {"label": rule.path, "detail": f"{rule.value}（默认标准）"}
        for rule in sorted(preset.rules.values(), key=lambda item: item.path)
    ]


def _pending_edit_ids(store: TaskStore, task_id: str) -> set[str]:
    return {row.id for row in store.edits(task_id) if row.status == "pending"}


def _auto_apply_note(
    request: Request,
    session: Any,
    store: TaskStore,
    task: TaskRow,
    before_ids: set[str],
) -> str:
    """自动应用模式：把**本轮新产生**的提案一次性写入副本，返回补充说明。

    只处理本轮新增的提案：历史遗留的待确认条目仍留在预览里，避免把用户还没看过的
    旧提案（比如 AI 的占位标题）一起改掉。失败则回滚为待确认，不静默吞掉。
    """
    if not getattr(task, "auto_apply_edits", False):
        return ""
    pending = [
        row for row in store.edits(task.id) if row.status == "pending" and row.id not in before_ids
    ]
    if not pending:
        return ""
    from app.services.changesets import ChangeSetService

    newly_accepted_ids: list[str] = []
    try:
        for row in pending:
            store.decide_edit(row.id, decision="accepted")
            newly_accepted_ids.append(row.id)
        session.flush()
        # M4-B 收口：自动应用也统一走 ChangeSetService，不再直接 apply_accepted_edits 写文件。
        service = ChangeSetService(
            session,
            storage=request.app.state.artifact_store,
            settings=request.app.state.settings,
            store=store,
        )
        changeset = service.create_edit_draft(
            task.id, edit_ids=newly_accepted_ids, title="对话修改自动应用"
        )
        item_ids = [item.id for item in service.items(changeset.id)]
        service.decide_items(changeset.id, selected_item_ids=item_ids)
        try:
            result = service.apply(changeset.id)
        except ConflictError as exc:
            if exc.code == "changeset_review_required":
                # 非 local/test：落 changeset_review 审批单，等待人工确认后再应用。
                service.confirm(changeset.id)
                session.flush()
                return f"\n\n已生成变更集（{len(item_ids)} 项），需在审批卡确认后应用；原稿未变。"
            raise
        return (
            f"\n\n已自动应用 {len(result.applied_edit_ids)} 条修改："
            "预览里绿色段落就是改后的副本，原稿未变。"
        )
    except Exception as exc:  # 应用失败要让用户看见，只回滚本轮新接受的提案
        store.reset_accepted_edits(task.id, edit_ids=newly_accepted_ids)
        return f"\n\n自动应用失败：{exc}。提案保留为待确认，可在预览里手动处理。"


def _clip_detail(value: object, limit: int = 160) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _edit_write_items(
    tool_name: str, arguments: dict[str, Any], *, auto_apply: bool
) -> list[dict[str, Any]]:
    """授权卡里列出编辑类写工具将产生什么，以及是否会直接写入派生副本。"""
    items: list[dict[str, Any]] = []
    if tool_name == "propose_edits":
        edits = arguments.get("edits")
        if isinstance(edits, list):
            for index, item in enumerate(edits[:5], 1):
                if not isinstance(item, dict):
                    continue
                locator = str(item.get("locator") or "")
                action = str(item.get("action") or "replace")
                if action == "delete":
                    detail = f"{locator} 删除整段"
                else:
                    detail = f"{locator} → {_clip_detail(item.get('new_text'))}"
                reason = str(item.get("reason") or "").strip()
                if reason:
                    detail += f"（{_clip_detail(reason, 60)}）"
                items.append({"label": f"修改 {index}", "detail": detail})
            if len(edits) > 5:
                items.append({"label": "其余修改", "detail": f"另有 {len(edits) - 5} 条"})
    items.append(
        {
            "label": "写入方式",
            "detail": (
                "已开启自动应用：批准后会把新提案直接写入派生副本，原稿不变。"
                if auto_apply
                else "未开启自动应用：批准后只记录提案，需在预览里确认后再写入副本。"
            ),
        }
    )
    return items


def _auto_apply_suffix(task: TaskRow) -> str | None:
    if not getattr(task, "auto_apply_edits", False):
        return None
    return (
        "本任务已开启「自动应用修改」：你调用 propose_edits、fix_structure_issues 或 "
        "fix_numbering_issues 后，用户在授权卡上批准时系统会直接把新提案写入副本，"
        "不需要再让用户逐条确认。请直接告诉用户改了哪些地方；空标题等需要用户决定的内容，"
        "仍在对话里提问。"
    )


def _turn_confirmation_ids(
    request: Request,
    store: TaskStore,
    task: TaskRow,
    task_id: str,
    turn: AgentTurn,
    reply_row: MessageRow,
    user_content: str,
) -> list[str]:
    """为停在授权节点的每个写/外发调用建确认单；不需要授权时返回空列表。"""
    if turn.stopped_reason != "needs_confirmation" or not turn.pending_tool:
        return []
    calls = list(turn.pending_calls) or [
        ToolCall(id="", name=turn.pending_tool, arguments=turn.pending_arguments)
    ]
    ids: list[str] = []
    for call in calls:
        ids.append(
            _create_call_confirmation(
                request,
                store,
                task,
                task_id,
                tool_name=call.name,
                arguments=call.arguments,
                tool_call_id=call.id,
                reply_row=reply_row,
                user_content=user_content,
            )
        )
    return ids


def _create_call_confirmation(
    request: Request,
    store: TaskStore,
    task: TaskRow,
    task_id: str,
    *,
    tool_name: str,
    arguments: dict[str, Any],
    tool_call_id: str,
    reply_row: MessageRow,
    user_content: str,
) -> str:
    spec = build_agent_tool_map().get(tool_name)
    access = spec.access if spec is not None else "external"
    destination = str(getattr(request.app.state.model_gateway, "destination", "") or "外部模型")

    if access == "write":
        # 写类工具（提取规则 / 确认规则）不发送正文，授权卡只说明会发生什么。
        title, summary = _WRITE_PENDING_COPY.get(
            tool_name, ("确认执行这一步", "确认后才会执行；拒绝则不产生任何产物。")
        )
        items: list[dict[str, Any]] = [{"label": "操作", "detail": tool_name}]
        if tool_name in _EDIT_WRITE_TOOLS:
            items.extend(
                _edit_write_items(
                    tool_name,
                    arguments,
                    auto_apply=bool(getattr(task, "auto_apply_edits", False)),
                )
            )
        if tool_name == "confirm_rules":
            items.extend(_rule_preview(store, task_id))
        elif tool_name == "use_standard_rules":
            items.extend(_preset_preview(str(arguments.get("preset") or "gb_t_7713_2")))
        payload_fields: dict[str, Any] = {
            "message_id": reply_row.id,
            "tool": tool_name,
            "arguments": arguments,
            "user_message": user_content,
        }
    else:
        title = "确认把论文段落发送到外部模型"
        summary = (
            f"确认后才会把选中段落发送到 {destination}；"
            "拒绝则不发送、跳过这一步润色，原稿不受任何影响。"
        )
        items = [
            {"label": "工具", "detail": tool_name},
            {
                "label": "参数",
                "detail": json.dumps(arguments, ensure_ascii=False),
            },
            {"label": "发送目的地", "detail": destination},
        ]
        payload_fields = {
            "message_id": reply_row.id,
            "tool": tool_name,
            "arguments": arguments,
            "destination": destination,
            "user_message": user_content,
        }
    if tool_call_id:
        payload_fields["tool_call_id"] = tool_call_id

    confirmation = store.create_confirmation(
        task_id=task_id,
        # 不属于步骤流，用固定值占位（导出确认也这么做）。
        step_id="agent",
        kind=ConfirmationKind.agent_external_call,
        title=title,
        summary=summary,
        items=items,
        payload=payload_fields,
    )
    return confirmation.id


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
    task = store.require_task(task_id)
    conversation = store.ensure_conversation(task_id)

    # 先把历史读出来再落用户消息，避免把本轮问题重复塞进上下文。
    history = _history(store.recent_messages(conversation.id, limit=HISTORY_LIMIT))

    user_row = store.append_message(conversation.id, role="user", content=payload.content)
    # 先提交再调模型：模型可能跑几十秒，不能一直占着数据库锁；
    # 万一下游失败，用户这条消息也仍然在。
    session.commit()

    before_edit_ids = _pending_edit_ids(store, task_id)
    loop = AgentLoop(gateway=request.app.state.model_gateway, tools=build_agent_tool_map())
    turn = loop.run(
        _context(request, session, store, task_id),
        history,
        user_message=payload.content,
        task_id=task_id,
        system_suffix=_auto_apply_suffix(task),
    )

    auto_note = _auto_apply_note(request, session, store, task, before_edit_ids)
    reply_row = store.append_message(
        conversation.id,
        role="assistant",
        content=turn.reply + auto_note,
        tool_traces=_traces(turn),
        stopped_reason=turn.stopped_reason,
    )

    pending_confirmation_ids = _turn_confirmation_ids(
        request, store, task, task_id, turn, reply_row, payload.content
    )

    session.commit()

    return SendMessageOut(
        conversation_id=conversation.id,
        user_message=_message_out(user_row),
        reply=_message_out(reply_row),
        stopped_reason=turn.stopped_reason,
        pending_tool=turn.pending_tool,
        pending_confirmation_id=pending_confirmation_ids[0] if pending_confirmation_ids else None,
        pending_confirmation_ids=pending_confirmation_ids,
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
    task = store.require_task(task_id)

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
    conversation = store.ensure_conversation(task_id)
    target = session.get(MessageRow, message_id)
    if target is None or target.conversation_id != conversation.id:
        raise NotFoundError("消息", message_id)
    if info.get("message_id") != message_id:
        raise ConflictError("确认单与这条消息不对应", code="confirmation_message_mismatch")

    tool_name = str(info.get("tool") or "")
    arguments = info.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise ConflictError("确认单参数格式无效，请重新发起", code="invalid_confirmation_payload")
    if tool_name not in build_agent_tool_map():
        raise ConflictError("确认单里的工具已不存在，请重新发起", code="tool_unavailable")

    user_row = session.execute(
        select(MessageRow)
        .where(
            MessageRow.conversation_id == conversation.id,
            MessageRow.seq < target.seq,
            MessageRow.role == "user",
        )
        .order_by(MessageRow.seq.desc())
        .limit(1)
    ).scalar_one_or_none()
    if user_row is None:
        user_row = target

    # 所有会失败的校验都在消费确认单之前完成，避免错误请求把确认单白白用掉。
    consumed = store.consume_confirmation(
        confirmation.id,
        marker={"consumed_at": utcnow().isoformat(), "resumed_message_id": message_id},
    )
    if not consumed:
        session.commit()
        raise ConflictError("这张确认单已经用过了", code="confirmation_already_consumed")
    session.commit()

    history = _history(
        store.recent_messages(conversation.id, limit=HISTORY_LIMIT, before_seq=user_row.seq)
    )

    # 恢复同样先提交再调模型：模型调用会写 model_calls，长事务会把它锁在 SQLite 外面。
    session.commit()

    call = ToolCall(
        id=str(info.get("tool_call_id") or f"call_{confirmation.id}"),
        name=tool_name,
        arguments=dict(arguments),
    )
    before_edit_ids = _pending_edit_ids(store, task_id)
    loop = AgentLoop(gateway=request.app.state.model_gateway, tools=build_agent_tool_map())
    turn = loop.run(
        _context(request, session, store, task_id),
        history,
        user_message=str(info.get("user_message") or user_row.content),
        task_id=task_id,
        seed_calls=(call,),
        system_suffix=_auto_apply_suffix(task),
    )

    auto_note = _auto_apply_note(request, session, store, task, before_edit_ids)
    reply_row = store.append_message(
        conversation.id,
        role="assistant",
        content=turn.reply + auto_note,
        tool_traces=_traces(turn),
        stopped_reason=turn.stopped_reason,
    )
    pending_confirmation_ids = _turn_confirmation_ids(
        request,
        store,
        task,
        task_id,
        turn,
        reply_row,
        str(info.get("user_message") or user_row.content),
    )
    session.commit()

    return SendMessageOut(
        conversation_id=conversation.id,
        user_message=_message_out(user_row),
        reply=_message_out(reply_row),
        stopped_reason=turn.stopped_reason,
        pending_tool=turn.pending_tool,
        pending_confirmation_id=pending_confirmation_ids[0] if pending_confirmation_ids else None,
        pending_confirmation_ids=pending_confirmation_ids,
    )


__all__ = [
    "ConversationOut",
    "MessageOut",
    "ResumeIn",
    "SendMessageIn",
    "SendMessageOut",
    "router",
]
