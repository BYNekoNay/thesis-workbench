"""edits.operation: 提案动作（replace / delete）

空标题如果是误插的，需要能删除整段；只靠"替换文字"无法表达删除。

Revision ID: 0014_edit_operation
Revises: 0013_edits
Create Date: 2026-11-01
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0014_edit_operation"
down_revision: str | None = "0013_edits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "edits",
        sa.Column("operation", sa.String(length=16), nullable=False, server_default="replace"),
    )


def downgrade() -> None:
    op.drop_column("edits", "operation")
