"""配置的启动前校验：合法默认值、非法值拒绝、密钥缺失不阻塞启动。"""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.capabilities import check_model
from app.core.config import REPO_ROOT, ModelProvider, unknown_env_keys
from tests.support import make_settings


def test_defaults_start_without_any_env() -> None:
    settings = make_settings()
    assert settings.app_env.value == "local"
    assert settings.model_provider is ModelProvider.mock
    assert settings.redis_url is None
    assert settings.model_api_key is None
    assert settings.api_port == 8000
    assert settings.database_url.startswith("sqlite:///")


def test_relative_sqlite_path_is_anchored_to_repo_root() -> None:
    settings = make_settings(database_url="sqlite:///./var/x.db")
    resolved = settings.resolved_database_url
    assert REPO_ROOT.as_posix() in resolved
    assert not resolved.endswith("./var/x.db")
    assert settings.sqlite_file is not None
    assert settings.sqlite_file.is_absolute()
    assert settings.sqlite_file == (REPO_ROOT / "var" / "x.db").resolve()


def test_env_prefix_and_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TSW_API_PORT", "9001")
    monkeypatch.setenv("TSW_APP_ENV", "ci")
    settings = make_settings()
    assert settings.api_port == 9001
    assert settings.app_env.value == "ci"


@pytest.mark.parametrize(
    ("env", "value", "fragment"),
    [
        ("TSW_API_PORT", "70000", "less than or equal to 65535"),
        ("TSW_DATABASE_URL", "mysql://root@localhost/thesis", "database_url"),
        ("TSW_REDIS_URL", "http://localhost:6379", "redis_url"),
        ("TSW_MODEL_PROVIDER", "some-vendor", "model_provider"),
        ("TSW_LOG_LEVEL", "verbose", "log_level"),
    ],
)
def test_invalid_config_fails_before_startup(
    monkeypatch: pytest.MonkeyPatch, env: str, value: str, fragment: str
) -> None:
    monkeypatch.setenv(env, value)
    with pytest.raises(ValidationError) as excinfo:
        make_settings()
    assert fragment in str(excinfo.value)


def test_typo_in_env_key_is_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    """pydantic-settings 会静默忽略未知变量，因此必须自己发现拼写错误。"""
    monkeypatch.setenv("TSW_DATABSE_URL", "sqlite:///./var/dev.db")
    monkeypatch.setenv("TSW_API_PORT", "9001")

    # 构造仍然成功——这正是需要显式检测的原因。
    settings = make_settings()
    assert settings.api_port == 9001

    assert unknown_env_keys() == ["TSW_DATABSE_URL"]


def test_openai_compatible_requires_base_url_and_model() -> None:
    with pytest.raises(ValidationError) as excinfo:
        make_settings(model_provider="openai_compatible")
    message = str(excinfo.value)
    assert "TSW_MODEL_BASE_URL" in message
    assert "TSW_MODEL_NAME" in message


def test_missing_api_key_does_not_block_startup() -> None:
    """计划要求：缺少外部模型 Key 时应用仍能启动，只是能力上明确降级。"""
    settings = make_settings(
        model_provider="openai_compatible",
        model_base_url="https://example.invalid/v1",
        model_name="demo-model",
    )
    assert settings.model_api_key is None
    assert settings.model_configured is True

    result = check_model(settings)
    assert result.name == "model"
    assert result.status == "unavailable"
    assert "TSW_MODEL_API_KEY" in result.detail


def test_mock_provider_is_offline() -> None:
    result = check_model(make_settings())
    assert result.status == "ok"
    assert "离线" in result.detail


def test_libreoffice_path_must_exist(tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "soffice.exe"
    with pytest.raises(ValidationError):
        make_settings(libreoffice_path=missing)


def test_blank_libreoffice_path_is_treated_as_unset() -> None:
    """``TSW_LIBREOFFICE_PATH=`` 留空必须当成未配置。

    否则 pydantic 会把空串解析成 ``Path(".")``，既通过"路径必须存在"的校验，
    又让能力探测把当前目录当 soffice，健康检查报 PermissionError 而不是
    如实的 unavailable。修之前从 .env.example 直接复制就会踩这个坑。
    """
    assert make_settings(libreoffice_path="").libreoffice_path is None
    assert make_settings(libreoffice_path="   ").libreoffice_path is None


def test_example_env_file_is_valid() -> None:
    """防止 .env.example 与实际字段漂移。"""
    example = REPO_ROOT / ".env.example"
    assert example.exists()
    overrides: dict[str, object] = {}
    for raw in example.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.startswith("TSW_") and value:
            overrides[key.removeprefix("TSW_").lower()] = value
    settings = make_settings(**overrides)
    assert settings.api_port == 8000
    assert settings.model_provider is ModelProvider.mock
