"""``audit_document``：按已确认规则包审计 DocumentIR。

拒绝未确认的规则包：``inferred`` 规则不能当作学校要求执行（R-004 / 0.3 验收）。
"""

from __future__ import annotations

from typing import Any

from app.tools.contracts import ToolError, ToolResult, ToolStatus
from app.tools.registry import ToolRegistry, ToolSpec
from document_ir import DocumentIR, DocumentParseError
from rule_engine import PackStatus, RulePack, audit_document

AUDIT_TOOL = "audit_document"

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ir": {"type": "object"},
        "rule_pack": {"type": "object"},
    },
    "required": ["ir", "rule_pack"],
    "additionalProperties": False,
}


def _handler(payload: dict[str, Any]) -> ToolResult:
    try:
        ir = DocumentIR.from_dict(payload["ir"])
        pack = RulePack.from_dict(payload["rule_pack"])
    except (DocumentParseError, KeyError, TypeError, ValueError) as exc:
        code = getattr(exc, "code", "invalid_input")
        return ToolResult(
            status=ToolStatus.failed,
            error=ToolError(code=code, message=f"输入校验失败：{exc}"),
            warnings=["IR 或规则包不合法，未执行审计"],
        )

    if pack.status is not PackStatus.confirmed:
        return ToolResult(
            status=ToolStatus.failed,
            error=ToolError(
                code="rule_pack_not_confirmed",
                message=(
                    f"规则包 {pack.pack_id}@{pack.version} 状态为 {pack.status.value}，"
                    "必须先确认再审计"
                ),
            ),
            warnings=["未确认的规则不能当作学校规定执行"],
        )

    report = audit_document(ir, pack)
    total = len(report.findings)
    return ToolResult(
        status=ToolStatus.needs_review if total else ToolStatus.succeeded,
        data={"report": report.to_dict(), "counts": report.counts},
        confidence=1.0,
        needs_confirmation=total > 0,
        warnings=[f"发现 {total} 个问题"] if total else [],
    )


def register_audit_document(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name=AUDIT_TOOL,
            description="按已确认规则包审计 DocumentIR，产出可定位的问题清单",
            input_schema=INPUT_SCHEMA,
            handler=_handler,
            metadata={"reads_document": False, "pure": True},
        )
    )


__all__ = ["AUDIT_TOOL", "INPUT_SCHEMA", "register_audit_document"]
