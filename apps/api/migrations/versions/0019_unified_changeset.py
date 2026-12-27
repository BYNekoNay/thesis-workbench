"""统一 ChangeSet：新增 changesets 与 changeset_items。

Revision ID: 0019_unified_changeset
Revises: 0018_wave1_hardening
Create Date: 2026-12-27
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019_unified_changeset"
down_revision: str | None = "0018_wave1_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _sqlite_foreign_keys(enabled: bool) -> None:
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        return
    flag = "ON" if enabled else "OFF"
    with op.get_context().autocommit_block():
        op.execute(sa.text(f"PRAGMA foreign_keys={flag}"))


def upgrade() -> None:
    _sqlite_foreign_keys(False)
    try:
        op.create_table(
            "changesets",
            sa.Column("id", sa.String(length=40), nullable=False),
            sa.Column("task_id", sa.String(length=40), nullable=False),
            sa.Column("kind", sa.String(length=16), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("summary", sa.Text(), nullable=True),
            sa.Column("base_artifact_id", sa.String(length=40), nullable=False),
            sa.Column("base_sha256", sa.String(length=64), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False),
            sa.Column("approval_id", sa.String(length=40), nullable=True),
            sa.Column("applied_artifact_id", sa.String(length=40), nullable=True),
            sa.Column("result", sa.JSON(), nullable=True),
            sa.Column("source_refs", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_changesets_task_id", "changesets", ["task_id"])
        op.create_index("ix_changesets_status", "changesets", ["status"])
        op.create_index("ix_changesets_task_status", "changesets", ["task_id", "status"])

        op.create_table(
            "changeset_items",
            sa.Column("id", sa.String(length=40), nullable=False),
            sa.Column("changeset_id", sa.String(length=40), nullable=False),
            sa.Column("task_id", sa.String(length=40), nullable=False),
            sa.Column("locator", sa.String(length=200), nullable=False),
            sa.Column("node_id", sa.String(length=40), nullable=True),
            sa.Column("operation", sa.String(length=40), nullable=False),
            sa.Column("target", sa.JSON(), nullable=False),
            sa.Column("before", sa.JSON(), nullable=True),
            sa.Column("after", sa.JSON(), nullable=True),
            sa.Column("reason", sa.Text(), nullable=False),
            sa.Column("source", sa.String(length=24), nullable=False),
            sa.Column("source_ref", sa.String(length=160), nullable=False),
            sa.Column("severity", sa.String(length=8), nullable=True),
            sa.Column("risk", sa.String(length=16), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("diff", sa.JSON(), nullable=True),
            sa.Column("order_no", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["changeset_id"], ["changesets.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["task_id"], ["tasks.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint(
                "changeset_id",
                "source",
                "source_ref",
                "locator",
                "operation",
                name="uq_changeset_items_identity",
            ),
        )
        op.create_index("ix_changeset_items_changeset_id", "changeset_items", ["changeset_id"])
        op.create_index("ix_changeset_items_task_id", "changeset_items", ["task_id"])
        op.create_index(
            "ix_changeset_items_changeset_status",
            "changeset_items",
            ["changeset_id", "status"],
        )
    finally:
        _sqlite_foreign_keys(True)


def downgrade() -> None:
    _sqlite_foreign_keys(False)
    try:
        op.drop_index("ix_changeset_items_changeset_status", table_name="changeset_items")
        op.drop_index("ix_changeset_items_task_id", table_name="changeset_items")
        op.drop_index("ix_changeset_items_changeset_id", table_name="changeset_items")
        op.drop_table("changeset_items")
        op.drop_index("ix_changesets_task_status", table_name="changesets")
        op.drop_index("ix_changesets_status", table_name="changesets")
        op.drop_index("ix_changesets_task_id", table_name="changesets")
        op.drop_table("changesets")
    finally:
        _sqlite_foreign_keys(True)
