"""personal_account_wallet_and_redemption：C 端个人账号、点数钱包与兑换码底座（M6-A）。

新增 4 张表：
- ``users``：个人账号（scrypt 密码摘要、角色、启用状态）；
- ``user_wallets``：点数钱包余额与累计赠送/消耗；
- ``wallet_transactions``：钱包流水，按 owner_id + created_at 建复合索引；
- ``redemption_codes``：兑换码，支持批量生成、次数上限与过期时间。

兼容 SQLite 与 PostgreSQL；downgrade 逆序删除索引与表，可干净回退。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023_users_wallets_and_redemption"
down_revision: str | None = "0022_thesis_drafts"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("username", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=120), nullable=True),
        sa.Column("password_hash", sa.String(length=256), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False, server_default="user"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_users_username", "users", ["username"], unique=True)
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "user_wallets",
        sa.Column("owner_id", sa.String(length=64), primary_key=True),
        sa.Column("token_balance", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_granted_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("total_consumed_tokens", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    op.create_table(
        "wallet_transactions",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("owner_id", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("delta_tokens", sa.Integer(), nullable=False),
        sa.Column("balance_after", sa.Integer(), nullable=False),
        sa.Column("ref_id", sa.String(length=80), nullable=True),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_wallet_transactions_owner_id", "wallet_transactions", ["owner_id"])
    op.create_index(
        "ix_wallet_transactions_owner_created",
        "wallet_transactions",
        ["owner_id", "created_at"],
    )

    op.create_table(
        "redemption_codes",
        sa.Column("id", sa.String(length=40), primary_key=True),
        sa.Column("code", sa.String(length=64), nullable=False),
        sa.Column("grant_tokens", sa.Integer(), nullable=False),
        sa.Column("max_uses", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("used_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("note", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_redemption_codes_code", "redemption_codes", ["code"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_redemption_codes_code", table_name="redemption_codes")
    op.drop_table("redemption_codes")

    op.drop_index("ix_wallet_transactions_owner_created", table_name="wallet_transactions")
    op.drop_index("ix_wallet_transactions_owner_id", table_name="wallet_transactions")
    op.drop_table("wallet_transactions")

    op.drop_table("user_wallets")

    op.drop_index("ix_users_email", table_name="users")
    op.drop_index("ix_users_username", table_name="users")
    op.drop_table("users")
