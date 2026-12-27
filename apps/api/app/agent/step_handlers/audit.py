"""格式审计步骤。"""

from __future__ import annotations

from typing import Any

from app.agent.step_handlers.common import (
    ConfirmationDraft,
    StepContext,
    StepOutcome,
    get_ir_artifact,
    skipped_outcome,
)
from app.domain.confirmation import ConfirmationKind
from app.models.agent import StepRow, TaskRow
from app.persistence.artifacts import latest_thesis_artifact
from app.tools.audit_document import AUDIT_TOOL
from app.tools.contracts import ToolStatus
from rule_engine.models import PackStatus


def audit_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    pack_row = ctx.store.current_rule_pack(task.id)
    if pack_row is None:
        return skipped_outcome("audit.json", "audit_report", "没有规则包，跳过格式审计")
    if pack_row.status != PackStatus.confirmed.value:
        return skipped_outcome(
            "audit.json", "audit_report", "规则包尚未确认，未确认的规则不能用于审计"
        )

    thesis = latest_thesis_artifact(ctx.store.artifacts(task.id))
    if thesis is None:
        return skipped_outcome("audit.json", "audit_report", "未上传论文，跳过格式审计")

    ir_row = get_ir_artifact(ctx, task.id, thesis.filename, thesis.sha256)
    if ir_row is None:
        return skipped_outcome("audit.json", "audit_report", "论文尚未解析，无法审计")

    result = ctx.tools.invoke(AUDIT_TOOL, {"ir": ir_row.content, "rule_pack": pack_row.content})
    if result.error is not None:
        raise RuntimeError(f"{result.error.code}: {result.error.message}")
    if result.status is ToolStatus.failed:
        raise RuntimeError("审计失败，但工具没有返回错误详情")

    report = result.data["report"]
    counts = report["counts"]
    findings = report["findings"]
    content: dict[str, Any] = {
        "mock": False,
        "rule_pack": report["rule_pack"],
        "counts": counts,
        "checksum": report["checksum"],
        "findings": findings,
    }
    items = [
        {
            "id": finding["id"],
            "label": f"{finding['severity']} {finding['rule_path']}",
            "detail": finding["message"],
            "risk": "high" if finding["severity"] in {"P0", "P1"} else "medium",
        }
        for finding in findings[:20]
    ]
    if not items:
        items = [
            {
                "id": "none",
                "label": "未发现问题",
                "detail": "没有违反已确认规则的地方",
                "risk": "low",
            }
        ]
    return StepOutcome(
        artifact_kind="audit_report",
        artifact_name="audit.json",
        content=content,
        tool_name=AUDIT_TOOL,
        tool_payload={
            "findings": len(findings),
            "p1": counts.get("P1", 0),
            "p2": counts.get("P2", 0),
        },
        tool_result=result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.audit_review,
            title="确认审计结果",
            summary=(
                f"P0 {counts.get('P0', 0)} / P1 {counts.get('P1', 0)} / "
                f"P2 {counts.get('P2', 0)} / P3 {counts.get('P3', 0)}"
            ),
            items=items,
        ),
    )
