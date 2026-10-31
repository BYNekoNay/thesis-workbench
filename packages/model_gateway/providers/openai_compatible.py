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
        self.base_url = base_url.rstrip("/")
        self.model = model
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._transport = transport
        parsed = urlparse(self.base_url)
        self.destination = f"{parsed.scheme}://{parsed.netloc}"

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
            with httpx.Client(timeout=self._timeout_s, transport=self._transport) as client:
                response = client.post(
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
            raise ModelUnavailable(
                f"模型服务返回 HTTP {response.status_code}（可重试）",
                details={"provider": self.name, "status": response.status_code},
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

        choices = body.get("choices") or []
        if not choices:
            raise ModelInvalidOutput("模型响应缺少 choices")
        message = choices[0].get("message") or {}
        tool_calls = tuple(ToolCall.from_openai(item) for item in (message.get("tool_calls") or []))
        content = message.get("content")
        if not isinstance(content, str):
            # 只请求工具时 content 为 null 是合法的；没有任何工具也没有文本才是坏响应。
            if tool_calls:
                content = ""
            else:
                raise ModelInvalidOutput("模型响应缺少 message.content")

        usage = body.get("usage") or {}
        return ModelResponse(
            text=content,
            provider=self.name,
            model=str(body.get("model") or request.model or self.model),
            model_version=body.get("system_fingerprint"),
            usage=Usage(
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
            ),
            # 没有配置价格表时如实记 None，不编造费用。
            cost_usd=None,
            destination=self.destination,
            tool_calls=tool_calls,
            finish_reason=choices[0].get("finish_reason"),
        )


__all__ = ["OpenAICompatibleProvider"]
