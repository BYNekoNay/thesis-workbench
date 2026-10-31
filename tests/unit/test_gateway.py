"""模型网关：离线、重试、降级、结构化校验、隐私与日志。

这些测试全部不联网：mock provider 是纯本地的，外部适配器用 httpx 的
MockTransport 注入响应，因此"provider mock 下不访问外网"可被证明。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable

import httpx
import pytest

from model_gateway import (
    Message,
    MockProvider,
    ModelCallRecord,
    ModelGateway,
    ModelGatewayError,
    ModelInvalidOutput,
    ModelProvider,
    ModelRequest,
    ModelRequestRejected,
    ModelTimeout,
    ModelUnavailable,
    OpenAICompatibleProvider,
    PrivacyBlocked,
)

STRUCTURED_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "risk": {"enum": ["low", "high"]},
    },
    "required": ["summary", "risk"],
    "additionalProperties": False,
}


class InMemoryRecorder:
    def __init__(self) -> None:
        self.records: list[ModelCallRecord] = []

    def record(self, call: ModelCallRecord) -> None:
        self.records.append(call)


def _request(prompt: str = "请总结这段内容", *, schema: dict | None = None) -> ModelRequest:
    return ModelRequest(
        messages=[Message(role="user", content=prompt)],
        purpose="test",
        prompt_template="test/v1",
        response_schema=schema,
    )


def _gateway(
    *,
    provider: ModelProvider | None = None,
    allow_external: bool = False,
    fallback: ModelProvider | None = None,
    max_attempts: int = 2,
) -> tuple[ModelGateway, InMemoryRecorder]:
    recorder = InMemoryRecorder()
    gateway = ModelGateway(
        provider if provider is not None else MockProvider(),
        allow_external=allow_external,
        fallback=fallback,
        recorder=recorder,
        max_attempts=max_attempts,
        backoff_s=0.0,
    )
    return gateway, recorder


# ------------------------------------------------------------------ 离线


def test_mock_provider_is_offline_and_structured() -> None:
    provider = MockProvider()
    gateway, recorder = _gateway(provider=provider)

    response = gateway.complete(_request(schema=STRUCTURED_SCHEMA))

    assert provider.calls == 1
    assert response.data == {"summary": "mock", "risk": "low"}
    assert response.provider == "mock"
    assert response.cost_usd == 0.0
    assert response.degraded is False
    assert len(recorder.records) == 1  # type: ignore[arg-type]


def test_scope_describes_destination_without_content() -> None:
    gateway, _ = _gateway()
    scope = gateway.scope(_request("很长的正文：" * 10))

    assert scope.external is False
    assert scope.purpose == "test"
    assert scope.message_count == 1
    assert scope.prompt_chars > 0
    assert "很长的正文" not in repr(scope)


# ------------------------------------------------------------------ 重试


def test_retry_then_succeeds() -> None:
    provider = MockProvider(failures=[ModelTimeout("第一次超时")])
    gateway, recorder = _gateway(provider=provider, max_attempts=2)

    response = gateway.complete(_request())

    assert provider.calls == 2
    assert response.attempts == 2
    record = recorder.records[0]
    assert record.status == "succeeded"  # type: ignore[attr-defined]
    assert record.attempts == 2  # type: ignore[attr-defined]


def test_retry_is_bounded_and_failure_is_recorded() -> None:
    provider = MockProvider(failures=[ModelTimeout("超时1"), ModelTimeout("超时2")])
    gateway, recorder = _gateway(provider=provider, max_attempts=2)

    with pytest.raises(ModelTimeout) as excinfo:
        gateway.complete(_request())

    assert excinfo.value.code == "model_timeout"
    assert excinfo.value.status_code == 504
    assert provider.calls == 2

    record = recorder.records[0]
    assert record.status == "failed"  # type: ignore[attr-defined]
    assert record.error_code == "model_timeout"  # type: ignore[attr-defined]
    assert record.attempts == 2  # type: ignore[attr-defined]


def test_max_attempts_one_means_no_retry() -> None:
    provider = MockProvider(failures=[ModelUnavailable("不可用")])
    gateway, _ = _gateway(provider=provider, max_attempts=1)

    with pytest.raises(ModelUnavailable):
        gateway.complete(_request())
    assert provider.calls == 1


# ------------------------------------------------------------------ 降级


def test_fallback_degrades_and_is_marked() -> None:
    primary = MockProvider(failures=[ModelUnavailable("坏了"), ModelUnavailable("还坏")])
    fallback = MockProvider()
    gateway, recorder = _gateway(provider=primary, fallback=fallback, max_attempts=2)

    response = gateway.complete(_request())

    assert response.degraded is True
    assert response.provider == "mock"
    assert fallback.calls == 1

    record = recorder.records[0]
    assert record.status == "degraded"  # type: ignore[attr-defined]
    assert record.error_code == "model_unavailable"  # type: ignore[attr-defined]


def test_degraded_result_still_honors_schema() -> None:
    primary = MockProvider(failures=[ModelUnavailable("坏了"), ModelUnavailable("还坏")])
    gateway, _ = _gateway(provider=primary, fallback=MockProvider(), max_attempts=2)

    response = gateway.complete(_request(schema=STRUCTURED_SCHEMA))
    assert response.degraded is True
    assert response.data == {"summary": "mock", "risk": "low"}


# -------------------------------------------------------------- 结构化输出


def test_invalid_json_is_retried() -> None:
    provider = MockProvider(invalid_json=1)
    gateway, recorder = _gateway(provider=provider, max_attempts=2)

    response = gateway.complete(_request(schema=STRUCTURED_SCHEMA))

    assert provider.calls == 2
    assert response.data == {"summary": "mock", "risk": "low"}
    assert recorder.records[0].status == "succeeded"  # type: ignore[attr-defined]


def test_invalid_json_exhausts_attempts() -> None:
    provider = MockProvider(invalid_json=5)
    gateway, recorder = _gateway(provider=provider, max_attempts=2)

    with pytest.raises(ModelInvalidOutput) as excinfo:
        gateway.complete(_request(schema=STRUCTURED_SCHEMA))
    assert excinfo.value.code == "model_invalid_output"
    assert recorder.records[0].error_code == "model_invalid_output"  # type: ignore[attr-defined]


def test_schema_violation_is_rejected() -> None:
    provider = MockProvider(payload={"summary": "只有 summary"})
    gateway, _ = _gateway(provider=provider, max_attempts=1)

    with pytest.raises(ModelInvalidOutput) as excinfo:
        gateway.complete(_request(schema=STRUCTURED_SCHEMA))
    assert "risk" in str(excinfo.value)


# ------------------------------------------------------------------ 隐私


def test_external_provider_blocked_when_not_authorized() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"choices": []})

    provider = OpenAICompatibleProvider(
        base_url="https://example.invalid/v1",
        model="demo",
        api_key="sk-test",
        transport=httpx.MockTransport(handler),
    )
    gateway, recorder = _gateway(provider=provider, allow_external=False)

    with pytest.raises(PrivacyBlocked) as excinfo:
        gateway.complete(_request("机密正文"))

    assert excinfo.value.status_code == 403
    assert calls == [], "未授权时绝不能发出任何请求"

    # 被策略拦下的调用也要留痕：谁试图把多少内容发到哪里。
    assert len(recorder.records) == 1
    blocked = recorder.records[0]
    assert blocked.status == "failed"  # type: ignore[attr-defined]
    assert blocked.error_code == "privacy_blocked"  # type: ignore[attr-defined]
    assert blocked.attempts == 0  # type: ignore[attr-defined]
    assert blocked.destination == "https://example.invalid"  # type: ignore[attr-defined]


def test_external_without_key_fails_before_network() -> None:
    calls: list[httpx.Request] = []

    provider = OpenAICompatibleProvider(
        base_url="https://example.invalid/v1",
        model="demo",
        api_key=None,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={})),
    )
    gateway, _ = _gateway(provider=provider, allow_external=True)

    with pytest.raises(ModelUnavailable) as excinfo:
        gateway.complete(_request())
    assert "TSW_MODEL_API_KEY" in str(excinfo.value)
    assert calls == []


def test_logs_and_records_contain_no_prompt_or_key(caplog: pytest.LogCaptureFixture) -> None:
    secret_prompt = "机密论文正文-XYZ"
    api_key = "sk-super-secret-key"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "demo-1",
                "choices": [{"message": {"content": '{"summary":"s","risk":"low"}'}}],
                "usage": {"prompt_tokens": 7, "completion_tokens": 3},
            },
        )

    provider = OpenAICompatibleProvider(
        base_url="https://example.invalid/v1",
        model="demo",
        api_key=api_key,
        transport=httpx.MockTransport(handler),
    )
    gateway, recorder = _gateway(provider=provider, allow_external=True)

    with caplog.at_level(logging.DEBUG):
        response = gateway.complete(
            _request(secret_prompt, schema=STRUCTURED_SCHEMA), task_id="task_x"
        )

    assert secret_prompt not in caplog.text
    assert api_key not in caplog.text

    record = recorder.records[0]
    dumped = repr(record)
    assert secret_prompt not in dumped
    assert api_key not in dumped
    assert record.prompt_chars == len(secret_prompt)  # type: ignore[attr-defined]
    assert record.prompt_sha256 == hashlib.sha256(secret_prompt.encode()).hexdigest()  # type: ignore[attr-defined]
    assert record.prompt_tokens == 7  # type: ignore[attr-defined]
    assert record.cost_usd is None, "未配置价格表时不能编造费用"  # type: ignore[attr-defined]
    assert record.task_id == "task_x"  # type: ignore[attr-defined]
    assert response.model_version is None


# ---------------------------------------------------------- OpenAI 适配器


def _completion_transport(
    *,
    status_code: int = 200,
    body: dict | None = None,
    raise_exc: Exception | None = None,
    captured: list[httpx.Request] | None = None,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if captured is not None:
            captured.append(request)
        if raise_exc is not None:
            raise raise_exc
        return httpx.Response(
            status_code,
            json=body
            if body is not None
            else {
                "model": "demo-1",
                "system_fingerprint": "fp_1",
                "choices": [{"message": {"content": '{"summary":"s","risk":"high"}'}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 5},
            },
        )

    return httpx.MockTransport(handler)


def test_openai_adapter_sends_and_parses() -> None:
    captured: list[httpx.Request] = []
    provider = OpenAICompatibleProvider(
        base_url="https://example.invalid/v1",
        model="demo",
        api_key="sk-test",
        transport=_completion_transport(captured=captured),
    )
    gateway, recorder = _gateway(provider=provider, allow_external=True)

    response = gateway.complete(_request(schema=STRUCTURED_SCHEMA))

    assert len(captured) == 1
    sent = captured[0]
    assert sent.headers["Authorization"] == "Bearer sk-test"
    assert sent.url.path.endswith("/chat/completions")
    assert response.data == {"summary": "s", "risk": "high"}
    assert response.model_version == "fp_1"
    assert response.usage.prompt_tokens == 11
    assert recorder.records[0].provider == "openai_compatible"  # type: ignore[attr-defined]
    assert recorder.records[0].attempts == 1  # type: ignore[attr-defined]


def test_openai_timeout_maps_to_model_timeout() -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://example.invalid/v1",
        model="demo",
        api_key="sk-test",
        transport=_completion_transport(raise_exc=httpx.ReadTimeout("slow")),
    )
    gateway, _ = _gateway(provider=provider, allow_external=True, max_attempts=2)

    with pytest.raises(ModelTimeout):
        gateway.complete(_request())


def test_openai_4xx_is_not_retried() -> None:
    captured: list[httpx.Request] = []
    provider = OpenAICompatibleProvider(
        base_url="https://example.invalid/v1",
        model="demo",
        api_key="sk-test",
        transport=_completion_transport(status_code=400, captured=captured),
    )
    gateway, recorder = _gateway(provider=provider, allow_external=True, max_attempts=3)

    with pytest.raises(ModelRequestRejected):
        gateway.complete(_request())

    assert len(captured) == 1, "4xx 重试没有意义"
    assert recorder.records[0].attempts == 1  # type: ignore[attr-defined]


# ------------------------------------------------------------------ 审计


def test_recorder_failure_does_not_break_the_call() -> None:
    class ExplodingRecorder:
        def record(self, call: object) -> None:
            raise RuntimeError("db is down")

    gateway = ModelGateway(
        MockProvider(), allow_external=False, recorder=ExplodingRecorder(), max_attempts=1
    )
    response = gateway.complete(_request())
    assert response.provider == "mock"


def test_gateway_info_has_no_secrets() -> None:
    provider = OpenAICompatibleProvider(
        base_url="https://example.invalid/v1",
        model="demo",
        api_key="sk-hidden",
        transport=_completion_transport(),
    )
    gateway, _ = _gateway(provider=provider, allow_external=True)

    info = gateway.info
    assert info["provider"] == "openai_compatible"
    assert info["external"] is True
    assert info["configured"] is True
    assert "sk-hidden" not in repr(info)


@pytest.mark.parametrize(
    "error_cls",
    [ModelTimeout, ModelUnavailable, ModelInvalidOutput, PrivacyBlocked, ModelRequestRejected],
)
def test_error_taxonomy_codes_are_stable(error_cls: Callable[[str], ModelGatewayError]) -> None:
    error = error_cls("x")
    assert error.code
    assert 400 <= error.status_code <= 599
