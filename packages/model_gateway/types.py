"""模型网关的数据契约。

刻意不依赖 ``app.*``：网关是可在别的进程/服务里复用的库，只描述
"请求、响应、用量、发送范围、调用审计记录"这五件事。
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant", "tool"]
CallStatus = Literal["succeeded", "degraded", "failed"]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """模型请求调用一个工具。

    ``arguments`` 是模型给出的原始 JSON，**未经任何校验**：能不能执行、参数是否合法，
    都由工具注册表（``ToolRegistry.invoke``）决定，不在这一层信任。
    """

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)

    def to_openai(self) -> dict[str, Any]:
        """回灌给模型时用的 OpenAI 形状。"""
        return {
            "id": self.id,
            "type": "function",
            "function": {
                "name": self.name,
                "arguments": json.dumps(self.arguments, ensure_ascii=False),
            },
        }

    @classmethod
    def from_openai(cls, payload: dict[str, Any]) -> ToolCall:
        function = payload.get("function") or {}
        raw = function.get("arguments")
        if isinstance(raw, str):
            try:
                arguments = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                # 模型给了坏 JSON：保留原文，交给工具层去拒绝，不在这里猜。
                arguments = {"__raw__": raw}
        elif isinstance(raw, dict):
            arguments = raw
        else:
            arguments = {}
        return cls(
            id=str(payload.get("id") or ""),
            name=str(function.get("name") or ""),
            arguments=arguments,
        )


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str = ""
    # role=tool 时回填：工具名与它所对应的调用 id。
    name: str | None = None
    tool_call_id: str | None = None
    # role=assistant 时可能带工具调用请求。
    tool_calls: tuple[ToolCall, ...] = ()

    def to_openai(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.name is not None:
            payload["name"] = self.name
        if self.tool_call_id is not None:
            payload["tool_call_id"] = self.tool_call_id
        if self.tool_calls:
            payload["tool_calls"] = [call.to_openai() for call in self.tool_calls]
        return payload


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


@dataclass(frozen=True, slots=True)
class ModelRequest:
    messages: Sequence[Message]
    model: str | None = None
    temperature: float = 0.0
    max_tokens: int | None = None
    # 给了 schema 就要求模型输出 JSON，并由网关负责校验。
    response_schema: dict[str, Any] | None = None
    # 可调用的工具（OpenAI tools 形状）。空表示这一轮不允许调用工具。
    tools: Sequence[dict[str, Any]] = ()
    tool_choice: str | None = None
    purpose: str = "unspecified"
    prompt_template: str = "inline"


@dataclass(frozen=True, slots=True)
class ModelResponse:
    text: str
    provider: str
    model: str
    data: dict[str, Any] | None = None
    model_version: str | None = None
    usage: Usage = field(default_factory=Usage)
    latency_ms: float = 0.0
    cost_usd: float | None = None
    # 降级到本地/模拟模型时为 True：调用方必须把它当"不可信结果"处理。
    degraded: bool = False
    attempts: int = 1
    destination: str = ""
    # 模型请求调用的工具。非空时 text 通常为空串，调用方应执行工具后继续循环。
    tool_calls: tuple[ToolCall, ...] = ()
    finish_reason: str | None = None

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


@dataclass(frozen=True, slots=True)
class SendScope:
    """一次调用会把什么发到哪里。用于隐私提示与审计，永不包含正文。"""

    destination: str
    purpose: str
    external: bool
    message_count: int
    prompt_chars: int


@dataclass(frozen=True, slots=True)
class ModelCallRecord:
    provider: str
    model: str
    model_version: str | None
    prompt_template: str
    purpose: str
    status: CallStatus
    error_code: str | None
    attempts: int
    latency_ms: float
    prompt_chars: int
    response_chars: int
    prompt_sha256: str
    response_sha256: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    cost_usd: float | None
    destination: str
    task_id: str | None = None
    step_id: str | None = None


class ModelCallRecorder(Protocol):
    def record(self, call: ModelCallRecord) -> None: ...


class ModelProvider(Protocol):
    name: str
    destination: str
    external: bool
    requires_credentials: bool

    def has_credentials(self) -> bool: ...

    def complete(self, request: ModelRequest) -> ModelResponse: ...


__all__ = [
    "CallStatus",
    "Message",
    "ModelCallRecord",
    "ModelCallRecorder",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "Role",
    "SendScope",
    "ToolCall",
    "Usage",
]
