"""导出打包（Flow G）：把审计记录、变更日志与派生文档登记成一个 Artifact。

设计约束：

- **不覆盖任何中间产物**：导出只读已有 Artifact，压缩包本身登记为新 Artifact；
- **高风险/未确认要显式确认**：存在待确认节点或 P0/P1 问题时，必须传
  ``acknowledged_risks=true``，否则 409 并返回预览；
- **可追溯**：包内 ``manifest.json`` 记录每个文件的 sha256、规则包版本与审计 checksum；
- **确定性**：ZIP 条目按名字排序、时间戳固定为 1980-01-01，同一份内容得到同一份字节。
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.guards import EXPORT_APPROVAL, require_approval
from app.api.audit_export import AuditExportOut, build_audit_export
from app.api.tasks import ArtifactOut, SessionDep, artifact_out
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus, Decision, resolve
from app.domain.errors import ConflictError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import ArtifactRow, ConfirmationRow, TaskRow
from app.persistence.artifacts import latest_thesis_artifact, load_active_ir
from app.persistence.store import TaskStore, new_id, utcnow
from app.services.audit_report import render_audit_report_html
from app.storage.local import LocalArtifactStore
from document_ir.relations import build_relations
from docx_engine.preflight import (
    DocxPackageScan,
    DocxPreflightError,
    scan_docx_bytes,
)
from docx_engine.redline import build_redline_bytes
from docx_engine.text_diff import diff_docx_bytes
from render_engine import RenderUnavailable, render_docx

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["exports"])

EXPORT_BUNDLE_SCHEMA = "export-bundle/v1"
CHANGE_LOG_SCHEMA = "change-log/v1"


class PreflightCheckItem(BaseModel):
    key: str
    label: str
    status: Literal["pass", "warn", "fail"]
    detail: str
    count: int = 0
    locator: str | None = None


class ExportPreviewOut(BaseModel):
    task_id: str
    audit_checksum: str
    audit_counts: dict[str, int] | None
    rule_pack: dict[str, Any] | None
    source: dict[str, Any] | None
    derived: dict[str, Any] | None
    pending_confirmation: dict[str, Any] | None
    pending_suggestions: int
    requires_acknowledgement: bool
    warnings: list[str]
    redline_diff: dict[str, Any] = Field(default_factory=dict)
    preflight_checks: list[PreflightCheckItem] = Field(default_factory=list)


class CreateExportIn(BaseModel):
    acknowledged_risks: bool = False
    include_pdf: bool = False


class ExportBundleOut(BaseModel):
    artifact: ArtifactOut
    manifest: dict[str, Any]
    warnings: list[str]


# ------------------------------------------------------------------ 内部


def _artifact_ref(row: ArtifactRow | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "artifact_id": row.id,
        "name": row.filename or row.name,
        "artifact_name": row.name,
        "kind": row.kind,
        "sha256": row.sha256,
        "size_bytes": row.size_bytes,
        "origin": row.origin,
    }


def _latest_derived(store: TaskStore, task: TaskRow) -> ArtifactRow | None:
    """导出用“当前版本”：优先用户选中的 active，其次最新派生稿。"""
    active = store.active_artifact(task.id)
    if active is not None:
        # 用户显式选中了原稿：当前版本就是原稿，不能再回退到“最新派生稿”。
        if active.kind in {"edited_docx", "patched_docx", "rewritten_docx"}:
            return active
        return None
    candidates = [
        row
        for row in store.artifacts(task.id)
        if row.kind in {"edited_docx", "patched_docx", "rewritten_docx"} and row.storage_path
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda row: (_created_at_key(row), row.id))


def _created_at_key(row: ArtifactRow) -> float:
    value = row.created_at
    if value is None:
        return 0.0
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.timestamp()


def _document_extension(row: ArtifactRow) -> str:
    filename = row.filename or row.name or ""
    suffix = Path(filename).suffix.lower()
    if suffix in {".docx", ".pdf"}:
        return suffix
    media_type = (row.media_type or "").lower()
    if "pdf" in media_type:
        return ".pdf"
    if "wordprocessingml" in media_type or "docx" in media_type:
        return ".docx"
    return suffix or ".docx"


def _read_artifact_bytes(storage: LocalArtifactStore, row: ArtifactRow) -> bytes:
    relative = row.storage_path or ""
    try:
        return storage.resolve(relative).read_bytes()
    except (FileNotFoundError, OSError) as exc:
        raise ConflictError(
            f"Artifact {row.id} 的文件缺失，无法导出",
            code="artifact_file_missing",
            details={"artifact_id": row.id, "name": row.name},
        ) from exc


def _source_artifact(artifacts: list[ArtifactRow]) -> ArtifactRow | None:
    # 与 load_task_ir 共用同一基准稿选择：最新上传或在线编译生成的论文原稿（upload/authored 平权）。
    return latest_thesis_artifact(artifacts, require_storage=True)


def _pending_suggestions(store: TaskStore, task_id: str) -> int:
    return sum(1 for row in store.suggestions(task_id) if row.status in {"pending", "needs_review"})


def _high_risk(audit: AuditExportOut) -> int:
    counts = audit.summary.get("audit_counts") or {}
    return int(counts.get("P0", 0)) + int(counts.get("P1", 0))


def _warnings_for(source: ArtifactRow | None, derived: ArtifactRow | None) -> list[str]:
    warnings: list[str] = []
    if source is None:
        warnings.append("任务没有论文原稿，导出只包含审计记录")
    elif derived is None:
        # 结果扩展名跟随基准稿（PDF 原稿导出的是 documents/result.pdf）。
        result_ext = _document_extension(source)
        warnings.append(f"没有派生稿，documents/result{result_ext} 与原稿相同")
    return warnings


_OBJECT_LABELS = {
    "images": "图片",
    "omml_formulas": "公式",
    "textboxes": "文本框",
    "ole_objects": "嵌入对象",
}
_CROSS_PAGE_CODES = {"table_cross_page", "caption_cross_page"}


def _object_counts_summary(counts: dict[str, int]) -> str:
    return " · ".join(f"{label} {counts.get(key, 0)}" for key, label in _OBJECT_LABELS.items())


def _preflight_checks(
    *,
    store: TaskStore,
    session: Session | None,
    task: TaskRow,
    audit: AuditExportOut,
    source: ArtifactRow | None,
    derived: ArtifactRow | None,
    storage: LocalArtifactStore | None,
    source_bytes: bytes | None = None,
    result_bytes: bytes | None = None,
) -> list[PreflightCheckItem]:
    """聚合 7 项交稿前终审只读核验；不修改任何文档或业务状态。"""
    checks: list[PreflightCheckItem] = []
    audit_counts = audit.summary.get("audit_counts") or {}
    p0_count = int(audit_counts.get("P0", 0) or 0)
    checks.append(
        PreflightCheckItem(
            key="p0_blockers",
            label="P0 阻断项清零",
            status="fail" if p0_count > 0 else "pass",
            detail=(
                f"P0 阻断项 {p0_count} 项，需修复后再交稿" if p0_count > 0 else "P0 阻断项已清零"
            ),
            count=p0_count,
        )
    )

    result_row = derived or source
    bytes_error: str | None = None
    if source is not None:
        if storage is None and (source_bytes is None or result_bytes is None):
            bytes_error = "Artifact 存储不可用"
        else:
            try:
                if source_bytes is None:
                    assert storage is not None
                    source_bytes = _read_artifact_bytes(storage, source)
                if result_bytes is None:
                    if result_row is None or result_row is source:
                        result_bytes = source_bytes
                    else:
                        assert storage is not None
                        result_bytes = _read_artifact_bytes(storage, result_row)
            except ConflictError as exc:
                bytes_error = str(exc)

    is_docx = (
        source is not None
        and result_row is not None
        and _document_extension(source) == ".docx"
        and _document_extension(result_row) == ".docx"
    )
    scan_source: DocxPackageScan | None = None
    scan_result: DocxPackageScan | None = None
    scan_error: str | None = None
    if source is not None and bytes_error is None and is_docx:
        assert source_bytes is not None and result_bytes is not None
        try:
            scan_source = scan_docx_bytes(source_bytes)
            scan_result = (
                scan_source
                if result_row is source or source_bytes == result_bytes
                else scan_docx_bytes(result_bytes)
            )
        except DocxPreflightError as exc:
            scan_error = str(exc)

    # 对象完整性（图片 / 公式 / 文本框 / 嵌入对象）。
    if source is None:
        checks.append(
            PreflightCheckItem(
                key="object_integrity",
                label="图片、公式、文本框与嵌入对象零丢失",
                status="pass",
                detail="任务无论文原稿，无对象丢失风险",
                count=0,
            )
        )
    elif bytes_error is not None:
        checks.append(
            PreflightCheckItem(
                key="object_integrity",
                label="图片、公式、文本框与嵌入对象零丢失",
                status="fail",
                detail=f"无法读取文档核对对象完整性：{bytes_error}",
                count=1,
            )
        )
    elif not is_docx:
        checks.append(
            PreflightCheckItem(
                key="object_integrity",
                label="图片、公式、文本框与嵌入对象零丢失",
                status="pass",
                detail="非 DOCX 文档，导出内容与原稿文件指纹一致，无需对象级扫描",
                count=0,
            )
        )
    elif scan_error is not None or scan_source is None or scan_result is None:
        checks.append(
            PreflightCheckItem(
                key="object_integrity",
                label="图片、公式、文本框与嵌入对象零丢失",
                status="fail",
                detail=f"DOCX 对象完整性扫描失败：{scan_error or '未知错误'}",
                count=1,
            )
        )
    else:
        source_counts = scan_source.object_counts
        result_counts = scan_result.object_counts
        lost = {
            key: max(0, source_counts.get(key, 0) - result_counts.get(key, 0))
            for key in _OBJECT_LABELS
        }
        lost_total = sum(lost.values())
        if lost_total > 0:
            lost_detail = "、".join(
                f"{_OBJECT_LABELS[key]}缺失 {value}" for key, value in lost.items() if value > 0
            )
            checks.append(
                PreflightCheckItem(
                    key="object_integrity",
                    label="图片、公式、文本框与嵌入对象零丢失",
                    status="fail",
                    detail=f"检测到对象丢失：{lost_detail}",
                    count=lost_total,
                )
            )
        else:
            checks.append(
                PreflightCheckItem(
                    key="object_integrity",
                    label="图片、公式、文本框与嵌入对象零丢失",
                    status="pass",
                    detail=f"{_object_counts_summary(source_counts)}，均无丢失",
                    count=0,
                )
            )

    # 正文文字保护（展示真实增删字数）。
    deleted_chars = 0
    inserted_chars = 0
    text_detail: str | None = None
    text_status: Literal["pass", "warn", "fail"] = "pass"
    if source is None:
        text_detail = "任务无论文原稿，正文文字未改动（删 0 字 / 增 0 字）"
    elif bytes_error is not None:
        text_status = "fail"
        text_detail = f"无法读取文档核对正文文字：{bytes_error}"
    elif not is_docx:
        text_detail = "非 DOCX 文档，按文件指纹核对未改动（删 0 字 / 增 0 字）"
    elif scan_error is not None:
        text_status = "fail"
        text_detail = f"无法解析文档核对正文文字：{scan_error}"
    else:
        assert source_bytes is not None and result_bytes is not None
        if source_bytes == result_bytes:
            text_detail = "原稿与派生稿正文文字零改动（删 0 字 / 增 0 字）"
        else:
            try:
                diff = diff_docx_bytes(
                    source_bytes,
                    result_bytes,
                    base_filename=source.filename or source.name,
                    revised_filename=(result_row.filename or result_row.name)
                    if result_row is not None
                    else "result.docx",
                )
                deleted_chars = int(diff.summary.total_deleted_chars)
                inserted_chars = int(diff.summary.total_inserted_chars)
                if deleted_chars or inserted_chars:
                    text_status = "warn"
                    text_detail = (
                        f"相对原稿删 {deleted_chars} 字 / 增 {inserted_chars} 字，"
                        "请确认属于已批准润色或修订"
                    )
                else:
                    text_detail = "原稿与派生稿正文文字零改动（删 0 字 / 增 0 字）"
            except Exception as exc:  # 只读核验失败仅提醒，不阻断导出预览
                logger.warning("preflight text protection diff failed: %s", exc)
                text_status = "warn"
                text_detail = f"正文文字差异扫描失败，请人工复核（{str(exc)[:120]}）"
    checks.append(
        PreflightCheckItem(
            key="text_protection",
            label="正文文字保护",
            status=text_status,
            detail=text_detail,
            count=deleted_chars + inserted_chars,
        )
    )

    # 目录域刷新状态。
    if source is None or not is_docx:
        checks.append(
            PreflightCheckItem(
                key="toc_refresh",
                label="目录域刷新状态",
                status="pass",
                detail="非 DOCX 或无原稿，无需检查自动目录域",
                count=0,
            )
        )
    elif scan_error is not None or scan_result is None:
        checks.append(
            PreflightCheckItem(
                key="toc_refresh",
                label="目录域刷新状态",
                status="fail",
                detail=f"DOCX 目录域扫描失败：{scan_error or '未知错误'}",
                count=1,
            )
        )
    elif scan_result.toc_status == "dirty":
        checks.append(
            PreflightCheckItem(
                key="toc_refresh",
                label="目录域刷新状态",
                status="warn",
                detail="目录域仅带脏标记，请在 Word 中更新目录后重新导出",
                count=1,
            )
        )
    elif scan_result.toc_status == "none":
        checks.append(
            PreflightCheckItem(
                key="toc_refresh",
                label="目录域刷新状态",
                status="warn",
                detail="未检测到自动目录域，请确认手动目录页码无误",
                count=1,
            )
        )
    else:
        checks.append(
            PreflightCheckItem(
                key="toc_refresh",
                label="目录域刷新状态",
                status="pass",
                detail="目录域已刷新，无待更新标记",
                count=0,
            )
        )

    # 残留批注与未接受修订。
    if source is None or not is_docx:
        checks.append(
            PreflightCheckItem(
                key="residual_marks",
                label="残留批注与未接受修订",
                status="pass",
                detail="未发现残留批注与未接受修订",
                count=0,
            )
        )
    elif scan_error is not None or scan_result is None:
        checks.append(
            PreflightCheckItem(
                key="residual_marks",
                label="残留批注与未接受修订",
                status="fail",
                detail=f"DOCX 批注与修订扫描失败：{scan_error or '未知错误'}",
                count=1,
            )
        )
    else:
        marks = scan_result.comments_count + scan_result.revisions_count
        if marks > 0:
            checks.append(
                PreflightCheckItem(
                    key="residual_marks",
                    label="残留批注与未接受修订",
                    status="warn",
                    detail=(
                        f"残留批注 {scan_result.comments_count} 条 · "
                        f"未接受修订 {scan_result.revisions_count} 处，请在交稿前清理"
                    ),
                    count=marks,
                )
            )
        else:
            checks.append(
                PreflightCheckItem(
                    key="residual_marks",
                    label="残留批注与未接受修订",
                    status="pass",
                    detail="未发现残留批注与未接受修订",
                    count=0,
                )
            )

    # 图/表/参考文献编号与引用闭环（复用 relations 报告）。
    relations_report = None
    relations_error: str | None = None
    if session is not None and source is not None and storage is not None:
        try:
            relations_report = build_relations(load_active_ir(session, task.id, storage))
        except Exception as exc:
            relations_error = str(exc)
    if relations_report is None:
        if source is None:
            checks.append(
                PreflightCheckItem(
                    key="numbering_closure",
                    label="图/表/参考文献编号与引用闭环",
                    status="pass",
                    detail="尚无论文正文，无需核对编号与引用闭环",
                    count=0,
                )
            )
        else:
            detail = (
                f"未能核对编号与引用闭环：{relations_error[:100]}"
                if relations_error
                else "当前环境无法读取正文解析结果，请运行体检确认编号与引用闭环"
            )
            checks.append(
                PreflightCheckItem(
                    key="numbering_closure",
                    label="图/表/参考文献编号与引用闭环",
                    status="warn",
                    detail=detail,
                    count=1,
                )
            )
    else:
        rel_counts = relations_report.counts
        closure_issues = [
            issue for issue in relations_report.issues if issue.code not in _CROSS_PAGE_CODES
        ]
        closure_detail = (
            f"图 {rel_counts.get('figures', 0)} · 表 {rel_counts.get('tables', 0)} · "
            f"公式 {rel_counts.get('equations', 0)} · "
            f"参考文献 {rel_counts.get('reference_entries', 0)} 条；"
            + ("编号与引用闭环一致" if not closure_issues else f"闭环问题 {len(closure_issues)} 项")
        )
        checks.append(
            PreflightCheckItem(
                key="numbering_closure",
                label="图/表/参考文献编号与引用闭环",
                status="warn" if closure_issues else "pass",
                detail=closure_detail,
                count=len(closure_issues),
                locator=closure_issues[0].locator if closure_issues else None,
            )
        )

    # 空白页与跨页高风险版式告警。
    if source is None:
        checks.append(
            PreflightCheckItem(
                key="layout_risk",
                label="空白页与跨页高风险版式",
                status="pass",
                detail="尚无论文原稿，无版式风险",
                count=0,
            )
        )
    elif not is_docx:
        checks.append(
            PreflightCheckItem(
                key="layout_risk",
                label="空白页与跨页高风险版式",
                status="pass",
                detail="非 DOCX 文档，跳过空白页与跨页风险扫描",
                count=0,
            )
        )
    elif scan_error is not None or scan_result is None:
        checks.append(
            PreflightCheckItem(
                key="layout_risk",
                label="空白页与跨页高风险版式",
                status="fail",
                detail=f"DOCX 版式风险扫描失败：{scan_error or '未知错误'}",
                count=1,
            )
        )
    else:
        cross_page_issues = list(
            issue
            for issue in (relations_report.issues if relations_report is not None else ())
            if issue.code in _CROSS_PAGE_CODES
        )
        risk_counts = {
            "blank": scan_result.blank_page_count,
            "rows": scan_result.rows_without_cant_split,
            "cross": len(cross_page_issues),
        }
        risk_total = sum(risk_counts.values())
        if risk_total > 0:
            checks.append(
                PreflightCheckItem(
                    key="layout_risk",
                    label="空白页与跨页高风险版式",
                    status="warn",
                    detail=(
                        f"空白页风险 {risk_counts['blank']} 处 · "
                        f"未设置禁止跨页断行的表格行 {risk_counts['rows']} 行 · "
                        f"跨页估算提醒 {risk_counts['cross']} 项"
                    ),
                    count=risk_total,
                    locator=cross_page_issues[0].locator if cross_page_issues else None,
                )
            )
        else:
            checks.append(
                PreflightCheckItem(
                    key="layout_risk",
                    label="空白页与跨页高风险版式",
                    status="pass",
                    detail="未发现空白页或高风险跨页版式",
                    count=0,
                )
            )
    return checks


def _preview(
    store: TaskStore,
    task: TaskRow,
    audit: AuditExportOut,
    *,
    session: Session | None = None,
    storage: LocalArtifactStore | None = None,
) -> ExportPreviewOut:
    artifacts = store.artifacts(task.id)
    source = _source_artifact(artifacts)
    derived = _latest_derived(store, task)
    pending = store.pending_confirmation(task.id)
    warnings = _warnings_for(source, derived)
    redline_diff = _preview_redline_diff(
        source=source,
        derived=derived,
        audit=audit.model_dump(mode="json"),
        storage=storage,
    )
    preflight = _preflight_checks(
        store=store,
        session=session,
        task=task,
        audit=audit,
        source=source,
        derived=derived,
        storage=storage,
    )
    return ExportPreviewOut(
        task_id=task.id,
        audit_checksum=audit.checksum,
        audit_counts=audit.summary.get("audit_counts"),
        rule_pack=audit.rule_pack,
        source=_artifact_ref(source),
        derived=_artifact_ref(derived),
        pending_confirmation=(
            {"id": pending.id, "kind": pending.kind, "title": pending.title}
            if pending is not None
            else None
        ),
        pending_suggestions=_pending_suggestions(store, task.id),
        requires_acknowledgement=pending is not None or _high_risk(audit) > 0,
        warnings=warnings,
        redline_diff=redline_diff,
        preflight_checks=preflight,
    )


def _preview_redline_diff(
    *,
    source: ArtifactRow | None,
    derived: ArtifactRow | None,
    audit: dict[str, Any],
    storage: LocalArtifactStore | None,
) -> dict[str, Any]:
    """导出预览里提前透出修订对比稿生成口径与统计；失败只降级不阻断预览。"""
    if source is None:
        return {"included": False, "reason": "no_source"}
    if derived is None:
        return {"included": False, "reason": "no_derived"}
    if storage is None:
        return {"included": False, "reason": "storage_unavailable"}
    try:
        source_bytes = _read_artifact_bytes(storage, source)
        result_bytes = _read_artifact_bytes(storage, derived)
    except ConflictError:
        return {"included": False, "reason": "artifact_file_missing"}
    _, info, _ = _build_redline_artifact(
        source_bytes=source_bytes,
        result_bytes=result_bytes,
        source_row=source,
        result_row=derived,
        audit=audit,
    )
    return info


def _build_change_log(
    audit: dict[str, Any], redline_info: dict[str, Any] | None = None
) -> dict[str, Any]:
    rule_pack = audit.get("rule_pack")
    task_data = audit.get("task") or {}
    return {
        "redline_diff": redline_info or {"included": False, "reason": "not_applicable"},
        "schema_version": CHANGE_LOG_SCHEMA,
        "task_id": audit["task"]["id"],
        "generated_at": audit["generated_at"],
        "audit_checksum": audit["checksum"],
        "active_artifact_id": task_data.get("active_artifact_id"),
        "auto_apply_edits": bool(task_data.get("auto_apply_edits")),
        "edits": audit.get("edits") or [],
        "issue_decisions": audit.get("issue_decisions") or [],
        "rule_pack": (
            {
                "pack_id": rule_pack["pack_id"],
                "version": rule_pack["version"],
                "status": rule_pack["status"],
                "checksum": rule_pack["checksum"],
            }
            if rule_pack
            else None
        ),
        "patch_plans": [
            {
                "id": plan["id"],
                "status": plan["status"],
                "applied_artifact_id": plan["applied_artifact_id"],
                "operations": plan["operations"],
                "skipped": plan["skipped"],
                "changes": (plan.get("result") or {}).get("changes") or [],
            }
            for plan in audit["patch_plans"]
        ],
        "rewrite_applications": audit["rewrite_applications"],
        "suggestion_plans": audit.get("suggestion_plans") or [],
        "suggestions": [
            {
                "id": item["id"],
                "status": item["status"],
                "locator": item["locator"],
                "paragraph_node_id": item["paragraph_node_id"],
                "risk": item["risk"],
                "decided_at": item["decided_at"],
            }
            for item in audit["suggestions"]
        ],
        "confirmations": [
            {
                "id": item["id"],
                "kind": item["kind"],
                "status": item["status"],
                "resolved_at": item["resolved_at"],
                "decision_note": item["decision_note"],
            }
            for item in audit["confirmations"]
        ],
        "events": len(audit["events"]),
    }


def _change_log_markdown(change_log: dict[str, Any]) -> str:
    lines = [
        f"# 变更日志：{change_log['task_id']}",
        "",
        f"- 生成时间：{change_log['generated_at']}",
        f"- 审计 checksum：{change_log['audit_checksum']}",
    ]
    rule_pack = change_log.get("rule_pack")
    if rule_pack:
        lines.append(
            f"- 规则包：{rule_pack['pack_id']} v{rule_pack['version']}"
            f"（{rule_pack['status']}，{rule_pack['checksum'][:12]}）"
        )
    lines.extend(["", "## 格式修复", ""])
    if not change_log["patch_plans"]:
        lines.append("- 没有修复计划。")
    for plan in change_log["patch_plans"]:
        lines.append(
            f"- {plan['id']}：{plan['status']}，"
            f"{len(plan['operations'])} 个操作，{len(plan['changes'])} 条变更"
        )
        for change in plan["changes"]:
            lines.append(f"  - {change.get('locator')}：{change.get('old')} → {change.get('new')}")
    lines.extend(["", "## 润色应用", ""])
    if not change_log["rewrite_applications"]:
        lines.append("- 没有应用到文档的润色建议。")
    for application in change_log["rewrite_applications"]:
        lines.append(
            f"- {application['name']}：{len(application['suggestion_ids'])} 条建议，"
            f"{len(application['changes'])} 条变更"
        )
        for change in application["changes"]:
            lines.append(f"  - {change.get('locator')}：{change.get('old')} → {change.get('new')}")
    if change_log["suggestions"]:
        lines.extend(["", "## 润色建议决策", ""])
        for suggestion in change_log["suggestions"]:
            lines.append(f"- {suggestion['id']}：{suggestion['status']}（{suggestion['locator']}）")
    lines.extend(["", "## 润色应用计划", ""])
    if not change_log.get("suggestion_plans"):
        lines.append("- 没有润色应用计划。")
    else:
        for plan in change_log["suggestion_plans"]:
            lines.append(
                f"- {plan['id']}：{plan['status']}，"
                f"{len(plan.get('operations') or [])} 个操作，"
                f"{len(plan.get('skipped') or [])} 项跳过"
            )
    if change_log.get("edits"):
        lines.extend(["", "## 对话式修改提案", ""])
        for edit in change_log["edits"]:
            lines.append(
                f"- {edit.get('id')}：{edit.get('status')}（{edit.get('locator')}，"
                f"{edit.get('operation')}）"
            )
    if change_log.get("issue_decisions"):
        lines.extend(["", "## 人工项决策", ""])
        for issue in change_log["issue_decisions"]:
            lines.append(
                f"- {issue.get('fingerprint')}：{issue.get('status')}"
                f"（{issue.get('severity') or '-'}，{issue.get('locator') or '-'}）"
            )
    lines.extend(["", "## Word 修订对比稿", ""])
    redline = change_log.get("redline_diff") or {}
    if redline.get("included"):
        lines.append(
            f"- 已生成 {redline.get('path', 'documents/redline-diff.docx')}："
            f"{redline.get('text_changes', 0)} 处文本修订、"
            f"{redline.get('format_changes', 0)} 处版式说明"
        )
    else:
        reason = redline.get("reason") or "not_applicable"
        lines.append(f"- 未生成修订对比稿（{reason}）。")
    lines.extend(["", "## 用户确认记录", ""])
    if not change_log.get("confirmations"):
        lines.append("- 没有用户确认记录。")
    else:
        for confirmation in change_log["confirmations"]:
            lines.append(
                f"- {confirmation['id']}：{confirmation['kind']} → {confirmation['status']}"
            )
    return "\n".join(lines) + "\n"


def _redline_items_from_audit(audit: dict[str, Any]) -> list[dict[str, Any]]:
    """把已应用的版式/润色/修改提案变更汇总给修订对比稿的摘要页。"""
    items: list[dict[str, Any]] = []
    for plan in audit.get("patch_plans") or []:
        changes = (plan.get("result") or {}).get("changes") or []
        for change in changes:
            items.append(
                {
                    "locator": change.get("locator"),
                    "operation": change.get("op") or "layout",
                    "reason": f"{change.get('old')} → {change.get('new')}",
                }
            )
    for application in audit.get("rewrite_applications") or []:
        for change in application.get("changes") or []:
            items.append(
                {
                    "locator": change.get("locator"),
                    "operation": "rewrite",
                    "reason": f"{change.get('old')} → {change.get('new')}",
                }
            )
    for edit in audit.get("edits") or []:
        if edit.get("status") not in {"accepted", "applied"}:
            continue
        items.append(
            {
                "locator": edit.get("locator"),
                "operation": edit.get("operation") or "edit",
                "reason": edit.get("reason") or "",
            }
        )
    return items


def _build_redline_artifact(
    *,
    source_bytes: bytes,
    result_bytes: bytes,
    source_row: ArtifactRow | None,
    result_row: ArtifactRow | None,
    audit: dict[str, Any],
) -> tuple[bytes | None, dict[str, Any], list[str]]:
    """生成 Word 修订对比稿；任何失败都降级为跳过，不阻断主导出。"""
    if source_row is None:
        return None, {"included": False, "reason": "no_source"}, []
    if result_row is None:
        return None, {"included": False, "reason": "no_derived"}, []
    source_ext = _document_extension(source_row)
    result_ext = _document_extension(result_row)
    if source_ext != ".docx" or result_ext != ".docx":
        return (
            None,
            {
                "included": False,
                "reason": "not_applicable",
                "source_type": source_ext,
                "result_type": result_ext,
            },
            [],
        )
    if source_bytes == result_bytes:
        return (
            None,
            {"included": False, "reason": "no_differences", "path": "documents/redline-diff.docx"},
            [],
        )
    try:
        redline_bytes, result = build_redline_bytes(
            source_bytes,
            result_bytes,
            changeset_items=_redline_items_from_audit(audit),
            timestamp=audit.get("generated_at"),
        )
    except Exception as exc:  # 容错降级：修订对比稿失败不能阻断主导出
        logger.warning("redline-diff.docx generation failed: %s", exc)
        return (
            None,
            {"included": False, "reason": "generation_failed", "error": str(exc)[:200]},
            [f"Word 修订对比稿生成失败，已跳过（不影响主导出）：{exc}"],
        )
    info = result.to_metadata()
    info["path"] = "documents/redline-diff.docx"
    if not result.changed:
        info["reason"] = "no_differences"
        return None, info, []
    return redline_bytes, info, []


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(entries):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, entries[name])
    return buffer.getvalue()


# ------------------------------------------------------------------ 路由


@router.get(
    "/tasks/{task_id}/export-preview",
    response_model=ExportPreviewOut,
    summary="导出预览：将包含哪些文件、是否有未确认/高风险项",
)
def preview_export(task_id: str, request: Request, session: SessionDep) -> ExportPreviewOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    audit = build_audit_export(session, task_id, storage=request.app.state.artifact_store)
    return _preview(store, task, audit, session=session, storage=request.app.state.artifact_store)


@router.get(
    "/tasks/{task_id}/export-report",
    response_class=HTMLResponse,
    summary="生成可打印的自包含交稿审计报告（HTML）",
)
def export_task_report(task_id: str, request: Request, session: SessionDep) -> HTMLResponse:
    store = TaskStore(session)
    task = store.require_task(task_id)
    audit = build_audit_export(session, task_id, storage=request.app.state.artifact_store)
    storage = request.app.state.artifact_store
    artifacts = store.artifacts(task.id)
    source = _source_artifact(artifacts)
    derived = _latest_derived(store, task)
    audit_payload = audit.model_dump(mode="json")
    redline_info = _preview_redline_diff(
        source=source, derived=derived, audit=audit_payload, storage=storage
    )
    checks = _preflight_checks(
        store=store,
        session=session,
        task=task,
        audit=audit,
        source=source,
        derived=derived,
        storage=storage,
    )
    html = render_audit_report_html(
        audit=audit,
        preflight_checks=[item.model_dump(mode="json") for item in checks],
        source_meta=_artifact_ref(source),
        derived_meta=_artifact_ref(derived),
        redline_info=redline_info,
    )
    return HTMLResponse(
        content=html,
        headers={"Content-Disposition": 'inline; filename="audit-report.html"'},
    )


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _build_bundle(
    *,
    store: TaskStore,
    session: Session,
    task: TaskRow,
    audit: AuditExportOut,
    include_pdf: bool,
    acknowledged_risks: bool,
    storage: LocalArtifactStore,
    max_bytes: int,
) -> ExportBundleOut:
    """生成 ZIP 并登记 Artifact；只 flush，不提交事务。"""
    artifacts = store.artifacts(task.id)
    source = _source_artifact(artifacts)
    derived = _latest_derived(store, task)
    if include_pdf and source is None:
        raise ConflictError("没有可渲染的文档", code="no_document_for_pdf")

    audit_payload = audit.model_dump(mode="json")
    source_bytes: bytes | None = None
    result_bytes: bytes | None = None
    result_row: ArtifactRow | None = None
    if source is not None:
        source_bytes = _read_artifact_bytes(storage, source)
        result_row = derived or source
        result_bytes = (
            source_bytes if result_row is source else _read_artifact_bytes(storage, result_row)
        )

    if source is not None and source_bytes is not None:
        redline_bytes, redline_info, redline_warnings = _build_redline_artifact(
            source_bytes=source_bytes,
            result_bytes=result_bytes or b"",
            source_row=source,
            result_row=derived,
            audit=audit_payload,
        )
    else:
        redline_bytes, redline_info, redline_warnings = (
            None,
            {"included": False, "reason": "no_source"},
            [],
        )

    change_log = _build_change_log(audit_payload, redline_info)
    preflight_checks = _preflight_checks(
        store=store,
        session=session,
        task=task,
        audit=audit,
        source=source,
        derived=derived,
        storage=storage,
        source_bytes=source_bytes,
        result_bytes=result_bytes,
    )
    report_html = render_audit_report_html(
        audit=audit,
        preflight_checks=[item.model_dump(mode="json") for item in preflight_checks],
        source_meta=_artifact_ref(source),
        derived_meta=_artifact_ref(derived),
        redline_info=redline_info,
    )
    entries: dict[str, bytes] = {
        "audit.json": json.dumps(
            audit_payload, ensure_ascii=False, sort_keys=True, indent=2
        ).encode(),
        "changes.json": json.dumps(
            change_log, ensure_ascii=False, sort_keys=True, indent=2
        ).encode(),
        "changes.md": _change_log_markdown(change_log).encode(),
        "reports/audit-report.html": report_html.encode("utf-8"),
    }

    if source is not None and source_bytes is not None and result_bytes is not None:
        assert result_row is not None
        source_ext = _document_extension(source)
        result_ext = _document_extension(result_row)
        entries[f"documents/source{source_ext}"] = source_bytes
        entries[f"documents/result{result_ext}"] = result_bytes
        if redline_bytes is not None:
            entries["documents/redline-diff.docx"] = redline_bytes

        if include_pdf:
            if result_ext == ".pdf":
                # 原稿本身就是 PDF 且没有派生 DOCX：直接复用原 PDF，不交给 render_docx。
                entries["documents/result.pdf"] = result_bytes
            else:
                with tempfile.TemporaryDirectory() as tmp:
                    docx_path = Path(tmp) / "result.docx"
                    docx_path.write_bytes(result_bytes)
                    try:
                        rendered = render_docx(docx_path, Path(tmp) / "render")
                    except RenderUnavailable as exc:
                        raise ConflictError(str(exc), code="render_unavailable") from exc
                    entries["documents/result.pdf"] = rendered.pdf_path.read_bytes()
                    for image in rendered.page_images:
                        entries[f"documents/pages/{image.name}"] = image.read_bytes()

    warnings = _warnings_for(source, derived) + redline_warnings
    manifest = {
        "schema_version": EXPORT_BUNDLE_SCHEMA,
        "task_id": task.id,
        "generated_at": audit.generated_at,
        "audit_checksum": audit.checksum,
        "rule_pack": (
            {
                "pack_id": audit.rule_pack["pack_id"],
                "version": audit.rule_pack["version"],
                "status": audit.rule_pack["status"],
                "checksum": audit.rule_pack["checksum"],
            }
            if audit.rule_pack
            else None
        ),
        "redline_diff": redline_info,
        "preflight_checks": [item.model_dump(mode="json") for item in preflight_checks],
        "audit_report": "reports/audit-report.html",
        "acknowledged_risks": acknowledged_risks,
        "warnings": warnings,
        "contents": [
            {
                "name": item_name,
                "sha256": hashlib.sha256(item_data).hexdigest(),
                "size_bytes": len(item_data),
            }
            for item_name, item_data in sorted(entries.items())
        ],
    }
    entries["manifest.json"] = json.dumps(
        manifest, ensure_ascii=False, sort_keys=True, indent=2
    ).encode()

    bundle = _zip_bytes(entries)
    name = f"export-{hashlib.sha256(bundle).hexdigest()[:12]}.zip"
    existing = next((row for row in artifacts if row.name == name), None)
    if existing is not None:
        return ExportBundleOut(
            artifact=artifact_out(existing),
            manifest=dict(existing.content or {}),
            warnings=warnings,
        )

    stored = storage.save_bundle(task.id, name, io.BytesIO(bundle), max_bytes=max_bytes)
    artifact = ArtifactRow(
        id=new_id("art"),
        task_id=task.id,
        step_id=None,
        kind="export_bundle",
        name=name,
        sha256=stored.sha256,
        size_bytes=stored.size_bytes,
        content=manifest,
        confirmed=False,
        role=None,
        filename=name,
        media_type="application/zip",
        storage_path=stored.relative_path,
        origin="export",
        created_at=utcnow(),
    )
    session.add(artifact)
    session.flush()
    store.append_event(
        task.id,
        PendingEvent(
            type=EventType.artifact_created,
            payload={
                "artifact_id": artifact.id,
                "name": artifact.name,
                "kind": artifact.kind,
                "sha256": artifact.sha256,
                "size_bytes": artifact.size_bytes,
                "origin": "export",
                "audit_checksum": audit.checksum,
            },
            actor=Actor.agent,
        ),
    )
    return ExportBundleOut(artifact=artifact_out(artifact), manifest=manifest, warnings=warnings)


@router.post(
    "/tasks/{task_id}/exports",
    response_model=ExportBundleOut,
    status_code=201,
    summary="导出打包：审计记录 + 变更日志 + 原稿/派生文档（ZIP Artifact）",
)
def create_export(
    task_id: str,
    payload: CreateExportIn,
    request: Request,
    session: SessionDep,
) -> ExportBundleOut:
    store = TaskStore(session)
    task = store.require_task(task_id)

    # 导出必须有人批准过范围；不再接受客户端传一个 acknowledged_risks=true 就放行。
    # 确认单由 /export-requests 创建、经 /confirmations/{id} 批准。
    require_approval(
        store,
        task_id,
        EXPORT_APPROVAL,
        match=lambda row: (
            bool((row.payload or {}).get("include_pdf", False)) == payload.include_pdf
        ),
    )

    audit = build_audit_export(session, task_id, storage=request.app.state.artifact_store)
    preview = _preview(
        store, task, audit, session=session, storage=request.app.state.artifact_store
    )
    if preview.requires_acknowledgement and not payload.acknowledged_risks:
        raise ConflictError(
            "导出包包含未确认节点或 P0/P1 风险，请显式确认 acknowledged_risks=true",
            code="export_acknowledgement_required",
            details={"preview": preview.model_dump(mode="json")},
        )

    result = _build_bundle(
        store=store,
        session=session,
        task=task,
        audit=audit,
        include_pdf=payload.include_pdf,
        acknowledged_risks=payload.acknowledged_risks,
        storage=request.app.state.artifact_store,
        max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
    )
    session.commit()
    return result


# ------------------------------------------------------------------ 导出确认


class ExportRequestIn(BaseModel):
    include_pdf: bool = False
    acknowledged_risks: bool = False


class ExportRequestOut(BaseModel):
    id: str
    task_id: str
    kind: str
    status: str
    include_pdf: bool
    preview: ExportPreviewOut | None = None
    artifact_id: str | None = None
    created_at: str
    resolved_at: str | None = None


class ResolveExportRequestIn(BaseModel):
    decision: Literal["approved", "rejected"]


class ResolveExportRequestOut(BaseModel):
    request: ExportRequestOut
    artifact: ArtifactOut | None = None
    manifest: dict[str, Any] | None = None
    warnings: list[str] = Field(default_factory=list)


def _export_request_out(row: ConfirmationRow) -> ExportRequestOut:
    data = dict(row.payload or {})
    result = dict(row.result or {})
    preview_data = data.get("preview")
    return ExportRequestOut(
        id=row.id,
        task_id=row.task_id,
        kind=row.kind,
        status=row.status,
        include_pdf=bool(data.get("include_pdf")),
        preview=(ExportPreviewOut.model_validate(preview_data) if preview_data else None),
        artifact_id=result.get("artifact_id"),
        created_at=_iso(row.requested_at) or "",
        resolved_at=_iso(row.resolved_at),
    )


@router.post(
    "/tasks/{task_id}/export-requests",
    response_model=ExportRequestOut,
    status_code=201,
    summary="发起导出确认（正式确认节点，不改任务状态）",
)
def create_export_request(
    task_id: str, payload: ExportRequestIn, request: Request, session: SessionDep
) -> ExportRequestOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    audit = build_audit_export(session, task_id, storage=request.app.state.artifact_store)
    preview = _preview(
        store, task, audit, session=session, storage=request.app.state.artifact_store
    )

    source_label = (preview.source or {}).get("name") or "无原稿"
    derived_label = (preview.derived or {}).get("name") or "无派生稿"
    counts = preview.audit_counts or {}
    high = int(counts.get("P0", 0)) + int(counts.get("P1", 0))
    items = [
        {
            "id": "scope",
            "label": "导出范围",
            "detail": f"原稿 {source_label}；结果 {derived_label}",
            "risk": "low",
        },
        {
            "id": "risks",
            "label": "未确认/高风险",
            "detail": (
                f"待确认节点 {'有' if preview.pending_confirmation else '无'}；"
                f"P0/P1 {high}；待审建议 {preview.pending_suggestions}"
            ),
            "risk": "high" if preview.requires_acknowledgement else "low",
        },
    ]
    row = store.create_confirmation(
        task_id=task_id,
        step_id="export",
        kind=ConfirmationKind.export_review,
        title="确认导出范围",
        summary="确认后生成 ZIP 导出包（审计记录 + 变更日志 + 文档）；拒绝则不生成。",
        items=items,
        payload={
            "include_pdf": payload.include_pdf,
            "acknowledged_risks": payload.acknowledged_risks,
            "preview": preview.model_dump(mode="json"),
        },
    )
    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.confirmation_requested,
            payload={
                "confirmation_id": row.id,
                "kind": row.kind,
                "title": row.title,
                "item_count": len(row.items),
            },
            actor=Actor.agent,
        ),
    )
    session.commit()
    return _export_request_out(row)


@router.post(
    "/tasks/{task_id}/export-requests/{request_id}/resolve",
    response_model=ResolveExportRequestOut,
    summary="批准/拒绝导出确认；批准后生成 ZIP 包",
)
def resolve_export_request(
    task_id: str,
    request_id: str,
    payload: ResolveExportRequestIn,
    request: Request,
    session: SessionDep,
) -> ResolveExportRequestOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    row = store.require_confirmation(task_id, request_id)
    if row.kind != ConfirmationKind.export_review.value:
        raise ConflictError("该确认单不是导出确认", code="not_export_request")

    current = ConfirmationStatus(row.status)
    decision = Decision(payload.decision)
    next_status = resolve(current, decision)

    if next_status is current:
        # 同一决议重复提交：返回已落库的结果，不重新打包。
        result = dict(row.result or {})
        artifact_id = result.get("artifact_id")
        artifact = session.get(ArtifactRow, artifact_id) if artifact_id else None
        return ResolveExportRequestOut(
            request=_export_request_out(row),
            artifact=artifact_out(artifact) if artifact is not None else None,
            manifest=result.get("manifest"),
            warnings=list(result.get("warnings") or []),
        )

    if next_status is ConfirmationStatus.rejected:
        row.status = next_status.value
        row.resolved_at = utcnow()
        row.resolved_by = Actor.user.value
        store.append_event(
            task_id,
            PendingEvent(
                type=EventType.confirmation_resolved,
                payload={
                    "confirmation_id": row.id,
                    "kind": row.kind,
                    "decision": next_status.value,
                    "item_count": len(row.items),
                },
                actor=Actor.user,
            ),
        )
        session.commit()
        return ResolveExportRequestOut(request=_export_request_out(row))

    data = dict(row.payload or {})
    # 原子占用确认单，防止并发批准时重复打包；构建失败由事务回滚一并释放。
    claimed = store.consume_confirmation(
        row.id,
        marker={"consumed_at": utcnow().isoformat(), "resolved_by": Actor.user.value},
    )
    if not claimed:
        raise ConflictError("这张导出确认已经被处理", code="confirmation_already_consumed")
    audit = build_audit_export(session, task_id, storage=request.app.state.artifact_store)
    bundle = _build_bundle(
        store=store,
        session=session,
        task=task,
        audit=audit,
        include_pdf=bool(data.get("include_pdf")),
        acknowledged_risks=bool(data.get("acknowledged_risks", False)),
        storage=request.app.state.artifact_store,
        max_bytes=int(request.app.state.settings.max_upload_mb) * 1024 * 1024,
    )

    row.status = next_status.value
    row.resolved_at = utcnow()
    row.resolved_by = Actor.user.value
    # 生成即消费：这张授权只能支撑这一次导出，之后的 /exports 必须重新请人批准。
    row.consumed_at = utcnow()
    row.result = {
        "artifact_id": bundle.artifact.id,
        "manifest": bundle.manifest,
        "warnings": bundle.warnings,
    }
    store.append_event(
        task_id,
        PendingEvent(
            type=EventType.confirmation_resolved,
            payload={
                "confirmation_id": row.id,
                "kind": row.kind,
                "decision": next_status.value,
                "item_count": len(row.items),
                "artifact_id": bundle.artifact.id,
            },
            actor=Actor.user,
        ),
    )
    session.commit()
    return ResolveExportRequestOut(
        request=_export_request_out(row),
        artifact=bundle.artifact,
        manifest=bundle.manifest,
        warnings=bundle.warnings,
    )


__all__ = ["router"]
