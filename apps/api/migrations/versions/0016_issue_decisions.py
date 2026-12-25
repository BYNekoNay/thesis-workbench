"""issue_decisions: 人工项台账

把“不可自动修 / 被跳过 / 被安全守卫拦下”的问题持久化，支持同样的输入重跑时
保留用户已处理/已忽略的决议，而不是每次都重新冒出一批人工项。

Revision ID: 0016_issue_decisions
Revises: 0015_auto_apply_edits
Create Date: 2026-11-02
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016_issue_decisions"
down_revision: str | None = "0015_auto_apply_edits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "issue_decisions",
        sa.Column("id", sa.String(length=40), nullable=False),
        sa.Column("task_id", sa.String(length=40), nullable=False),
        sa.Column("fingerprint", sa.String(length=64), nullable=False),
        sa.Column("category", sa.String(length=40), nullable=True),
        sa.Column("code", sa.String(length=120), nullable=False),
        sa.Column("severity", sa.String(length=8), nullable=True),
        sa.Column("locator", sa.String(length=240), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("current", sa.JSON(), nullable=True),
        sa.Column("expected", sa.JSON(), nullable=True),
        sa.Column("suggested_action", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False, server_default="open"),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("task_id", "fingerprint", name="uq_issue_decisions_task_fp"),
    )
    op.create_index("ix_issue_decisions_task_id", "issue_decisions", ["task_id"], unique=False)
    op.create_index("ix_issue_decisions_status", "issue_decisions", ["status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_issue_decisions_status", table_name="issue_decisions")
    op.drop_index("ix_issue_decisions_task_id", table_name="issue_decisions")
    op.drop_table("issue_decisions")
