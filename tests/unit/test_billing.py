"""个人 Token 计费核心纯函数测试：feature 映射、Token 估算兜底、单价快照与额度策略。"""

from __future__ import annotations

import math
from datetime import UTC, datetime
from types import SimpleNamespace

from app.models.agent import TaskRow, UsageLedgerRow
from app.persistence.store import utcnow
from app.services.billing import (
    BillingConfig,
    ModelPrice,
    QuotaExceeded,
    QuotaPolicy,
    build_billing_config,
    check_user_quota,
    compute_cost,
    estimate_tokens_from_chars,
    feature_for_purpose,
    record_usage_for_call,
    resolve_call_tokens,
)
from tests.support import make_settings


def test_feature_mapping_covers_chat_rewrite_spec_audit_export() -> None:
    assert feature_for_purpose("agent") == "chat"
    assert feature_for_purpose("rewrite") == "rewrite"
    assert feature_for_purpose("rules_from_spec") == "spec_extract"
    assert feature_for_purpose("audit") == "audit"
    assert feature_for_purpose("export") == "export"
    assert feature_for_purpose("custom-spec-extractor") == "spec_extract"
    assert feature_for_purpose("unknown-purpose") == "chat"


def test_estimated_tokens_used_when_usage_missing_and_reported_preferred() -> None:
    estimated = resolve_call_tokens(
        prompt_tokens=0,
        completion_tokens=None,
        prompt_chars=300,
        response_chars=150,
    )
    assert estimated.prompt_tokens == math.ceil(300 / 1.5)
    assert estimated.completion_tokens == math.ceil(150 / 1.5)
    assert estimated.total_tokens == 300
    assert estimated.token_source == "estimated"

    reported = resolve_call_tokens(
        prompt_tokens=120,
        completion_tokens=30,
        prompt_chars=999,
        response_chars=999,
    )
    assert reported.prompt_tokens == 120
    assert reported.completion_tokens == 30
    assert reported.total_tokens == 150
    assert reported.token_source == "reported"

    # 只有一边缺失：仍标记 estimated，已上报的一边保持原值
    mixed = resolve_call_tokens(
        prompt_tokens=100,
        completion_tokens=0,
        prompt_chars=0,
        response_chars=30,
    )
    assert mixed.prompt_tokens == 100
    assert mixed.completion_tokens == 20
    assert mixed.token_source == "estimated"
    assert estimate_tokens_from_chars(0) == 0


def test_price_table_config_and_cost_snapshot() -> None:
    settings = make_settings(
        billing_currency="cny",
        billing_price_table={
            "mock/Mock-Echo-1": {"input_per_1k": 1.5, "output_per_1k": 3.0},
            "fallback-model": {"input_per_1k": 0.5},
        },
        billing_default_input_per_1k=0.1,
        billing_default_output_per_1k=0.2,
    )
    config = build_billing_config(settings)
    assert config.currency == "CNY"
    # 表键大小写不敏感，支持 provider/model 组合键
    price = config.price_for("mock", "mock-echo-1")
    assert price == ModelPrice(input_per_1k=1.5, output_per_1k=3.0)
    fallback = config.price_for("other", "fallback-model")
    assert fallback == ModelPrice(input_per_1k=0.5, output_per_1k=0.0)
    default = config.price_for("other", "unknown")
    assert default == ModelPrice(input_per_1k=0.1, output_per_1k=0.2)

    tokens = resolve_call_tokens(
        prompt_tokens=1000, completion_tokens=500, prompt_chars=0, response_chars=0
    )
    assert compute_cost(tokens, price) == round(1.5 + 1.5, 6)
    assert compute_cost(tokens, ModelPrice()) == 0.0


def test_quota_policy_default_allows_and_enabled_limit_blocks() -> None:
    assert check_user_quota(None, "local-user") is None  # type: ignore[arg-type]
    assert (
        check_user_quota(
            None,  # type: ignore[arg-type]
            "local-user",
            policy=QuotaPolicy(enabled=True),
        )
        is None
    )


def test_record_usage_skips_failed_and_missing_task() -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.added: list[object] = []

        def get(self, model: type[TaskRow], key: str) -> TaskRow | None:
            if key == "t1":
                task = TaskRow(
                    id="t1",
                    status="created",
                    goal="g",
                    content_review=False,
                    auto_apply_edits=False,
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
                task.owner_id = "local-user"
                task.org_id = None
                return task
            return None

        def add(self, row: object) -> None:
            self.added.append(row)

    session = FakeSession()
    failed = SimpleNamespace(
        status="failed",
        task_id="t1",
        provider="mock",
        model="mock-echo-1",
        purpose="agent",
        prompt_tokens=10,
        completion_tokens=5,
        prompt_chars=10,
        response_chars=5,
    )
    assert record_usage_for_call(session, failed, BillingConfig()) is None  # type: ignore[arg-type]

    orphan = SimpleNamespace(**{**failed.__dict__, "status": "succeeded", "task_id": "missing"})
    assert record_usage_for_call(session, orphan, BillingConfig()) is None  # type: ignore[arg-type]
    assert session.added == []

    ok = SimpleNamespace(
        **{**failed.__dict__, "status": "succeeded"},
    )
    row = record_usage_for_call(
        session,  # type: ignore[arg-type]
        ok,
        BillingConfig(price_table={"mock/mock-echo-1": ModelPrice(1.0, 2.0)}, currency="CNY"),
        now=datetime(2026, 12, 28, tzinfo=UTC),
    )
    assert isinstance(row, UsageLedgerRow)
    assert row.owner_id == "local-user"
    assert row.task_id == "t1"
    assert row.feature == "chat"
    assert row.prompt_tokens == 10
    assert row.completion_tokens == 5
    assert row.total_tokens == 15
    assert row.token_source == "reported"
    assert row.unit_price_input_per_1k == 1.0
    assert row.unit_price_output_per_1k == 2.0
    assert row.cost_amount == 0.02
    assert session.added == [row]
    assert QuotaExceeded is not None


def test_enabled_quota_policy_raises_after_ledger_usage(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session

    from app.models.agent import Base, TaskRow

    engine = create_engine(f"sqlite:///{(tmp_path / 'quota.db').as_posix()}")
    Base.metadata.create_all(engine)
    try:
        with Session(engine) as session:
            task = TaskRow(
                id="t1",
                status="created",
                goal="g",
                content_review=False,
                auto_apply_edits=False,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            session.add(task)
            session.add(
                UsageLedgerRow(
                    id="usage_1",
                    owner_id="local-user",
                    task_id="t1",
                    feature="chat",
                    provider="mock",
                    model_name="mock-echo-1",
                    prompt_tokens=10,
                    completion_tokens=5,
                    total_tokens=15,
                    token_source="reported",
                    unit_price_input_per_1k=0.0,
                    unit_price_output_per_1k=0.0,
                    cost_amount=0.0,
                    currency="CNY",
                    created_at=datetime(2026, 12, 28, tzinfo=UTC),
                )
            )
            session.commit()
            policy = QuotaPolicy(enabled=True, daily_token_limit=15)
            try:
                check_user_quota(
                    session,
                    "local-user",
                    policy=policy,
                    now=datetime(2026, 12, 28, 12, 0, tzinfo=UTC),
                )
            except QuotaExceeded as exc:
                assert exc.used_tokens == 15
                assert exc.limit_tokens == 15
            else:  # pragma: no cover - 超限必须拦截
                raise AssertionError("启用后的日额度超限应抛出 QuotaExceeded")
    finally:
        engine.dispose()
