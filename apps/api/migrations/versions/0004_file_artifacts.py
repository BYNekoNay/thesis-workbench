"""file artifacts: role / filename / storage path / task source artifacts

Revision ID: 0004_file_artifacts
Revises: 0003_model_calls
Create Date: 2026-10-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_file_artifacts"
down_revision: str | None = "0003_model_calls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("artifacts", sa.Column("role", sa.String(length=20), nullable=True))
    op.add_column("artifacts", sa.Column("filename", sa.String(length=255), nullable=True))
    op.add_column("artifacts", sa.Column("media_type", sa.String(length=120), nullable=True))
    op.add_column("artifacts", sa.Column("storage_path", sa.String(length=500), nullable=True))
    op.add_column(
        "artifacts",
        sa.Column("origin", sa.String(length=20), nullable=False, server_default="inline"),
    )
    op.add_column("tasks", sa.Column("source_artifact_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "source_artifact_ids")
    op.drop_column("artifacts", "origin")
    op.drop_column("artifacts", "storage_path")
    op.drop_column("artifacts", "media_type")
    op.drop_column("artifacts", "filename")
    op.drop_column("artifacts", "role")
