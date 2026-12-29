"""配置与启动前校验。

设计原则（对应计划的 U-001 / Security Gates）：

- 所有键都有安全默认值，缺少外部模型 Key 不得导致启动失败；
- 配置错误在**构造 Settings 时**就报错，而不是等到第一次请求；
- 相对路径（尤其是 SQLite）一律锚定到仓库根，避免随 CWD 漂移。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

# apps/api/app/core/config.py -> 仓库根
REPO_ROOT = Path(__file__).resolve().parents[4]

ALLOWED_DB_SCHEMES = frozenset({"sqlite", "postgresql", "postgresql+psycopg"})
ALLOWED_REDIS_SCHEMES = frozenset({"redis", "rediss"})
DEFAULT_SQLITE_URL = "sqlite:///./var/dev.db"

LogLevel = Literal["critical", "error", "warning", "info", "debug"]


class AppEnv(StrEnum):
    local = "local"
    test = "test"
    ci = "ci"
    prod = "prod"


class ModelProvider(StrEnum):
    mock = "mock"
    openai_compatible = "openai_compatible"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TSW_",
        env_file=(".env",),
        env_file_encoding="utf-8",
        extra="forbid",
        case_sensitive=False,
    )

    app_env: AppEnv = AppEnv.local
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    database_url: str = DEFAULT_SQLITE_URL
    redis_url: str | None = None
    libreoffice_path: Path | None = None
    model_provider: ModelProvider = ModelProvider.mock
    model_base_url: str | None = None
    model_api_key: SecretStr | None = None
    model_name: str | None = None
    # 显式允许向外部模型发送内容；未开启时即便配置了 openai_compatible 也会被 PrivacyBlocked 拦截。
    model_allow_external: bool = False
    model_timeout_s: float = Field(default=30.0, gt=0, le=300)
    model_max_attempts: int = Field(default=2, ge=1, le=5)
    model_backoff_s: float = Field(default=0.2, ge=0, le=10)
    # 单任务 LLM 预算的全局默认上限；任务级 max_llm_calls/max_llm_tokens 为空时回落到这里（M4-B）。
    default_max_llm_calls: int = Field(default=30, ge=1)
    default_max_llm_tokens: int = Field(default=240000, ge=1)
    # 结构诊断单次模型输出上限；默认 32768，None 时不设 max_tokens（由服务端决定）。
    structure_diagnose_max_tokens: int | None = Field(default=32768, ge=1)
    # 进程内异步作业线程池大小（零 Redis 默认执行器）；配置 TSW_REDIS_URL 时可插拔扩展。
    job_max_workers: int = Field(default=4, ge=1, le=32)
    # LibreOffice 渲染类重作业的独立并发上限（M4-C）：默认 1，避免挤占 audit/apply 线程。
    max_render_concurrency: int = Field(default=1, ge=1, le=4)
    log_level: LogLevel = "info"
    short_timeout_s: float = Field(default=2.0, gt=0, le=30)
    # 文件型 Artifact：原稿只读存放在这里，默认在仓库 var/ 下，不进 git。
    artifact_root: Path = Field(default_factory=lambda: REPO_ROOT / "var" / "artifacts")
    max_upload_mb: int = Field(default=50, ge=1, le=500)
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://127.0.0.1:3000"]
    )
    # 非 local/test 环境启用 Bearer Token 鉴权；未配置时拒绝所有受保护请求。
    api_token: SecretStr | None = None
    # 个人 Token 计费账本（M5-A）：单价表按模型配置，写入账本时快照锁死。
    # 例：TSW_BILLING_PRICE_TABLE='{"mock-echo-1": {"input_per_1k": 0.5, "output_per_1k": 1.5}}'
    billing_currency: str = "CNY"
    billing_price_table: dict[str, dict[str, float]] = Field(default_factory=dict)
    billing_default_input_per_1k: float = Field(default=0.0, ge=0)
    billing_default_output_per_1k: float = Field(default=0.0, ge=0)
    # ---- M6-A：C 端账号、点数钱包、限流与后台 GC --------------------------------
    auth_enabled: bool = Field(
        default=False,
        description="启用 C 端账号认证；local/test 未显式开启时继续使用 local-user 零摩擦模式",
    )
    auth_jwt_secret: SecretStr | None = Field(
        default=None,
        description="HS256 JWT 签名密钥；未配置时可回退 api_token，非 local/test 两者皆空拒绝签发",
    )
    auth_jwt_ttl_seconds: int = Field(
        default=7 * 24 * 60 * 60,
        ge=300,
        le=30 * 24 * 60 * 60,
        description="访问令牌有效期（秒，5 分钟 ~ 30 天）",
    )
    wallet_enforce_balance: bool = Field(
        default=False,
        description="是否开启点数钱包余额扣费限制（关闭时仅记账不拦截调用）",
    )
    wallet_signup_bonus_tokens: int = Field(
        default=50000,
        ge=0,
        description="新用户注册赠送体验 Token 数",
    )
    rate_limit_enabled: bool = Field(
        default=True,
        description="启用纯内存滑动窗口限流（app_env=test 未显式开启时默认关闭）",
    )
    artifact_gc_enabled: bool = Field(default=False, description="启用后台磁盘产物 GC 线程")
    artifact_gc_retention_days: int = Field(
        default=14, ge=1, le=365, description="孤儿/临时产物保留天数"
    )
    artifact_gc_interval_seconds: int = Field(
        default=3600, ge=60, description="后台 GC 扫描间隔（秒）"
    )

    # ---------------------------------------------------------------- 校验

    @field_validator("auth_jwt_secret", mode="before")
    @classmethod
    def _blank_auth_jwt_secret_is_unset(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url")
    @classmethod
    def _check_database_url(cls, value: str) -> str:
        try:
            url = make_url(value)
        except ArgumentError as exc:
            msg = f"database_url 不是合法 SQLAlchemy URL: {exc}"
            raise ValueError(msg) from exc
        if url.get_backend_name() not in ALLOWED_DB_SCHEMES:
            allowed = ", ".join(sorted(ALLOWED_DB_SCHEMES))
            msg = f"database_url 仅支持 {allowed}，收到 {url.get_backend_name()!r}"
            raise ValueError(msg)
        return value

    @field_validator("redis_url")
    @classmethod
    def _check_redis_url(cls, value: str | None) -> str | None:
        if value is None or value.strip() == "":
            return None
        try:
            url = make_url(value)
        except ArgumentError as exc:
            msg = f"redis_url 不合法: {exc}"
            raise ValueError(msg) from exc
        if url.get_backend_name() not in ALLOWED_REDIS_SCHEMES:
            msg = f"redis_url 仅支持 redis:// 或 rediss://，收到 {value!r}"
            raise ValueError(msg)
        return value

    @field_validator("billing_currency")
    @classmethod
    def _check_billing_currency(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned or len(cleaned) > 8:
            msg = "billing_currency 必须是非空的 1-8 位货币代码（如 CNY）"
            raise ValueError(msg)
        return cleaned

    @field_validator("billing_price_table")
    @classmethod
    def _check_billing_price_table(
        cls, value: dict[str, dict[str, float]]
    ) -> dict[str, dict[str, float]]:
        cleaned: dict[str, dict[str, float]] = {}
        for model_key, entry in value.items():
            if not str(model_key).strip():
                msg = "billing_price_table 的模型键不能为空"
                raise ValueError(msg)
            normalized: dict[str, float] = {}
            for field_name in ("input_per_1k", "output_per_1k"):
                raw = entry.get(field_name)
                if raw is None:
                    continue
                if raw < 0:
                    msg = f"billing_price_table[{model_key!r}].{field_name} 不能为负数"
                    raise ValueError(msg)
                normalized[field_name] = float(raw)
            cleaned[str(model_key).strip()] = normalized
        return cleaned

    @field_validator("libreoffice_path", mode="before")
    @classmethod
    def _blank_libreoffice_path_is_unset(cls, value: object) -> object:
        """``TSW_LIBREOFFICE_PATH=``（留空）必须当成"未配置"。

        否则 pydantic 会把空串解析成 ``Path(".")``，既通过"路径必须存在"的校验，
        又让能力探测去把当前目录当成 soffice，健康检查会报 PermissionError
        而不是如实的 unavailable。
        """
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("libreoffice_path")
    @classmethod
    def _check_libreoffice_path(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        if not value.exists():
            msg = f"libreoffice_path 指向的文件不存在: {value}"
            raise ValueError(msg)
        return value

    @model_validator(mode="after")
    def _check_model_provider(self) -> Settings:
        if self.model_provider is ModelProvider.openai_compatible:
            missing = [name for name in ("model_base_url", "model_name") if not getattr(self, name)]
            if missing:
                msg = "model_provider=openai_compatible 时缺少必填配置: " + ", ".join(
                    f"TSW_{name.upper()}" for name in missing
                )
                raise ValueError(msg)
            if self.model_api_key is None:
                # 不阻止启动：调用时会明确降级，健康检查可见。
                pass
        return self

    # ---------------------------------------------------------------- 派生值

    @property
    def is_testing(self) -> bool:
        return self.app_env in {AppEnv.test, AppEnv.ci}

    @property
    def rate_limiting_active(self) -> bool:
        """测试环境未显式开启时默认关闭限流；显式传 rate_limit_enabled=True 可验证 429。"""
        if not self.rate_limit_enabled:
            return False
        return not (
            self.app_env is AppEnv.test and "rate_limit_enabled" not in self.model_fields_set
        )

    @property
    def resolved_database_url(self) -> str:
        """相对 SQLite 路径锚定到仓库根，保证 CI 与本机一致。

        手工拼接而不是 ``url.set(...)``＋``str(url)``：后者会把 Windows 盘符和中文
        路径做百分号转义，sqlite 驱动拿到的就成了一个不存在的目录。
        """
        url = make_url(self.database_url)
        if url.get_backend_name() != "sqlite":
            return str(url)
        database = url.database
        if not database or database == ":memory:":
            return str(url)
        path = Path(database)
        if not path.is_absolute():
            path = (REPO_ROOT / path).resolve()
        return f"sqlite:///{path.as_posix()}"

    @property
    def sqlite_file(self) -> Path | None:
        url = make_url(self.database_url)
        if url.get_backend_name() != "sqlite" or not url.database or url.database == ":memory:":
            return None
        return Path(make_url(self.resolved_database_url).database or "")

    @property
    def model_configured(self) -> bool:
        if self.model_provider is ModelProvider.mock:
            return True
        return bool(self.model_base_url and self.model_name)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    """测试用：清掉进程级缓存，让新环境变量生效。"""
    get_settings.cache_clear()


def unknown_env_keys(environ: Mapping[str, str] | None = None) -> list[str]:
    """拼错的 TSW_* 变量不会被 pydantic-settings 拒绝，这里显式找出来。

    pydantic-settings 会静默忽略匹配不到字段的环境变量，因此
    ``TSW_DATABSE_URL`` 这种拼写错误只会表现为“配置没生效”。应用启动时调用本函数
    并记 warning，让问题可见。
    """
    source = os.environ if environ is None else environ
    known = {f"TSW_{name.upper()}" for name in Settings.model_fields}
    return sorted(
        key for key in source if key.upper().startswith("TSW_") and key.upper() not in known
    )


__all__ = [
    "ALLOWED_DB_SCHEMES",
    "REPO_ROOT",
    "AppEnv",
    "ModelProvider",
    "Settings",
    "ValidationError",
    "get_settings",
    "reset_settings_cache",
    "unknown_env_keys",
]
