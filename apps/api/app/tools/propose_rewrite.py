"""``propose_rewrite``：校验模型给出的段落润色建议。

工具本身不调用模型：它吃"段落原文 + 模型建议"，产出经保护项校验的建议列表。
这样模型编排（发送范围、重试、降级）与"能不能改"的判定彻底解耦，
校验逻辑可以被单测覆盖，也不会被模型输出绕过。
"""

from __future__ import annotations

from typing import Any

from app.tools.contracts import ToolError, ToolResult, ToolStatus
from app.tools.registry import ToolRegistry, ToolSpec
from rule_engine.rewrite import build_suggestion

PROPOSE_TOOL = "propose_rewrite"

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "paragraphs": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "required": ["id", "text"],
                "properties": {
                    "id": {"type": "string", "minLength": 1},
                    "text": {"type": "string", "minLength": 1},
                },
                "additionalProperties": False,
            },
        },
        "suggestions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["paragraph_id", "suggested", "reason", "risk"],
                "properties": {
                    "paragraph_id": {"type": "string", "minLength": 1},
                    "suggested": {"type": "string", "minLength": 1},
                    "reason": {"type": "string", "minLength": 1},
                    "risk": {"enum": ["low", "medium", "high"]},
                },
                "additionalProperties": False,
            },
        },
    },
    "required": ["paragraphs"],
    "additionalProperties": False,
}


def _handler(payload: dict[str, Any]) -> ToolResult:
    paragraphs = {item["id"]: item["text"] for item in payload["paragraphs"]}
    raw_suggestions = payload.get("suggestions") or []

    suggestions: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    for item in raw_suggestions:
        original = paragraphs.get(item["paragraph_id"])
        if original is None:
            skipped.append(
                {"paragraph_id": item["paragraph_id"], "reason": "段落不存在或不在发送范围内"}
            )
            continue
        suggestions.append(
            build_suggestion(
                paragraph_id=item["paragraph_id"],
                original=original,
                suggested=item["suggested"],
                reason=item["reason"],
                risk=item["risk"],
            )
        )

    blocked = [item for item in suggestions if item["status"] == "needs_review"]
    if raw_suggestions and not suggestions:
        return ToolResult(
            status=ToolStatus.failed,
            error=ToolError(
                code="no_valid_suggestion",
                message="模型返回的建议没有一条能对应到发送的段落",
            ),
            warnings=["建议与段落不匹配，未产生任何可用结果"],
        )

    warnings: list[str] = []
    if blocked:
        warnings.append(f"{len(blocked)} 条建议改动了受保护内容（数字/单位/公式/引用），需人工确认")
    if skipped:
        warnings.append(f"{len(skipped)} 条建议指向了不存在的段落，已丢弃")

    return ToolResult(
        status=ToolStatus.needs_review if (blocked or skipped) else ToolStatus.succeeded,
        data={
            "suggestions": suggestions,
            "blocked": len(blocked),
            "pending": len(suggestions) - len(blocked),
            "skipped": skipped,
        },
        confidence=1.0,
        needs_confirmation=True,
        warnings=warnings,
    )


def register_propose_rewrite(registry: ToolRegistry) -> None:
    registry.register(
        ToolSpec(
            name=PROPOSE_TOOL,
            description="校验段落润色建议：数字/单位/公式/引用/专有名词必须保留，违规降级为人工复核",
            input_schema=INPUT_SCHEMA,
            handler=_handler,
            metadata={"reads_document": False, "pure": True, "calls_model": False},
        )
    )


__all__ = ["INPUT_SCHEMA", "PROPOSE_TOOL", "register_propose_rewrite"]
