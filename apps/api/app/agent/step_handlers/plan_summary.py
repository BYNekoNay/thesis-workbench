"""计划步骤与交付汇总步骤。"""

from __future__ import annotations

from typing import Any

from app.agent.step_handlers.common import (
    MOCK_NOTICE,
    STEP_DETAILS,
    ConfirmationDraft,
    StepContext,
    StepOutcome,
)
from app.domain.confirmation import ConfirmationKind
from app.models.agent import StepRow, TaskRow


def plan_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    uploaded = [artifact for artifact in ctx.store.artifacts(task.id) if artifact.storage_path]

    content: dict[str, Any] = {
        "mock": not uploaded,
        "notice": MOCK_NOTICE if not uploaded else "已收到上传文件，结构检查将解析真实文档。",
        "goal": task.goal,
        "source_artifacts": [
            {"artifact_id": item.id, "filename": item.filename, "role": item.role}
            for item in uploaded
        ],
        "planned_steps": [
            {"seq": spec.seq, "name": spec.name, "kind": spec.kind}
            for spec in ctx.store.steps(task.id)
        ],
    }
    items = [
        {
            "id": f"step:{spec.seq}",
            "label": spec.name,
            "detail": STEP_DETAILS.get(spec.kind, "按计划执行"),
            "risk": "low",
        }
        for spec in ctx.store.steps(task.id)
        if spec.seq > step.seq
    ]
    return StepOutcome(
        artifact_kind="plan",
        artifact_name="plan.json",
        content=content,
        confirmation=ConfirmationDraft(
            kind=ConfirmationKind.task_plan,
            title="确认任务计划",
            summary="确认后 Agent 会按计划继续；拒绝则任务暂停，已有产物全部保留。",
            items=items,
        ),
    )


def summarize_step(task: TaskRow, step: StepRow, ctx: StepContext) -> StepOutcome:
    artifacts = ctx.store.artifacts(task.id)
    content: dict[str, Any] = {
        "mock": not any(artifact.storage_path for artifact in artifacts),
        "goal": task.goal,
        "artifacts": [
            {"name": item.name, "kind": item.kind, "sha256": item.sha256, "role": item.role}
            for item in artifacts
        ],
        "next": "修复计划与润色建议仍需逐条确认；原稿不会被自动改写。",
    }
    return StepOutcome(
        artifact_kind="summary",
        artifact_name="delivery.json",
        content=content,
    )
