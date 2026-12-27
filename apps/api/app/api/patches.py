"""修复计划 API（Deprecated 过渡适配层）。

路径与响应 DTO 保持不变；内部委托 ``ChangeSetService``：创建时同步投影
``patch_plans``，确认时创建 ``changeset_review``，应用/复核/渲染统一走 ChangeSet。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.domain.errors import ConflictError
from app.persistence.store import TaskStore, new_id
from app.services.changesets import ChangeSetService

router = APIRouter(prefix="/api/v1", tags=["patches"])


class PatchPlanOut(BaseModel):
    id: str
    task_id: str
    status: str
    base_artifact_id: str
    base_sha256: str
    operations: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    applied_artifact_id: str | None = None
    created_at: str
    confirmed_at: str | None = None


class CreatePatchPlanIn(BaseModel):
    rule_paths: list[str] = Field(default_factory=list)


class ApplyOut(BaseModel):
    plan: PatchPlanOut
    artifact: ArtifactOut
    changes: list[dict[str, Any]]
    artifact_sha256: str


class VerifyOut(BaseModel):
    plan_id: str
    resolved: list[dict[str, Any]]
    remaining: list[dict[str, Any]]
    needs_review: list[dict[str, Any]]
    counts: dict[str, int]
    checksum: str


class RenderOut(BaseModel):
    artifact: ArtifactOut
    page_count: int


class PatchPlanApprovalOut(BaseModel):
    """请求确认的结果：计划本身 + 那张待用户批准的确认单。"""

    plan: PatchPlanOut
    confirmation_id: str
    confirmation_status: str


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _plan_out(row: Any) -> PatchPlanOut:
    return PatchPlanOut(
        id=row.id,
        task_id=row.task_id,
        status=row.status,
        base_artifact_id=row.base_artifact_id,
        base_sha256=row.base_sha256,
        operations=list(row.operations),
        skipped=list(row.skipped),
        applied_artifact_id=row.applied_artifact_id,
        created_at=_iso(row.created_at) or "",
        confirmed_at=_iso(row.confirmed_at),
    )


def _service(request: Request, session: Any) -> ChangeSetService:
    return ChangeSetService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )


def _changeset_id(service: ChangeSetService, plan_id: str) -> str:
    changeset_id = service.legacy_id("patch_plan", plan_id)
    if service.get_optional(changeset_id) is None:
        raise ConflictError(
            "修复计划尚未同步到统一 ChangeSet，请先执行 ChangeSet 回填",
            code="changeset_not_synced",
        )
    return changeset_id


@router.post(
    "/tasks/{task_id}/patch-plans",
    response_model=PatchPlanOut,
    status_code=201,
    summary="根据审计结果生成修复计划（draft）",
    deprecated=True,
)
def create_patch_plan(
    task_id: str, payload: CreatePatchPlanIn, request: Request, session: SessionDep
) -> PatchPlanOut:
    service = _service(request, session)
    plan_id = new_id("plan")
    service.create_layout_draft(
        task_id,
        rule_paths=payload.rule_paths,
        legacy_plan_id=plan_id,
        title="修复计划",
        summary="由审计结果生成的可修复排版操作",
    )
    session.commit()
    row = TaskStore(session).get_patch_plan(plan_id)
    return _plan_out(row)


@router.get(
    "/patch-plans/{plan_id}",
    response_model=PatchPlanOut,
    summary="查看修复计划",
    deprecated=True,
)
def get_patch_plan(plan_id: str, session: SessionDep) -> PatchPlanOut:
    return _plan_out(TaskStore(session).get_patch_plan(plan_id))


@router.post(
    "/patch-plans/{plan_id}/confirm",
    response_model=PatchPlanApprovalOut,
    summary="发起修复计划确认（人批准后才生效）",
    deprecated=True,
)
def confirm_patch_plan(plan_id: str, request: Request, session: SessionDep) -> PatchPlanApprovalOut:
    store = TaskStore(session)
    row = store.get_patch_plan(plan_id)
    service = _service(request, session)
    changeset_id = _changeset_id(service, plan_id)
    confirmation = service.confirm(
        changeset_id,
        step_id="patch",
        title="确认修复计划",
        summary=f"批准后才会把 {len(row.operations)} 项修改写到论文副本上；原稿保持不变。",
        payload_extra={"plan_id": plan_id},
    )
    session.commit()
    return PatchPlanApprovalOut(
        plan=_plan_out(row),
        confirmation_id=confirmation.id,
        confirmation_status=confirmation.status,
    )


@router.post(
    "/patch-plans/{plan_id}/apply",
    response_model=ApplyOut,
    summary="应用到副本（幂等）",
    deprecated=True,
)
def apply_patch_plan(plan_id: str, request: Request, session: SessionDep) -> ApplyOut:
    store = TaskStore(session)
    row = store.get_patch_plan(plan_id)
    service = _service(request, session)
    changeset_id = _changeset_id(service, plan_id)
    result = service.apply(
        changeset_id,
        allow_local_bypass=False,
        allow_legacy_patch_plan=True,
        approval_code="patch_plan_approval_required",
    )
    session.commit()
    row = store.get_patch_plan(plan_id)
    return ApplyOut(
        plan=_plan_out(row),
        artifact=artifact_out(result.artifact),
        changes=list(result.changes),
        artifact_sha256=result.artifact.sha256,
    )


@router.post(
    "/patch-plans/{plan_id}/verify",
    response_model=VerifyOut,
    summary="重新解析并复核",
    deprecated=True,
)
def verify_patch_plan(plan_id: str, request: Request, session: SessionDep) -> VerifyOut:
    row = TaskStore(session).get_patch_plan(plan_id)
    service = _service(request, session)
    changeset_id = _changeset_id(service, plan_id)
    data = service.verify(changeset_id, not_applied_code="plan_not_applied")
    return VerifyOut(plan_id=row.id, **data)


@router.post(
    "/patch-plans/{plan_id}/render",
    response_model=RenderOut,
    summary="渲染页面（缺失时明确不可用）",
    deprecated=True,
)
def render_patch_plan(plan_id: str, request: Request, session: SessionDep) -> RenderOut:
    TaskStore(session).get_patch_plan(plan_id)
    service = _service(request, session)
    changeset_id = _changeset_id(service, plan_id)
    artifact, page_count = service.render(changeset_id, not_applied_code="plan_not_applied")
    session.commit()
    return RenderOut(artifact=artifact_out(artifact), page_count=page_count)


__all__ = ["router"]
