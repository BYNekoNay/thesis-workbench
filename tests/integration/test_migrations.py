"""迁移可重复性：upgrade 幂等、downgrade/upgrade 往返、版本戳正确。"""

from __future__ import annotations

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import UniqueConstraint, create_engine, inspect, text

from app.models.agent import Base

ALEMBIC_INI = Path(__file__).resolve().parents[2] / "apps" / "api" / "alembic.ini"


def _config(url: str) -> Config:
    config = Config(str(ALEMBIC_INI))
    # env.py 优先读取该属性，避免测试污染开发库。
    config.attributes["sqlalchemy_url"] = url
    return config


def _head(config: Config) -> str:
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    return head


def test_upgrade_is_idempotent(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'schema.db').as_posix()}"
    config = _config(url)

    command.upgrade(config, "head")
    command.upgrade(config, "head")  # 第二次必须是 no-op

    engine = create_engine(url)
    try:
        assert "app_meta" in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM app_meta")).scalar_one() == 1, (
                "重复 upgrade 不能重复插入基线行"
            )
            assert (
                conn.execute(
                    text("SELECT value FROM app_meta WHERE key='schema_version'")
                ).scalar_one()
                == "0.1.0"
            )
            assert conn.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == _head(config)
            assert conn.execute(text("SELECT updated_at FROM app_meta")).scalar_one() is not None
    finally:
        engine.dispose()


def test_migrations_match_orm_metadata(tmp_path: Path) -> None:
    """迁移脚本与 ORM 模型不得漂移：表名、列名、唯一约束都要对得上。"""
    url = f"sqlite:///{(tmp_path / 'parity.db').as_posix()}"
    config = _config(url)
    command.upgrade(config, "head")

    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        actual_tables = set(inspector.get_table_names())
        expected_tables = set(Base.metadata.tables)
        assert expected_tables <= actual_tables, f"缺少表: {expected_tables - actual_tables}"

        for table_name, table in Base.metadata.tables.items():
            actual_columns = {column["name"] for column in inspector.get_columns(table_name)}
            assert actual_columns == set(table.columns.keys()), f"{table_name} 列不一致"

            actual_uniques = {
                frozenset(constraint["column_names"])
                for constraint in inspector.get_unique_constraints(table_name)
            }
            expected_uniques = {
                frozenset(column.name for column in constraint.columns)
                for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint)
            }
            assert actual_uniques == expected_uniques, f"{table_name} 唯一约束不一致"
    finally:
        engine.dispose()


def test_downgrade_then_upgrade_roundtrip(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'roundtrip.db').as_posix()}"
    config = _config(url)

    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = create_engine(url)
    try:
        assert "app_meta" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()

    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        assert "app_meta" in inspect(engine).get_table_names()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM app_meta")).scalar_one() == 1
    finally:
        engine.dispose()


def test_cli_entrypoint_resolves_to_configured_database(tmp_path: Path, monkeypatch) -> None:
    """不注入 attributes 时，env.py 必须回落到 TSW_DATABASE_URL。"""
    db = tmp_path / "from-env.db"
    monkeypatch.setenv("TSW_DATABASE_URL", f"sqlite:///{db.as_posix()}")

    from app.core.config import reset_settings_cache

    reset_settings_cache()
    command.upgrade(Config(str(ALEMBIC_INI)), "head")

    engine = create_engine(f"sqlite:///{db.as_posix()}")
    try:
        assert "app_meta" in inspect(engine).get_table_names()
    finally:
        engine.dispose()
