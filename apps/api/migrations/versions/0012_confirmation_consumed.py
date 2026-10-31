"""confirmations.consumed_at: 授权单的"已用掉"标记

对话式 Agent 的恢复端点靠它做防重放：条件更新 `consumed_at IS NULL`。

不塞进 result 的原因：SQLAlchemy 的 JSON 列默认把 None 序列化成字符串 'null'
（不是 SQL NULL），`result IS NULL` 永远匹配不到，条件更新会静默失效——
第一版就是这么写的，测试直接抓到了。

Revision ID: 0012_confirmation_consumed
Revises: 0011_conversations
Create Date: 2026-10-31
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_confirmation_consumed"
down_revision: str | None = "0011_conversations"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "confirmations",
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("confirmations", "consumed_at")
