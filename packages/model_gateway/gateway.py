"""模型网关：授权、重试、结构化校验、降级、审计。

对应计划 R-012 / R-013 / R-014：

- 授权：外部 provider 必须显式开启（``allow_external``），否则抛 ``PrivacyBlocked``；
- 重试：只有 ``retryable`` 的错误才重试，次数与退避可配置；
- 结构化：给了 ``response_schema`` 就用 JSON Schema 校验，失败按可重试错误处理；
- 降级：重试用尽后若配置了本地 fallback，返回 **标记为 degraded** 的结果；
- 审计：每次逻辑调用写一条 ``ModelCallRecord``，只记哈希与长度，**绝不记正文和 Key**。
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from model_gateway.errors import (
    ModelGatewayError,
    ModelInvalidOutput,
    ModelUnavailable,
    PrivacyBlocked,
)
from model_gateway.types import (
    ModelCallRecord,
    ModelCallRecorder,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    SendScope,
)

logger = logging.getLogger(__name__)

DEFAULT_MAX_ATTEMPTS = 2


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class ModelGateway:
    def __init__(
        self,
        provider: ModelProvider,
        *,
        allow_external: bool,
        fallback: ModelProvider | None = None,
        recorder: ModelCallRecorder | None = None,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        backoff_s: float = 0.0,
        sleep: Callable[[float], None] = time.sleep,
        budget_guard: Callable[[str], None] | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts 至少为 1")
        self.provider = provider
        self.allow_external = allow_external
        self.fallback = fallback
        self.recorder = recorder
        self.max_attempts = max_attempts
        self.backoff_s = max(0.0, backoff_s)
        self._sleep = sleep
        # 任务级预算熔断钩子：complete 在授权/外发前调用，超限抛 BudgetExceeded（M4-B）。
        self.budget_guard = budget_guard

    def with_recorder(self, recorder: ModelCallRecorder) -> ModelGateway:
        """返回一个使用指定 recorder 的网关副本（共享同一 provider 配置）。"""
        return ModelGateway(
            self.provider,
            allow_external=self.allow_external,
            fallback=self.fallback,
            recorder=recorder,
            max_attempts=self.max_attempts,
            backoff_s=self.backoff_s,
            sleep=self._sleep,
            budget_guard=self.budget_guard,
        )

    def with_budget_guard(self, budget_guard: Callable[[str], None] | None) -> ModelGateway:
        """返回一个绑定预算熔断钩子的网关副本（共享 provider/recorder 配置）。"""
        return ModelGateway(
            self.provider,
            allow_external=self.allow_external,
            fallback=self.fallback,
            recorder=self.recorder,
            max_attempts=self.max_attempts,
            backoff_s=self.backoff_s,
            sleep=self._sleep,
            budget_guard=budget_guard,
        )

    # ---------------------------------------------------------------- 元信息

    @property
    def info(self) -> dict[str, Any]:
        return {
            "provider": self.provider.name,
            "model": getattr(self.provider, "model", None),
            "external": self.provider.external,
            "destination": self.provider.destination,
            "allow_external": self.allow_external,
            "configured": self.provider.has_credentials(),
            "max_attempts": self.max_attempts,
            "fallback": self.fallback.name if self.fallback is not None else None,
        }

    def scope(self, request: ModelRequest) -> SendScope:
        return SendScope(
            destination=self.provider.destination,
            purpose=request.purpose,
            external=self.provider.external,
            message_count=len(request.messages),
            prompt_chars=sum(len(message.content) for message in request.messages),
        )

    # ---------------------------------------------------------------- 主流程

    def complete(
        self,
        request: ModelRequest,
        *,
        task_id: str | None = None,
        step_id: str | None = None,
    ) -> ModelResponse:
        scope = self.scope(request)
        try:
            # 预算熔断先于授权与外发：超限直接拒绝，不发起任何请求（M4-B）。
            if task_id is not None and self.budget_guard is not None:
                self.budget_guard(task_id)
            self._authorize()
        except ModelGatewayError as exc:
            # 被授权/预算策略拦下的调用也要留痕：谁试图把什么发到哪里。
            self._record(
                request,
                response=None,
                status="failed",
                error_code=exc.code,
                attempts=0,
                latency_ms=0.0,
                scope=scope,
                task_id=task_id,
                step_id=step_id,
            )
            raise

        started = time.perf_counter()
        attempts = 0
        last_error: ModelGatewayError | None = None

        while attempts < self.max_attempts:
            attempts += 1
            try:
                response = self.provider.complete(request)
                data = (
                    self._validate_structured(response, request.response_schema)
                    if request.response_schema is not None
                    else None
                )
            except ModelGatewayError as exc:
                last_error = exc
                if exc.retryable and attempts < self.max_attempts:
                    self._backoff(attempts, error=exc)
                    continue
                break
            except Exception as exc:
                last_error = ModelUnavailable(
                    f"provider {self.provider.name} 抛出 {type(exc).__name__}"
                )
                if attempts < self.max_attempts:
                    self._backoff(attempts, error=last_error)
                    continue
                break

            latency_ms = (time.perf_counter() - started) * 1000
            final = replace(
                response,
                data=data,
                latency_ms=round(latency_ms, 2),
                attempts=attempts,
            )
            self._record(
                request,
                response=final,
                status="succeeded",
                error_code=None,
                attempts=attempts,
                latency_ms=latency_ms,
                scope=scope,
                task_id=task_id,
                step_id=step_id,
            )
            return final

        latency_ms = (time.perf_counter() - started) * 1000
        assert last_error is not None

        degraded = self._try_fallback(
            request,
            last_error=last_error,
            attempts=attempts,
            latency_ms=latency_ms,
            scope=scope,
            task_id=task_id,
            step_id=step_id,
        )
        if degraded is not None:
            return degraded

        self._record(
            request,
            response=None,
            status="failed",
            error_code=last_error.code,
            attempts=attempts,
            latency_ms=latency_ms,
            scope=scope,
            task_id=task_id,
            step_id=step_id,
        )
        raise last_error

    # ---------------------------------------------------------------- 内部

    def _authorize(self) -> None:
        self._authorize_provider(self.provider)

    def _authorize_provider(self, provider: ModelProvider) -> None:
        if provider.external and not self.allow_external:
            raise PrivacyBlocked(
                "当前是本地模式，未授权向外部模型发送内容；"
                "请显式切换到 openai_compatible 并确认发送范围",
                details={"destination": provider.destination},
            )
        if provider.requires_credentials and not provider.has_credentials():
            raise ModelUnavailable(
                f"{provider.name} 缺少凭据（TSW_MODEL_API_KEY），未发起任何请求",
                details={"destination": provider.destination},
            )

    def _try_fallback(
        self,
        request: ModelRequest,
        *,
        last_error: ModelGatewayError,
        attempts: int,
        latency_ms: float,
        scope: SendScope,
        task_id: str | None,
        step_id: str | None,
    ) -> ModelResponse | None:
        fallback = self.fallback
        if fallback is None or fallback is self.provider:
            return None
        try:
            self._authorize_provider(fallback)
            response = fallback.complete(request)
            data = self._validate_structured(response, request.response_schema)
        except Exception as exc:
            error = (
                exc
                if isinstance(exc, ModelGatewayError)
                else ModelUnavailable(f"fallback {fallback.name} 抛出 {type(exc).__name__}")
            )
            logger.warning(
                "model.fallback_failed",
                extra={"check": type(exc).__name__, "status": error.code},
            )
            self._record(
                request,
                response=None,
                status="failed",
                error_code=error.code,
                attempts=attempts + 1,
                latency_ms=latency_ms,
                scope=scope,
                task_id=task_id,
                step_id=step_id,
                provider=fallback,
            )
            return None

        degraded = replace(
            response,
            data=data,
            degraded=True,
            attempts=attempts + 1,
            latency_ms=round(latency_ms, 2),
        )
        self._record(
            request,
            response=degraded,
            status="degraded",
            error_code=last_error.code,
            attempts=attempts + 1,
            latency_ms=latency_ms,
            scope=scope,
            task_id=task_id,
            step_id=step_id,
        )
        logger.warning(
            "model.degraded",
            extra={
                "check": last_error.code,
                "status": "degraded",
            },
        )
        return degraded

    def _validate_structured(
        self, response: ModelResponse, schema: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        if schema is None:
            return None
        data = response.data
        if data is None:
            try:
                data = json.loads(response.text)
            except json.JSONDecodeError as exc:
                raise ModelInvalidOutput(f"模型返回的不是合法 JSON：{exc.msg}") from exc
        if not isinstance(data, dict):
            raise ModelInvalidOutput("结构化输出必须是 JSON 对象")
        try:
            Draft202012Validator(schema).validate(data)
        except ValidationError as exc:
            path = "/".join(str(part) for part in exc.absolute_path) or "<root>"
            raise ModelInvalidOutput(f"结构化输出不符合 schema（{path}）：{exc.message}") from exc
        return data

    def _backoff(self, attempts: int, *, error: ModelGatewayError | None = None) -> None:
        delay = self.backoff_s * attempts if self.backoff_s else 0.0
        # 429 是服务端限流：0.2s 的退避几乎必然再被拒，至少等够几秒。
        if error is not None and error.details.get("status") == 429:
            delay = max(delay, 3.0)
        if delay:
            self._sleep(delay)

    def _record(
        self,
        request: ModelRequest,
        *,
        response: ModelResponse | None,
        status: str,
        error_code: str | None,
        attempts: int,
        latency_ms: float,
        scope: SendScope,
        task_id: str | None,
        step_id: str | None,
        provider: ModelProvider | None = None,
    ) -> None:
        effective_provider = provider or self.provider
        prompt = "\n".join(message.content for message in request.messages)
        record = ModelCallRecord(
            provider=response.provider if response is not None else effective_provider.name,
            model=response.model
            if response is not None
            else str(getattr(effective_provider, "model", "")),
            model_version=response.model_version if response is not None else None,
            prompt_template=request.prompt_template,
            purpose=request.purpose,
            status=status,  # type: ignore[arg-type]
            error_code=error_code,
            attempts=attempts,
            latency_ms=round(latency_ms, 2),
            prompt_chars=len(prompt),
            response_chars=len(response.text) if response is not None else 0,
            prompt_sha256=_sha256(prompt),
            response_sha256=_sha256(response.text) if response is not None else None,
            prompt_tokens=response.usage.prompt_tokens if response is not None else None,
            completion_tokens=response.usage.completion_tokens if response is not None else None,
            cost_usd=response.cost_usd if response is not None else None,
            destination=response.destination
            if response is not None and response.destination
            else getattr(effective_provider, "destination", scope.destination),
            task_id=task_id,
            step_id=step_id,
        )

        # 只记元数据：正文、Key、提示词都不进日志。
        logger.info(
            "model.call",
            extra={
                "check": f"{record.provider}:{record.purpose}",
                "status": record.status,
                "duration_ms": record.latency_ms,
            },
        )

        if self.recorder is None:
            return
        try:
            self.recorder.record(record)
        except Exception as exc:
            logger.warning("model.audit_failed", extra={"check": type(exc).__name__})


__all__ = ["DEFAULT_MAX_ATTEMPTS", "ModelGateway"]
