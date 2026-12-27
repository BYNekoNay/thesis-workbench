"""修改提案接口：列表 → 逐条决策 → 应用到副本。

流程（与界面一致）：

1. 对话 Agent 调 ``propose_edits`` 记录提案（不改文件）；
2. 预览把对应段落标红，用户逐条接受/拒绝；
3. 用户点「应用已接受的修改」，这里写出派生 DOCX，原稿不动；
4. 界面切到派生副本，已应用的段落标绿。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agent.edit_apply import apply_accepted_edits
from app.agent.guards import EDIT_BATCH_APPROVAL, require_approval_or_local
from app.api.tasks import (
    ArtifactOut,
    ConfirmationOut,
    NullableUtcDateTime,
    SessionDep,
    UtcDateTime,
    artifact_out,
)
from app.domain.confirmation import ConfirmationKind
from app.domain.events import Actor, EventType, PendingEvent
from app.persistence.artifacts import load_active_ir
from app.persistence.store import TaskStore

router = APIRouter(prefix="/api/v1", tags=["edits"])

EditStatus = Literal["pending", "accepted", "rejected", "applied"]


class EditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    paragraph_node_id: str
    locator: str
    operation: str
    original: str
    suggested: str
    reason: str
    status: str
    applied_artifact_id: str | None = None
    created_at: UtcDateTime
    decided_at: NullableUtcDateTime = None
    applied_at: NullableUtcDateTime = None


class EditListOut(BaseModel):
    task_id: str
    edits: list[EditOut]
    counts: dict[str, int]


class DecideEditIn(BaseModel):
    decision: Literal["accepted", "rejected"]


class ApplyEditsOut(BaseModel):
    task_id: str
    artifact: ArtifactOut
    changes: list[dict[str, Any]]
    applied_edit_ids: list[str]
    skipped: list[dict[str, Any]]
    reused: bool
    # 界面直接用这些 locator 把已写入的段落标绿。
    applied_locators: list[str] = Field(default_factory=list)


@router.get(
    "/tasks/{task_id}/edits",
    response_model=EditListOut,
    summary="任务下的修改提案（预览据此标红/标绿）",
)
def list_edits(
    task_id: str,
    session: SessionDep,
    status: Annotated[EditStatus | None, Query()] = None,
) -> EditListOut:
    store = TaskStore(session)
    store.require_task(task_id)
    rows = store.edits(task_id)

    counts = {"pending": 0, "accepted": 0, "rejected": 0, "applied": 0}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    if status is not None:
        rows = [row for row in rows if row.status == status]

    return EditListOut(
        task_id=task_id,
        edits=[EditOut.model_validate(row) for row in rows],
        counts=counts,
    )


@router.post(
    "/edits/{edit_id}/decision",
    response_model=EditOut,
    summary="接受或拒绝一条修改提案",
)
def decide_edit(edit_id: str, payload: DecideEditIn, session: SessionDep) -> EditOut:
    store = TaskStore(session)
    row = store.decide_edit(edit_id, decision=payload.decision)
    session.commit()
    return EditOut.model_validate(row)


class AutoApplyIn(BaseModel):
    enabled: bool


class AutoApplyOut(BaseModel):
    task_id: str
    auto_apply_edits: bool
    actions: list[str]


@router.post(
    "/tasks/{task_id}/edits/apply",
    response_model=ApplyEditsOut,
    summary="把已接受的修改写到论文副本（原稿不动，幂等）",
)
def apply_edits(task_id: str, request: Request, session: SessionDep) -> ApplyEditsOut:
    store = TaskStore(session)
    store.require_task(task_id)
    result = apply_task_edits(store, request, session, task_id)
    session.commit()
    return _apply_out(task_id, result)


@router.post(
    "/tasks/{task_id}/edits/request-confirmation",
    response_model=ConfirmationOut,
    summary="为批量应用/自动应用修改发起 edit_batch 确认单",
)
def request_edit_batch_confirmation(task_id: str, session: SessionDep) -> ConfirmationOut:
    store = TaskStore(session)
    store.require_task(task_id)
    pending = next(
        (
            item
            for item in store.confirmations(task_id)
            if item.kind == ConfirmationKind.edit_batch.value and item.status == "pending"
        ),
        None,
    )
    if pending is not None:
        return ConfirmationOut.model_validate(pending)

    edits = store.edits(task_id)
    pending_edits = [row for row in edits if row.status == "pending"]
    accepted_edits = [row for row in edits if row.status == "accepted"]
    listed = accepted_edits or pending_edits
    items = [
        {
            "id": row.id,
            "label": row.locator,
            "detail": (
                f"{row.operation}：{(row.original or '')[:60]} → {(row.suggested or '')[:60]}"
            ),
            "status": row.status,
            "risk": "medium",
        }
        for row in listed[:50]
    ]
    if not items:
        items = [
            {
                "id": "no-pending-edits",
                "label": "暂无待应用的修改提案",
                "detail": "当前没有待确认或已接受的修改；批准后可用于开启自动应用。",
                "risk": "low",
            }
        ]
    confirmation = store.create_confirmation(
        task_id=task_id,
        step_id="edits",
        kind=ConfirmationKind.edit_batch,
        title="确认批量应用修改提案",
        summary=(
            f"批准后允许把 {len(listed)} 条修改批量写入论文副本；原稿不变，拒绝则不改动任何文件。"
        ),
        items=items,
        payload={"pending": len(pending_edits), "accepted": len(accepted_edits)},
    )
    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.confirmation_requested,
            payload={
                "confirmation_id": confirmation.id,
                "kind": confirmation.kind,
                "title": confirmation.title,
            },
            actor=Actor.agent,
        ),
    )
    session.commit()
    return ConfirmationOut.model_validate(confirmation)


@router.post(
    "/tasks/{task_id}/edits/apply-pending",
    response_model=ApplyEditsOut,
    summary="一次性接受并应用所有待确认修改（不再逐条点）",
)
def apply_pending_edits(task_id: str, request: Request, session: SessionDep) -> ApplyEditsOut:
    store = TaskStore(session)
    store.require_task(task_id)
    require_approval_or_local(store, request, task_id, EDIT_BATCH_APPROVAL)
    for row in store.edits(task_id):
        if row.status == "pending":
            store.decide_edit(row.id, decision="accepted")
    session.flush()
    result = apply_task_edits(store, request, session, task_id)
    session.commit()
    return _apply_out(task_id, result)


@router.post(
    "/tasks/{task_id}/auto-apply",
    response_model=AutoApplyOut,
    summary="开关：AI 提出的修改是否在同一轮直接写入副本",
)
def set_auto_apply(
    task_id: str, payload: AutoApplyIn, request: Request, session: SessionDep
) -> AutoApplyOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    if payload.enabled:
        # 守卫校验必须前置到修改内存属性之前：校验失败时不留下被改过的 task 对象。
        require_approval_or_local(store, request, task_id, EDIT_BATCH_APPROVAL)
    task.auto_apply_edits = bool(payload.enabled)
    store.touch(task)

    actions: list[str] = []
    if payload.enabled:
        # 打开开关时把已经堆着的待确认提案一并处理，避免用户还被旧提案卡着。
        for row in store.edits(task_id):
            if row.status == "pending":
                store.decide_edit(row.id, decision="accepted")
        session.flush()
        if any(row.status == "accepted" for row in store.edits(task_id)):
            result = apply_task_edits(store, request, session, task_id)
            actions.append(f"已自动应用 {len(result.applied_edit_ids)} 条待确认修改")
    session.commit()
    return AutoApplyOut(
        task_id=task_id,
        auto_apply_edits=task.auto_apply_edits,
        actions=actions,
    )


def apply_task_edits(store: TaskStore, request: Request, session: Any, task_id: str) -> Any:
    """把已接受的提案写入副本；批量/脚本接口也复用这一入口。"""
    ir = load_active_ir(session, task_id, request.app.state.artifact_store)
    result = apply_accepted_edits(
        store=store,
        storage=request.app.state.artifact_store,
        task_id=task_id,
        ir=ir,
        max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
    )
    store.mark_edits_applied(list(result.applied_edit_ids), artifact_id=result.artifact.id)
    return result


def _apply_out(task_id: str, result: Any) -> ApplyEditsOut:
    return ApplyEditsOut(
        task_id=task_id,
        artifact=artifact_out(result.artifact),
        changes=list(result.changes),
        applied_edit_ids=list(result.applied_edit_ids),
        skipped=list(result.skipped),
        reused=result.reused,
        applied_locators=[str(item.get("locator", "")) for item in result.changes],
    )


__all__ = ["router"]
