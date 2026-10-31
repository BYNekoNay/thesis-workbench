"""工具调用契约：解析、回灌、mock 脚本化，以及 provider 对"无文本只有工具"的容错。"""

from __future__ import annotations

import json

import httpx
import pytest

from model_gateway.errors import ModelInvalidOutput
from model_gateway.providers.mock import MockProvider
from model_gateway.providers.openai_compatible import OpenAICompatibleProvider
from model_gateway.types import Message, ModelRequest, ToolCall

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "audit_format",
            "description": "按规则包审计格式",
            "parameters": {"type": "object", "additionalProperties": False},
        },
    }
]


def _provider(handler) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        base_url="https://example.test/v1",
        model="test-model",
        api_key="test-key",
        transport=httpx.MockTransport(handler),
    )


def test_tool_call_parses_openai_shape() -> None:
    call = ToolCall.from_openai(
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "audit_format", "arguments": '{"severity_floor": "P1"}'},
        }
    )

    assert call.id == "call_1"
    assert call.name == "audit_format"
    assert call.arguments == {"severity_floor": "P1"}


def test_broken_arguments_are_kept_not_guessed() -> None:
    """模型给出坏 JSON 时保留原文，交给工具层拒绝，不在网关里替它猜。"""
    call = ToolCall.from_openai({"id": "c", "function": {"name": "f", "arguments": '{"a": '}})

    assert call.arguments == {"__raw__": '{"a": '}


def test_message_replays_tool_calls_in_openai_shape() -> None:
    call = ToolCall(id="c1", name="f", arguments={"x": 1})

    payload = Message(role="assistant", tool_calls=(call,)).to_openai()

    assert payload["tool_calls"][0]["id"] == "c1"
    assert payload["tool_calls"][0]["function"]["name"] == "f"
    assert json.loads(payload["tool_calls"][0]["function"]["arguments"]) == {"x": 1}


def test_tool_message_carries_name_and_call_id() -> None:
    payload = Message(role="tool", content="{}", name="f", tool_call_id="c1").to_openai()

    assert payload == {"role": "tool", "content": "{}", "name": "f", "tool_call_id": "c1"}


def test_mock_provider_scripts_tool_calls_then_falls_back_to_text() -> None:
    provider = MockProvider(tool_call_script=[[ToolCall(id="c1", name="f", arguments={})]])
    request = ModelRequest(messages=[Message(role="user", content="hi")], tools=TOOLS)

    first = provider.complete(request)
    second = provider.complete(request)

    assert first.wants_tools is True
    assert first.finish_reason == "tool_calls"
    assert first.tool_calls[0].name == "f"
    assert second.wants_tools is False
    assert second.text


def test_provider_sends_tools_and_accepts_tool_calls_without_text() -> None:
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "model": "test-model",
                "choices": [
                    {
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_9",
                                    "type": "function",
                                    "function": {"name": "audit_format", "arguments": "{}"},
                                }
                            ],
                        },
                    }
                ],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
            },
        )

    response = _provider(handler).complete(
        ModelRequest(messages=[Message(role="user", content="hi")], tools=TOOLS)
    )

    assert captured["tools"] == TOOLS
    assert response.wants_tools is True
    assert response.tool_calls[0].name == "audit_format"
    assert response.text == "", "只有工具调用时文本为空，不应被当成坏响应"
    assert response.finish_reason == "tool_calls"


def test_provider_still_rejects_response_with_neither_text_nor_tools() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"role": "assistant", "content": None}}]}
        )

    with pytest.raises(ModelInvalidOutput):
        _provider(handler).complete(ModelRequest(messages=[Message(role="user", content="hi")]))
