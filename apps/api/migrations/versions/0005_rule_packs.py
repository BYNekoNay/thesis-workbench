"""rule_packs + tasks.rule_pack_id/version

Revision ID: 0005_rule_packs
Revises: 0004_file_artifacts
Create Date: 2026-10-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_rule_packs"
down_revision: str | None = "0004_file_artifacts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "rule_packs",
        sa.Column("pack_id", sa.String(length=40), primary_key=True),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.String(length=40), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("parent_version", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_rule_packs_task_id", "rule_packs", ["task_id"])
    op.add_column("tasks", sa.Column("rule_pack_id", sa.String(length=40), nullable=True))
    op.add_column("tasks", sa.Column("rule_pack_version", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "rule_pack_version")
    op.drop_column("tasks", "rule_pack_id")
    op.drop_index("ix_rule_packs_task_id", table_name="rule_packs")
    op.drop_table("rule_packs")
