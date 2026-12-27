"""jobs_and_llm_budget：持久化异步作业表 + 任务级 LLM 预算字段（M4-B）。

背景：M4-B 引入独立 ``/jobs`` 异步能力。作业状态必须持久化（进程重启可恢复查询），
进度与终态同步写入既有 ``events`` 表，从而复用现成的任务 SSE 通道。同时给任务增加
可选的单任务 LLM 预算上限（调用次数 / Token），为空时回落到全局默认配置。

设计要点：
- ``background_jobs`` 独立新表，不改动既有表结构；``task_id`` 外键 CASCADE，
  任务删除时作业随之清理。
- ``tasks`` 仅追加两个可空整数列（``max_llm_calls`` / ``max_llm_tokens``），
  SQLite 与 PostgreSQL 均支持 ``ADD COLUMN``， downgrade 对称移除。
- 状态机：queued → running → (awaiting_review | succeeded | failed | cancelled)。
  ``awaiting_review`` 表示非 local/test 触发 changeset_review_required，等待人工审批。

兼容 SQLite 与 PostgreSQL；支持干净 downgrade。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020_jobs_and_llm_budget"
down_revision: str | None = "0019_unified_changeset"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _sqlite_foreign_keys(enabled: bool) -> None:
    """SQLite batch 改表会重建 tasks；关闭外键避免 CASCADE 误删子表存量数据。"""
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
            "background_jobs",
            sa.Column("id", sa.String(length=64), primary_key=True),
            sa.Column(
                "task_id",
                sa.String(length=64),
                sa.ForeignKey("tasks.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("kind", sa.String(length=32), nullable=False),
            sa.Column("status", sa.String(length=24), nullable=False, server_default="queued"),
            sa.Column("progress", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("stage", sa.String(length=64), nullable=False, server_default=""),
            sa.Column("message", sa.Text(), nullable=False, server_default=""),
            sa.Column("payload", sa.JSON(), nullable=False, server_default="{}"),
            sa.Column("result", sa.JSON(), nullable=True),
            sa.Column("error", sa.JSON(), nullable=True),
            sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_background_jobs_task_id", "background_jobs", ["task_id"])
        op.create_index("ix_background_jobs_status", "background_jobs", ["status"])
        op.create_index("ix_background_jobs_task_status", "background_jobs", ["task_id", "status"])

        with op.batch_alter_table("tasks") as batch:
            batch.add_column(sa.Column("max_llm_calls", sa.Integer(), nullable=True))
            batch.add_column(sa.Column("max_llm_tokens", sa.Integer(), nullable=True))
    finally:
        _sqlite_foreign_keys(True)


def downgrade() -> None:
    _sqlite_foreign_keys(False)
    try:
        with op.batch_alter_table("tasks") as batch:
            batch.drop_column("max_llm_tokens")
            batch.drop_column("max_llm_calls")

        op.drop_index("ix_background_jobs_task_status", table_name="background_jobs")
        op.drop_index("ix_background_jobs_status", table_name="background_jobs")
        op.drop_index("ix_background_jobs_task_id", table_name="background_jobs")
        op.drop_table("background_jobs")
    finally:
        _sqlite_foreign_keys(True)
