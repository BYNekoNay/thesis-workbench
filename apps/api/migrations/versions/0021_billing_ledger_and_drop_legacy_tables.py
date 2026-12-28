"""billing_ledger_and_drop_legacy_tables：个人 Token 账本 + 清理历史废表（M5-A）。

三件事：
1. ``tasks`` / ``model_calls`` 增加个人归属字段 ``owner_id``（默认 ``local-user``，带索引）
   与可选 ``org_id``（未来机构扩展预留）；
2. 新增 ``usage_ledger`` 表：每次真实获得模型响应的调用记一条账，单价与金额快照固化；
3. 删除已无活跃读写的两张历史遗留表 ``patch_plans`` / ``suggestion_plans``。

注意：``suggestions`` 与 ``edits`` 仍是活跃路由依赖，严禁删除。downgrade 会完整恢复
两张历史表结构（含 task_id 外键与索引）并回退归属字段与账本表。

兼容 SQLite 与 PostgreSQL；支持干净 downgrade。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021_billing_ledger_and_drop_legacy_tables"
down_revision: str | None = "0020_jobs_and_llm_budget"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _sqlite_foreign_keys(enabled: bool) -> None:
    """SQLite batch 改表会重建 tasks / model_calls；关闭外键避免 CASCADE 误删子表存量数据。"""
    bind = op.get_bind()
    if bind.dialect.name != "sqlite":
        return
    flag = "ON" if enabled else "OFF"
    with op.get_context().autocommit_block():
        op.execute(sa.text(f"PRAGMA foreign_keys={flag}"))


def _create_legacy_patch_plans() -> None:
    op.create_table(
        "patch_plans",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("task_id", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("base_artifact_id", sa.String(length=40), nullable=False),
        sa.Column("base_sha256", sa.String(length=64), nullable=False),
        sa.Column("operations", sa.JSON(), nullable=False),
        sa.Column("skipped", sa.JSON(), nullable=False),
        sa.Column("applied_artifact_id", sa.String(length=40), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["task_id"], ["tasks.id"], name="fk_patch_plans_task_id_tasks", ondelete="CASCADE"
        ),
    )
    op.create_index("ix_patch_plans_task_id", "patch_plans", ["task_id"])


def _create_legacy_suggestion_plans() -> None:
    op.create_table(
        "suggestion_plans",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("task_id", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("base_artifact_id", sa.String(length=40), nullable=False),
        sa.Column("base_sha256", sa.String(length=64), nullable=False),
        sa.Column("suggestion_ids", sa.JSON(), nullable=False),
        sa.Column("operations", sa.JSON(), nullable=False),
        sa.Column("skipped", sa.JSON(), nullable=False),
        sa.Column("applied_artifact_id", sa.String(length=40), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["task_id"], ["tasks.id"], name="fk_suggestion_plans_task_id_tasks", ondelete="CASCADE"
        ),
    )
    op.create_index("ix_suggestion_plans_task_id", "suggestion_plans", ["task_id"])


def upgrade() -> None:
    _sqlite_foreign_keys(False)
    try:
        # 1) 历史归属字段
        with op.batch_alter_table("tasks", recreate="auto") as batch:
            batch.add_column(
                sa.Column(
                    "owner_id",
                    sa.String(length=64),
                    nullable=False,
                    server_default="local-user",
                )
            )
            batch.add_column(sa.Column("org_id", sa.String(length=64), nullable=True))
        op.create_index("ix_tasks_owner_id", "tasks", ["owner_id"])

        with op.batch_alter_table("model_calls", recreate="auto") as batch:
            batch.add_column(
                sa.Column(
                    "owner_id",
                    sa.String(length=64),
                    nullable=False,
                    server_default="local-user",
                )
            )
            batch.add_column(sa.Column("org_id", sa.String(length=64), nullable=True))
        op.create_index("ix_model_calls_owner_id", "model_calls", ["owner_id"])

        # 2) 个人 Token 计量与扣费账本
        op.create_table(
            "usage_ledger",
            sa.Column("id", sa.String(length=40), primary_key=True),
            sa.Column(
                "owner_id",
                sa.String(length=64),
                nullable=False,
                server_default="local-user",
            ),
            sa.Column("org_id", sa.String(length=64), nullable=True),
            sa.Column(
                "task_id",
                sa.String(length=40),
                sa.ForeignKey("tasks.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("feature", sa.String(length=24), nullable=False),
            sa.Column("provider", sa.String(length=60), nullable=False),
            sa.Column("model_name", sa.String(length=120), nullable=False),
            sa.Column("prompt_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("completion_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column(
                "token_source", sa.String(length=16), nullable=False, server_default="reported"
            ),
            sa.Column("unit_price_input_per_1k", sa.Float(), nullable=False, server_default="0"),
            sa.Column("unit_price_output_per_1k", sa.Float(), nullable=False, server_default="0"),
            sa.Column("cost_amount", sa.Float(), nullable=False, server_default="0"),
            sa.Column("currency", sa.String(length=8), nullable=False, server_default="CNY"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_usage_ledger_owner_id", "usage_ledger", ["owner_id"])
        op.create_index("ix_usage_ledger_task_id", "usage_ledger", ["task_id"])
        op.create_index("ix_usage_ledger_owner_feature", "usage_ledger", ["owner_id", "feature"])
        op.create_index("ix_usage_ledger_owner_created", "usage_ledger", ["owner_id", "created_at"])

        # 3) 清理确认无活跃读写的两张历史废表
        op.drop_index("ix_patch_plans_task_id", table_name="patch_plans")
        op.drop_table("patch_plans")
        op.drop_index("ix_suggestion_plans_task_id", table_name="suggestion_plans")
        op.drop_table("suggestion_plans")
    finally:
        _sqlite_foreign_keys(True)


def downgrade() -> None:
    _sqlite_foreign_keys(False)
    try:
        # 1) 删除账本表
        op.drop_index("ix_usage_ledger_owner_created", table_name="usage_ledger")
        op.drop_index("ix_usage_ledger_owner_feature", table_name="usage_ledger")
        op.drop_index("ix_usage_ledger_task_id", table_name="usage_ledger")
        op.drop_index("ix_usage_ledger_owner_id", table_name="usage_ledger")
        op.drop_table("usage_ledger")

        # 2) 回退个人归属字段
        op.drop_index("ix_model_calls_owner_id", table_name="model_calls")
        with op.batch_alter_table("model_calls", recreate="auto") as batch:
            batch.drop_column("org_id")
            batch.drop_column("owner_id")

        op.drop_index("ix_tasks_owner_id", table_name="tasks")
        with op.batch_alter_table("tasks", recreate="auto") as batch:
            batch.drop_column("org_id")
            batch.drop_column("owner_id")

        # 3) 完整恢复历史废表结构（供回滚到 0020 继续使用）
        _create_legacy_patch_plans()
        _create_legacy_suggestion_plans()
    finally:
        _sqlite_foreign_keys(True)
