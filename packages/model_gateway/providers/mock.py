"""确定性 mock provider：不联网、不花钱、可注入故障。

它是 0.1 阶段唯一默认启用的 provider，也是外部模型失败后的降级目标。
结构化输出由调用方给的 JSON Schema 反推一个合法样例——这样契约测试
校验的仍是真的 schema，而不是绕过校验的假数据。
"""

from __future__ import annotations

import json
import time
from collections.abc import Sequence
from typing import Any

from model_gateway.errors import ModelGatewayError
from model_gateway.prompt_guard import THESIS_DATA_BEGIN, THESIS_DATA_END
from model_gateway.types import ModelRequest, ModelResponse, ToolCall, Usage

MOCK_MODEL = "mock-echo-1"


def _rewrite_payload(request: ModelRequest) -> dict[str, Any] | None:
    """离线演示用：从 rewrite prompt 里读出段落，逐段追加一个占位润色。

    只在 ``purpose=rewrite`` 时生效；语义上等价于"模型返回了合法建议"，但仍要经过
    调用方的保护项校验，不能被当成真实模型能力。
    """
    if request.purpose != "rewrite":
        return None
    for message in reversed(request.messages):
        if message.role != "user":
            continue
        start = message.content.find("[")
        if start < 0:
            continue
        try:
            # prompt_guard 会用 <THESIS_DATA_BEGIN>/<THESIS_DATA_END> 包裹正文，
            # raw_decode 只取首个 JSON 值，忽略其后的边界标签等尾随文本。
            parsed, _ = json.JSONDecoder().raw_decode(message.content[start:])
        except json.JSONDecodeError:
            continue
        if not isinstance(parsed, list):
            continue
        suggestions: list[dict[str, Any]] = []
        for item in parsed[:5]:
            if not isinstance(item, dict):
                continue
            paragraph_id = item.get("id")
            text = item.get("text")
            if not isinstance(paragraph_id, str) or not isinstance(text, str):
                continue
            if not paragraph_id.strip() or not text.strip():
                continue
            suggestions.append(
                {
                    "paragraph_id": paragraph_id,
                    "suggested": text.strip() + "（模拟润色）",
                    "reason": "离线 mock 只追加占位文本，用来演示完整流程",
                    "risk": "low",
                }
            )
        if suggestions:
            return {"suggestions": suggestions}
    return None


def _draft_assist_payload(request: ModelRequest) -> dict[str, Any] | None:
    """离线演示用：按模式在原段落末尾追加占位改写，供 M6-B 红绿色差确认流程跑通。"""
    if request.purpose != "draft_assist":
        return None
    labels = {
        "polish": "模拟润色",
        "expand": "模拟扩写",
        "condense": "模拟压缩",
        "academic": "模拟学术化",
    }
    for message in reversed(request.messages):
        if message.role != "user":
            continue
        content = message.content
        start = content.find(THESIS_DATA_BEGIN)
        end = content.rfind(THESIS_DATA_END)
        if start < 0 or end <= start:
            continue
        original = content[start + len(THESIS_DATA_BEGIN) : end].strip("\n")
        if not original.strip():
            continue
        mode = "polish"
        for candidate in labels:
            if f"改写模式：{candidate}" in content:
                mode = candidate
                break
        revised = (
            f"{original[:-1]}（{labels[mode]}）"
            if original.endswith("。")
            else f"{original}（{labels[mode]}）"
        )
        return {
            "revised_text": revised,
            "note": "离线 mock 占位改写，请确认后采纳",
        }
    return None


def build_placeholder(schema: dict[str, Any]) -> Any:
    """按 JSON Schema 递归造一个满足 required 的占位值。"""
    enum = schema.get("enum")
    if enum:
        return enum[0]

    declared = schema.get("type")
    if isinstance(declared, list):
        declared = next((item for item in declared if item != "null"), "string")

    if declared == "object" or "properties" in schema:
        properties = schema.get("properties") or {}
        required = schema.get("required") or list(properties)
        return {
            name: build_placeholder(properties[name]) for name in required if name in properties
        }
    if declared == "array":
        items = schema.get("items")
        return [build_placeholder(items)] if isinstance(items, dict) else []
    if declared == "integer":
        return 0
    if declared == "number":
        return 0.0
    if declared == "boolean":
        return False
    if declared == "null":
        return None
    return "mock"


class MockProvider:
    name = "mock"
    destination = "local://mock"
    external = False
    requires_credentials = False

    def __init__(
        self,
        *,
        payload: dict[str, Any] | None = None,
        latency_s: float = 0.0,
        failures: Sequence[ModelGatewayError] = (),
        invalid_json: int = 0,
        model: str = MOCK_MODEL,
        tool_call_script: Sequence[Sequence[ToolCall]] = (),
    ) -> None:
        self.model = model
        self._payload = payload
        self._latency_s = latency_s
        self._failures = list(failures)
        self._invalid_json = invalid_json
        # 每轮调用依次弹出一组工具调用；脚本用完后恢复正常文本响应。
        self._tool_script: list[list[ToolCall]] = [list(item) for item in tool_call_script]
        self.calls = 0

    def has_credentials(self) -> bool:
        return True

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self._latency_s:
            time.sleep(self._latency_s)
        if self._failures:
            raise self._failures.pop(0)

        prompt_chars = sum(len(message.content) for message in request.messages)
        data: dict[str, Any] | None = None

        # 脚本化的工具调用：只在调用方提供了 tools 时生效，用完自动回落到文本。
        if request.tools and self._tool_script:
            plan = self._tool_script.pop(0)
            if plan:
                return ModelResponse(
                    text="",
                    provider=self.name,
                    model=request.model or self.model,
                    model_version=self.model,
                    usage=Usage(prompt_tokens=max(1, prompt_chars // 4), completion_tokens=1),
                    cost_usd=0.0,
                    destination=self.destination,
                    tool_calls=tuple(plan),
                    finish_reason="tool_calls",
                )

        if request.response_schema is not None:
            if self._invalid_json > 0:
                self._invalid_json -= 1
                text = '{"unterminated": '
            else:
                data = (
                    self._payload
                    if self._payload is not None
                    else (
                        _draft_assist_payload(request)
                        or _rewrite_payload(request)
                        or build_placeholder(request.response_schema)
                    )
                )
                text = json.dumps(data, ensure_ascii=False)
        else:
            text = f"[mock:{request.purpose}] 已收到 {prompt_chars} 个字符；本适配器不联网。"

        return ModelResponse(
            text=text,
            provider=self.name,
            model=request.model or self.model,
            model_version=self.model,
            usage=Usage(
                prompt_tokens=max(1, prompt_chars // 4),
                completion_tokens=max(1, len(text) // 4),
            ),
            cost_usd=0.0,
            destination=self.destination,
        )


__all__ = ["MOCK_MODEL", "MockProvider", "build_placeholder"]
