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


def upgrade() -> None:
    for table in _TABLES_WITH_TASK_FK:
        with op.batch_alter_table(table, recreate="always") as batch:
            batch.create_foreign_key(
                f"fk_{table}_task_id_tasks",
                "tasks",
                ["task_id"],
                ["id"],
                ondelete="CASCADE",
            )

    with op.batch_alter_table("tasks", recreate="always") as batch:
        batch.alter_column(
            "rule_pack_id", existing_type=sa.String(length=40), type_=sa.String(length=120)
        )
        batch.alter_column(
            "auto_apply_edits",
            existing_type=sa.Boolean(),
            server_default=sa.false(),
            existing_nullable=False,
        )

    with op.batch_alter_table("rule_packs", recreate="always") as batch:
        batch.alter_column(
            "pack_id", existing_type=sa.String(length=40), type_=sa.String(length=120)
        )

    with op.batch_alter_table("edits", recreate="always") as batch:
        batch.drop_constraint("uq_edits_task_locator_new", type_="unique")
        batch.create_unique_constraint(
            "uq_edits_task_locator_new", ["task_id", "locator", "operation", "suggested"]
        )


def downgrade() -> None:
    with op.batch_alter_table("edits", recreate="always") as batch:
        batch.drop_constraint("uq_edits_task_locator_new", type_="unique")
        batch.create_unique_constraint(
            "uq_edits_task_locator_new", ["task_id", "locator", "suggested"]
        )

    with op.batch_alter_table("rule_packs", recreate="always") as batch:
        batch.alter_column(
            "pack_id", existing_type=sa.String(length=120), type_=sa.String(length=40)
        )

    with op.batch_alter_table("tasks", recreate="always") as batch:
        batch.alter_column(
            "rule_pack_id", existing_type=sa.String(length=120), type_=sa.String(length=40)
        )
        batch.alter_column(
            "auto_apply_edits",
            existing_type=sa.Boolean(),
            server_default=sa.text("1"),
            existing_nullable=False,
        )

    for table in reversed(_TABLES_WITH_TASK_FK):
        with op.batch_alter_table(table, recreate="always") as batch:
            batch.drop_constraint(f"fk_{table}_task_id_tasks", type_="foreignkey")
