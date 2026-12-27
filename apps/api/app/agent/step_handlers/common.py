"""步骤上下文、公共类型与辅助函数。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.domain.confirmation import ConfirmationKind
from app.models.agent import TaskRow
from app.persistence.artifacts import ir_artifact_name, latest_thesis_artifact
from app.persistence.store import StepSpec, TaskStore
from app.tools.contracts import ToolResult
from app.tools.registry import ToolRegistry
from document_ir import DocumentIR, DocumentParseError
from model_gateway import ModelGateway


@dataclass(frozen=True, slots=True)
class StepContext:
    store: TaskStore
    tools: ToolRegistry
    gateway: ModelGateway | None = None


@dataclass(frozen=True, slots=True)
class ConfirmationDraft:
    kind: ConfirmationKind
    title: str
    summary: str
    items: list[dict[str, Any]]


@dataclass(frozen=True, slots=True)
class StepOutcome:
    artifact_kind: str
    artifact_name: str
    content: dict[str, Any]
    confirmation: ConfirmationDraft | None = None
    tool_name: str | None = None
    tool_payload: dict[str, Any] = field(default_factory=dict)
    tool_result: ToolResult | None = None


BASE_STEPS: tuple[StepSpec, ...] = (
    StepSpec(seq=1, name="生成任务计划", kind="plan"),
    StepSpec(seq=2, name="结构检查", kind="inspect"),
    StepSpec(seq=3, name="提取并确认格式规则", kind="rules"),
    StepSpec(seq=4, name="格式审计", kind="audit"),
    StepSpec(seq=5, name="图表/公式/引用关系检查", kind="relations"),
    StepSpec(seq=6, name="汇总交付说明", kind="summarize"),
)

CONTENT_REVIEW_STEPS: tuple[StepSpec, ...] = (
    StepSpec(seq=1, name="生成任务计划", kind="plan"),
    StepSpec(seq=2, name="结构检查", kind="inspect"),
    StepSpec(seq=3, name="提取并确认格式规则", kind="rules"),
    StepSpec(seq=4, name="格式审计", kind="audit"),
    StepSpec(seq=5, name="图表/公式/引用关系检查", kind="relations"),
    StepSpec(seq=6, name="确认润色发送范围", kind="rewrite_scope"),
    StepSpec(seq=7, name="生成润色建议", kind="suggestions"),
    StepSpec(seq=8, name="汇总交付说明", kind="summarize"),
)

DEMO_STEPS = BASE_STEPS


def steps_for(*, content_review: bool) -> tuple[StepSpec, ...]:
    return CONTENT_REVIEW_STEPS if content_review else BASE_STEPS


STEP_DETAILS = {
    "inspect": "解析上传的文档并给出结构证据",
    "rules": "从模板提取候选规则，等待确认",
    "audit": "按已确认规则审计论文格式",
    "relations": "检查图/表/公式编号与正文引用关系",
    "rewrite_scope": "列出将发送给模型的段落，先确认范围",
    "suggestions": "调用模型生成润色建议（需先确认范围）",
    "summarize": "汇总全部产物与下一步",
}

MOCK_NOTICE = "0.1 演示任务：本版本尚未接入 DOCX/PDF 解析，以下内容不含任何真实格式结论。"


def skipped_outcome(artifact_name: str, kind: str, reason: str) -> StepOutcome:
    return StepOutcome(
        artifact_kind=kind,
        artifact_name=artifact_name,
        content={"skipped": True, "reason": reason},
    )


def get_ir_artifact(
    ctx: StepContext,
    task_id: str,
    filename: str | None,
    sha256: str | None,
):
    if not filename or not sha256:
        return None
    target = ir_artifact_name(filename, sha256)
    for artifact in ctx.store.artifacts(task_id):
        if artifact.kind == "document_ir" and artifact.name == target:
            return artifact
    return None


def get_thesis_ir(task: TaskRow, ctx: StepContext) -> tuple[DocumentIR | None, str | None]:
    thesis = latest_thesis_artifact(ctx.store.artifacts(task.id))
    if thesis is None:
        return None, "未上传论文"
    ir_row = get_ir_artifact(ctx, task.id, thesis.filename, thesis.sha256)
    if ir_row is None:
        return None, "论文尚未解析"
    try:
        return DocumentIR.from_dict(ir_row.content), None
    except DocumentParseError as exc:
        return None, str(exc)
