"""文档结构检查步骤。"""

from __future__ import annotations

from typing import Any

from app.agent.step_handlers.common import (
    MOCK_NOTICE,
    ConfirmationDraft,
    StepContext,
    StepOutcome,
)
from app.domain.confirmation import ConfirmationKind
from app.models.agent import ArtifactRow, StepRow, TaskRow
from app.persistence.artifacts import ir_artifact_name
from app.tools.builtin import MOCK_INSPECT_TOOL
from app.tools.contracts import ToolResult, ToolStatus
from app.tools.inspect_document import INSPECT_TOOL
from document_ir import DocumentParseError


def inspect_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    artifact_ids = list(task.source_artifact_ids or [])
    if not artifact_ids:
        return _mock_inspect(task, step, ctx)
    return _inspect_files(task, step, ctx, artifact_ids)


def _mock_inspect(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    result = ctx.tools.invoke(MOCK_INSPECT_TOOL, {"artifact": "thesis.docx"})
    checks = result.data.get("checks") or []

    content: dict[str, Any] = {
        "mock": True,
        "notice": MOCK_NOTICE,
        "tool": MOCK_INSPECT_TOOL,
        "tool_status": result.status.value,
        "confidence": result.confidence,
        "checks": checks,
        "warnings": result.warnings,
        "evidence": [item.model_dump() for item in result.evidence],
    }
    items = [
        {
            "id": check.get("id", "unknown"),
            "label": check.get("id", "unknown"),
            "detail": check.get("detail", ""),
            "risk": "unknown",
        }
        for check in checks
    ]
    return StepOutcome(
        artifact_kind="inspection",
        artifact_name="inspection.json",
        content=content,
        tool_name=MOCK_INSPECT_TOOL,
        tool_payload={"artifact": "thesis.docx", "reads_document": False, "mock": True},
        tool_result=result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.inspection_review,
            title="确认检查结果",
            summary="这些检查项全部处于待人工复核状态，确认后任务进入交付汇总。",
            items=items,
        ),
    )


def _inspect_files(
    task: TaskRow, step: StepRow, ctx: StepContext, artifact_ids: list[str]
) -> StepOutcome:
    files: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    warnings: list[str] = []

    for artifact_id in artifact_ids:
        result = ctx.tools.invoke(
            INSPECT_TOOL,
            {"artifact_id": artifact_id},
            idempotency_key=f"{task.id}:{step.id}:{artifact_id}",
            store=ctx.store,
        )
        if result.status is ToolStatus.failed:
            failures.append(
                {
                    "artifact_id": artifact_id,
                    "error": result.error.model_dump() if result.error is not None else None,
                }
            )
            warnings.extend(result.warnings)
            continue

        summary = result.data.get("summary") or {}
        ir = result.data.get("ir") or {}
        filename = str(summary.get("filename") or artifact_id)
        source_sha = str((ir.get("source") or {}).get("sha256") or "")
        if not source_sha:
            source_row = ctx.store.session.get(ArtifactRow, artifact_id)
            source_sha = str(source_row.sha256) if source_row is not None else ""
        # IR 是本轮的稳定交付物：先落 Artifact（带哈希前缀，与 api/artifacts 对齐），
        # 再引用它的哈希。
        ctx.store.record_artifact(
            task_id=task.id,
            step_id=step.id,
            kind="document_ir",
            name=ir_artifact_name(filename, source_sha),
            content=ir,
        )
        files.append(
            {
                "artifact_id": artifact_id,
                "filename": filename,
                "format": summary.get("format"),
                "page_count": summary.get("page_count"),
                "counts": summary.get("counts"),
                "warnings": list(summary.get("warnings") or []),
                "tool_status": result.status.value,
            }
        )
        evidence.extend(
            {"artifact_id": artifact_id, **item.model_dump()} for item in result.evidence
        )
        warnings.extend(result.warnings)

    if not files:
        first = (failures[0].get("error") or {}) if failures else {}
        raise DocumentParseError(
            str(first.get("code") or "parse_failed"),
            str(first.get("message") or "所有文件解析失败"),
            details={"failures": failures},
        )

    content: dict[str, Any] = {
        "mock": False,
        "files": files,
        "failures": failures,
        "evidence": evidence[:20],
        "totals": {"files": len(files), "failed": len(failures)},
    }
    items = [
        {
            "id": file["artifact_id"],
            "label": file["filename"],
            "detail": (
                f"格式 {file.get('format')}；"
                f"段落 {((file.get('counts') or {}).get('paragraph')) or 0}；"
                f"表格 {((file.get('counts') or {}).get('table')) or 0}"
            ),
            "risk": "unknown" if file.get("warnings") else "low",
        }
        for file in files
    ]
    aggregate = ToolResult(
        status=ToolStatus.needs_review if (warnings or failures) else ToolStatus.succeeded,
        data={"files": len(files), "failed": len(failures)},
        warnings=warnings or ["结构解析完成，但格式结论仍需人工确认"],
    )
    return StepOutcome(
        artifact_kind="inspection",
        artifact_name="inspection.json",
        content=content,
        tool_name=INSPECT_TOOL,
        tool_payload={"files": len(files), "failed": len(failures), "mock": False},
        tool_result=aggregate,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.inspection_review,
            title="确认检查结果与文件角色",
            summary="确认文件角色和结构摘要；下一步会生成交付汇总。",
            items=items,
        ),
    )
