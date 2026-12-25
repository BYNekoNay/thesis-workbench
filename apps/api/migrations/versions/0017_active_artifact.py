"""active_artifact / parent_artifact: 版本回退与派生稿谱系

Revision ID: 0017_active_artifact
Revises: 0016_issue_decisions
Create Date: 2026-11-03
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017_active_artifact"
down_revision: str | None = "0016_issue_decisions"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("active_artifact_id", sa.String(length=40), nullable=True))
    op.add_column("artifacts", sa.Column("parent_artifact_id", sa.String(length=40), nullable=True))


def downgrade() -> None:
    op.drop_column("artifacts", "parent_artifact_id")
    op.drop_column("tasks", "active_artifact_id")
