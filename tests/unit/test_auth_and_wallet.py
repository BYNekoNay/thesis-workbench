"""M6-A 单元测试：scrypt/JWT、钱包与兑换码、滑动窗口限流器。"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.rate_limit import SlidingWindowRateLimiter
from app.domain.errors import DomainError
from app.models.agent import Base, RedemptionCodeRow, UserWalletRow, WalletTransactionRow
from app.persistence.store import utcnow
from app.services.auth import (
    AuthConfigurationError,
    InvalidTokenError,
    hash_password,
    issue_access_token,
    verify_access_token,
    verify_password,
)
from app.services.billing import QuotaExceeded
from app.services.wallet import (
    PaymentProvider,
    RedemptionCodeProvider,
    SandboxPaymentProvider,
    check_wallet_balance,
    consume_wallet_tokens,
    credit_wallet_tokens,
    get_or_create_wallet,
    redeem_code,
)
from tests.support import make_settings


@pytest.fixture
def session_factory(tmp_path: Path) -> sessionmaker[Session]:
    engine = create_engine(f"sqlite:///{tmp_path / 'wallet.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, class_=Session, expire_on_commit=False, future=True)


def _auth_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "app_env": "test",
        "auth_jwt_secret": "unit-test-jwt-secret",
        "auth_jwt_ttl_seconds": 300,
    }
    base.update(overrides)
    return make_settings(**base)


# ------------------------------------------------------------------ 密码与 JWT


def test_scrypt_password_hash_and_verify() -> None:
    first = hash_password("correct horse battery")
    second = hash_password("correct horse battery")
    assert first.startswith("scrypt$")
    assert first != second
    assert verify_password("correct horse battery", first) is True
    assert verify_password("wrong password", first) is False
    assert verify_password("anything", "not-a-valid-hash") is False
    assert verify_password("anything", "scrypt$zzzz$zzzz") is False


def test_jwt_issue_verify_expiry_and_tamper() -> None:
    settings = _auth_settings()
    token = issue_access_token("usr_123", "alice", "user", settings, now=1000, ttl_seconds=300)
    claims = verify_access_token(token, settings, now=1001)
    assert claims.user_id == "usr_123"
    assert claims.sub == "usr_123"
    assert claims.username == "alice"
    assert claims.role == "user"
    assert claims.exp == 1300
    assert claims.iat == 1000

    with pytest.raises(InvalidTokenError, match="过期"):
        verify_access_token(token, settings, now=1300)

    header, payload, signature = token.split(".")
    tampered_payload = payload[:-1] + ("A" if payload[-1] != "A" else "B")
    with pytest.raises(InvalidTokenError):
        verify_access_token(f"{header}.{tampered_payload}.{signature}", settings, now=1001)
    tampered_signature = signature[:-1] + ("A" if signature[-1] != "A" else "B")
    with pytest.raises(InvalidTokenError):
        verify_access_token(f"{header}.{payload}.{tampered_signature}", settings, now=1001)
    with pytest.raises(InvalidTokenError):
        verify_access_token("not.a.jwt", settings, now=1001)

    other_secret = _auth_settings(auth_jwt_secret="different-secret")
    with pytest.raises(InvalidTokenError, match="签名"):
        verify_access_token(token, other_secret, now=1001)


def test_jwt_secret_fallback_and_prod_requires_secret() -> None:
    fallback = make_settings(app_env="test", api_token="static-fallback-secret")
    token = issue_access_token("usr_x", "bob", "user", fallback, now=2000, ttl_seconds=300)
    assert verify_access_token(token, fallback, now=2001).username == "bob"

    prod_missing = make_settings(app_env="prod")
    with pytest.raises(AuthConfigurationError):
        issue_access_token("usr_x", "bob", "user", prod_missing, now=2000)
    with pytest.raises(AuthConfigurationError):
        verify_access_token(token, prod_missing, now=2001)


# ------------------------------------------------------------------ 钱包与兑换码


def test_wallet_signup_bonus_redeem_and_consume_ledger(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        wallet = get_or_create_wallet(session, "usr_alice")
        assert wallet.token_balance == 0
        wallet, bonus_tx = credit_wallet_tokens(
            session, "usr_alice", 50000, kind="signup_bonus", note="注册赠送"
        )
        assert wallet.token_balance == 50000
        assert wallet.total_granted_tokens == 50000
        assert wallet.total_consumed_tokens == 0
        assert bonus_tx.delta_tokens == 50000
        assert bonus_tx.balance_after == 50000
        assert bonus_tx.kind == "signup_bonus"

        provider = RedemptionCodeProvider(session)
        rows = provider.generate_codes(count=2, grant_tokens=500, max_uses=1, note="测试批次")
        assert len(rows) == 2
        assert all(row.code.startswith("TSW-") for row in rows)
        code = rows[0].code

        result = redeem_code(session, "usr_alice", f"  {code.lower()}  ")
        assert result.granted_tokens == 500
        assert result.wallet.token_balance == 50500
        assert result.wallet.total_granted_tokens == 50500
        assert result.transaction.kind == "redeem"
        assert result.transaction.delta_tokens == 500
        assert result.transaction.balance_after == 50500
        assert result.transaction.ref_id == result.code_row.id
        assert result.code_row.used_count == 1
        session.commit()

        with pytest.raises(DomainError) as exhausted:
            redeem_code(session, "usr_bob", code)
        assert exhausted.value.status_code == 409
        assert exhausted.value.code == "redemption_code_exhausted"

        # 正常扣减 30 -> 余 50470，再扣 99999 -> 最低归 0，但流水 delta 仍记 -total_tokens。
        tx1 = consume_wallet_tokens(session, "usr_alice", 30, ref_id="usage_1", note="chat")
        assert tx1 is not None
        assert tx1.kind == "consume"
        assert tx1.delta_tokens == -30
        assert tx1.balance_after == 50470
        tx2 = consume_wallet_tokens(session, "usr_alice", 99999, ref_id="usage_2", note="chat")
        assert tx2 is not None
        assert tx2.delta_tokens == -99999
        assert tx2.balance_after == 0
        session.commit()

        session.expire_all()
        stored_wallet = session.get(UserWalletRow, "usr_alice")
        assert stored_wallet is not None
        assert stored_wallet.token_balance == 0
        assert stored_wallet.total_consumed_tokens == 100029
        transactions = list(
            session.execute(
                select(WalletTransactionRow)
                .where(WalletTransactionRow.owner_id == "usr_alice")
                .order_by(WalletTransactionRow.created_at, WalletTransactionRow.id)
            ).scalars()
        )
        assert [tx.kind for tx in transactions] == [
            "signup_bonus",
            "redeem",
            "consume",
            "consume",
        ]

        with pytest.raises(QuotaExceeded):
            check_wallet_balance(session, "usr_alice", enforce=True)
        assert check_wallet_balance(session, "usr_alice", enforce=False) is None
        assert check_wallet_balance(session, "usr_missing", enforce=False) is None


def test_redemption_code_expired_invalid_and_inactive(
    session_factory: sessionmaker[Session],
) -> None:
    with session_factory() as session:
        with pytest.raises(DomainError) as missing:
            redeem_code(session, "usr_a", "TSW-NOT-EXIST")
        assert missing.value.status_code == 400
        assert missing.value.code == "invalid_redemption_code"

        provider = RedemptionCodeProvider(session)
        expired_rows = provider.generate_codes(
            count=1,
            grant_tokens=100,
            expires_at=utcnow() - timedelta(days=1),
        )
        with pytest.raises(DomainError) as expired:
            redeem_code(session, "usr_a", expired_rows[0].code)
        assert expired.value.status_code == 409
        assert expired.value.code == "redemption_code_expired"

        inactive_rows = provider.generate_codes(count=1, grant_tokens=100)
        inactive = session.get(RedemptionCodeRow, inactive_rows[0].id)
        assert inactive is not None
        inactive.is_active = False
        session.flush()
        with pytest.raises(DomainError) as inactive_error:
            redeem_code(session, "usr_a", inactive.code)
        assert inactive_error.value.code == "invalid_redemption_code"


def test_payment_provider_abstractions(session_factory: sessionmaker[Session]) -> None:
    sandbox = SandboxPaymentProvider()
    assert isinstance(sandbox, PaymentProvider)
    intent = sandbox.create_payment(owner_id="usr_a", tokens=1000, amount_cents=990)
    assert intent.status == "succeeded"
    assert sandbox.verify_payment(intent.order_id) is True
    assert sandbox.verify_payment("pay_missing") is False
    with session_factory() as session:
        provider = RedemptionCodeProvider(session)
        assert provider.name == "redemption_code"
        assert provider.generate_codes(count=1, grant_tokens=88)[0].grant_tokens == 88


# ------------------------------------------------------------------ 滑动窗口限流


def test_sliding_window_allow_block_and_recover() -> None:
    limiter = SlidingWindowRateLimiter({"auth": (2, 10)})
    first = limiter.check("auth", "1.2.3.4", now=100.0)
    assert first.allowed is True
    assert first.limit == 2
    assert first.remaining == 1
    second = limiter.check("auth", "1.2.3.4", now=100.5)
    assert second.allowed is True
    assert second.remaining == 0

    blocked = limiter.check("auth", "1.2.3.4", now=101.0)
    assert blocked.allowed is False
    assert blocked.remaining == 0
    assert blocked.retry_after == pytest.approx(9.0)
    assert limiter.allow("auth", "1.2.3.4", now=101.0) is False

    # 其它 IP 独立计数，不受影响。
    assert limiter.allow("auth", "5.6.7.8", now=101.0) is True

    # 到 110.01 时 100.0 的记录已滑出窗口，可以恢复一次。
    recovered = limiter.check("auth", "1.2.3.4", now=110.01)
    assert recovered.allowed is True
    assert recovered.remaining == 0

    # 未知桶直接放行。
    assert limiter.allow("unknown", "1.2.3.4", now=101.0) is True


def test_sliding_window_thread_safety_and_cleanup() -> None:
    limiter = SlidingWindowRateLimiter({"auth": (5, 60)})
    barrier = threading.Barrier(20)

    def worker() -> bool:
        barrier.wait()
        return limiter.check("auth", "9.9.9.9", now=1000.0).allowed

    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda _: worker(), range(20)))
    assert sum(1 for item in results if item) == 5

    # 周期性清理（每 128 次检查一次）后，长期过期键不会常驻内存。
    for index in range(300):
        limiter.check("auth", f"ip-{index}", now=2000.0 + index * 0.001)
    # 20 + 300 = 320 次检查；再补 64 次恰好触发第 384 次检查时的全局清理。
    for index in range(64):
        limiter.check("auth", f"cleanup-ip-{index}", now=3000.0 + index * 0.001)
    limiter.check("auth", "fresh-ip", now=3000.0)
    assert limiter.active_keys() < 100
