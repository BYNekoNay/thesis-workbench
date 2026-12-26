"""持久化接入层。

U-001 只负责：按配置建 Engine、保证 SQLite 父目录存在、迁移可重复执行。
业务表（Task/Step/Artifact/Confirmation/ModelCall）在 U-002 引入。

注意：Engine 是**懒连接**的，创建它不会碰数据库；即使 SQLite 目录不可写，
应用也应能启动，并让 /api/v1/health 如实报告 db=unavailable。
"""

from __future__ import annotations

import logging

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import Settings

logger = logging.getLogger(__name__)


def _ensure_parent(path: str | None) -> None:
    if not path or path == ":memory:":
        return
    from pathlib import Path

    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        # 不在这里抛：让连接阶段失败，健康检查才能给出可定位的 db 状态。
        logger.warning("sqlite.parent_unavailable", extra={"check": "db"})


def _install_sqlite_pragmas(engine: Engine, *, file_backed: bool) -> None:
    """SQLite 连接初始化：外键级联、WAL 与忙等待。"""

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection: object, _connection_record: object) -> None:
        cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            if file_backed:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA synchronous=NORMAL")
        finally:
            cursor.close()


def create_engine_from_settings(settings: Settings) -> Engine:
    url = make_url(settings.resolved_database_url)
    backend = url.get_backend_name()

    if backend == "sqlite":
        _ensure_parent(url.database)
        in_memory = url.database in (None, "", ":memory:")
        if in_memory:
            # 内存库必须共用一条连接，否则每个请求看到的是不同的库。
            engine = create_engine(
                url,
                future=True,
                poolclass=StaticPool,
                connect_args={"check_same_thread": False},
            )
        else:
            engine = create_engine(
                url,
                future=True,
                connect_args={"check_same_thread": False, "timeout": 10},
            )
        _install_sqlite_pragmas(engine, file_backed=not in_memory)
        return engine

    return create_engine(url, future=True, pool_pre_ping=True, pool_size=5, max_overflow=5)


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """expire_on_commit=False：提交后仍可安全读取刚写入的行去构造响应。"""
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False, future=True)


__all__ = ["create_engine_from_settings", "make_session_factory"]
