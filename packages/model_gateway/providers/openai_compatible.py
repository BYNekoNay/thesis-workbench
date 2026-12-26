"""OpenAI-compatible 适配器（唯一的外部 provider）。

红线：
- 没有 Key 时**不发请求**，直接报错；
- 错误信息里不回显响应体（可能含提示词回显），只保留状态码与错误类型；
- 不打印 Authorization 头，也不把正文写进异常。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx

from model_gateway.errors import (
    ModelInvalidOutput,
    ModelRequestRejected,
    ModelTimeout,
    ModelUnavailable,
)
from model_gateway.types import ModelRequest, ModelResponse, ToolCall, Usage


class OpenAICompatibleProvider:
    name = "openai_compatible"
    external = True
    requires_credentials = True

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        parsed = urlparse(base_url.rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("base_url 必须是 http(s) URL 且包含主机名")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._transport = transport
        self.destination = f"{parsed.scheme}://{parsed.netloc}"
        self._client = httpx.Client(timeout=self._timeout_s, transport=self._transport)

    def close(self) -> None:
        self._client.close()

    def has_credentials(self) -> bool:
        return bool(self._api_key)

    def complete(self, request: ModelRequest) -> ModelResponse:
        if not self._api_key:
            raise ModelUnavailable(
                "未配置 TSW_MODEL_API_KEY，拒绝向外部模型发起请求",
                details={"provider": self.name, "destination": self.destination},
            )

        payload: dict[str, Any] = {
            "model": request.model or self.model,
            "messages": [message.to_openai() for message in request.messages],
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.tools:
            payload["tools"] = list(request.tools)
            if request.tool_choice is not None:
                payload["tool_choice"] = request.tool_choice
        if request.response_schema is not None:
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": "structured_output",
                    "schema": request.response_schema,
                    "strict": True,
                },
            }

        url = f"{self.base_url}/chat/completions"
        try:
            response = self._client.post(
                url,
                json=payload,
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
            )
        except httpx.TimeoutException as exc:
            raise ModelTimeout(
                f"模型请求超时（{self._timeout_s:g}s）",
                details={"provider": self.name, "destination": self.destination},
            ) from exc
        except httpx.HTTPError as exc:
            raise ModelUnavailable(
                f"模型请求失败：{type(exc).__name__}",
                details={"provider": self.name, "destination": self.destination},
            ) from exc

        if response.status_code == 429 or response.status_code >= 500:
            details: dict[str, Any] = {
                "provider": self.name,
                "status": response.status_code,
            }
            retry_after = response.headers.get("Retry-After")
            if retry_after is not None:
                try:
                    retry_after_s = float(retry_after)
                except ValueError:
                    retry_after_s = None
                if retry_after_s is not None and retry_after_s >= 0:
                    details["retry_after_s"] = retry_after_s
            raise ModelUnavailable(
                f"模型服务返回 HTTP {response.status_code}（可重试）",
                details=details,
            )
        if response.status_code >= 400:
            raise ModelRequestRejected(
                f"模型服务拒绝请求：HTTP {response.status_code}",
                details={"provider": self.name, "status": response.status_code},
            )

        try:
            body = response.json()
        except ValueError as exc:
            raise ModelInvalidOutput("模型响应不是合法 JSON") from exc
        if not isinstance(body, dict):
            raise ModelInvalidOutput("模型响应必须是 JSON 对象")

        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ModelInvalidOutput("模型响应缺少 choices")
        first = choices[0]
        if not isinstance(first, dict):
            raise ModelInvalidOutput("模型响应的 choice 必须是对象")
        message = first.get("message")
        if not isinstance(message, dict):
            raise ModelInvalidOutput("模型响应缺少 message 对象")

        raw_tool_calls = message.get("tool_calls")
        if raw_tool_calls is None:
            raw_tool_calls = []
        if not isinstance(raw_tool_calls, list) or any(
            not isinstance(item, dict) for item in raw_tool_calls
        ):
            raise ModelInvalidOutput("模型响应的 tool_calls 格式不合法")
        try:
            tool_calls = tuple(ToolCall.from_openai(item) for item in raw_tool_calls)
        except (KeyError, TypeError, ValueError) as exc:
            raise ModelInvalidOutput("模型响应的 tool_calls 格式不合法") from exc

        content = message.get("content")
        if not isinstance(content, str):
            # 只请求工具时 content 为 null 是合法的；没有任何工具也没有文本才是坏响应。
            if tool_calls:
                content = ""
            else:
                raise ModelInvalidOutput("模型响应缺少 message.content")

        raw_usage = body.get("usage")
        if raw_usage is None:
            raw_usage = {}
        if not isinstance(raw_usage, dict):
            raise ModelInvalidOutput("模型响应的 usage 必须是对象")

        def _token_count(value: Any, field_name: str) -> int:
            if value is None:
                return 0
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ModelInvalidOutput(f"模型响应的 usage.{field_name} 必须是非负整数")
            return value

        prompt_tokens = _token_count(raw_usage.get("prompt_tokens"), "prompt_tokens")
        completion_tokens = _token_count(raw_usage.get("completion_tokens"), "completion_tokens")
        finish_reason = first.get("finish_reason")
        if finish_reason is not None and not isinstance(finish_reason, str):
            raise ModelInvalidOutput("模型响应的 finish_reason 格式不合法")
        model_version = body.get("system_fingerprint")
        if model_version is not None and not isinstance(model_version, str):
            model_version = str(model_version)

        return ModelResponse(
            text=content,
            provider=self.name,
            model=str(body.get("model") or request.model or self.model),
            model_version=model_version,
            usage=Usage(
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
            ),
            # 没有配置价格表时如实记 None，不编造费用。
            cost_usd=None,
            destination=self.destination,
            tool_calls=tool_calls,
            finish_reason=finish_reason,
        )


__all__ = ["OpenAICompatibleProvider"]
