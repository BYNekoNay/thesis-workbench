"""测试辅助：构造 Settings 与已建表的应用。"""

from __future__ import annotations

from typing import cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.domain.confirmation import ConfirmationKind, ConfirmationStatus
from app.main import create_app
from app.models.agent import Base
from app.persistence.store import TaskStore, utcnow


def make_settings(**overrides: object) -> Settings:
    # 用字典展开而不是命名参数：_env_file 是 pydantic-settings 的运行期参数，
    # 不出现在 Settings 的签名里，直接传会被 Pyright 判为未知参数。
    return Settings(**{"_env_file": None, **overrides})


def build_app(settings: Settings) -> tuple[FastAPI, TestClient]:
    """建应用并确保运行期表存在（测试用 create_all，迁移一致性另有专门测试）。"""
    app = create_app(settings)
    Base.metadata.create_all(app.state.engine)
    return app, TestClient(app)


def grant_approval(
    client: TestClient, task_id: str, kind: str, *, payload: dict | None = None
) -> str:
    """测试辅助：模拟"人已经在界面上批准了一张确认单"。

    生产路径里确认单只能经 ``POST /confirmations/{id}`` 变成 approved；这里直接落库，
    是为了让那些**只测业务逻辑**的用例不必每次都把整条审批链跑一遍。
    它不该掩盖被测逻辑：守卫本身另有专门用例验证"没有授权时必须拒绝"。

    ``payload`` 用于把授权绑定到具体对象（例如某张修复计划），与守卫的 ``match`` 配套。
    """
    app = cast(FastAPI, client.app)
    with app.state.session_factory() as session:
        store = TaskStore(session)
        row = store.create_confirmation(
            task_id=task_id,
            step_id="test",
            kind=ConfirmationKind(kind),
            title=f"测试授权：{kind}",
            summary="测试用：模拟用户已批准",
            items=[],
            payload=payload,
        )
        row.status = ConfirmationStatus.approved.value
        row.resolved_at = utcnow()
        row.resolved_by = "user"
        session.commit()
        return row.id
