from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, reset_settings_cache
from app.main import create_app
from tests.support import build_app, make_settings

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolate_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """测试不读宿主的 TSW_* 变量，也不读仓库里的 .env。"""
    for key in list(os.environ):
        if key.startswith("TSW_"):
            monkeypatch.delenv(key, raising=False)
    reset_settings_cache()
    yield
    reset_settings_cache()


@pytest.fixture
def settings_factory(tmp_path: Path) -> Callable[..., Settings]:
    def _make(**overrides: object) -> Settings:
        base: dict[str, object] = {
            "app_env": "test",
            "database_url": f"sqlite:///{tmp_path / 'test.db'}",
            "redis_url": None,
            "model_provider": "mock",
            # 测试不往仓库 var/ 写原稿；每个用例自己的临时目录。
            "artifact_root": tmp_path / "artifacts",
        }
        base.update(overrides)
        return make_settings(**base)

    return _make


@pytest.fixture
def settings(settings_factory: Callable[..., Settings]) -> Settings:
    return settings_factory()


@pytest.fixture
def client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        yield test_client


@pytest.fixture
def agent_settings(settings_factory: Callable[..., Settings]) -> Settings:
    return settings_factory()


@pytest.fixture
def agent_client(agent_settings: Settings) -> Iterator[TestClient]:
    _, test_client = build_app(agent_settings)
    with test_client:
        yield test_client
