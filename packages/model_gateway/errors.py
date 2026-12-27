"""网关错误。

每个错误自带稳定 ``code``、建议的 HTTP 状态和 ``retryable``；
网关按 ``retryable`` 决定是否重试，API 层按 code 输出统一错误体。
"""

from __future__ import annotations

from typing import Any


class ModelGatewayError(Exception):
    code: str = "model_error"
    status_code: int = 502
    retryable: bool = False

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class ModelTimeout(ModelGatewayError):
    code = "model_timeout"
    status_code = 504
    retryable = True


class ModelUnavailable(ModelGatewayError):
    code = "model_unavailable"
    status_code = 503
    retryable = True


class ModelInvalidOutput(ModelGatewayError):
    code = "model_invalid_output"
    status_code = 502
    retryable = True


class ModelRequestRejected(ModelGatewayError):
    """4xx：请求本身不被接受，重试没有意义。"""

    code = "model_request_rejected"
    status_code = 502
    retryable = False


class PrivacyBlocked(ModelGatewayError):
    code = "privacy_blocked"
    status_code = 403
    retryable = False


class BudgetExceeded(ModelGatewayError):
    """任务级 LLM 预算熔断：累计调用次数或 Token 用量超过上限，拒绝外发（M4-B）。

    ``details`` 携带 ``used_calls`` / ``max_calls`` / ``used_tokens`` / ``max_tokens``，
    供前端清晰展示已用/上限。不可重试——重试只会继续超限。
    """

    code = "llm_budget_exceeded"
    status_code = 409
    retryable = False


def as_gateway_error(exc: Exception) -> ModelGatewayError:
    if isinstance(exc, ModelGatewayError):
        return exc
    return ModelUnavailable(f"模型调用失败：{type(exc).__name__}")


__all__ = [
    "BudgetExceeded",
    "ModelGatewayError",
    "ModelInvalidOutput",
    "ModelRequestRejected",
    "ModelTimeout",
    "ModelUnavailable",
    "PrivacyBlocked",
    "as_gateway_error",
]
