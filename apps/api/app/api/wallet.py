"""个人点数钱包、兑换码与管理员生成接口（M6-A）。"""

from __future__ import annotations

import hmac
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.tasks import NullableUtcDateTime, SessionDep, UtcDateTime
from app.core.auth_context import current_owner_id, get_auth_context, is_admin_context
from app.domain.errors import DomainError
from app.models.agent import RedemptionCodeRow, UserWalletRow, WalletTransactionRow
from app.services.wallet import (
    RedemptionCodeProvider,
    get_or_create_wallet,
    redeem_code,
)

router = APIRouter(prefix="/api/v1", tags=["wallet"])


class WalletOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    owner_id: str
    token_balance: int
    total_granted_tokens: int
    total_consumed_tokens: int
    wallet_enforce_balance: bool
    updated_at: UtcDateTime


class WalletTransactionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    kind: str
    delta_tokens: int
    balance_after: int
    ref_id: str | None = None
    note: str | None = None
    created_at: UtcDateTime


class WalletTransactionsOut(BaseModel):
    items: list[WalletTransactionOut]
    total: int
    limit: int
    offset: int


class RedeemIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)


class RedeemOut(BaseModel):
    owner_id: str
    code: str
    granted_tokens: int
    delta_tokens: int
    token_balance: int
    total_granted_tokens: int
    total_consumed_tokens: int
    transaction: WalletTransactionOut


class GenerateRedemptionCodesIn(BaseModel):
    count: int = Field(default=1, ge=1, le=100)
    grant_tokens: int = Field(ge=1, le=10_000_000)
    max_uses: int = Field(default=1, ge=1, le=1000)
    expires_at: datetime | None = None
    note: str | None = Field(default=None, max_length=255)


class RedemptionCodeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    code: str
    grant_tokens: int
    max_uses: int
    used_count: int
    expires_at: NullableUtcDateTime = None
    is_active: bool
    note: str | None = None
    created_at: UtcDateTime


class RedemptionCodesOut(BaseModel):
    codes: list[RedemptionCodeOut]


def _wallet_out(wallet: UserWalletRow, enforce: bool) -> WalletOut:
    return WalletOut(
        owner_id=wallet.owner_id,
        token_balance=int(wallet.token_balance),
        total_granted_tokens=int(wallet.total_granted_tokens),
        total_consumed_tokens=int(wallet.total_consumed_tokens),
        wallet_enforce_balance=enforce,
        updated_at=wallet.updated_at,
    )


def _transaction_out(transaction: WalletTransactionRow) -> WalletTransactionOut:
    return WalletTransactionOut.model_validate(transaction)


def _has_admin_access(request: Request) -> bool:
    context = get_auth_context()
    if is_admin_context(context):
        return True
    settings = request.app.state.settings
    raw_token: Any = getattr(settings, "api_token", None)
    getter = getattr(raw_token, "get_secret_value", None)
    expected = str(getter() if callable(getter) else (raw_token or "")).strip()
    if not expected:
        return False
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return False
    provided = header[7:].strip()
    return bool(provided) and hmac.compare_digest(provided, expected)


@router.get("/wallet", response_model=WalletOut, summary="查询当前用户点数钱包")
def get_wallet(request: Request, session: SessionDep) -> WalletOut:
    owner_id = current_owner_id()
    wallet = get_or_create_wallet(session, owner_id)
    result = _wallet_out(
        wallet, bool(getattr(request.app.state.settings, "wallet_enforce_balance", False))
    )
    session.commit()
    return result


@router.get(
    "/wallet/transactions",
    response_model=WalletTransactionsOut,
    summary="分页查询个人点数流水",
)
def list_wallet_transactions(
    session: SessionDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> WalletTransactionsOut:
    from sqlalchemy import func, select

    owner_id = current_owner_id()
    total = int(
        session.execute(
            select(func.count(WalletTransactionRow.id)).where(
                WalletTransactionRow.owner_id == owner_id
            )
        ).scalar_one()
    )
    rows = list(
        session.execute(
            select(WalletTransactionRow)
            .where(WalletTransactionRow.owner_id == owner_id)
            .order_by(WalletTransactionRow.created_at.desc(), WalletTransactionRow.id.desc())
            .limit(limit)
            .offset(offset)
        ).scalars()
    )
    return WalletTransactionsOut(
        items=[_transaction_out(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/wallet/redeem", response_model=RedeemOut, summary="兑换码一键充值点数")
def redeem_wallet_code(payload: RedeemIn, session: SessionDep) -> RedeemOut:
    owner_id = current_owner_id()
    try:
        result = redeem_code(session, owner_id, payload.code)
        response = RedeemOut(
            owner_id=owner_id,
            code=result.code_row.code,
            granted_tokens=result.granted_tokens,
            delta_tokens=result.granted_tokens,
            token_balance=int(result.wallet.token_balance),
            total_granted_tokens=int(result.wallet.total_granted_tokens),
            total_consumed_tokens=int(result.wallet.total_consumed_tokens),
            transaction=_transaction_out(result.transaction),
        )
        session.commit()
    except Exception:
        session.rollback()
        raise
    return response


@router.post(
    "/admin/redemption-codes",
    response_model=RedemptionCodesOut,
    summary="管理员批量生成兑换码",
)
def generate_redemption_codes(
    payload: GenerateRedemptionCodesIn,
    request: Request,
    session: SessionDep,
) -> RedemptionCodesOut:
    if not _has_admin_access(request):
        raise DomainError(
            "需要管理员权限或有效静态 api_token", code="admin_required", status_code=403
        )
    provider = RedemptionCodeProvider(session)
    try:
        rows: list[RedemptionCodeRow] = provider.generate_codes(
            count=payload.count,
            grant_tokens=payload.grant_tokens,
            max_uses=payload.max_uses,
            expires_at=payload.expires_at,
            note=payload.note,
        )
        response = RedemptionCodesOut(codes=[RedemptionCodeOut.model_validate(row) for row in rows])
        session.commit()
    except ValueError as exc:
        session.rollback()
        raise DomainError(str(exc), code="invalid_redemption_code_batch", status_code=422) from exc
    except Exception:
        session.rollback()
        raise
    return response


__all__ = [
    "GenerateRedemptionCodesIn",
    "RedeemIn",
    "RedeemOut",
    "RedemptionCodeOut",
    "RedemptionCodesOut",
    "WalletOut",
    "WalletTransactionOut",
    "WalletTransactionsOut",
    "router",
]
