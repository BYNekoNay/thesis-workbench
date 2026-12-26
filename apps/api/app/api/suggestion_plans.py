"""润色应用计划：draft → confirmed → applied。

与修复计划同样的门禁：

- 创建计划时把"已接受建议 → 段落重写操作"固化成快照，之后建议再变也不影响计划；
- ``draft`` 状态不能 apply（409 ``plan_not_confirmed``）；
- apply 前校验原稿哈希，重复 apply 返回同一份派生 Artifact；
- 计划状态与派生产物 id 落库，审计导出可追溯。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.agent.guards import WRITE_COPY_APPROVAL, require_approval_or_local
from app.agent.layout_fix import latest_base_artifact
from app.agent.rewrite_apply import apply_rewrite_operations, prepare_rewrite_operations
from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import ArtifactRow, SuggestionPlanRow
from app.persistence.artifacts import load_active_ir
from app.persistence.store import TaskStore
from docx_engine.patches import PatchOperation

router = APIRouter(prefix="/api/v1", tags=["suggestion-plans"])

ACCEPTED = "accepted"


class SuggestionPlanOut(BaseModel):
    id: str
    task_id: str
    status: str
    base_artifact_id: str
    base_sha256: str
    suggestion_ids: list[str]
    operations: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    applied_artifact_id: str | None = None
    created_at: str
    confirmed_at: str | None = None
    applied_at: str | None = None


class ApplySuggestionPlanOut(BaseModel):
    plan: SuggestionPlanOut
    artifact: ArtifactOut
    changes: list[dict[str, Any]]
    reused: bool


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _plan_out(row: SuggestionPlanRow) -> SuggestionPlanOut:
    return SuggestionPlanOut(
        id=row.id,
        task_id=row.task_id,
        status=row.status,
        base_artifact_id=row.base_artifact_id,
        base_sha256=row.base_sha256,
        suggestion_ids=list(row.suggestion_ids),
        operations=list(row.operations),
        skipped=list(row.skipped),
        applied_artifact_id=row.applied_artifact_id,
        created_at=_iso(row.created_at) or "",
        confirmed_at=_iso(row.confirmed_at),
        applied_at=_iso(row.applied_at),
    )


@router.post(
    "/tasks/{task_id}/suggestion-plans",
    response_model=SuggestionPlanOut,
    status_code=201,
    summary="从已接受建议生成润色应用计划（draft，快照操作）",
)
def create_suggestion_plan(
    task_id: str, request: Request, session: SessionDep
) -> SuggestionPlanOut:
    store = TaskStore(session)
    store.require_task(task_id)
    base = latest_base_artifact(store, task_id)
    if base is None or base.storage_path is None:
        raise ConflictError("没有可应用的论文原稿", code="no_thesis_artifact")
    ir = load_active_ir(session, task_id, request.app.state.artifact_store)

    rows = store.suggestions(task_id)
    if not any(row.status == ACCEPTED for row in rows):
        raise ConflictError("没有已接受的润色建议", code="no_accepted_suggestions")

    operations, skipped, applied_ids = prepare_rewrite_operations(ir, rows)
    if not operations:
        raise ConflictError(
            "没有可应用的已接受建议",
            code="no_applicable_suggestions",
            details={"skipped": skipped},
        )

    row = store.create_suggestion_plan(
        task_id=task_id,
        base_artifact_id=base.id,
        base_sha256=base.sha256,
        suggestion_ids=applied_ids,
        operations=[operation.to_dict() for operation in operations],
        skipped=skipped,
    )
    session.commit()
    return _plan_out(row)


@router.get(
    "/suggestion-plans/{plan_id}",
    response_model=SuggestionPlanOut,
    summary="查看润色应用计划",
)
def get_suggestion_plan(plan_id: str, session: SessionDep) -> SuggestionPlanOut:
    return _plan_out(TaskStore(session).get_suggestion_plan(plan_id))


@router.post(
    "/suggestion-plans/{plan_id}/confirm",
    response_model=SuggestionPlanOut,
    summary="确认润色应用计划（唯一能解锁 apply 的动作）",
)
def confirm_suggestion_plan(
    plan_id: str, request: Request, session: SessionDep
) -> SuggestionPlanOut:
    store = TaskStore(session)
    existing = store.get_suggestion_plan(plan_id)
    require_approval_or_local(store, request, existing.task_id, WRITE_COPY_APPROVAL)
    row = store.confirm_suggestion_plan(plan_id)
    session.commit()
    return _plan_out(row)


@router.post(
    "/suggestion-plans/{plan_id}/apply",
    response_model=ApplySuggestionPlanOut,
    summary="应用已确认的润色计划（写入派生 DOCX，幂等）",
)
def apply_suggestion_plan(
    plan_id: str, request: Request, session: SessionDep
) -> ApplySuggestionPlanOut:
    store = TaskStore(session)
    plan = store.get_suggestion_plan(plan_id)

    if plan.status == "draft":
        raise ConflictError("润色计划尚未确认，不能应用", code="plan_not_confirmed")

    if plan.applied_artifact_id:
        artifact = session.get(ArtifactRow, plan.applied_artifact_id)
        if artifact is None:
            raise NotFoundError("派生 Artifact", plan.applied_artifact_id)
        result = plan.result or {}
        return ApplySuggestionPlanOut(
            plan=_plan_out(plan),
            artifact=artifact_out(artifact),
            changes=list(result.get("changes") or []),
            reused=True,
        )

    thesis = session.get(ArtifactRow, plan.base_artifact_id)
    if thesis is None or thesis.storage_path is None:
        raise NotFoundError("原稿 Artifact", plan.base_artifact_id)
    if thesis.sha256 != plan.base_sha256:
        raise ConflictError("原稿哈希与计划基线不一致", code="artifact_integrity_error")

    operations = [PatchOperation.from_dict(item) for item in plan.operations]
    applied = apply_rewrite_operations(
        store=store,
        storage=request.app.state.artifact_store,
        task_id=plan.task_id,
        thesis=thesis,
        operations=operations,
        suggestion_ids=list(plan.suggestion_ids),
        skipped=list(plan.skipped),
        max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
    )
    store.mark_suggestion_plan_applied(
        plan.id,
        artifact_id=applied.artifact.id,
        result={"changes": list(applied.changes), "sha256": applied.artifact.sha256},
    )
    session.commit()
    return ApplySuggestionPlanOut(
        plan=_plan_out(plan),
        artifact=artifact_out(applied.artifact),
        changes=list(applied.changes),
        reused=applied.reused,
    )


__all__ = ["router"]
