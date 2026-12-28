"""thesis_drafts：在线结构化论文草稿（M5-B）。

一个任务一份活跃结构化草稿（``task_id`` 唯一），``version`` 作为乐观锁版本号；
``draft_json`` 保存中英文摘要、章节树、参考文献等结构化内容，
``compiled_artifact_id`` 指向最近一次编译生成的 ``origin="authored"`` 论文原稿。

兼容 SQLite 与 PostgreSQL；支持干净 downgrade。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022_thesis_drafts"
down_revision: str | None = "0021_billing_ledger_and_drop_legacy_tables"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "thesis_drafts",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column(
            "task_id",
            sa.String(length=40),
            sa.ForeignKey("tasks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "owner_id",
            sa.String(length=64),
            nullable=False,
            server_default="local-user",
        ),
        sa.Column("rule_pack_id", sa.String(length=80), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("draft_json", sa.JSON(), nullable=False),
        sa.Column("compiled_artifact_id", sa.String(length=40), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("task_id", name="uq_thesis_drafts_task_id"),
    )
    op.create_index("ix_thesis_drafts_owner_id", "thesis_drafts", ["owner_id"])


def downgrade() -> None:
    op.drop_index("ix_thesis_drafts_owner_id", table_name="thesis_drafts")
    op.drop_table("thesis_drafts")
