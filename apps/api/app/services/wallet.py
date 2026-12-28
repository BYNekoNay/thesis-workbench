"""个人点数钱包、兑换码与支付渠道底座（M6-A）。

- 钱包余额扣减最低归零，流水记录 ``delta_tokens``、扣后余额与关联账本 id；
- 兑换码在事务内原子占用次数，失效/过期/耗尽返回稳定错误码；
- 预留 ``PaymentProvider`` 协议（未来微信/支付宝/Stripe），并提供
  ``RedemptionCodeProvider`` 与 ``SandboxPaymentProvider`` 最小实现。
"""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.domain.errors import DomainError
from app.models.agent import RedemptionCodeRow, UserWalletRow, WalletTransactionRow
from app.persistence.store import new_id, utcnow
from app.services.billing import QuotaExceeded

DEFAULT_OWNER_ID = "local-user"
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def normalize_redemption_code(code: str) -> str:
    return (code or "").strip().upper()


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def get_or_create_wallet(session: Session, owner_id: str) -> UserWalletRow:
    wallet = session.get(UserWalletRow, owner_id)
    if wallet is None:
        now = utcnow()
        wallet = UserWalletRow(
            owner_id=owner_id,
            token_balance=0,
            total_granted_tokens=0,
            total_consumed_tokens=0,
            updated_at=now,
        )
        session.add(wallet)
        session.flush()
    return wallet


def credit_wallet_tokens(
    session: Session,
    owner_id: str,
    amount: int,
    *,
    kind: str,
    ref_id: str | None = None,
    note: str | None = None,
    now: datetime | None = None,
) -> tuple[UserWalletRow, WalletTransactionRow]:
    """向钱包入账并写一条流水（赠送/兑换/退款等正向变动）。"""
    tokens = int(amount)
    if tokens < 0:
        raise ValueError("入账 Token 数不能为负数")
    current = now or utcnow()
    wallet = get_or_create_wallet(session, owner_id)
    wallet.token_balance = int(wallet.token_balance) + tokens
    wallet.total_granted_tokens = int(wallet.total_granted_tokens) + tokens
    wallet.updated_at = current
    transaction = WalletTransactionRow(
        id=new_id("wtx"),
        owner_id=owner_id,
        kind=kind,
        delta_tokens=tokens,
        balance_after=int(wallet.token_balance),
        ref_id=ref_id,
        note=note,
        created_at=current,
    )
    session.add(transaction)
    session.flush()
    return wallet, transaction


def wallet_exists(session: Session, owner_id: str) -> bool:
    return session.get(UserWalletRow, owner_id) is not None


def consume_wallet_tokens(
    session: Session,
    owner_id: str,
    total_tokens: int,
    *,
    ref_id: str | None = None,
    note: str | None = None,
    create_if_missing: bool = False,
    now: datetime | None = None,
) -> WalletTransactionRow | None:
    """原子扣减钱包余额，最低扣至 0；流水 delta_tokens 记 -total_tokens。"""
    tokens = max(0, int(total_tokens))
    wallet = session.get(UserWalletRow, owner_id)
    if wallet is None:
        if not create_if_missing:
            return None
        wallet = get_or_create_wallet(session, owner_id)
    if tokens <= 0:
        return None
    current = now or utcnow()
    new_balance = max(0, int(wallet.token_balance) - tokens)
    wallet.token_balance = new_balance
    wallet.total_consumed_tokens = int(wallet.total_consumed_tokens) + tokens
    wallet.updated_at = current
    transaction = WalletTransactionRow(
        id=new_id("wtx"),
        owner_id=owner_id,
        kind="consume",
        delta_tokens=-tokens,
        balance_after=new_balance,
        ref_id=ref_id,
        note=note,
        created_at=current,
    )
    session.add(transaction)
    session.flush()
    return transaction


def check_wallet_balance(
    session: Session,
    owner_id: str,
    *,
    enforce: bool,
) -> None:
    """钱包余额预检：仅 ``wallet_enforce_balance=True`` 时在 LLM 外发前拦截。"""
    if not enforce:
        return
    wallet = session.get(UserWalletRow, owner_id)
    if wallet is not None and int(wallet.token_balance) > 0:
        return
    used = int(wallet.total_consumed_tokens) if wallet is not None else 0
    limit = int(wallet.total_granted_tokens) if wallet is not None else 0
    balance = int(wallet.token_balance) if wallet is not None else 0
    raise QuotaExceeded(
        f"个人点数钱包余额不足（当前余额 {balance} Token），请先兑换点数后再发起 AI 调用。",
        owner_id=owner_id,
        used_tokens=used,
        limit_tokens=limit,
    )


@dataclass(frozen=True, slots=True)
class RedemptionResult:
    code_row: RedemptionCodeRow
    wallet: UserWalletRow
    transaction: WalletTransactionRow
    granted_tokens: int


def redeem_code(session: Session, owner_id: str, code: str) -> RedemptionResult:
    """事务内校验并兑换一个兑换码；不 commit，由调用方与流水一起提交。"""
    normalized = normalize_redemption_code(code)
    if not normalized:
        raise DomainError("兑换码不能为空", code="invalid_redemption_code", status_code=400)
    row = session.execute(
        select(RedemptionCodeRow).where(RedemptionCodeRow.code == normalized)
    ).scalar_one_or_none()
    if row is None or not row.is_active:
        raise DomainError("兑换码不存在或已失效", code="invalid_redemption_code", status_code=400)
    now = utcnow()
    if row.expires_at is not None and _as_utc(row.expires_at) <= now:
        raise DomainError("兑换码已过期", code="redemption_code_expired", status_code=409)
    if int(row.used_count) >= int(row.max_uses):
        raise DomainError("兑换码已用完", code="redemption_code_exhausted", status_code=409)

    updated = session.execute(
        update(RedemptionCodeRow)
        .where(
            RedemptionCodeRow.id == row.id,
            RedemptionCodeRow.is_active.is_(True),
            RedemptionCodeRow.used_count < RedemptionCodeRow.max_uses,
            or_(RedemptionCodeRow.expires_at.is_(None), RedemptionCodeRow.expires_at > now),
        )
        .values(used_count=RedemptionCodeRow.used_count + 1)
    )
    if int(getattr(updated, "rowcount", 0) or 0) != 1:
        session.refresh(row)
        if int(row.used_count) >= int(row.max_uses):
            raise DomainError("兑换码已用完", code="redemption_code_exhausted", status_code=409)
        if row.expires_at is not None and _as_utc(row.expires_at) <= now:
            raise DomainError("兑换码已过期", code="redemption_code_expired", status_code=409)
        raise DomainError("兑换码不存在或已失效", code="invalid_redemption_code", status_code=400)
    session.refresh(row)
    wallet, transaction = credit_wallet_tokens(
        session,
        owner_id,
        int(row.grant_tokens),
        kind="redeem",
        ref_id=row.id,
        note=f"兑换码 {row.code}",
        now=now,
    )
    return RedemptionResult(
        code_row=row,
        wallet=wallet,
        transaction=transaction,
        granted_tokens=int(row.grant_tokens),
    )


# ------------------------------------------------------------------ 支付渠道底座


@dataclass(frozen=True, slots=True)
class PaymentIntent:
    provider: str
    order_id: str
    owner_id: str
    tokens: int
    amount_cents: int
    currency: str
    status: str
    payment_url: str | None = None


@runtime_checkable
class PaymentProvider(Protocol):
    """未来支付渠道（微信/支付宝/Stripe）需实现的最小协议。"""

    name: str

    def create_payment(
        self, *, owner_id: str, tokens: int, amount_cents: int, currency: str = "CNY"
    ) -> PaymentIntent: ...

    def verify_payment(self, order_id: str) -> bool: ...


class RedemptionCodeProvider:
    """兑换码渠道：生成批量兑换码并在钱包侧兑换。"""

    name = "redemption_code"

    def __init__(self, session: Session) -> None:
        self.session = session

    def generate_codes(
        self,
        *,
        count: int = 1,
        grant_tokens: int,
        max_uses: int = 1,
        expires_at: datetime | None = None,
        note: str | None = None,
        now: datetime | None = None,
    ) -> list[RedemptionCodeRow]:
        if count < 1 or count > 100:
            raise ValueError("count 需在 1~100 之间")
        if grant_tokens < 1:
            raise ValueError("grant_tokens 必须大于 0")
        if max_uses < 1:
            raise ValueError("max_uses 必须大于 0")
        created_at = now or utcnow()
        rows: list[RedemptionCodeRow] = []
        for _ in range(count):
            code = self._new_code()
            row = RedemptionCodeRow(
                id=new_id("rcd"),
                code=code,
                grant_tokens=int(grant_tokens),
                max_uses=int(max_uses),
                used_count=0,
                expires_at=expires_at,
                is_active=True,
                note=note,
                created_at=created_at,
            )
            self.session.add(row)
            rows.append(row)
        self.session.flush()
        return rows

    def redeem(self, owner_id: str, code: str) -> RedemptionResult:
        return redeem_code(self.session, owner_id, code)

    def _new_code(self) -> str:
        for _ in range(8):
            chunks = ["".join(secrets.choice(_CODE_ALPHABET) for _ in range(4)) for _ in range(4)]
            candidate = f"TSW-{'-'.join(chunks)}"
            exists = self.session.execute(
                select(RedemptionCodeRow.id).where(RedemptionCodeRow.code == candidate)
            ).scalar_one_or_none()
            if exists is None:
                return candidate
        raise RuntimeError("兑换码生成冲突，请重试")


class SandboxPaymentProvider:
    """沙箱支付渠道：不发起真实外部请求，仅返回已成功的支付意图，供联调测试。"""

    name = "sandbox"

    def __init__(self) -> None:
        self._verified: set[str] = set()

    def create_payment(
        self, *, owner_id: str, tokens: int, amount_cents: int, currency: str = "CNY"
    ) -> PaymentIntent:
        if tokens < 1 or amount_cents < 0:
            raise ValueError("支付 Token 数必须大于 0 且金额不能为负")
        order_id = new_id("pay")
        intent = PaymentIntent(
            provider=self.name,
            order_id=order_id,
            owner_id=owner_id,
            tokens=int(tokens),
            amount_cents=int(amount_cents),
            currency=currency,
            status="succeeded",
            payment_url=None,
        )
        self._verified.add(order_id)
        return intent

    def verify_payment(self, order_id: str) -> bool:
        return order_id in self._verified


def payment_provider_names(default: Iterable[PaymentProvider] | None = None) -> list[str]:
    names = [provider.name for provider in (default or ())]
    for builtin_name in ("redemption_code", "sandbox"):
        if builtin_name not in names:
            names.append(builtin_name)
    return names


__all__ = [
    "DEFAULT_OWNER_ID",
    "PaymentIntent",
    "PaymentProvider",
    "RedemptionCodeProvider",
    "RedemptionResult",
    "SandboxPaymentProvider",
    "check_wallet_balance",
    "consume_wallet_tokens",
    "credit_wallet_tokens",
    "get_or_create_wallet",
    "normalize_redemption_code",
    "payment_provider_names",
    "redeem_code",
    "wallet_exists",
]
