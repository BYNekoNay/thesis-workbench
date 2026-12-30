"""任务审计记录导出。

0.5 验收：导出的审计记录必须包含**解析器、规则版本、模型调用摘要、用户确认和所有变更**。
这里把分散在各表与各 Artifact 里的信息聚合成一份可离线保存的 JSON：

- ``documents``：每份 DocumentIR 的解析器、版本、源文件哈希、结构计数与警告；
- ``rule_pack``：任务当时确认的规则包版本与规则内容；
- ``confirmations``：所有确认单（决议、时间、条目）；
- ``patch_plans`` / ``derived_artifacts``：修复计划、应用结果与逐条变更；
  （``patch_plans`` / ``suggestion_plans`` 字段为向后兼容的 ChangeSet 投影视图，
  原历史表已在迁移 0021 中下线，不再直接读取旧表）
- ``model_calls``：只含元数据与哈希，不含提示词、正文或 Key；
- ``suggestions``：润色建议与逐条决策；
- ``events``：append-only 事件流（落库前已脱敏）。

``checksum`` 对除 ``generated_at`` 外的全部内容做规范化哈希：同一任务、同一状态
导出两次的 checksum 相同，可以直接比对"这次导出的内容有没有变"。
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.tasks import SessionDep
from app.models.agent import (
    ArtifactRow,
    ChangeSetItemRow,
    ChangeSetRow,
    EditRow,
    EventRow,
    IssueDecisionRow,
    ModelCallRow,
)
from app.persistence.artifacts import load_active_ir
from app.persistence.model_calls import model_calls_for_task
from app.persistence.store import TaskStore, canonical_json, sha256_text, utcnow
from app.storage.local import LocalArtifactStore
from document_ir import DocumentIR, DocumentParseError
from rule_engine import PackStatus, RulePack, audit_document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["audit"])

EXPORT_SCHEMA_VERSION = "task-audit-export/v1"


class AuditExportOut(BaseModel):
    schema_version: str
    generated_at: str
    checksum: str
    task: dict[str, Any]
    documents: list[dict[str, Any]]
    rule_pack: dict[str, Any] | None
    audit_reports: list[dict[str, Any]]
    confirmations: list[dict[str, Any]]
    patch_plans: list[dict[str, Any]]
    suggestion_plans: list[dict[str, Any]]
    rewrite_applications: list[dict[str, Any]]
    derived_artifacts: list[dict[str, Any]]
    artifacts: list[dict[str, Any]]
    suggestions: list[dict[str, Any]]
    edits: list[dict[str, Any]]
    issue_decisions: list[dict[str, Any]]
    model_calls: list[dict[str, Any]]
    events: list[dict[str, Any]]
    summary: dict[str, Any]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


# ------------------------------------------------------------------ 序列化


def _artifact_summary(row: ArtifactRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "step_id": row.step_id,
        "kind": row.kind,
        "name": row.name,
        "sha256": row.sha256,
        "size_bytes": row.size_bytes,
        "role": row.role,
        "filename": row.filename,
        "media_type": row.media_type,
        "origin": row.origin,
        "confirmed": row.confirmed,
        "created_at": _iso(row.created_at),
        "download_path": f"/api/v1/artifacts/{row.id}/download" if row.storage_path else None,
    }


def _document_summary(row: ArtifactRow, artifacts: list[ArtifactRow]) -> dict[str, Any]:
    try:
        ir = DocumentIR.from_dict(row.content)
    except (DocumentParseError, KeyError, TypeError) as exc:
        return {
            "artifact_id": row.id,
            "name": row.name,
            "error": getattr(exc, "code", type(exc).__name__),
        }
    source = next((item for item in artifacts if item.sha256 == ir.source.sha256), None)
    return {
        "artifact_id": row.id,
        "name": row.name,
        "filename": ir.source.filename,
        "sha256": ir.source.sha256,
        "media_type": ir.source.media_type,
        "role": source.role if source is not None else None,
        "parser": ir.source.parser,
        "parser_version": ir.source.parser_version,
        "parsed_at": _iso(ir.source.parsed_at),
        "page_count": ir.source.page_count,
        "counts": ir.counts,
        "warnings": list(ir.warnings),
    }


def _rule_pack_summary(pack_row: Any) -> dict[str, Any] | None:
    if pack_row is None:
        return None
    return {
        "pack_id": pack_row.pack_id,
        "version": pack_row.version,
        "status": pack_row.status,
        "checksum": pack_row.checksum,
        "parent_version": pack_row.parent_version,
        "created_at": _iso(pack_row.created_at),
        "confirmed_at": _iso(pack_row.confirmed_at),
        "content": pack_row.content,
    }


def _confirmation_summary(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "step_id": row.step_id,
        "kind": row.kind,
        "status": row.status,
        "title": row.title,
        "summary": row.summary,
        "items": list(row.items),
        "payload": row.payload,
        "result": row.result,
        "requested_at": _iso(row.requested_at),
        "resolved_at": _iso(row.resolved_at),
        "resolved_by": row.resolved_by,
        "decision_note": row.decision_note,
    }


def _changeset_operations(items: list[ChangeSetItemRow]) -> list[dict[str, Any]]:
    return [
        {
            "op": item.operation,
            "target_locator": item.locator,
            "old_value": item.before,
            "new_value": item.after,
            "rule_id": item.source_ref,
        }
        for item in items
    ]


def _plan_summary(row: ChangeSetRow, items: list[ChangeSetItemRow]) -> dict[str, Any]:
    refs = row.source_refs or {}
    return {
        "id": row.id,
        "status": row.status,
        "base_artifact_id": row.base_artifact_id,
        "base_sha256": row.base_sha256,
        "operations": _changeset_operations(items),
        "skipped": list(refs.get("skipped") or []),
        "applied_artifact_id": row.applied_artifact_id,
        "result": row.result,
        "created_at": _iso(row.created_at),
        "confirmed_at": _iso(row.approved_at),
        "applied_at": _iso(row.applied_at),
    }


def _suggestion_plan_summary(row: ChangeSetRow, items: list[ChangeSetItemRow]) -> dict[str, Any]:
    refs = row.source_refs or {}
    summary = _plan_summary(row, items)
    summary["suggestion_ids"] = list(refs.get("suggestion_ids") or [])
    return summary


def _suggestion_summary(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "paragraph_node_id": row.paragraph_node_id,
        "locator": row.locator,
        "original": row.original,
        "suggested": row.suggested,
        "reason": row.reason,
        "risk": row.risk,
        "status": row.status,
        "violations": list(row.violations),
        "diff": list(row.diff),
        "model_provider": row.model_provider,
        "model_name": row.model_name,
        "created_at": _iso(row.created_at),
        "decided_at": _iso(row.decided_at),
    }


def _edit_summary(row: EditRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "paragraph_node_id": row.paragraph_node_id,
        "locator": row.locator,
        "operation": row.operation,
        "original": row.original,
        "suggested": row.suggested,
        "reason": row.reason,
        "status": row.status,
        "applied_artifact_id": row.applied_artifact_id,
        "created_at": _iso(row.created_at),
        "decided_at": _iso(row.decided_at),
        "applied_at": _iso(row.applied_at),
    }


def _issue_decision_summary(row: IssueDecisionRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "fingerprint": row.fingerprint,
        "category": row.category,
        "code": row.code,
        "severity": row.severity,
        "locator": row.locator,
        "message": row.message,
        "current": row.current,
        "expected": row.expected,
        "suggested_action": row.suggested_action,
        "status": row.status,
        "note": row.note,
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
    }


def _model_call_summary(row: ModelCallRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "step_id": row.step_id,
        "provider": row.provider,
        "model": row.model,
        "model_version": row.model_version,
        "prompt_template": row.prompt_template,
        "purpose": row.purpose,
        "status": row.status,
        "error_code": row.error_code,
        "attempts": row.attempts,
        "latency_ms": row.latency_ms,
        "prompt_chars": row.prompt_chars,
        "response_chars": row.response_chars,
        "prompt_sha256": row.prompt_sha256,
        "response_sha256": row.response_sha256,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "cost_usd": row.cost_usd,
        "destination": row.destination,
        "created_at": _iso(row.created_at),
    }


def _event_summary(row: EventRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "seq": row.seq,
        "type": row.type,
        "occurred_at": _iso(row.occurred_at),
        "schema_version": row.schema_version,
        "actor": row.actor,
        "payload": row.payload,
    }


def _all_events(store: TaskStore, task_id: str) -> list[EventRow]:
    """导出不截断：按 seq 分页读完整事件流。"""
    rows: list[EventRow] = []
    after = 0
    while True:
        batch = store.events(task_id, after_seq=after, limit=500)
        if not batch:
            return rows
        rows.extend(batch)
        after = batch[-1].seq


# ------------------------------------------------------------------ 构建


def build_audit_export(
    session: Session, task_id: str, storage: LocalArtifactStore | None = None
) -> AuditExportOut:
    """构造完整审计记录；REST 接口与导出打包共用同一份数据。

    只读的 ``/audit/run`` 不落 Artifact；若任务尚无持久化审计报告，则基于当前
    已确认规则包与有效基线 DocumentIR 现场计算一次汇总，避免导出报告与终审
    Checklist 的 P0–P3 数据恒为空。
    """
    store = TaskStore(session)
    task = store.require_task(task_id)

    artifacts = store.artifacts(task_id)
    confirmations = store.confirmations(task_id)
    changeset_rows = list(
        session.execute(
            select(ChangeSetRow)
            .where(ChangeSetRow.task_id == task_id)
            .order_by(ChangeSetRow.created_at, ChangeSetRow.id)
        ).scalars()
    )
    items_by_changeset: dict[str, list[ChangeSetItemRow]] = {}
    for cs in changeset_rows:
        items_by_changeset[cs.id] = list(
            session.execute(
                select(ChangeSetItemRow)
                .where(ChangeSetItemRow.changeset_id == cs.id)
                .order_by(ChangeSetItemRow.order_no, ChangeSetItemRow.id)
            ).scalars()
        )
    plans = [cs for cs in changeset_rows if cs.kind == "layout"]
    suggestion_plans = [cs for cs in changeset_rows if cs.kind == "rewrite"]
    suggestions = store.suggestions(task_id)
    edits = store.edits(task_id)
    issue_decisions = list(
        session.execute(
            select(IssueDecisionRow)
            .where(IssueDecisionRow.task_id == task_id)
            .order_by(IssueDecisionRow.severity, IssueDecisionRow.locator)
        ).scalars()
    )
    model_calls = model_calls_for_task(session, task_id)
    events = _all_events(store, task_id)

    documents = [
        _document_summary(row, artifacts) for row in artifacts if row.kind == "document_ir"
    ]
    audit_reports = [
        {
            "artifact_id": row.id,
            "name": row.name,
            "sha256": row.sha256,
            "created_at": _iso(row.created_at),
            "content": row.content,
        }
        for row in artifacts
        if row.kind == "audit_report"
    ]
    derived = [_artifact_summary(row) for row in artifacts if row.origin in {"derived", "rendered"}]
    rewrite_applications = [
        {
            "artifact_id": row.id,
            "name": row.name,
            "sha256": row.sha256,
            "created_at": _iso(row.created_at),
            "base_sha256": (row.content or {}).get("base_sha256"),
            "suggestion_ids": list((row.content or {}).get("suggestion_ids") or []),
            "changes": list((row.content or {}).get("changes") or []),
        }
        for row in artifacts
        if row.kind == "rewritten_docx"
    ]
    model_calls_data = [_model_call_summary(row) for row in model_calls]

    latest_audit = audit_reports[-1]["content"] if audit_reports else None
    if latest_audit is None:
        try:
            pack_row = store.current_rule_pack(task_id)
            if pack_row is not None:
                pack = RulePack.from_dict(pack_row.content)
                if pack.status is PackStatus.confirmed:
                    ir = load_active_ir(session, task_id, storage)
                    live_report = audit_document(ir, pack)
                    latest_audit = {
                        "counts": live_report.counts,
                        "checksum": live_report.checksum,
                    }
        except Exception:
            logger.warning("live audit fallback failed for task %s", task_id, exc_info=True)
    summary = {
        "artifacts": len(artifacts),
        "documents": len(documents),
        "confirmations": dict(Counter(row.status for row in confirmations)),
        "patch_plans": {
            "total": len(plans),
            "applied": sum(1 for row in plans if row.status == "applied"),
        },
        "suggestion_plans": {
            "total": len(suggestion_plans),
            "applied": sum(1 for row in suggestion_plans if row.status == "applied"),
        },
        "rewrite_applications": len(rewrite_applications),
        "model_calls": dict(Counter(item["status"] for item in model_calls_data)),
        "suggestions": dict(Counter(row.status for row in suggestions)),
        "edits": dict(Counter(row.status for row in edits)),
        "issue_decisions": dict(Counter(row.status for row in issue_decisions)),
        "events": len(events),
        "active_artifact_id": task.active_artifact_id,
        "auto_apply_edits": bool(task.auto_apply_edits),
        "audit_counts": latest_audit.get("counts") if latest_audit else None,
    }

    payload: dict[str, Any] = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "task": {
            "id": task.id,
            "goal": task.goal,
            "status": task.status,
            "pause_reason": task.pause_reason,
            "failure_reason": task.failure_reason,
            "rule_pack_id": task.rule_pack_id,
            "rule_pack_version": task.rule_pack_version,
            "content_review": task.content_review,
            "auto_apply_edits": task.auto_apply_edits,
            "active_artifact_id": task.active_artifact_id,
            "source_artifact_ids": list(task.source_artifact_ids or []),
            "created_at": _iso(task.created_at),
            "updated_at": _iso(task.updated_at),
        },
        "documents": documents,
        "rule_pack": _rule_pack_summary(store.current_rule_pack(task_id)),
        "audit_reports": audit_reports,
        "confirmations": [_confirmation_summary(row) for row in confirmations],
        "patch_plans": [_plan_summary(row, items_by_changeset[row.id]) for row in plans],
        "suggestion_plans": [
            _suggestion_plan_summary(row, items_by_changeset[row.id]) for row in suggestion_plans
        ],
        "rewrite_applications": rewrite_applications,
        "derived_artifacts": derived,
        "artifacts": [_artifact_summary(row) for row in artifacts],
        "suggestions": [_suggestion_summary(row) for row in suggestions],
        "edits": [_edit_summary(row) for row in edits],
        "issue_decisions": [_issue_decision_summary(row) for row in issue_decisions],
        "model_calls": model_calls_data,
        "events": [_event_summary(row) for row in events],
        "summary": summary,
    }
    checksum = sha256_text(canonical_json(payload))
    return AuditExportOut(
        generated_at=_iso(utcnow()) or "",
        checksum=checksum,
        **payload,
    )


# ------------------------------------------------------------------ 路由


@router.get(
    "/tasks/{task_id}/audit-export",
    response_model=AuditExportOut,
    summary="导出完整审计记录（解析器、规则版本、模型调用、确认与变更）",
)
def export_task_audit(
    task_id: str,
    request: Request,
    session: SessionDep,
    response: Response,
    download: Annotated[bool, Query(description="加上附件下载头")] = False,
) -> AuditExportOut:
    result = build_audit_export(session, task_id, storage=request.app.state.artifact_store)
    if download:
        safe_name = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in task_id)
        response.headers["Content-Disposition"] = (
            f'attachment; filename="task-{safe_name}-audit.json"'
        )
    return result


__all__ = ["EXPORT_SCHEMA_VERSION", "router"]
