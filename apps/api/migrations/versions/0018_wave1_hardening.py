"""Wave 1 数据库加固：外键级联、编辑唯一约束与规则包 ID 长度。

Revision ID: 0018_wave1_hardening
Revises: 0017_active_artifact
Create Date: 2026-12-26
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0018_wave1_hardening"
down_revision: str | None = "0017_active_artifact"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES_WITH_TASK_FK = (
    "rule_packs",
    "patch_plans",
    "suggestions",
    "suggestion_plans",
    "edits",
)


def _sqlite_foreign_keys(enabled: bool) -> None:
    """SQLite 重建表前关闭外键检查，避免 DROP TABLE 触发级联/外键报错。

    ``PRAGMA foreign_keys`` 在事务内是 no-op，必须借助 alembic 的
    autocommit block 在事务外执行；PostgreSQL 等方言直接跳过。
    """
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        return
    flag = "ON" if enabled else "OFF"
    with op.get_context().autocommit_block():
        op.execute(sa.text(f"PRAGMA foreign_keys={flag}"))


def upgrade() -> None:
    _sqlite_foreign_keys(False)
    try:
        # 1) 先扩长 tasks 列：PG 下 recreate="auto" 走 ALTER COLUMN，不 DROP TABLE；
        #    SQLite 会重建表，必须赶在子表外键指向 tasks 之前完成（且外键检查已关）。
        with op.batch_alter_table("tasks", recreate="auto") as batch:
            batch.alter_column(
                "rule_pack_id", existing_type=sa.String(length=40), type_=sa.String(length=120)
            )
            batch.alter_column(
                "auto_apply_edits",
                existing_type=sa.Boolean(),
                server_default=sa.false(),
                existing_nullable=False,
            )

        # 2) 再处理各子表：每个表只开一次 batch_alter_table，把列扩长、唯一约束与外键合并。
        with op.batch_alter_table("rule_packs", recreate="auto") as batch:
            batch.alter_column(
                "pack_id", existing_type=sa.String(length=40), type_=sa.String(length=120)
            )
            batch.create_foreign_key(
                "fk_rule_packs_task_id_tasks",
                "tasks",
                ["task_id"],
                ["id"],
                ondelete="CASCADE",
            )

        with op.batch_alter_table("edits", recreate="auto") as batch:
            batch.drop_constraint("uq_edits_task_locator_new", type_="unique")
            batch.create_unique_constraint(
                "uq_edits_task_locator_new", ["task_id", "locator", "operation", "suggested"]
            )
            batch.create_foreign_key(
                "fk_edits_task_id_tasks",
                "tasks",
                ["task_id"],
                ["id"],
                ondelete="CASCADE",
            )

        for table in ("patch_plans", "suggestions", "suggestion_plans"):
            with op.batch_alter_table(table, recreate="auto") as batch:
                batch.create_foreign_key(
                    f"fk_{table}_task_id_tasks",
                    "tasks",
                    ["task_id"],
                    ["id"],
                    ondelete="CASCADE",
                )
    except Exception:
        # 迁移失败时让外层事务回滚，不强行提交半成品。
        raise
    _sqlite_foreign_keys(True)


def downgrade() -> None:
    _sqlite_foreign_keys(False)
    try:
        with op.batch_alter_table("edits", recreate="auto") as batch:
            batch.drop_constraint("fk_edits_task_id_tasks", type_="foreignkey")
            batch.drop_constraint("uq_edits_task_locator_new", type_="unique")
            batch.create_unique_constraint(
                "uq_edits_task_locator_new", ["task_id", "locator", "suggested"]
            )

        with op.batch_alter_table("rule_packs", recreate="auto") as batch:
            batch.drop_constraint("fk_rule_packs_task_id_tasks", type_="foreignkey")
            batch.alter_column(
                "pack_id", existing_type=sa.String(length=120), type_=sa.String(length=40)
            )

        for table in ("patch_plans", "suggestions", "suggestion_plans"):
            with op.batch_alter_table(table, recreate="auto") as batch:
                batch.drop_constraint(f"fk_{table}_task_id_tasks", type_="foreignkey")

        with op.batch_alter_table("tasks", recreate="auto") as batch:
            batch.alter_column(
                "rule_pack_id", existing_type=sa.String(length=120), type_=sa.String(length=40)
            )
            batch.alter_column(
                "auto_apply_edits",
                existing_type=sa.Boolean(),
                server_default=sa.false(),
                existing_nullable=False,
            )
    except Exception:
        raise
    _sqlite_foreign_keys(True)
