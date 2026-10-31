"""模型网关的数据契约。

刻意不依赖 ``app.*``：网关是可在别的进程/服务里复用的库，只描述
"请求、响应、用量、发送范围、调用审计记录"这五件事。
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Role = Literal["system", "user", "assistant"]
CallStatus = Literal["succeeded", "degraded", "failed"]


@dataclass(frozen=True, slots=True)
class Message:
    role: Role
    content: str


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
    "Usage",
]
