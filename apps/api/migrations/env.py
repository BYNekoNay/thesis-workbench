"""Alembic 环境。

数据库 URL 的优先级：
1. ``config.attributes["sqlalchemy_url"]``（测试与脚本注入）
2. ``TSW_DATABASE_URL`` / 默认 SQLite（应用配置）

SQLite 使用 ``render_as_batch``，保证后续 ALTER 类迁移在 SQLite 上也可重复执行。
"""

from __future__ import annotations

import sys
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, event, pool

API_DIR = Path(__file__).resolve().parents[1]  # apps/api
REPO_ROOT = API_DIR.parents[1]
for candidate in (str(API_DIR), str(REPO_ROOT)):
    if candidate not in sys.path:
        sys.path.insert(0, candidate)

from app.core.config import get_settings  # noqa: E402
from app.models.agent import Base  # noqa: E402

config = context.config
target_metadata = Base.metadata


def _database_url() -> str:
    override = context.config.attributes.get("sqlalchemy_url")
    if override:
        return str(override)
    return get_settings().resolved_database_url


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {}) or {}
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )
    if connectable.dialect.name == "sqlite":

        @event.listens_for(connectable, "connect")
        def _sqlite_foreign_keys_on(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                render_as_batch=True,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
