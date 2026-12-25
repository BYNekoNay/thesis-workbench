"""edits: 对话式 Agent 的逐条修改提案（标红 → 确认 → 应用到副本 → 标绿）

Revision ID: 0013_edits
Revises: 0012_confirmation_consumed
Create Date: 2026-11-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013_edits"
down_revision: str | None = "0012_confirmation_consumed"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "edits",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("task_id", sa.String(length=40), nullable=False),
        sa.Column("paragraph_node_id", sa.String(length=40), nullable=False),
        sa.Column("locator", sa.String(length=200), nullable=False),
        sa.Column("original", sa.Text(), nullable=False),
        sa.Column("suggested", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("applied_artifact_id", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("task_id", "locator", "suggested", name="uq_edits_task_locator_new"),
    )
    op.create_index("ix_edits_task_id", "edits", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_edits_task_id", table_name="edits")
    op.drop_table("edits")
