"""图表/公式/引用关系检查步骤。"""

from __future__ import annotations

from app.agent.step_handlers.common import (
    ConfirmationDraft,
    StepContext,
    StepOutcome,
    get_thesis_ir,
    skipped_outcome,
)
from app.domain.confirmation import ConfirmationKind
from app.models.agent import StepRow, TaskRow
from app.tools.contracts import ToolStatus
from app.tools.detect_figures_tables import DETECT_TOOL


def relations_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    ir, reason = get_thesis_ir(task, ctx)
    if ir is None:
        return skipped_outcome(
            "relations.json", "relations", f"{reason}，跳过图表/公式/引用关系检查"
        )

    result = ctx.tools.invoke(DETECT_TOOL, {"ir": ir.to_dict()})
    if result.error is not None:
        raise RuntimeError(f"{result.error.code}: {result.error.message}")
    if result.status is ToolStatus.failed:
        raise RuntimeError("关系检查失败，但工具没有返回错误详情")

    report = result.data["report"]
    counts = report["counts"]
    issues = report["issues"]
    items = [
        {
            "id": f"{index}:{issue['code']}",
            "label": issue["code"],
            "detail": issue["message"],
            "risk": "high" if issue["severity"] in {"P0", "P1"} else "medium",
        }
        for index, issue in enumerate(issues[:20])
    ] or [
        {
            "id": "none",
            "label": "未发现问题",
            "detail": "图/表/公式编号与正文引用一致",
            "risk": "low",
        }
    ]
    return StepOutcome(
        artifact_kind="relations",
        artifact_name="relations.json",
        content={
            "mock": False,
            "counts": counts,
            "issues": issues,
            "checksum": report["checksum"],
        },
        tool_name=DETECT_TOOL,
        tool_payload={
            "issues": len(issues),
            "needs_review": counts.get("needs_review", 0),
        },
        tool_result=result,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.relations_review,
            title="确认图表/公式/引用关系",
            summary=(
                f"发现 {len(issues)} 个问题"
                f"（P1 {counts.get('P1', 0)} / P2 {counts.get('P2', 0)} / "
                f"P3 {counts.get('P3', 0)}）。"
            ),
            items=items,
        ),
    )
