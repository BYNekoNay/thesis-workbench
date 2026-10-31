"""可替换的模型适配器。

- ``mock``：完全离线、确定性输出，用于开发、测试和降级；
- ``openai_compatible``：唯一的外部适配器，只在显式配置后才会被构造。

两者都只实现 ``ModelProvider`` 协议，网关不关心背后是哪家。
"""

from model_gateway.providers.mock import MockProvider, build_placeholder
from model_gateway.providers.openai_compatible import OpenAICompatibleProvider

__all__ = ["MockProvider", "OpenAICompatibleProvider", "build_placeholder"]
