"""propose_rewrite 工具：保护项、段落匹配、失败形态。"""

from __future__ import annotations

import pytest

from app.tools.propose_rewrite import PROPOSE_TOOL, register_propose_rewrite
from app.tools.registry import ToolInputError, ToolRegistry

PARAGRAPHS = [
    {"id": "par-1", "text": "本文针对论文格式问题进行了深入研究，样本 120 例。"},
    {"id": "par-2", "text": "综上所述，该方法具有一定的参考价值。"},
]


def _registry() -> ToolRegistry:
    registry = ToolRegistry()
    register_propose_rewrite(registry)
    return registry


def test_clean_suggestion_is_pending() -> None:
    result = _registry().invoke(
        PROPOSE_TOOL,
        {
            "paragraphs": PARAGRAPHS,
            "suggestions": [
                {
                    "paragraph_id": "par-2",
                    "suggested": "综上，该方法具有参考价值。",
                    "reason": "压缩套话",
                    "risk": "low",
                }
            ],
        },
    )

    assert result.status.value == "succeeded"
    assert result.data["pending"] == 1
    assert result.data["blocked"] == 0
    assert result.data["suggestions"][0]["status"] == "pending"
    assert result.data["suggestions"][0]["diff"]


def test_protected_token_violation_blocks_suggestion() -> None:
    result = _registry().invoke(
        PROPOSE_TOOL,
        {
            "paragraphs": PARAGRAPHS,
            "suggestions": [
                {
                    "paragraph_id": "par-1",
                    "suggested": "本文深入研究了论文格式问题。",
                    "reason": "精简",
                    "risk": "low",
                }
            ],
        },
    )

    assert result.status.value == "needs_review"
    assert result.data["blocked"] == 1
    assert result.data["suggestions"][0]["status"] == "needs_review"
    assert any("120" in item for item in result.data["suggestions"][0]["violations"])
    assert result.warnings


def test_unknown_paragraph_is_skipped() -> None:
    result = _registry().invoke(
        PROPOSE_TOOL,
        {
            "paragraphs": PARAGRAPHS,
            "suggestions": [
                {"paragraph_id": "par-404", "suggested": "改写", "reason": "x", "risk": "low"}
            ],
        },
    )

    assert result.status.value == "failed"
    assert result.error is not None
    assert result.error.code == "no_valid_suggestion"


def test_mixed_suggestions_report_counts() -> None:
    result = _registry().invoke(
        PROPOSE_TOOL,
        {
            "paragraphs": PARAGRAPHS,
            "suggestions": [
                {
                    "paragraph_id": "par-1",
                    "suggested": "本文研究了论文格式问题，样本 120 例。",
                    "reason": "精简",
                    "risk": "low",
                },
                {
                    "paragraph_id": "par-2",
                    "suggested": "综上，该方法具有参考价值。",
                    "reason": "压缩",
                    "risk": "low",
                },
                {"paragraph_id": "par-404", "suggested": "x", "reason": "x", "risk": "low"},
            ],
        },
    )

    assert result.status.value == "needs_review"
    assert result.data["pending"] == 2
    assert result.data["blocked"] == 0
    assert len(result.data["skipped"]) == 1


def test_empty_suggestions_succeed_without_change() -> None:
    result = _registry().invoke(PROPOSE_TOOL, {"paragraphs": PARAGRAPHS, "suggestions": []})
    assert result.status.value == "succeeded"
    assert result.data["suggestions"] == []


def test_invalid_input_is_rejected_by_schema() -> None:
    registry = _registry()
    with pytest.raises(ToolInputError):
        registry.invoke(PROPOSE_TOOL, {"paragraphs": []})
    with pytest.raises(ToolInputError):
        registry.invoke(
            PROPOSE_TOOL, {"paragraphs": PARAGRAPHS, "suggestions": [{"paragraph_id": "x"}]}
        )


def test_tool_is_registered_with_model_free_metadata() -> None:
    registry = _registry()
    spec = registry.get(PROPOSE_TOOL)
    assert spec.metadata["calls_model"] is False
    assert spec.metadata["pure"] is True
