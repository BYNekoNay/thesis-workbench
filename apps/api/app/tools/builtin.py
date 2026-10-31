"""0.1 内置工具：只有占位实现，明确标注"不读文档"。

真实解析器（DOCX/PDF）在 U-004 接入；现在保留这个工具是为了让
"注册 → Schema 校验 → ToolResult → 事件"这条协议先跑通并被测试覆盖。
"""

from __future__ import annotations

from typing import Any

from app.domain.artifacts import ArtifactLookup
from app.tools.analyze_template import register_analyze_template
from app.tools.audit_document import register_audit_document
from app.tools.contracts import ToolEvidence, ToolResult, ToolStatus
from app.tools.detect_figures_tables import register_detect_figures_tables
from app.tools.inspect_document import register_inspect_document
from app.tools.propose_rewrite import register_propose_rewrite
from app.tools.registry import ToolRegistry, ToolSpec

MOCK_INSPECT_TOOL = "mock.inspect_document"

_MOCK_CHECKS: list[dict[str, Any]] = [
    {
        "id": "document.structure",
        "status": "needs_review",
        "detail": "未接入 DOCX 解析，无法读取节、样式或页边距（U-004）",
    },
    {
        "id": "figures.captions",
        "status": "needs_review",
        "detail": "未接入图表题注识别（U-007）",
    },
]


def _mock_inspect(payload: dict[str, Any]) -> ToolResult:
    artifact = payload.get("artifact", "（未提供）")
    return ToolResult(
        status=ToolStatus.needs_review,
        data={"artifact": artifact, "checks": _MOCK_CHECKS},
        evidence=[ToolEvidence(locator="mock:not-read", quote=None, confidence=None)],
        confidence=None,
        needs_confirmation=True,
        warnings=[
            "mock: 本工具不读取任何文档，输出仅用于验证工具协议",
            f"收到 artifact={artifact}，但没有任何文件被解析",
        ],
    )


def build_tool_registry(artifact_lookup: ArtifactLookup | None = None) -> ToolRegistry:
    """注册所有内置工具。

    ``artifact_lookup`` 绑定到请求会话：只有真正要解析文件时才需要它；
    目录接口（/api/v1/tools）用无 lookup 的注册表，只列 schema。
    """
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name=MOCK_INSPECT_TOOL,
            description="占位结构检查：不读文档，返回 needs_review 的检查项（仅用于演示）",
            input_schema={
                "type": "object",
                "properties": {"artifact": {"type": "string", "minLength": 1}},
                "required": [],
                "additionalProperties": False,
            },
            handler=_mock_inspect,
            requires_confirmation=True,
            metadata={"mock": True, "reads_document": False},
        )
    )
    register_inspect_document(registry, artifact_lookup)
    register_analyze_template(registry)
    register_audit_document(registry)
    register_detect_figures_tables(registry)
    register_propose_rewrite(registry)
    return registry


__all__ = ["MOCK_INSPECT_TOOL", "build_tool_registry"]
