"""人工项台账接口：列表 → 逐条结案/忽略。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, ConfigDict, Field

from app.api.tasks import SessionDep, UtcDateTime
from app.persistence.issues import DECISION_STATUSES, decide_issue, issue_counts, list_issues
from app.persistence.store import TaskStore

router = APIRouter(prefix="/api/v1", tags=["issues"])

IssueStatus = Literal["open", "acknowledged", "ignored", "fixed"]


class IssueOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    fingerprint: str
    category: str | None = None
    code: str
    severity: str | None = None
    locator: str | None = None
    message: str
    current: Any = None
    expected: Any = None
    suggested_action: str | None = None
    status: str
    note: str | None = None
    created_at: UtcDateTime
    updated_at: UtcDateTime


class IssueListOut(BaseModel):
    task_id: str
    issues: list[IssueOut]
    counts: dict[str, int]


class DecideIssueIn(BaseModel):
    status: Literal["acknowledged", "ignored", "fixed"]
    note: str | None = Field(default=None, max_length=2000)


@router.get(
    "/tasks/{task_id}/manual-items",
    response_model=IssueListOut,
    summary="人工项台账（可按状态过滤）",
)
def list_manual_items(
    task_id: str,
    session: SessionDep,
    status: Annotated[IssueStatus | None, Query()] = None,
) -> IssueListOut:
    store = TaskStore(session)
    store.require_task(task_id)
    rows = list_issues(session, task_id, status=status)
    return IssueListOut(
        task_id=task_id,
        issues=[IssueOut.model_validate(row) for row in rows],
        counts=issue_counts(list_issues(session, task_id)),
    )


@router.post(
    "/tasks/{task_id}/manual-items/{issue_id}/decision",
    response_model=IssueOut,
    summary="标记人工项：已处理 / 忽略 / 已修复",
)
def decide_manual_item(
    task_id: str, issue_id: str, payload: DecideIssueIn, session: SessionDep
) -> IssueOut:
    store = TaskStore(session)
    store.require_task(task_id)
    row = decide_issue(session, task_id, issue_id, status=payload.status, note=payload.note)
    session.commit()
    return IssueOut.model_validate(row)


__all__ = ["DECISION_STATUSES", "router"]
