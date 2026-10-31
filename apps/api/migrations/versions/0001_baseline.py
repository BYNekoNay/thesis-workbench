"""baseline: app_meta

只为证明“迁移链路可用且可重复执行”，不承载业务模型。
Task/Step/Artifact/Confirmation/ModelCall 在 U-002 引入。

Revision ID: 0001_baseline
Revises:
Create Date: 2026-10-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001_baseline"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "app_meta",
        sa.Column("key", sa.String(length=64), primary_key=True),
        sa.Column("value", sa.String(length=512), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    meta = sa.table(
        "app_meta",
        sa.column("key", sa.String),
        sa.column("value", sa.String),
    )
    op.bulk_insert(meta, [{"key": "schema_version", "value": "0.1.0"}])


def downgrade() -> None:
    op.drop_table("app_meta")
