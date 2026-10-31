"""suggestion_plans: 润色应用计划（draft → confirmed → applied）

把"已接受建议"先固化成不可变操作快照，确认后才允许写派生 DOCX。
与 patch_plans 保持一致的门禁语义，但不复制其表结构。

Revision ID: 0009_suggestion_plans
Revises: 0008_task_content_review
Create Date: 2026-10-31
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_suggestion_plans"
down_revision: str | None = "0008_task_content_review"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "suggestion_plans",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("task_id", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("base_artifact_id", sa.String(length=40), nullable=False),
        sa.Column("base_sha256", sa.String(length=64), nullable=False),
        sa.Column("suggestion_ids", sa.JSON(), nullable=False),
        sa.Column("operations", sa.JSON(), nullable=False),
        sa.Column("skipped", sa.JSON(), nullable=False),
        sa.Column("applied_artifact_id", sa.String(length=40), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_suggestion_plans_task_id", "suggestion_plans", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_suggestion_plans_task_id", table_name="suggestion_plans")
    op.drop_table("suggestion_plans")
