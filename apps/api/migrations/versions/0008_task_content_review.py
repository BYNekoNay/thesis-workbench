"""tasks.content_review: 是否把润色建议纳入任务步骤流

默认 false：格式审计任务不会被自动推着把正文发给模型。
只有显式创建 ``content_review=true`` 的任务，才会执行
rewrite_scope（发送范围确认）→ suggestions（模型）→ suggestion_review 三个步骤。

Revision ID: 0008_task_content_review
Revises: 0007_suggestions
Create Date: 2026-10-31
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_task_content_review"
down_revision: str | None = "0007_suggestions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("content_review", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("tasks", "content_review")
