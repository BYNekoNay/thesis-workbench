"""suggestions: 段落润色建议（逐条决策）

Revision ID: 0007_suggestions
Revises: 0006_patch_plans
Create Date: 2026-10-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_suggestions"
down_revision: str | None = "0006_patch_plans"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "suggestions",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("task_id", sa.String(length=40), nullable=False),
        sa.Column("paragraph_node_id", sa.String(length=40), nullable=False),
        sa.Column("locator", sa.String(length=200), nullable=False),
        sa.Column("original", sa.Text(), nullable=False),
        sa.Column("suggested", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("risk", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("violations", sa.JSON(), nullable=False),
        sa.Column("diff", sa.JSON(), nullable=False),
        sa.Column("model_provider", sa.String(length=60), nullable=True),
        sa.Column("model_name", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_suggestions_task_id", "suggestions", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_suggestions_task_id", table_name="suggestions")
    op.drop_table("suggestions")
