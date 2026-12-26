"""确定性分析与修复接口：不调用模型，供批量脚本与界面按钮复用。

- ``POST /tasks/{id}/audit/run``：用当前**已确认**规则包跑一次审计（纯函数）；
- ``POST /tasks/{id}/fixes/structure``：标题缺空格 / 空标题 / 伪标题 / 编号重排；
- ``POST /tasks/{id}/fixes/numbering``：图/表/公式题注 + 参考文献顺序。

两个修复接口默认 ``apply=true``：只把**本轮新增**的提案接受并写入副本，历史积压提案不夹带；
与对话里的自动应用口径一致（见 ``app/api/conversations.py`` 的 ``_auto_apply_note``）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

from app.agent.agent_tools import (
    AgentToolContext,
    run_numbering_fixes,
    run_structure_fixes,
)
from app.agent.fix_pipeline import ALL_CATEGORIES, run_fix_pipeline
from app.agent.layout_fix import fix_typography as apply_typography
from app.api.edits import apply_task_edits
from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.domain.errors import ConflictError
from app.persistence.artifacts import load_active_ir, load_task_ir
from app.persistence.issues import sync_issues
from app.persistence.store import TaskStore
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
    # 审计当前版本（active 派生稿），而不是永远审计上传时的原稿。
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


def _run_fix(handler: Any, task_id: str, payload: FixIn, request: Request, session: Any) -> FixOut:
    store = TaskStore(session)
    store.require_task(task_id)
    # 先按统一口径校验原稿与解析状态：没原稿 → no_thesis_artifact；未解析 → document_not_parsed。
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

    for row in store.edits(task_id):
        if row.id in created_ids and row.status == "pending":
            store.decide_edit(row.id, decision="accepted")
    session.flush()
    applied = apply_task_edits(store, request, session, task_id)
    out.applied = len(applied.applied_edit_ids)
    out.artifact = artifact_out(applied.artifact)
    out.skipped = list(applied.skipped)
    session.commit()
    return out


@router.post(
    "/tasks/{task_id}/fixes/structure",
    response_model=FixOut,
    summary="确定性修复标题结构（缺空格/空标题/伪标题/编号重排）",
)
def fix_structure(task_id: str, payload: FixIn, request: Request, session: SessionDep) -> FixOut:
    return _run_fix(run_structure_fixes, task_id, payload, request, session)


@router.post(
    "/tasks/{task_id}/fixes/numbering",
    response_model=FixOut,
    summary="确定性修复编号（图/表/公式题注 + 参考文献顺序）",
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


@router.post(
    "/tasks/{task_id}/fixes/typography",
    response_model=TypographyOut,
    summary="按已确认规则自动修排版（页边距/字号字体/行距/各级标题）",
)
def fix_typography(
    task_id: str, payload: FixIn, request: Request, session: SessionDep
) -> TypographyOut:
    store = TaskStore(session)
    store.require_task(task_id)
    result = apply_typography(
        store=store,
        session=session,
        task_id=task_id,
        storage=request.app.state.artifact_store,
        max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
        apply=payload.apply,
    )
    session.commit()
    return _typography_out(task_id, result)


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
)
def fix_run(task_id: str, payload: FixRunIn, request: Request, session: SessionDep) -> FixRunOut:
    """一次跑完选定类别，并重新解析/审计，返回已解决、残余可修、需人工三类结果。"""
    store = TaskStore(session)
    store.require_task(task_id)
    report = run_fix_pipeline(
        session=session,
        store=store,
        task_id=task_id,
        storage=request.app.state.artifact_store,
        max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
        categories=payload.categories,
        max_passes=payload.max_passes,
        apply=payload.apply,
    )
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
