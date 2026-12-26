"""把配置装配成可用的运行期对象。

``main.create_app`` 只调这里，避免把 provider/registry 的构造细节散落到路由里。
"""

from __future__ import annotations

from app.core.config import ModelProvider, Settings
from app.persistence.model_calls import SqlModelCallRecorder
from app.tools.builtin import build_tool_registry
from app.tools.registry import ToolRegistry
from model_gateway import (
    MockProvider,
    ModelGateway,
    OpenAICompatibleProvider,
)


def build_model_gateway(
    settings: Settings, recorder: SqlModelCallRecorder | None = None
) -> ModelGateway:
    """按配置构造网关。

    - ``mock``：完全离线，不允许外部发送，也没有 fallback（没必要降级到自身）；
    - ``openai_compatible``：显式授权外部发送，失败时降级到本地 mock **并标记 degraded**。
    """
    if settings.model_provider is ModelProvider.mock:
        return ModelGateway(
            MockProvider(),
            allow_external=False,
            recorder=recorder,
            max_attempts=settings.model_max_attempts,
            backoff_s=settings.model_backoff_s,
        )

    base_url = settings.model_base_url or ""
    api_key = settings.model_api_key.get_secret_value() if settings.model_api_key else None
    provider = OpenAICompatibleProvider(
        base_url=base_url,
        model=settings.model_name or "",
        api_key=api_key,
        timeout_s=settings.model_timeout_s,
    )
    return ModelGateway(
        provider,
        allow_external=settings.model_allow_external,
        fallback=MockProvider(),
        recorder=recorder,
        max_attempts=settings.model_max_attempts,
        backoff_s=settings.model_backoff_s,
    )


__all__ = ["ToolRegistry", "build_model_gateway", "build_tool_registry"]
