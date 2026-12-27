"""段落润色建议接口：切片 → 模型 → 保护项校验 → 逐条决策。

三条边界在这里落地（0.5 验收）：

- 只发送被选中的段落，发送范围随响应返回，可核对；
- 模型非法 JSON 或建议对不上任何段落 → 502，且不落库、不改原稿；
- 改动了数字/单位/公式/引用的建议落库即 ``needs_review``，接受返回 409
  ``suggestion_blocked``；拒绝不产生任何派生 Artifact。

生成与判定刻意分开：生成只写 ``suggestions`` 表，决策只改状态；
在接入"应用建议"之前，任何路径都不会改动论文原稿。
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agent.guards import EXTERNAL_SEND_APPROVAL, require_approval
from app.agent.layout_fix import latest_base_artifact
from app.agent.rewrite_apply import prepare_rewrite_operations
from app.agent.suggestion_flow import (
    build_rewrite_request,
    generate_suggestions,
    select_rewrite_slices,
)
from app.api.tasks import (
    ArtifactOut,
    ConfirmationOut,
    NullableUtcDateTime,
    SessionDep,
    UtcDateTime,
    artifact_out,
)
from app.domain.confirmation import ConfirmationKind
from app.domain.errors import ConflictError
from app.domain.events import Actor, EventType, PendingEvent
from app.persistence.artifacts import load_active_ir
from app.persistence.store import TaskStore
from app.services.changesets import ChangeSetService
from model_gateway import ModelGateway
from rule_engine.rewrite import select_paragraphs

router = APIRouter(prefix="/api/v1", tags=["suggestions"])

SuggestionStatus = Literal["pending", "needs_review", "accepted", "rejected"]


# --------------------------------------------------------------------- 模型


class CreateSuggestionsIn(BaseModel):
    max_paragraphs: int = Field(
        default=5, ge=1, le=5, description="本次最多发送几个正文段落（上限 5）"
    )
    min_chars: int = Field(default=20, ge=1, le=500, description="短于该长度的段落不参与润色")
    paragraph_ids: list[str] | None = Field(
        default=None, max_length=200, description="只润色这些段落（与章节过滤取交集）"
    )
    section_ids: list[str] | None = Field(
        default=None, max_length=200, description="只润色这些章节下的段落"
    )
    page_from: int | None = Field(
        default=None, ge=1, le=999, description="估算起始页（DOCX 为估算值）"
    )
    page_to: int | None = Field(
        default=None, ge=1, le=999, description="估算结束页（DOCX 为估算值）"
    )


class SuggestionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    paragraph_node_id: str
    locator: str
    original: str
    suggested: str
    reason: str
    risk: str
    status: str
    violations: list[str]
    diff: list[dict[str, Any]]
    model_provider: str | None = None
    model_name: str | None = None
    created_at: UtcDateTime
    decided_at: NullableUtcDateTime = None


class SendingScopeOut(BaseModel):
    """这次模型调用"把什么发到哪里"。正文之外的段落不在请求里。"""

    destination: str
    purpose: str
    external: bool
    message_count: int
    prompt_chars: int
    paragraphs: list[str] = Field(description="本次发送的段落 locator 列表")


class SuggestionBatchOut(BaseModel):
    task_id: str
    suggestions: list[SuggestionOut]
    pending: int
    needs_review: int
    skipped: list[dict[str, Any]]
    warnings: list[str]
    sending_scope: SendingScopeOut
    degraded: bool


class SuggestionListOut(BaseModel):
    task_id: str
    suggestions: list[SuggestionOut]
    counts: dict[str, int]


class RewriteSectionOut(BaseModel):
    id: str
    title: str | None = None
    level: int | None = None
    paragraph_count: int


class RewriteCandidateOut(BaseModel):
    id: str
    locator: str
    text: str
    section_id: str | None = None
    section_title: str | None = None
    section_level: int | None = None
    page: int | None = None
    estimated_page: int | None = None


class RewriteCandidatesOut(BaseModel):
    task_id: str
    sections: list[RewriteSectionOut]
    paragraphs: list[RewriteCandidateOut]


class DecideSuggestionIn(BaseModel):
    decision: Literal["accepted", "rejected"]


class ApplySuggestionsOut(BaseModel):
    task_id: str
    artifact: ArtifactOut
    changes: list[dict[str, Any]]
    applied_suggestion_ids: list[str]
    skipped: list[dict[str, Any]]
    reused: bool


# --------------------------------------------------------------------- 路由


@router.post(
    "/tasks/{task_id}/suggestions",
    response_model=SuggestionBatchOut,
    status_code=201,
    summary="生成段落润色建议（模型只看到被选中的段落）",
)
def create_suggestions(
    task_id: str,
    payload: CreateSuggestionsIn,
    request: Request,
    session: SessionDep,
) -> SuggestionBatchOut:
    store = TaskStore(session)
    store.require_task(task_id)
    ir = load_active_ir(session, task_id, request.app.state.artifact_store)

    # 这一步会把选中段落发给外部模型，必须先有人批准发送范围，并在外发前原子占用授权单。
    approval = require_approval(store, task_id, EXTERNAL_SEND_APPROVAL, consume=False)
    session.commit()
    claimed = store.consume_confirmation(
        approval.id, marker={"consumed_by": EXTERNAL_SEND_APPROVAL.code, "purpose": "rewrite"}
    )
    session.commit()
    if not claimed:
        raise ConflictError(
            "该外部发送授权单已被其他请求使用，请重新确认发送范围",
            code="confirmation_already_consumed",
        )

    gateway: ModelGateway = request.app.state.model_gateway
    batch = generate_suggestions(
        gateway=gateway,
        registry=request.app.state.tool_registry,
        store=store,
        task_id=task_id,
        ir=ir,
        max_paragraphs=payload.max_paragraphs,
        min_chars=payload.min_chars,
        paragraph_ids=payload.paragraph_ids,
        section_ids=payload.section_ids,
        page_from=payload.page_from,
        page_to=payload.page_to,
    )
    # 外发授权已在模型调用前原子占用，这里不再重复消费。
    session.commit()
    return SuggestionBatchOut(
        task_id=task_id,
        suggestions=[SuggestionOut.model_validate(row) for row in batch.saved],
        pending=batch.pending,
        needs_review=batch.needs_review,
        skipped=batch.skipped,
        warnings=list(batch.tool_result.warnings),
        sending_scope=SendingScopeOut(
            destination=batch.scope.destination,
            purpose=batch.scope.purpose,
            external=batch.scope.external,
            message_count=batch.scope.message_count,
            prompt_chars=batch.scope.prompt_chars,
            paragraphs=[item.locator for item in batch.slices],
        ),
        degraded=batch.response.degraded,
    )


@router.post(
    "/tasks/{task_id}/suggestions/request-rewrite-scope",
    response_model=ConfirmationOut,
    summary="为发送润色范围发起 rewrite_scope 确认单（供界面在 409 后引导批准）",
)
def request_rewrite_scope_confirmation(
    task_id: str,
    request: Request,
    session: SessionDep,
    payload: CreateSuggestionsIn | None = None,
) -> ConfirmationOut:
    store = TaskStore(session)
    store.require_task(task_id)
    pending = next(
        (
            item
            for item in store.confirmations(task_id)
            if item.kind == ConfirmationKind.rewrite_scope.value and item.status == "pending"
        ),
        None,
    )
    if pending is not None:
        return ConfirmationOut.model_validate(pending)

    params = payload or CreateSuggestionsIn()
    ir = load_active_ir(session, task_id, request.app.state.artifact_store)
    slices = select_rewrite_slices(
        ir,
        max_paragraphs=params.max_paragraphs,
        min_chars=params.min_chars,
        paragraph_ids=params.paragraph_ids,
        section_ids=params.section_ids,
        page_from=params.page_from,
        page_to=params.page_to,
    )
    model_request = build_rewrite_request(slices)
    gateway = request.app.state.model_gateway
    scope = gateway.scope(model_request) if gateway is not None else None
    destination = scope.destination if scope is not None else "unknown"
    external = scope.external if scope is not None else False
    items = [
        {
            "id": item.id,
            "label": item.locator,
            "detail": f"{item.section_title or '未分节'}｜{item.text[:100]}",
            "risk": "medium" if external else "low",
        }
        for item in slices
    ]
    confirmation = store.create_confirmation(
        task_id=task_id,
        step_id="suggestions",
        kind=ConfirmationKind.rewrite_scope,
        title="确认润色发送范围",
        summary=(
            f"确认后才会把以上 {len(slices)} 个段落发送到 {destination}；拒绝则不会调用模型。"
        ),
        items=items,
        payload={
            "destination": destination,
            "external": external,
            "paragraph_ids": [item.id for item in slices],
        },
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
    "/tasks/{task_id}/suggestions/request-apply-approval",
    response_model=ConfirmationOut,
    summary="为应用润色建议发起 changeset_review 确认单（payload.changeset_id 精确绑定）",
    deprecated=True,
)
def request_suggestion_apply_approval(
    task_id: str, request: Request, session: SessionDep
) -> ConfirmationOut:
    store = TaskStore(session)
    store.require_task(task_id)
    service = ChangeSetService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )
    pending = next(
        (
            item
            for item in reversed(store.confirmations(task_id))
            if item.kind == ConfirmationKind.changeset_review.value
            and item.status == "pending"
            and (item.payload or {}).get("changeset_id")
        ),
        None,
    )
    if pending is not None:
        return ConfirmationOut.model_validate(pending)

    accepted = [row for row in store.suggestions(task_id) if row.status == "accepted"]
    summary_text = (
        f"将把已接受的 {len(accepted)} 条润色建议写入论文副本；原稿不变，拒绝则不改动文件。"
    )
    if accepted:
        changeset = service.create_rewrite_draft(
            task_id,
            title="确认应用润色建议",
            summary=summary_text,
        )
    else:
        base = latest_base_artifact(store, task_id)
        changeset = service.create_draft(
            task_id,
            kind="rewrite",
            title="确认应用润色建议",
            summary="当前没有已接受的润色建议可应用。",
            base_artifact_id=base.id if base else "",
            base_sha256=base.sha256 if base else "",
            items=[],
            source_refs={"source": "suggestion", "suggestion_ids": [], "skipped": []},
        )
    confirmation = service.confirm(
        changeset.id,
        step_id="suggestions",
        title="确认应用润色建议",
        summary=summary_text,
        payload_extra={"accepted": len(accepted)},
    )
    session.commit()
    return ConfirmationOut.model_validate(confirmation)


@router.get(
    "/tasks/{task_id}/suggestions",
    response_model=SuggestionListOut,
    summary="任务下的润色建议（可按状态筛选）",
)
def list_suggestions(
    task_id: str,
    session: SessionDep,
    status: Annotated[SuggestionStatus | None, Query()] = None,
) -> SuggestionListOut:
    store = TaskStore(session)
    store.require_task(task_id)
    rows = store.suggestions(task_id)

    counts = {"pending": 0, "needs_review": 0, "accepted": 0, "rejected": 0}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    if status is not None:
        rows = [row for row in rows if row.status == status]

    return SuggestionListOut(
        task_id=task_id,
        suggestions=[SuggestionOut.model_validate(row) for row in rows],
        counts=counts,
    )


@router.get(
    "/tasks/{task_id}/rewrite-candidates",
    response_model=RewriteCandidatesOut,
    summary="可润色的正文段落候选（含章节上下文）",
)
def list_rewrite_candidates(
    task_id: str,
    request: Request,
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    min_chars: Annotated[int, Query(ge=1, le=500)] = 20,
) -> RewriteCandidatesOut:
    store = TaskStore(session)
    store.require_task(task_id)
    slices = select_paragraphs(
        load_active_ir(session, task_id, request.app.state.artifact_store),
        max_paragraphs=limit,
        min_chars=min_chars,
    )

    sections: dict[str, RewriteSectionOut] = {}
    for item in slices:
        if item.section_id is None:
            continue
        existing = sections.get(item.section_id)
        if existing is None:
            sections[item.section_id] = RewriteSectionOut(
                id=item.section_id,
                title=item.section_title,
                level=item.section_level,
                paragraph_count=1,
            )
        else:
            existing.paragraph_count += 1

    return RewriteCandidatesOut(
        task_id=task_id,
        sections=list(sections.values()),
        paragraphs=[RewriteCandidateOut(**item.to_dict()) for item in slices],
    )


@router.post(
    "/tasks/{task_id}/suggestions/apply",
    response_model=ApplySuggestionsOut,
    summary="把已接受的润色建议应用到论文副本（只写派生 Artifact）",
    deprecated=True,
)
def apply_suggestions(
    task_id: str,
    request: Request,
    session: SessionDep,
) -> ApplySuggestionsOut:
    store = TaskStore(session)
    store.require_task(task_id)
    service = ChangeSetService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )
    accepted_ids = {row.id for row in store.suggestions(task_id) if row.status == "accepted"}

    # 幂等重放：同一批 accepted 建议已应用过，直接返回同一个派生副本。
    if accepted_ids:
        applied_row = service.applied_for_suggestions(task_id, accepted_ids)
        if applied_row is not None and applied_row.applied_artifact_id:
            result = service.apply(applied_row.id)
            return ApplySuggestionsOut(
                task_id=task_id,
                artifact=artifact_out(result.artifact),
                changes=list(result.changes),
                applied_suggestion_ids=list(result.applied_suggestion_ids),
                skipped=list(result.skipped),
                reused=True,
            )

    # 只认绑定到当前 ChangeSet 的 changeset_review；旧 suggestion_review 不再放行。
    authorized = service.authorized_changeset(task_id, kind="rewrite")
    if authorized is None:
        raise ConflictError(
            "应用润色建议需要先发起并批准 changeset_review 确认单",
            code="suggestion_review_required",
            details={"changeset_id": None},
        )
    if not accepted_ids:
        raise ConflictError("没有已接受的润色建议", code="no_accepted_suggestions")

    # 应用前按当前库内建议重新校验保护项，防止批准后被篡改。
    ir = load_active_ir(session, task_id, request.app.state.artifact_store)
    operations, skipped, current_ids = prepare_rewrite_operations(ir, store.suggestions(task_id))
    if not operations:
        raise ConflictError(
            "没有可应用的已接受建议",
            code="no_applicable_suggestions",
            details={"skipped": skipped},
        )
    approved_ids = set((authorized.source_refs or {}).get("suggestion_ids") or [])
    if set(current_ids) != approved_ids:
        raise ConflictError(
            "已接受的润色建议与已批准的变更集不一致，请重新发起 changeset_review 确认",
            code="suggestion_review_required",
            details={"changeset_id": authorized.id},
        )

    result = service.apply(
        authorized.id,
        allow_local_bypass=False,
        approval_code="suggestion_review_required",
    )
    session.commit()
    return ApplySuggestionsOut(
        task_id=task_id,
        artifact=artifact_out(result.artifact),
        changes=list(result.changes),
        applied_suggestion_ids=list(result.applied_suggestion_ids),
        skipped=list(result.skipped),
        reused=result.reused,
    )


@router.post(
    "/suggestions/{suggestion_id}/decision",
    response_model=SuggestionOut,
    summary="接受或拒绝一条润色建议",
)
def decide_suggestion(
    suggestion_id: str,
    payload: DecideSuggestionIn,
    session: SessionDep,
) -> SuggestionOut:
    store = TaskStore(session)
    row = store.decide_suggestion(suggestion_id, decision=payload.decision)
    session.commit()
    return SuggestionOut.model_validate(row)


__all__ = ["router"]
