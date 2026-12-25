"""tasks.auto_apply_edits: 对话式修改是否自动应用

用户反馈逐条确认太卡：开启后 AI 在本轮提出的修改会直接写入派生副本，
预览即时标绿；仍可在界面上关掉，回到逐条确认模式。

Revision ID: 0015_auto_apply_edits
Revises: 0014_edit_operation
Create Date: 2026-11-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015_auto_apply_edits"
down_revision: str | None = "0014_edit_operation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "tasks",
        sa.Column("auto_apply_edits", sa.Boolean(), nullable=False, server_default=sa.text("1")),
    )


def downgrade() -> None:
    op.drop_column("tasks", "auto_apply_edits")
