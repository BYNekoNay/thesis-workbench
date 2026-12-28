"""任务 API：创建、查询、推进、暂停、确认，以及事件流。

契约要点：
- 每个会改状态的接口都接受 ``Idempotency-Key`` 头；同键同请求返回原响应，
  同键不同请求返回 409。这样"网络重试"不会产生第二个任务/步骤/产物。
- ``GET /{id}/events`` 是 SSE；``GET /{id}/timeline`` 是它的 REST 快照，
  两者内容一致，方便前端刷新后一次性对齐。
- 时间统一输出 UTC + ``Z``；SQLite 读回的是 naive datetime，这里补时区。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, Header, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.agent.runtime import TaskRuntime, TaskView
from app.core.auth_context import get_auth_context
from app.core.errors import ApiError
from app.core.tickets import TicketOut, issue_for_settings
from app.domain.confirmation import Decision
from app.domain.errors import DomainError
from app.domain.events import Actor, EventType, PendingEvent
from app.domain.task import TERMINAL_STATUSES
from app.models.agent import ArtifactRow, EventRow, TaskRow
from app.persistence.artifacts import make_artifact_lookup
from app.persistence.model_calls import SessionModelCallRecorder, SqlModelCallRecorder
from app.persistence.store import TaskStore, canonical_json, sha256_text
from app.tools.builtin import build_tool_registry

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])

MAX_IDEMPOTENCY_KEY_LENGTH = 200
SSE_POLL_INTERVAL_S = 0.25


# --------------------------------------------------------------------- 时间


def _iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


UtcDateTime = Annotated[datetime, PlainSerializer(_iso_utc, return_type=str)]
NullableUtcDateTime = Annotated[datetime | None, PlainSerializer(_iso_utc, return_type=str | None)]


# --------------------------------------------------------------------- 模型


class StepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    seq: int
    name: str
    kind: str
    status: str
    started_at: NullableUtcDateTime = None
    completed_at: NullableUtcDateTime = None
    output: dict[str, Any] | None = None


class ArtifactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    name: str
    sha256: str
    size_bytes: int
    confirmed: bool
    created_at: UtcDateTime
    # 文件型 Artifact（U-004）；内联 JSON 产物这些字段为空。
    role: str | None = None
    filename: str | None = None
    media_type: str | None = None
    origin: str = "inline"
    parent_artifact_id: str | None = None
    download_path: str | None = None


class ConfirmationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    kind: str
    status: str
    title: str
    summary: str | None = None
    items: list[dict[str, Any]]
    payload: dict[str, Any] | None = None
    result: dict[str, Any] | None = None
    requested_at: UtcDateTime
    resolved_at: NullableUtcDateTime = None
    resolved_by: str | None = None
    decision_note: str | None = None


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str = "local-user"
    status: str
    goal: str
    current_step_id: str | None = None
    pause_reason: str | None = None
    failure_reason: str | None = None
    source_artifact_ids: list[str] = Field(default_factory=list)
    active_artifact_id: str | None = None
    content_review: bool = False
    auto_apply_edits: bool = False
    max_llm_calls: int | None = None
    max_llm_tokens: int | None = None
    created_at: UtcDateTime
    updated_at: UtcDateTime

    @field_validator("source_artifact_ids", mode="before")
    @classmethod
    def _none_becomes_empty(cls, value: object) -> object:
        # 老任务（迁移前创建）该列为 NULL；对外始终是数组。
        return value or []


class TaskDetailOut(BaseModel):
    task: TaskOut
    steps: list[StepOut]
    artifacts: list[ArtifactOut]
    confirmations: list[ConfirmationOut]
    pending_confirmation: ConfirmationOut | None = None


class TaskListOut(BaseModel):
    tasks: list[TaskOut]


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    seq: int
    type: str
    occurred_at: UtcDateTime
    schema_version: str
    actor: str
    payload: dict[str, Any]


class EventListOut(BaseModel):
    task_id: str
    events: list[EventOut]
    last_seq: int


class CreateTaskIn(BaseModel):
    goal: str = Field(min_length=1, max_length=2000, description="用户用一句自然语言描述目标")
    content_review: bool = Field(
        default=False,
        description="是否把段落润色纳入步骤流；开启后会先确认发送范围，再调用模型",
    )
    max_llm_calls: int | None = Field(
        default=None, ge=1, description="单任务 LLM 调用次数上限；为空回落全局默认（M4-B）"
    )
    max_llm_tokens: int | None = Field(
        default=None, ge=1, description="单任务 LLM Token 上限；为空回落全局默认（M4-B）"
    )


class ResolveConfirmationIn(BaseModel):
    decision: Decision
    items: list[dict[str, Any]] | None = Field(
        default=None, description="decision=edited 时提交修改后的条目"
    )
    note: str | None = Field(default=None, max_length=2000)


# --------------------------------------------------------------------- 依赖


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    finally:
        session.close()


SessionDep = Annotated[Session, Depends(get_session)]


# --------------------------------------------------------------------- 转换


def artifact_out(row: ArtifactRow) -> ArtifactOut:
    """文件型 Artifact 额外给出下载路径；内联产物没有可下载文件。"""
    return ArtifactOut(
        id=row.id,
        kind=row.kind,
        name=row.name,
        sha256=row.sha256,
        size_bytes=row.size_bytes,
        confirmed=row.confirmed,
        created_at=row.created_at,
        role=row.role,
        filename=row.filename,
        media_type=row.media_type,
        origin=row.origin,
        parent_artifact_id=row.parent_artifact_id,
        download_path=f"/api/v1/artifacts/{row.id}/download" if row.storage_path else None,
    )


def _to_detail(view: TaskView) -> TaskDetailOut:
    pending = view.pending_confirmation
    return TaskDetailOut(
        task=TaskOut.model_validate(view.task),
        steps=[StepOut.model_validate(step) for step in view.steps],
        artifacts=[artifact_out(artifact) for artifact in view.artifacts],
        confirmations=[ConfirmationOut.model_validate(item) for item in view.confirmations],
        pending_confirmation=ConfirmationOut.model_validate(pending)
        if pending is not None
        else None,
    )


def _normalize_idempotency_key(key: str | None) -> str | None:
    if key is None:
        return None
    stripped = key.strip()
    if not stripped:
        raise ApiError("invalid_idempotency_key", "Idempotency-Key 不能为空", status_code=400)
    if len(stripped) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise ApiError(
            "invalid_idempotency_key",
            f"Idempotency-Key 不能超过 {MAX_IDEMPOTENCY_KEY_LENGTH} 字符",
            status_code=400,
        )
    return stripped


def execute_idempotent(
    session: Session,
    *,
    scope: str,
    key: str | None,
    request_payload: dict[str, Any],
    produce: Callable[[], TaskDetailOut],
    success_status_code: int = 200,
) -> TaskDetailOut:
    """执行一次写操作，并保证同一 Idempotency-Key 只生效一次。

    幂等记录与业务写入在同一个事务里提交；并发同键请求由主键冲突兜底，
    失败的一方回滚后读取已存在的记录并返回同样的响应。
    """
    normalized = _normalize_idempotency_key(key)
    if normalized is None:
        detail = produce()
        session.commit()
        return detail

    store = TaskStore(session)
    record_key = f"{scope}:{normalized}"
    request_hash = sha256_text(canonical_json(request_payload))

    existing = store.idempotency_get(record_key)
    if existing is not None:
        if existing.request_hash != request_hash:
            raise DomainError(
                "同一 Idempotency-Key 被用于了不同的请求",
                code="idempotency_conflict",
                status_code=409,
            )
        return TaskDetailOut.model_validate(existing.response)

    detail = produce()
    try:
        store.idempotency_put(
            key=record_key,
            scope=scope,
            request_hash=request_hash,
            status_code=success_status_code,
            response=detail.model_dump(mode="json"),
        )
        session.commit()
    except IntegrityError as exc:
        session.rollback()
        existing = TaskStore(session).idempotency_get(record_key)
        if existing is None:
            raise
        if existing.request_hash != request_hash:
            raise DomainError(
                "同一 Idempotency-Key 被用于了不同的请求",
                code="idempotency_conflict",
                status_code=409,
            ) from exc
        return TaskDetailOut.model_validate(existing.response)
    return detail


# --------------------------------------------------------------------- 路由


def _runtime(request: Request, session: Session) -> TaskRuntime:
    """运行期需要工具注册表；文件工具绑定到当前会话与存储。"""
    lookup = make_artifact_lookup(session, request.app.state.artifact_store)
    gateway = request.app.state.model_gateway
    base_recorder = getattr(gateway, "recorder", None)
    if isinstance(base_recorder, SqlModelCallRecorder):
        # 步骤流在请求事务内执行：模型调用审计复用请求 session，避免 SQLite 写锁互斥，
        # 也让业务写、审计与幂等记录保持同一事务。
        billing_config = getattr(request.app.state, "billing_config", None)
        gateway = gateway.with_recorder(
            SessionModelCallRecorder(session, billing_config=billing_config)
        )
    return TaskRuntime(
        TaskStore(session),
        registry=build_tool_registry(lookup),
        gateway=gateway,
    )


@router.post("", response_model=TaskDetailOut, status_code=201, summary="创建任务")
def create_task(
    payload: CreateTaskIn,
    request: Request,
    session: SessionDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TaskDetailOut:
    runtime = _runtime(request, session)

    def _produce() -> TaskDetailOut:
        view = runtime.create(payload.goal, content_review=payload.content_review)
        # 单任务 LLM 预算（M4-B）：创建时可选指定，为空回落全局默认。
        if payload.max_llm_calls is not None or payload.max_llm_tokens is not None:
            row = session.get(TaskRow, view.task.id)
            if row is not None:
                row.max_llm_calls = payload.max_llm_calls
                row.max_llm_tokens = payload.max_llm_tokens
                session.flush()
        return _to_detail(view)

    return execute_idempotent(
        session,
        scope="create_task",
        key=idempotency_key,
        request_payload={
            "goal": payload.goal,
            "content_review": payload.content_review,
            "max_llm_calls": payload.max_llm_calls,
            "max_llm_tokens": payload.max_llm_tokens,
        },
        produce=_produce,
        success_status_code=201,
    )


@router.get("", response_model=TaskListOut, summary="最近任务列表")
def list_tasks(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> TaskListOut:
    statement = select(TaskRow)
    context = get_auth_context()
    if context is not None and context.enforce_ownership and not context.is_admin:
        statement = statement.where(TaskRow.owner_id == context.owner_id)
    rows = (
        session.execute(statement.order_by(TaskRow.created_at.desc()).limit(limit)).scalars().all()
    )
    return TaskListOut(tasks=[TaskOut.model_validate(row) for row in rows])


@router.get("/{task_id}", response_model=TaskDetailOut, summary="任务详情（刷新后恢复用）")
def get_task(task_id: str, request: Request, session: SessionDep) -> TaskDetailOut:
    return _to_detail(_runtime(request, session).get(task_id))


class ActivateArtifactIn(BaseModel):
    artifact_id: str


@router.post(
    "/{task_id}/active-artifact",
    response_model=TaskDetailOut,
    summary="切换当前版本（版本回退/前进）",
)
def activate_artifact(
    task_id: str, payload: ActivateArtifactIn, request: Request, session: SessionDep
) -> TaskDetailOut:
    """把某个 DOCX 版本设为 active；回退时把不在其谱系上的已应用编辑退回 pending。"""
    store = TaskStore(session)
    store.require_task(task_id)
    artifact = store.set_active_artifact(task_id, payload.artifact_id)
    reverted = store.rollback_applied_edits(task_id, artifact.id)
    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.artifact_activated,
            payload={
                "artifact_id": artifact.id,
                "name": artifact.name,
                "reverted_edit_ids": [row.id for row in reverted],
            },
            actor=Actor.user,
        ),
    )
    session.commit()
    return _to_detail(_runtime(request, session).get(task_id))


@router.post("/{task_id}/run", response_model=TaskDetailOut, summary="推进到下一个确认节点")
def run_task(
    task_id: str,
    request: Request,
    session: SessionDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TaskDetailOut:
    runtime = _runtime(request, session)
    return execute_idempotent(
        session,
        scope=f"run_task:{task_id}",
        key=idempotency_key,
        request_payload={"task_id": task_id},
        produce=lambda: _to_detail(runtime.run(task_id)),
    )


@router.post("/{task_id}/pause", response_model=TaskDetailOut, summary="暂停任务")
def pause_task(
    task_id: str,
    request: Request,
    session: SessionDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TaskDetailOut:
    runtime = _runtime(request, session)
    return execute_idempotent(
        session,
        scope=f"pause_task:{task_id}",
        key=idempotency_key,
        request_payload={"task_id": task_id},
        produce=lambda: _to_detail(runtime.pause(task_id)),
    )


@router.post(
    "/{task_id}/confirmations/{confirmation_id}",
    response_model=TaskDetailOut,
    summary="提交确认（批准 / 拒绝 / 修改）",
)
def resolve_confirmation(
    task_id: str,
    confirmation_id: str,
    payload: ResolveConfirmationIn,
    request: Request,
    session: SessionDep,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> TaskDetailOut:
    runtime = _runtime(request, session)
    return execute_idempotent(
        session,
        scope=f"resolve_confirmation:{task_id}:{confirmation_id}",
        key=idempotency_key,
        request_payload={
            "decision": payload.decision.value,
            "note": payload.note,
            "items": payload.items,
        },
        produce=lambda: _resolve_confirmation_and_advance(
            runtime,
            task_id,
            confirmation_id,
            payload,
        ),
    )


def _resolve_confirmation_and_advance(
    runtime: Any,
    task_id: str,
    confirmation_id: str,
    payload: ResolveConfirmationIn,
) -> TaskDetailOut:
    view = runtime.resolve_confirmation(
        task_id,
        confirmation_id,
        payload.decision,
        items=payload.items,
        note=payload.note,
        advance=False,
    )
    current = view.task.status if hasattr(view, "task") else None
    # 拒绝/幂等返回不会进入下一步；只有已提交为 running 且等待推进的状态才需要推进。
    # 推进与业务写都留在当前事务里，由 execute_idempotent 与 idempotency_records 一起提交，
    # 不能在中间提前 commit（否则并发同键请求会留下侧效果）。
    from app.domain.task import TaskStatus

    if current == TaskStatus.running.value:
        detail = _to_detail(runtime.advance_task(task_id))
    else:
        detail = _to_detail(view)
    return detail


@router.get("/{task_id}/timeline", response_model=EventListOut, summary="事件时间线（REST 快照）")
def task_timeline(
    task_id: str,
    session: SessionDep,
    after_seq: Annotated[int, Query(ge=0)] = 0,
) -> EventListOut:
    store = TaskStore(session)
    store.require_task(task_id)
    events = store.events(task_id, after_seq=after_seq)
    return EventListOut(
        task_id=task_id,
        events=[EventOut.model_validate(event) for event in events],
        last_seq=events[-1].seq if events else after_seq,
    )


@router.post(
    "/{task_id}/events-ticket",
    response_model=TicketOut,
    summary="签发任务事件流短期票据（供 EventSource 使用，避免长效 Token 进 URL）",
)
def create_task_events_ticket(task_id: str, request: Request, session: SessionDep) -> TicketOut:
    TaskStore(session).require_task(task_id)
    ticket, ttl = issue_for_settings(
        request.app.state.settings, scope="task_events", task_id=task_id
    )
    return TicketOut(
        ticket=ticket,
        expires_in=ttl,
        url=f"/api/v1/tasks/{task_id}/events?ticket={ticket}",
    )


def _require_task(factory: Any, task_id: str) -> None:
    with factory() as session:
        TaskStore(session).require_task(task_id)


def _poll_events(factory: Any, task_id: str, after_seq: int) -> tuple[list[dict[str, Any]], bool]:
    with factory() as session:
        task = TaskStore(session).require_task(task_id)
        rows = (
            session.execute(
                select(EventRow)
                .where(EventRow.task_id == task_id, EventRow.seq > after_seq)
                .order_by(EventRow.seq)
                .limit(200)
            )
            .scalars()
            .all()
        )
        events = [
            {
                "id": row.id,
                "seq": row.seq,
                "type": row.type,
                "occurred_at": _iso_utc(row.occurred_at),
                "schema_version": row.schema_version,
                "actor": row.actor,
                "payload": row.payload,
            }
            for row in rows
        ]
        terminal = task.status in {status.value for status in TERMINAL_STATUSES}
        return events, terminal


def _format_sse(event: dict[str, Any]) -> str:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n"


@router.get("/{task_id}/events", summary="事件流（SSE，任务终态后自动关闭）")
async def stream_events(
    task_id: str,
    request: Request,
    after_seq: Annotated[int, Query(ge=0)] = 0,
) -> StreamingResponse:
    factory = request.app.state.session_factory
    await run_in_threadpool(_require_task, factory, task_id)

    header_cursor = request.headers.get("last-event-id")
    header_seq = (
        int(header_cursor)
        if header_cursor and header_cursor.isascii() and header_cursor.isdigit()
        else 0
    )
    cursor = max(after_seq, header_seq)

    async def event_stream() -> AsyncIterator[str]:
        last = cursor
        idle_polls = 0
        while True:
            events, terminal = await run_in_threadpool(_poll_events, factory, task_id, last)
            if events:
                idle_polls = 0
                for event in events:
                    last = int(event["seq"])
                    yield _format_sse(event)
                if terminal and len(events) < 200:
                    return
                continue
            if terminal:
                return
            if await request.is_disconnected():
                return
            idle_polls += 1
            if idle_polls % 20 == 0:
                yield ": keep-alive\n\n"
            await anyio.sleep(SSE_POLL_INTERVAL_S)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
