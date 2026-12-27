"""模型网关：可替换 provider + 授权/重试/降级/结构化校验/审计。

对外只暴露 ``ModelGateway`` 与 provider 实现；调用方不直接碰 httpx。
"""

from model_gateway.errors import (
    BudgetExceeded,
    ModelGatewayError,
    ModelInvalidOutput,
    ModelRequestRejected,
    ModelTimeout,
    ModelUnavailable,
    PrivacyBlocked,
)
from model_gateway.gateway import ModelGateway
from model_gateway.prompt_guard import (
    UNTRUSTED_DATA_SYSTEM_NOTICE,
    wrap_untrusted_thesis_text,
)
from model_gateway.providers.mock import MockProvider, build_placeholder
from model_gateway.providers.openai_compatible import OpenAICompatibleProvider
from model_gateway.types import (
    Message,
    ModelCallRecord,
    ModelCallRecorder,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    SendScope,
    Usage,
)

__all__ = [
    "UNTRUSTED_DATA_SYSTEM_NOTICE",
    "BudgetExceeded",
    "Message",
    "MockProvider",
    "ModelCallRecord",
    "ModelCallRecorder",
    "ModelGateway",
    "ModelGatewayError",
    "ModelInvalidOutput",
    "ModelProvider",
    "ModelRequest",
    "ModelRequestRejected",
    "ModelResponse",
    "ModelTimeout",
    "ModelUnavailable",
    "OpenAICompatibleProvider",
    "PrivacyBlocked",
    "SendScope",
    "Usage",
    "build_placeholder",
    "wrap_untrusted_thesis_text",
]
