"""修改提案接口（只读列表 + 单条决策 + 自动应用偏好开关）。

M4-A 起批量应用/确认统一走 ``/api/v1/changesets*``（``kind=edit``）；
本模块不再提供任何直接写论文副本的旧端点。``auto-apply`` 仅作为
"是否预勾选并自动应用后续修改提案"的偏好开关，本身不写文档。
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict

from app.api.tasks import NullableUtcDateTime, SessionDep, UtcDateTime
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
    "/tasks/{task_id}/auto-apply",
    response_model=AutoApplyOut,
    summary="偏好开关：是否预勾选并自动应用后续修改提案（不直接写文档）",
)
def set_auto_apply(task_id: str, payload: AutoApplyIn, session: SessionDep) -> AutoApplyOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    task.auto_apply_edits = bool(payload.enabled)
    store.touch(task)
    session.commit()
    actions = (
        ["已开启自动应用偏好：后续修改提案将预勾选并通过统一 ChangeSet 应用"]
        if payload.enabled
        else ["已关闭自动应用偏好"]
    )
    return AutoApplyOut(task_id=task_id, auto_apply_edits=task.auto_apply_edits, actions=actions)


__all__ = ["router"]
