"""Mock provider：rewrite 目的下产出可被保护项校验的占位建议。"""

from __future__ import annotations

import json

from model_gateway import MockProvider, ModelRequest
from model_gateway.types import Message
from rule_engine.rewrite import (
    REWRITE_RESPONSE_SCHEMA,
    ParagraphSlice,
    build_rewrite_messages,
)

SLICES = [
    ParagraphSlice("par-1", "docx:body/p[1]", "本文研究论文格式规范的自动化检查方法。"),
]


def _request(purpose: str) -> ModelRequest:
    raw = build_rewrite_messages(SLICES)
    return ModelRequest(
        messages=[
            Message(role="system", content=raw[0]["content"]),
            Message(role="user", content=raw[1]["content"]),
        ],
        response_schema=REWRITE_RESPONSE_SCHEMA,
        purpose=purpose,
    )


def test_rewrite_purpose_returns_suggestions_for_prompt_paragraphs() -> None:
    response = MockProvider().complete(_request("rewrite"))

    suggestions = json.loads(response.text)["suggestions"]
    assert len(suggestions) == 1
    assert suggestions[0]["paragraph_id"] == "par-1"
    assert suggestions[0]["suggested"] == "本文研究论文格式规范的自动化检查方法。（模拟润色）"
    assert suggestions[0]["risk"] == "low"


def test_other_purposes_still_use_schema_placeholder() -> None:
    response = MockProvider().complete(_request("other-purpose"))

    suggestions = json.loads(response.text)["suggestions"]
    assert suggestions[0]["paragraph_id"] == "mock"
    assert suggestions[0]["suggested"] == "mock"
