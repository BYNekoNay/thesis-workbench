"""确定性分析与修复接口：写副本的修复统一委托 ChangeSetService。

非 local/test 环境 ``/fixes/*`` 的 ``apply=true`` 必须先生成 pending
``changeset_review`` 确认单并返回 409，严禁免守卫直写副本；local/test 允许
通过 ChangeSetService 直通应用，但同样完整落库 ``changesets`` + ``changeset_items``。
"""

from __future__ import annotations

import hashlib
from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.agent.agent_tools import (
    AgentToolContext,
    run_numbering_fixes,
    run_structure_fixes,
)
from app.agent.fix_pipeline import ALL_CATEGORIES, run_fix_pipeline
from app.agent.layout_fix import latest_base_artifact
from app.agent.layout_plan import build_layout_operations
from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.domain.errors import ConflictError, DomainError
from app.persistence.artifacts import load_active_ir, load_task_ir
from app.persistence.issues import sync_issues
from app.persistence.store import TaskStore
from app.services.changesets import LOCAL_ENVS, ChangeSetService
from rule_engine import PackStatus, RulePack, audit_document

router = APIRouter(prefix="/api/v1", tags=["analysis"])


class AuditRunOut(BaseModel):
    task_id: str
    report: dict[str, Any]
    counts: dict[str, int]
    checksum: str
    warnings: list[str] = Field(default_factory=list)


class FixIn(BaseModel):
    apply: bool = True


class FixOut(BaseModel):
    task_id: str
    created: int
    applied: int
    edits: list[dict[str, Any]] = Field(default_factory=list)
    needs_review: list[dict[str, Any]] = Field(default_factory=list)
    duplicates: list[dict[str, Any]] = Field(default_factory=list)
    dangling: list[dict[str, Any]] = Field(default_factory=list)
    artifact: ArtifactOut | None = None
    skipped: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


def _service(request: Request, session: Any) -> ChangeSetService:
    return ChangeSetService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )


def _local_mode(request: Request) -> bool:
    return request.app.state.settings.app_env.value in LOCAL_ENVS


def _op_counts(changes: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for change in changes:
        key = str(change.get("op") or "unknown")
        counts[key] = counts.get(key, 0) + 1
    return counts


@router.post(
    "/tasks/{task_id}/audit/run",
    response_model=AuditRunOut,
    summary="用当前已确认规则包跑一次审计（不写 Artifact）",
)
def run_audit(task_id: str, request: Request, session: SessionDep) -> AuditRunOut:
    store = TaskStore(session)
    store.require_task(task_id)
    row = store.current_rule_pack(task_id)
    if row is None:
        raise ConflictError(
            "该任务还没有规则包：先调用 /rules/school 或上传模板生成规则",
            code="no_rule_pack",
        )
    pack = RulePack.from_dict(row.content)
    if pack.status is not PackStatus.confirmed:
        raise ConflictError(
            f"规则包状态为 {pack.status.value}，确认后才能审计",
            code="rule_pack_not_confirmed",
        )
    ir = load_active_ir(session, task_id, request.app.state.artifact_store)
    report = audit_document(ir, pack)
    warnings: list[str] = []
    if ir.source.media_type == "application/pdf" or ir.source.filename.lower().endswith(".pdf"):
        warnings.append(
            "PDF 来源仅支持文本与结构层面的核查，暂不支持样式、页边距、页眉页脚、"
            "图表题注等版式审计；相关规则在 PDF 文档上不会产生问题项，请下载原文件人工核对。"
        )
    payload = report.to_dict()
    payload["warnings"] = warnings
    return AuditRunOut(
        task_id=task_id,
        report=payload,
        counts=report.counts,
        checksum=report.checksum,
        warnings=warnings,
    )


def _block_pending_review(
    session: Any,
    changeset_id: str,
    confirmation_id: str,
    *,
    title: str,
) -> None:
    # 被风控拦下时要先持久化 pending ChangeSet 与确认单，再返回 409。
    session.commit()
    raise ConflictError(
        f"{title}需要用户先批准 changeset_review 确认单（仅 local/test 允许直通）",
        code="changeset_review_required",
        details={"changeset_id": changeset_id, "confirmation_id": confirmation_id},
    )


def _run_fix(handler: Any, task_id: str, payload: FixIn, request: Request, session: Any) -> FixOut:
    store = TaskStore(session)
    store.require_task(task_id)
    load_task_ir(session, task_id)
    before = {row.id for row in store.edits(task_id)}
    context = AgentToolContext(session=session, store=store, task_id=task_id)
    result = handler(context)
    session.flush()

    created_ids = [row.id for row in store.edits(task_id) if row.id not in before]
    if result.get("error") == "document_not_ready":
        session.rollback()
        raise ConflictError(
            str(result.get("message") or "论文尚未解析"), code="document_not_parsed"
        )
    out = FixOut(
        task_id=task_id,
        created=len(created_ids),
        applied=0,
        edits=list(result.get("edits") or []),
        needs_review=list(result.get("needs_review") or []),
        duplicates=list(result.get("duplicates") or []),
        dangling=list(result.get("dangling") or []),
        error=result.get("message") if result.get("error") else None,
    )
    if result.get("error") or not payload.apply or not created_ids:
        session.commit()
        return out

    service = _service(request, session)
    handler_name = getattr(handler, "__name__", "fix")
    changeset = service.create_edit_draft(
        task_id,
        edit_ids=created_ids,
        include_pending=True,
        title=f"确定性修复：{handler_name}",
        summary=f"{handler_name} 生成的 {len(created_ids)} 条修改提案",
        source_refs={"source": "layout_fix", "handler": handler_name},
    )
    if not _local_mode(request):
        confirmation = service.confirm(
            changeset.id,
            step_id="fixes",
            title="确认应用修复提案",
            summary=f"批准后才会把 {len(created_ids)} 条确定性修复写入论文副本。",
        )
        _block_pending_review(
            session,
            changeset.id,
            confirmation.id,
            title="应用修复提案",
        )
    applied = service.apply(changeset.id, allow_local_bypass=True)
    out.applied = len(applied.applied_edit_ids)
    out.artifact = artifact_out(applied.artifact)
    out.skipped = list(applied.skipped)
    session.commit()
    return out


@router.post(
    "/tasks/{task_id}/fixes/structure",
    response_model=FixOut,
    summary="确定性修复标题结构（缺空格/空标题/伪标题/编号重排）",
    deprecated=True,
)
def fix_structure(task_id: str, payload: FixIn, request: Request, session: SessionDep) -> FixOut:
    return _run_fix(run_structure_fixes, task_id, payload, request, session)


@router.post(
    "/tasks/{task_id}/fixes/numbering",
    response_model=FixOut,
    summary="确定性修复编号（图/表/公式题注 + 参考文献顺序）",
    deprecated=True,
)
def fix_numbering(task_id: str, payload: FixIn, request: Request, session: SessionDep) -> FixOut:
    return _run_fix(run_numbering_fixes, task_id, payload, request, session)


class TypographyOut(BaseModel):
    task_id: str
    created: int
    applied: int
    artifact: ArtifactOut | None = None
    changes: list[dict[str, Any]] = Field(default_factory=list)
    op_counts: dict[str, int] = Field(default_factory=dict)
    skipped: list[dict[str, Any]] = Field(default_factory=list)
    audit_before: dict[str, int] = Field(default_factory=dict)
    reused: bool = False
    error: str | None = None


def _typography_out(task_id: str, result: dict[str, Any]) -> TypographyOut:
    artifact = result.get("artifact")
    return TypographyOut(
        task_id=task_id,
        created=int(result.get("created") or 0),
        applied=int(result.get("applied") or 0),
        artifact=artifact_out(artifact) if artifact is not None else None,
        changes=list(result.get("changes") or []),
        op_counts=dict(result.get("op_counts") or {}),
        skipped=list(result.get("skipped") or []),
        audit_before=dict(result.get("audit_before") or {}),
        reused=bool(result.get("reused")),
        error=result.get("error"),
    )


def _typography_core(
    service: ChangeSetService,
    store: TaskStore,
    session: Any,
    task_id: str,
    storage: Any,
    *,
    apply: bool,
    local_mode: bool,
) -> tuple[dict[str, Any], tuple[str, str] | None]:
    pack_row = store.current_rule_pack(task_id)
    if pack_row is None:
        raise ConflictError("该任务还没有规则包", code="no_rule_pack")
    pack = RulePack.from_dict(pack_row.content)
    if pack.status is not PackStatus.confirmed:
        raise ConflictError("规则包尚未确认，不能修排版", code="rule_pack_not_confirmed")
    base = latest_base_artifact(store, task_id)
    if base is None or base.storage_path is None:
        raise ConflictError("没有可修复的论文原稿", code="no_thesis_artifact")
    source = storage.resolve(base.storage_path)
    if hashlib.sha256(source.read_bytes()).hexdigest() != base.sha256:
        raise ConflictError("原稿哈希与上传时不一致", code="artifact_integrity_error")
    ir = load_active_ir(session, task_id, storage, artifact_id=base.id)
    report = audit_document(ir, pack)
    operations, skipped = build_layout_operations(list(report.to_dict()["findings"]), set())
    out: dict[str, Any] = {
        "created": len(operations),
        "applied": 0,
        "reused": False,
        "artifact": None,
        "changes": [],
        "op_counts": {},
        "skipped": skipped[:200],
        "audit_before": dict(report.counts),
        "error": None,
    }
    if not operations or not apply:
        return out, None
    try:
        changeset = service.create_layout_draft(
            task_id,
            title="排版修复草稿",
            summary="按已确认规则自动修排版（页边距/字号字体/行距/各级标题）",
            source_refs={"source": "layout_fix"},
        )
    except ConflictError as exc:
        if exc.code == "nothing_to_fix":
            return out, None
        raise
    if not local_mode:
        confirmation = service.confirm(
            changeset.id,
            step_id="fixes",
            title="确认排版修复",
            summary=f"批准后才会把 {len(operations)} 项排版修复写入论文副本。",
        )
        return out, (changeset.id, confirmation.id)
    try:
        result = service.apply(changeset.id, allow_local_bypass=True)
    except DomainError as exc:
        out["error"] = exc.code
        return out, None
    changes = list(result.changes)
    out.update(
        {
            "applied": len(result.applied_item_ids),
            "reused": result.reused,
            "artifact": result.artifact,
            "changes": changes[:200],
            "op_counts": _op_counts(changes),
            "skipped": list(result.skipped)[:200],
        }
    )
    return out, None


@router.post(
    "/tasks/{task_id}/fixes/typography",
    response_model=TypographyOut,
    summary="按已确认规则自动修排版（页边距/字号字体/行距/各级标题）",
    deprecated=True,
)
def fix_typography(
    task_id: str, payload: FixIn, request: Request, session: SessionDep
) -> TypographyOut:
    store = TaskStore(session)
    store.require_task(task_id)
    service = _service(request, session)
    out, pending = _typography_core(
        service,
        store,
        session,
        task_id,
        request.app.state.artifact_store,
        apply=payload.apply,
        local_mode=_local_mode(request),
    )
    if pending is not None:
        _block_pending_review(session, pending[0], pending[1], title="应用排版修复")
    session.commit()
    return _typography_out(task_id, out)


class FixRunIn(BaseModel):
    categories: list[str] = Field(default_factory=lambda: list(ALL_CATEGORIES))
    max_passes: int = Field(default=2, ge=1, le=3)
    apply: bool = True


class FixRunOut(BaseModel):
    task_id: str
    report: dict[str, Any]


@router.post(
    "/tasks/{task_id}/fixes/run",
    response_model=FixRunOut,
    summary="统一修复管线：结构/编号/排版/编辑 + 修复后复核",
    deprecated=True,
)
def fix_run(task_id: str, payload: FixRunIn, request: Request, session: SessionDep) -> FixRunOut:
    store = TaskStore(session)
    store.require_task(task_id)
    service = _service(request, session)
    local_mode = _local_mode(request)

    if local_mode:

        def edit_callback(accepted_ids: list[str]) -> Any:
            if not accepted_ids:
                raise ConflictError("没有已接受的修改提案", code="no_accepted_edits")
            changeset = service.create_edit_draft(
                task_id,
                edit_ids=accepted_ids,
                title="修复管线：修改提案",
                summary=f"修复管线产生并应用的 {len(accepted_ids)} 条修改",
                source_refs={"source": "layout_fix", "handler": "fix_pipeline"},
            )
            return service.apply(changeset.id, allow_local_bypass=True)

        def typography_runner(**kwargs: Any) -> dict[str, Any]:
            result, _pending = _typography_core(
                service,
                store,
                session,
                task_id,
                kwargs["storage"],
                apply=bool(kwargs.get("apply", True)),
                local_mode=True,
            )
            return result

        report = run_fix_pipeline(
            session=session,
            store=store,
            task_id=task_id,
            storage=request.app.state.artifact_store,
            max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
            categories=payload.categories,
            max_passes=payload.max_passes,
            apply=payload.apply,
            edit_apply_callback=edit_callback if payload.apply else None,
            typography_fn=typography_runner,
        )
    elif not payload.apply:
        report = run_fix_pipeline(
            session=session,
            store=store,
            task_id=task_id,
            storage=request.app.state.artifact_store,
            max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
            categories=payload.categories,
            max_passes=payload.max_passes,
            apply=False,
        )
    else:
        # 非 local/test：先跑提案（不写副本），统一落成 pending changeset_review 后返回 409。
        proposed_report = run_fix_pipeline(
            session=session,
            store=store,
            task_id=task_id,
            storage=request.app.state.artifact_store,
            max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
            categories=payload.categories,
            max_passes=payload.max_passes,
            apply=False,
        )
        edit_rows = [row for row in store.edits(task_id) if row.status in {"pending", "accepted"}]
        if edit_rows:
            changeset = service.create_edit_draft(
                task_id,
                include_pending=True,
                title="确认应用修复管线变更",
                summary=f"批准后才会把 {len(edit_rows)} 条修复提案写入论文副本。",
                source_refs={"source": "layout_fix", "handler": "fix_pipeline"},
            )
            confirmation = service.confirm(
                changeset.id,
                step_id="fixes",
                title="确认应用修复管线变更",
                summary=f"批准后才会把 {len(edit_rows)} 条修复提案写入论文副本。",
            )
            _block_pending_review(session, changeset.id, confirmation.id, title="应用修复管线变更")
        _out, pending = _typography_core(
            service,
            store,
            session,
            task_id,
            request.app.state.artifact_store,
            apply=True,
            local_mode=False,
        )
        if pending is not None:
            _block_pending_review(session, pending[0], pending[1], title="应用排版修复")
        report = proposed_report

    rows = sync_issues(session, task_id, report.manual_items)
    by_fingerprint = {row.fingerprint: row for row in rows}
    for item in report.manual_items:
        row = by_fingerprint.get(str(item.get("fingerprint") or ""))
        if row is not None:
            item["id"] = row.id
            item["status"] = row.status
    session.commit()
    return FixRunOut(task_id=task_id, report=report.to_dict())


__all__ = ["router"]
