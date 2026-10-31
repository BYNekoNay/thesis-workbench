"""``detect_figures_tables``：从 DocumentIR 构建图表/公式/引用关系图。"""

from __future__ import annotations

from typing import Any

from app.tools.contracts import ToolError, ToolResult, ToolStatus
from app.tools.registry import ToolRegistry, ToolSpec
from document_ir import DocumentIR, DocumentParseError
from document_ir.relations import build_relations

DETECT_TOOL = "detect_figures_tables"

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"ir": {"type": "object"}},
    "required": ["ir"],
    "additionalProperties": False,
}


def _handler(payload: dict[str, Any]) -> ToolResult:
    try:
        ir = DocumentIR.from_dict(payload["ir"])
    except (DocumentParseError, KeyError, TypeError) as exc:
        return ToolResult(
            status=ToolStatus.failed,
            error=ToolError(code=getattr(exc, "code", "invalid_ir"), message=str(exc)),
            warnings=["无法从未校验的 IR 构建关系图"],
        )
    report = build_relations(ir)
    payload_out = report.to_dict()
    return ToolResult(
        status=ToolStatus.needs_review if report.issues else ToolStatus.succeeded,
        data={"report": payload_out, "counts": report.counts},
        confidence=1.0,
        needs_confirmation=bool(report.issues),
        warnings=[f"发现 {len(report.issues)} 个图表/引用问题"] if report.issues else [],
    )


def register_detect_figures_tables(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name=DETECT_TOOL,
            description="构建图/表/公式/题注/正文引用/参考文献的关系图并检查一致性",
            input_schema=INPUT_SCHEMA,
            handler=_handler,
            metadata={"reads_document": False, "pure": True},
        )
    )


__all__ = ["DETECT_TOOL", "INPUT_SCHEMA", "register_detect_figures_tables"]
