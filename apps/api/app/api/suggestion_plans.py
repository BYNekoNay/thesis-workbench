"""润色应用计划 API（Deprecated 过渡适配层）。

旧路径与 DTO 不变；内部委托 ``ChangeSetService``，同步投影 ``suggestion_plans``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.domain.errors import ConflictError
from app.models.agent import SuggestionPlanRow
from app.persistence.store import TaskStore, new_id
from app.services.changesets import LOCAL_ENVS, ChangeSetService

router = APIRouter(prefix="/api/v1", tags=["suggestion-plans"])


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


def _service(request: Request, session: Any) -> ChangeSetService:
    return ChangeSetService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )


def _changeset_id(service: ChangeSetService, plan_id: str) -> str:
    changeset_id = service.legacy_id("suggestion_plan", plan_id)
    if service.get_optional(changeset_id) is None:
        raise ConflictError(
            "润色计划尚未同步到统一 ChangeSet，请先执行 ChangeSet 回填",
            code="changeset_not_synced",
        )
    return changeset_id


@router.post(
    "/tasks/{task_id}/suggestion-plans",
    response_model=SuggestionPlanOut,
    status_code=201,
    summary="从已接受建议生成润色应用计划（draft，快照操作）",
    deprecated=True,
)
def create_suggestion_plan(
    task_id: str, request: Request, session: SessionDep
) -> SuggestionPlanOut:
    service = _service(request, session)
    plan_id = new_id("splan")
    service.create_rewrite_draft(
        task_id,
        legacy_plan_id=plan_id,
        title="润色应用计划",
        summary="从已接受润色建议固化的段落重写快照",
    )
    session.commit()
    return _plan_out(TaskStore(session).get_suggestion_plan(plan_id))


@router.get(
    "/suggestion-plans/{plan_id}",
    response_model=SuggestionPlanOut,
    summary="查看润色应用计划",
    deprecated=True,
)
def get_suggestion_plan(plan_id: str, session: SessionDep) -> SuggestionPlanOut:
    return _plan_out(TaskStore(session).get_suggestion_plan(plan_id))


@router.post(
    "/suggestion-plans/{plan_id}/confirm",
    response_model=SuggestionPlanOut,
    summary="确认润色应用计划（唯一能解锁 apply 的动作）",
    deprecated=True,
)
def confirm_suggestion_plan(
    plan_id: str, request: Request, session: SessionDep
) -> SuggestionPlanOut:
    store = TaskStore(session)
    store.get_suggestion_plan(plan_id)
    service = _service(request, session)
    changeset_id = _changeset_id(service, plan_id)
    local_mode = request.app.state.settings.app_env.value in LOCAL_ENVS
    service.approve_for_legacy(changeset_id, local_mode=local_mode)
    row = store.confirm_suggestion_plan(plan_id)
    session.commit()
    return _plan_out(row)


@router.post(
    "/suggestion-plans/{plan_id}/apply",
    response_model=ApplySuggestionPlanOut,
    summary="应用已确认的润色计划（写入派生 DOCX，幂等）",
    deprecated=True,
)
def apply_suggestion_plan(
    plan_id: str, request: Request, session: SessionDep
) -> ApplySuggestionPlanOut:
    store = TaskStore(session)
    plan = store.get_suggestion_plan(plan_id)
    if plan.status == "draft":
        raise ConflictError("润色计划尚未确认，不能应用", code="plan_not_confirmed")
    service = _service(request, session)
    changeset_id = _changeset_id(service, plan_id)
    try:
        result = service.apply(
            changeset_id,
            allow_local_bypass=True,
            approval_code="changeset_review_required",
        )
    except ConflictError as exc:
        if exc.code == "changeset_base_stale":
            raise ConflictError(
                "原稿哈希与计划基线不一致", code="artifact_integrity_error"
            ) from exc
        raise
    session.commit()
    plan = store.get_suggestion_plan(plan_id)
    return ApplySuggestionPlanOut(
        plan=_plan_out(plan),
        artifact=artifact_out(result.artifact),
        changes=list(result.changes),
        reused=result.reused,
    )


__all__ = ["router"]
