"""patch_plans: 修复计划（draft → confirmed → applied）

Revision ID: 0006_patch_plans
Revises: 0005_rule_packs
Create Date: 2026-10-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_patch_plans"
down_revision: str | None = "0005_rule_packs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "patch_plans",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("task_id", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("base_artifact_id", sa.String(length=40), nullable=False),
        sa.Column("base_sha256", sa.String(length=64), nullable=False),
        sa.Column("operations", sa.JSON(), nullable=False),
        sa.Column("skipped", sa.JSON(), nullable=False),
        sa.Column("applied_artifact_id", sa.String(length=40), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_patch_plans_task_id", "patch_plans", ["task_id"])


def downgrade() -> None:
    op.drop_index("ix_patch_plans_task_id", table_name="patch_plans")
    op.drop_table("patch_plans")
