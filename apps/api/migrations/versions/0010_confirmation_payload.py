"""confirmations.payload/result: 确认单的上下文与副作用结果

导出确认需要保存"导出范围预览"（payload）与"生成后的 Artifact"（result），
而不是把这些塞进 items 或 summary。两个字段都允许为空，旧确认单不受影响。

Revision ID: 0010_confirmation_payload
Revises: 0009_suggestion_plans
Create Date: 2026-10-31
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_confirmation_payload"
down_revision: str | None = "0009_suggestion_plans"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("confirmations", sa.Column("payload", sa.JSON(), nullable=True))
    op.add_column("confirmations", sa.Column("result", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("confirmations", "result")
    op.drop_column("confirmations", "payload")
