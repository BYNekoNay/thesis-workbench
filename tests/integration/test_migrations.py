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


def test_0018_upgrade_with_seed_rows_downgrade_and_reupgrade(tmp_path: Path) -> None:
    """带数据回环：先扩列再加外键，downgrade 不报错且数据不丢。"""
    url = f"sqlite:///{(tmp_path / 'seed-roundtrip.db').as_posix()}"
    config = _config(url)

    command.upgrade(config, "0017_active_artifact")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tasks (id, status, goal, content_review, auto_apply_edits, "
                    "created_at, updated_at) VALUES "
                    "('t1', 'created', 'm1 migration', 0, 0, "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO rule_packs (pack_id, version, task_id, status, checksum, "
                    "content, created_at) VALUES "
                    "('p1', 1, 't1', 'draft', 'abc', '{}', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO edits (id, task_id, paragraph_node_id, locator, operation, "
                    "original, suggested, reason, status, created_at) VALUES "
                    "('e1', 't1', 'p1', 'docx:body/p[0]', 'replace', 'a', 'b', 'r', "
                    "'pending', '2026-01-01 00:00:00')"
                )
            )

        command.upgrade(config, "head")

        with engine.connect() as conn:
            for table in ("tasks", "rule_packs", "edits"):
                count = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                assert count == 1, f"{table} 数据在 upgrade 后丢失"
            edit_fks = conn.execute(text("PRAGMA foreign_key_list('edits')")).all()
            assert any(row[2] == "tasks" and row[3] == "task_id" for row in edit_fks)
            pack_fks = conn.execute(text("PRAGMA foreign_key_list('rule_packs')")).all()
            assert any(row[2] == "tasks" and row[3] == "task_id" for row in pack_fks)
            task_columns = {
                row[1]: row for row in conn.execute(text("PRAGMA table_info('tasks')")).all()
            }
            default = task_columns["auto_apply_edits"][4]
            assert default in {"0", "false", "FALSE"}

        command.downgrade(config, "-1")
        with engine.connect() as conn:
            for table in ("tasks", "rule_packs", "edits"):
                count = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                assert count == 1, f"{table} 数据在 downgrade 后丢失"

        command.upgrade(config, "head")
        with engine.connect() as conn:
            for table in ("tasks", "rule_packs", "edits"):
                count = conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()
                assert count == 1
            edit_fks = conn.execute(text("PRAGMA foreign_key_list('edits')")).all()
            assert any(row[2] == "tasks" and row[3] == "task_id" for row in edit_fks)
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


def test_0019_changeset_migration_and_idempotent_backfill_roundtrip(tmp_path: Path) -> None:
    """带存量计划/提案数据：0018 -> seed -> 0019 -> 回填 -> 重复回填 -> downgrade -> 再 upgrade。"""
    url = f"sqlite:///{(tmp_path / 'm2b-roundtrip.db').as_posix()}"
    config = _config(url)

    command.upgrade(config, "0018_wave1_hardening")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tasks (id, status, goal, content_review, auto_apply_edits, "
                    "created_at, updated_at) VALUES "
                    "('t1', 'created', 'm2b migration', 0, 0, "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO patch_plans (id, task_id, status, base_artifact_id, "
                    "base_sha256, operations, skipped, created_at) VALUES "
                    "('plan_1', 't1', 'draft', 'art_base', 'sha_base', "
                    '\'[{"op": "set_margins", "target_locator": "docx:body", '
                    '"old_value": null, "new_value": {"top": 2.54}, '
                    '"rule_id": "page.margins.top", "confidence": 1.0, '
                    "\"reversible\": true}]', '[]', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO suggestion_plans (id, task_id, status, base_artifact_id, "
                    "base_sha256, suggestion_ids, operations, skipped, created_at) VALUES "
                    "('splan_1', 't1', 'draft', 'art_base', 'sha_base', '[\"sug_1\"]', "
                    '\'[{"op": "rewrite_paragraph", "target_locator": "docx:body/p[0]", '
                    '"old_value": "old", "new_value": "new", '
                    '"rule_id": "suggestion:sug_1", "confidence": 1.0, '
                    "\"reversible\": true}]', '[]', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO edits (id, task_id, paragraph_node_id, locator, operation, "
                    "original, suggested, reason, status, created_at) VALUES "
                    "('edit_1', 't1', 'p1', 'docx:body/p[0]', 'replace', 'a', 'b', 'r', "
                    "'pending', '2026-01-01 00:00:00'), "
                    "('edit_2', 't1', 'p2', 'docx:body/p[1]', 'replace', 'c', 'd', 'r', "
                    "'rejected', '2026-01-01 00:00:00')"
                )
            )

        # 0021 会删除旧表，因此 0019 回填路径在 0020 验证旧表可用性（最终 re-upgrade 仍到 head）。
        command.upgrade(config, "0020_jobs_and_llm_budget")
        from scripts.backfill_changesets import backfill_changesets

        first = backfill_changesets(engine)
        assert first["changesets_created"] == 3
        assert first["patch_plans_created"] == 1
        assert first["suggestion_plans_created"] == 1
        assert first["edit_groups_created"] == 1

        with engine.connect() as conn:
            rows = conn.execute(text("SELECT id, kind, status FROM changesets")).all()
            ids = {row[0] for row in rows}
            assert "cs_patch_plan_1" in ids
            assert "cs_splan_splan_1" in ids
            assert sum(1 for item in ids if item.startswith("cs_edit_")) == 1
            assert conn.execute(text("SELECT count(*) FROM changeset_items")).scalar_one() == 4
            assert conn.execute(text("SELECT count(*) FROM changesets")).scalar_one() == 3

        second = backfill_changesets(engine)
        assert second["changesets_created"] == 0
        assert second["changesets_skipped"] == 3
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM changesets")).scalar_one() == 3
            assert conn.execute(text("SELECT count(*) FROM changeset_items")).scalar_one() == 4

        command.downgrade(config, "0018_wave1_hardening")
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "changesets" not in tables and "changeset_items" not in tables
            assert conn.execute(text("SELECT count(*) FROM patch_plans")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM suggestion_plans")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM edits")).scalar_one() == 2

        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM changesets")).scalar_one() == 0
            assert conn.execute(text("SELECT count(*) FROM changeset_items")).scalar_one() == 0
            fks = conn.execute(text("PRAGMA foreign_key_list('changeset_items')")).all()
            assert any(row[2] == "changesets" and row[3] == "changeset_id" for row in fks)
            assert any(row[2] == "tasks" and row[3] == "task_id" for row in fks)
    finally:
        engine.dispose()


def test_0020_jobs_migration_roundtrip(tmp_path: Path) -> None:
    """M4-B：0019 -> seed 任务 -> 0020（jobs 表 + 预算列）-> downgrade -1 -> upgrade head。"""
    url = f"sqlite:///{(tmp_path / 'm4b-roundtrip.db').as_posix()}"
    config = _config(url)

    command.upgrade(config, "0019_unified_changeset")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tasks (id, status, goal, content_review, auto_apply_edits, "
                    "created_at, updated_at) VALUES "
                    "('t1', 'created', 'm4b migration', 0, 0, "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
        assert "background_jobs" not in inspect(engine).get_table_names()

        command.upgrade(config, "head")
        with engine.begin() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "background_jobs" in tables
            task_columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('tasks')")).all()
            }
            assert {"max_llm_calls", "max_llm_tokens"} <= task_columns
            conn.execute(
                text(
                    "INSERT INTO background_jobs (id, task_id, kind, status, progress, stage, "
                    "message, payload, cancel_requested, created_at) VALUES "
                    "('job_1', 't1', 'audit', 'queued', 0, 'queued', '', '{}', 0, "
                    "'2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text("UPDATE tasks SET max_llm_calls=5, max_llm_tokens=1000 WHERE id='t1'")
            )
        with engine.connect() as conn:
            fks = conn.execute(text("PRAGMA foreign_key_list('background_jobs')")).all()
            assert any(row[2] == "tasks" and row[3] == "task_id" for row in fks)

        command.downgrade(config, "0019_unified_changeset")
        with engine.connect() as conn:
            assert "background_jobs" not in inspect(conn).get_table_names()
            task_columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('tasks')")).all()
            }
            assert "max_llm_calls" not in task_columns
            assert "max_llm_tokens" not in task_columns
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1

        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert "background_jobs" in inspect(conn).get_table_names()
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM background_jobs")).scalar_one() == 0
    finally:
        engine.dispose()


def test_0021_billing_ledger_and_legacy_drop_roundtrip(tmp_path: Path) -> None:
    """M5-A：0020 -> seed -> 0021（归属字段 + 账本表 + 删废表）-> downgrade -1 -> upgrade head。"""
    url = f"sqlite:///{(tmp_path / 'm5a-roundtrip.db').as_posix()}"
    config = _config(url)

    command.upgrade(config, "0020_jobs_and_llm_budget")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tasks (id, status, goal, content_review, auto_apply_edits, "
                    "created_at, updated_at) VALUES "
                    "('t1', 'created', 'm5a migration', 0, 0, "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO patch_plans (id, task_id, status, base_artifact_id, "
                    "base_sha256, operations, skipped, created_at) VALUES "
                    "('plan_1', 't1', 'draft', 'art_base', 'sha_base', '[]', '[]', "
                    "'2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO suggestion_plans (id, task_id, status, base_artifact_id, "
                    "base_sha256, suggestion_ids, operations, skipped, created_at) VALUES "
                    "('splan_1', 't1', 'draft', 'art_base', 'sha_base', '[]', '[]', '[]', "
                    "'2026-01-01 00:00:00')"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO model_calls (id, task_id, provider, model, prompt_template, "
                    "purpose, status, attempts, latency_ms, prompt_chars, response_chars, "
                    "prompt_sha256, destination, created_at) VALUES "
                    "('mc_1', 't1', 'mock', 'mock-echo-1', 'test', 'agent', 'succeeded', 1, "
                    "1.0, 10, 10, 'abc', 'local', '2026-01-01 00:00:00')"
                )
            )

        command.upgrade(config, "0021_billing_ledger_and_drop_legacy_tables")
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "usage_ledger" in tables
            assert "patch_plans" not in tables
            assert "suggestion_plans" not in tables
            # 活跃表建议与修改提案必须保留
            assert "suggestions" in tables and "edits" in tables
            task_columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('tasks')")).all()
            }
            assert {"owner_id", "org_id"} <= task_columns
            call_columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('model_calls')")).all()
            }
            assert {"owner_id", "org_id"} <= call_columns
            # 存量行靠 server_default 回填为 local-user
            assert (
                conn.execute(text("SELECT owner_id FROM tasks WHERE id='t1'")).scalar_one()
                == "local-user"
            )
            assert (
                conn.execute(text("SELECT owner_id FROM model_calls WHERE id='mc_1'")).scalar_one()
                == "local-user"
            )
            ledger_columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('usage_ledger')")).all()
            }
            assert {
                "id",
                "owner_id",
                "org_id",
                "task_id",
                "feature",
                "provider",
                "model_name",
                "prompt_tokens",
                "completion_tokens",
                "total_tokens",
                "token_source",
                "unit_price_input_per_1k",
                "unit_price_output_per_1k",
                "cost_amount",
                "currency",
                "created_at",
            } <= ledger_columns
            fks = conn.execute(text("PRAGMA foreign_key_list('usage_ledger')")).all()
            assert any(row[2] == "tasks" and row[3] == "task_id" for row in fks)
            conn.execute(
                text(
                    "INSERT INTO usage_ledger (id, task_id, feature, provider, model_name, "
                    "prompt_tokens, completion_tokens, total_tokens, token_source, "
                    "unit_price_input_per_1k, unit_price_output_per_1k, cost_amount, "
                    "created_at) VALUES "
                    "('usage_1', 't1', 'chat', 'mock', 'mock-echo-1', 10, 5, 15, "
                    "'reported', 1.0, 2.0, 0.02, '2026-01-01 00:00:00')"
                )
            )

        command.downgrade(config, "-1")
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "usage_ledger" not in tables
            assert "patch_plans" in tables and "suggestion_plans" in tables
            task_columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('tasks')")).all()
            }
            assert "owner_id" not in task_columns and "org_id" not in task_columns
            call_columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('model_calls')")).all()
            }
            assert "owner_id" not in call_columns and "org_id" not in call_columns
            # 旧表结构完整恢复（含外键与索引）
            assert conn.execute(text("SELECT count(*) FROM patch_plans")).scalar_one() == 0
            assert conn.execute(text("SELECT count(*) FROM suggestion_plans")).scalar_one() == 0
            for table in ("patch_plans", "suggestion_plans"):
                fks = conn.execute(text(f"PRAGMA foreign_key_list('{table}')")).all()
                assert any(row[2] == "tasks" and row[3] == "task_id" for row in fks)
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM model_calls")).scalar_one() == 1

        command.upgrade(config, "head")
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "usage_ledger" in tables
            assert "patch_plans" not in tables and "suggestion_plans" not in tables
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM usage_ledger")).scalar_one() == 0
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
