"""统一 ChangeSet API：创建草稿、勾选、确认、应用、复核与渲染。"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from typing import Any, Literal, cast

from fastapi import APIRouter, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from app.agent.layout_fix import latest_base_artifact
from app.api.tasks import (
    ArtifactOut,
    NullableUtcDateTime,
    SessionDep,
    UtcDateTime,
    artifact_out,
)
from app.core.errors import ApiError
from app.core.tickets import issue_for_settings
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import ArtifactRow, ChangeSetRow
from app.persistence.store import TaskStore
from app.services.changesets import ChangeSetService
from app.services.visual_diff import VisualDiffService

router = APIRouter(prefix="/api/v1", tags=["changesets"])

ChangeSetKind = Literal["layout", "rewrite", "edit", "mixed"]
ChangeSetItemStatus = Literal["proposed", "accepted", "rejected"]


class ChangeSetItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    changeset_id: str
    task_id: str
    locator: str
    node_id: str | None = None
    operation: str
    target: dict[str, Any]
    before: Any | None = None
    after: Any | None = None
    reason: str
    source: str
    source_ref: str
    severity: str | None = None
    risk: str
    status: str
    diff: Any | None = None
    order_no: int
    created_at: UtcDateTime
    decided_at: NullableUtcDateTime = None


class ChangeSetOut(BaseModel):
    id: str
    task_id: str
    kind: str
    title: str
    summary: str | None = None
    base_artifact_id: str
    base_sha256: str
    status: str
    approval_id: str | None = None
    applied_artifact_id: str | None = None
    result: dict[str, Any] | None = None
    source_refs: dict[str, Any] | None = None
    created_at: UtcDateTime
    updated_at: UtcDateTime
    approved_at: NullableUtcDateTime = None
    applied_at: NullableUtcDateTime = None
    items: list[ChangeSetItemOut] = Field(default_factory=list)


class ChangeSetItemIn(BaseModel):
    locator: str
    node_id: str | None = None
    operation: str
    target: dict[str, Any] = Field(default_factory=dict)
    before: Any | None = None
    after: Any | None = None
    reason: str = ""
    source: Literal["audit_rule", "layout_fix", "suggestion", "edit", "manual"] = "manual"
    source_ref: str = ""
    severity: str | None = None
    risk: Literal["low", "medium", "high"] = "medium"
    status: ChangeSetItemStatus = "accepted"
    diff: Any | None = None
    order_no: int | None = None


class CreateChangeSetIn(BaseModel):
    kind: ChangeSetKind | None = None
    title: str | None = None
    summary: str | None = None
    rule_paths: list[str] = Field(default_factory=list)
    suggestion_ids: list[str] | None = None
    edit_ids: list[str] | None = None
    items: list[ChangeSetItemIn] | None = None
    base_artifact_id: str | None = None
    source_refs: dict[str, Any] = Field(default_factory=dict)


class ChangeSetItemDecisionIn(BaseModel):
    item_id: str
    decision: Literal["accepted", "rejected", "proposed"]


class PatchChangeSetItemsIn(BaseModel):
    decisions: list[ChangeSetItemDecisionIn] = Field(default_factory=list)
    selected_item_ids: list[str] | None = None


class ChangeSetConfirmOut(BaseModel):
    changeset: ChangeSetOut
    confirmation_id: str
    confirmation_status: str


class ChangeSetApplyOut(BaseModel):
    changeset: ChangeSetOut
    artifact: ArtifactOut
    changes: list[dict[str, Any]]
    skipped: list[dict[str, Any]]
    applied_item_ids: list[str]
    applied_suggestion_ids: list[str]
    applied_edit_ids: list[str]
    reused: bool


class ChangeSetVerifyOut(BaseModel):
    changeset_id: str
    resolved: list[dict[str, Any]]
    remaining: list[dict[str, Any]]
    needs_review: list[dict[str, Any]]
    counts: dict[str, int]
    checksum: str


class ChangeSetRenderOut(BaseModel):
    changeset_id: str
    artifact: ArtifactOut
    page_count: int


VisualDiffStatus = Literal["unchanged", "modified", "added", "removed"]


class PageDiffOut(BaseModel):
    """单页视觉对比结果；图片地址需配合 VisualDiffOut.ticket 访问。"""

    page: int
    base_page: int | None = None
    revised_page: int | None = None
    status: VisualDiffStatus
    diff_ratio: float
    base_image_url: str | None = None
    revised_image_url: str | None = None
    highlight_image_url: str | None = None


class VisualDiffOut(BaseModel):
    changeset_id: str
    base_artifact_id: str
    revised_artifact_id: str
    base_pages: int
    revised_pages: int
    page_delta: int
    changed_pages: int
    pages: list[PageDiffOut]
    ticket: str = ""
    ticket_expires_in: int = 0


def _service(request: Request, session: Any) -> ChangeSetService:
    return ChangeSetService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )


def _out(service: ChangeSetService, row: ChangeSetRow) -> ChangeSetOut:
    return ChangeSetOut(
        id=row.id,
        task_id=row.task_id,
        kind=row.kind,
        title=row.title,
        summary=row.summary,
        base_artifact_id=row.base_artifact_id,
        base_sha256=row.base_sha256,
        status=row.status,
        approval_id=row.approval_id,
        applied_artifact_id=row.applied_artifact_id,
        result=row.result,
        source_refs=row.source_refs,
        created_at=row.created_at,
        updated_at=row.updated_at,
        approved_at=row.approved_at,
        applied_at=row.applied_at,
        items=[ChangeSetItemOut.model_validate(item) for item in service.items(row.id)],
    )


def _base_for_manual(
    store: TaskStore,
    session: Any,
    task_id: str,
    base_artifact_id: str | None,
) -> ArtifactRow:
    if base_artifact_id is not None:
        row = session.get(ArtifactRow, base_artifact_id)
        if row is None or row.task_id != task_id:
            raise NotFoundError("基线 Artifact", base_artifact_id)
        return row
    base = latest_base_artifact(store, task_id)
    if base is None or base.storage_path is None:
        raise ConflictError("没有可应用的论文原稿", code="no_thesis_artifact")
    return base


@router.post(
    "/tasks/{task_id}/changesets",
    response_model=ChangeSetOut,
    status_code=201,
    summary="创建 ChangeSet 草稿（排版修复/润色/修改提案/手动 items）",
)
def create_changeset(
    task_id: str,
    payload: CreateChangeSetIn,
    request: Request,
    session: SessionDep,
) -> ChangeSetOut:
    store = TaskStore(session)
    store.require_task(task_id)
    service = _service(request, session)
    kind = payload.kind
    if kind is None:
        if payload.items is not None:
            kind = "mixed"
        elif payload.edit_ids is not None:
            kind = "edit"
        elif payload.suggestion_ids is not None:
            kind = "rewrite"
        else:
            kind = "layout"

    if payload.items is not None:
        base = _base_for_manual(store, session, task_id, payload.base_artifact_id)
        items = [
            {
                "locator": item.locator,
                "node_id": item.node_id,
                "operation": item.operation,
                "target": dict(item.target),
                "before": item.before,
                "after": item.after,
                "reason": item.reason,
                "source": item.source,
                "source_ref": item.source_ref or f"manual:{index}",
                "severity": item.severity,
                "risk": item.risk,
                "status": item.status,
                "diff": item.diff,
                "order_no": item.order_no if item.order_no is not None else index,
            }
            for index, item in enumerate(payload.items)
        ]
        row = service.create_draft(
            task_id,
            kind=kind,
            title=payload.title or "手动变更集",
            summary=payload.summary,
            base_artifact_id=base.id,
            base_sha256=base.sha256,
            items=items,
            source_refs=payload.source_refs,
        )
    elif kind == "edit":
        row = service.create_edit_draft(
            task_id,
            edit_ids=payload.edit_ids,
            include_pending=payload.edit_ids is not None,
            title=payload.title or "批量应用修改提案",
            summary=payload.summary,
            source_refs=payload.source_refs,
        )
    elif kind == "rewrite":
        row = service.create_rewrite_draft(
            task_id,
            suggestion_ids=payload.suggestion_ids,
            title=payload.title or "润色应用计划",
            summary=payload.summary,
            source_refs=payload.source_refs,
        )
    elif kind == "layout":
        row = service.create_layout_draft(
            task_id,
            rule_paths=payload.rule_paths,
            title=payload.title or "排版修复草稿",
            summary=payload.summary,
            source_refs=payload.source_refs,
        )
    else:
        raise ConflictError("mixed 类型需要显式提供 items", code="changeset_items_required")
    session.commit()
    return _out(service, row)


@router.get(
    "/changesets/{changeset_id}",
    response_model=ChangeSetOut,
    summary="查看 ChangeSet 及其变更项",
)
def get_changeset(
    changeset_id: str,
    request: Request,
    session: SessionDep,
) -> ChangeSetOut:
    service = _service(request, session)
    return _out(service, service.get(changeset_id))


@router.patch(
    "/changesets/{changeset_id}/items",
    response_model=ChangeSetOut,
    summary="批量勾选/拒绝变更项（仅 draft 状态）",
)
def patch_changeset_items(
    changeset_id: str,
    payload: PatchChangeSetItemsIn,
    request: Request,
    session: SessionDep,
) -> ChangeSetOut:
    service = _service(request, session)
    row = service.decide_items(
        changeset_id,
        decisions=[item.model_dump() for item in payload.decisions],
        selected_item_ids=payload.selected_item_ids,
    )
    session.commit()
    return _out(service, row)


@router.post(
    "/changesets/{changeset_id}/confirm",
    response_model=ChangeSetConfirmOut,
    summary="发起 changeset_review 确认单（payload.changeset_id 精确绑定）",
)
def confirm_changeset(
    changeset_id: str,
    request: Request,
    session: SessionDep,
) -> ChangeSetConfirmOut:
    service = _service(request, session)
    confirmation = service.confirm(changeset_id)
    session.commit()
    row = service.get(changeset_id)
    return ChangeSetConfirmOut(
        changeset=_out(service, row),
        confirmation_id=confirmation.id,
        confirmation_status=confirmation.status,
    )


@router.post(
    "/changesets/{changeset_id}/apply",
    response_model=ChangeSetApplyOut,
    summary="单事务应用变更集（基线校验、一次性消费授权、幂等）",
)
def apply_changeset(
    changeset_id: str,
    request: Request,
    session: SessionDep,
) -> ChangeSetApplyOut:
    service = _service(request, session)
    result = service.apply(changeset_id)
    session.commit()
    return ChangeSetApplyOut(
        changeset=_out(service, result.changeset),
        artifact=artifact_out(result.artifact),
        changes=list(result.changes),
        skipped=list(result.skipped),
        applied_item_ids=list(result.applied_item_ids),
        applied_suggestion_ids=list(result.applied_suggestion_ids),
        applied_edit_ids=list(result.applied_edit_ids),
        reused=result.reused,
    )


@router.post(
    "/changesets/{changeset_id}/verify",
    response_model=ChangeSetVerifyOut,
    summary="重新解析派生稿并复核已解决/残余问题",
)
def verify_changeset(
    changeset_id: str,
    request: Request,
    session: SessionDep,
) -> ChangeSetVerifyOut:
    service = _service(request, session)
    data = service.verify(changeset_id)
    return ChangeSetVerifyOut(changeset_id=changeset_id, **data)


@router.post(
    "/changesets/{changeset_id}/render",
    response_model=ChangeSetRenderOut,
    summary="渲染派生稿页面（缺失时明确不可用）",
)
def render_changeset(
    changeset_id: str,
    request: Request,
    session: SessionDep,
) -> ChangeSetRenderOut:
    service = _service(request, session)
    artifact, page_count = service.render(changeset_id)
    session.commit()
    return ChangeSetRenderOut(
        changeset_id=changeset_id,
        artifact=artifact_out(artifact),
        page_count=page_count,
    )


def _visual_service(request: Request, session: Any) -> VisualDiffService:
    return VisualDiffService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )


def _visual_image_url(changeset_id: str, image_id: str | None) -> str | None:
    if not image_id:
        return None
    return f"/api/v1/changesets/{changeset_id}/visual-diff/images/{image_id}"


def _issue_visual_ticket(request: Request, changeset_id: str) -> tuple[str, int]:
    try:
        return issue_for_settings(
            request.app.state.settings, scope="visual_diff_image", changeset_id=changeset_id
        )
    except ApiError as exc:
        # local/test 未配置 API Token：保持单机零配置可访问，不签发弱票据。
        if exc.code == "ticket_unavailable":
            return "", 0
        raise


@router.post(
    "/changesets/{changeset_id}/visual-diff",
    response_model=VisualDiffOut,
    summary="生成基线稿与修复稿的 PDF 页级视觉对比（需 LibreOffice；图片走短期票据）",
)
def visual_diff_changeset(
    changeset_id: str,
    request: Request,
    session: SessionDep,
) -> VisualDiffOut:
    service = _visual_service(request, session)
    runner = getattr(request.app.state, "job_runner", None)
    slot_factory = getattr(runner, "render_slot", None)
    slot: AbstractContextManager[None] = (
        cast(Callable[[], AbstractContextManager[None]], slot_factory)()
        if callable(slot_factory)
        else nullcontext()
    )
    # 与异步渲染作业共用同一渲染并发信号量（默认 1），避免同步渲染绕过上限。
    with slot:
        result = service.generate(changeset_id)
    session.commit()
    report = result.report
    pages = [
        PageDiffOut(
            page=item.page,
            base_page=item.base_page,
            revised_page=item.revised_page,
            status=item.status,
            diff_ratio=item.diff_ratio,
            base_image_url=_visual_image_url(
                changeset_id, result.image_ids.get((item.page, "base"))
            ),
            revised_image_url=_visual_image_url(
                changeset_id, result.image_ids.get((item.page, "revised"))
            ),
            highlight_image_url=_visual_image_url(
                changeset_id, result.image_ids.get((item.page, "highlight"))
            ),
        )
        for item in report.pages
    ]
    ticket, expires_in = _issue_visual_ticket(request, changeset_id)
    return VisualDiffOut(
        changeset_id=changeset_id,
        base_artifact_id=result.base_artifact_id,
        revised_artifact_id=result.revised_artifact_id,
        base_pages=report.base_pages,
        revised_pages=report.revised_pages,
        page_delta=report.page_delta,
        changed_pages=report.changed_pages,
        pages=pages,
        ticket=ticket,
        ticket_expires_in=expires_in,
    )


@router.get(
    "/changesets/{changeset_id}/visual-diff/images/{image_id}",
    summary="取视觉对比图片（短期签名票据或 Bearer 访问）",
    responses={200: {"content": {"image/png": {}}, "description": "PNG 图片"}},
)
def visual_diff_image(
    changeset_id: str,
    image_id: str,
    request: Request,
    session: SessionDep,
) -> Response:
    service = _visual_service(request, session)
    path = service.image_file(changeset_id, image_id)
    return Response(
        content=path.read_bytes(),
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


__all__ = ["router"]
