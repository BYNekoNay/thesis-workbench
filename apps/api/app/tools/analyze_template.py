"""``analyze_template``：从模板 IR 提取候选规则。

纯函数式工具：只吃 ``DocumentIR`` 的 JSON，不读文件、不联网，因此同一份 IR
必然得到同一份候选规则（0.3 验收）。
"""

from __future__ import annotations

from typing import Any

from app.tools.contracts import ToolError, ToolResult, ToolStatus
from app.tools.registry import ToolRegistry, ToolSpec
from document_ir import DocumentIR, DocumentParseError
from rule_engine import analyze_template

ANALYZE_TOOL = "analyze_template"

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
        code = getattr(exc, "code", "invalid_ir")
        return ToolResult(
            status=ToolStatus.failed,
            error=ToolError(code=code, message=f"DocumentIR 校验失败：{exc}"),
            warnings=["无法从未校验的 IR 提取规则"],
        )

    pack = analyze_template(ir, source_file=ir.source.filename)
    if not pack.rules:
        return ToolResult(
            status=ToolStatus.failed,
            error=ToolError(
                code="no_rules_extracted",
                message="模板里没有可提取的页边距/样式/标题规则",
                retryable=False,
            ),
            warnings=["模板结构不足，无法生成规则"],
        )

    return ToolResult(
        status=ToolStatus.needs_review,
        data={"pack": pack.to_dict(), "rule_count": len(pack.rules)},
        confidence=0.7,
        needs_confirmation=True,
        warnings=[f"从模板推断出 {len(pack.rules)} 条候选规则，全部需要人工确认"],
    )


def register_analyze_template(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name=ANALYZE_TOOL,
            description="从模板 DocumentIR 提取候选格式规则（页边距/字体/标题/题注）",
            input_schema=INPUT_SCHEMA,
            handler=_handler,
            metadata={"reads_document": False, "pure": True},
        )
    )


__all__ = ["ANALYZE_TOOL", "INPUT_SCHEMA", "register_analyze_template"]
