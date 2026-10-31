"""测试辅助：构造 Settings 与已建表的应用。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app
from app.models.agent import Base


def make_settings(**overrides: object) -> Settings:
    # 用字典展开而不是命名参数：_env_file 是 pydantic-settings 的运行期参数，
    # 不出现在 Settings 的签名里，直接传会被 Pyright 判为未知参数。
    return Settings(**{"_env_file": None, **overrides})


def build_app(settings: Settings) -> tuple[FastAPI, TestClient]:
    """建应用并确保运行期表存在（测试用 create_all，迁移一致性另有专门测试）。"""
    app = create_app(settings)
    Base.metadata.create_all(app.state.engine)
    return app, TestClient(app)
