"""个人（C 端）AI Token 计量与扣费账本（M5-A）。

职责边界：
- 只做"真实拿到模型响应"的调用记账（``succeeded`` / ``degraded``），失败调用不计费；
- Token 优先使用模型上报值；响应缺少 ``prompt_tokens`` / ``completion_tokens``（含 0）时
  按提示词/响应字符数估算并标 ``token_source="estimated"``；
- 单价表可配置；写入时把单价与金额快照固化进 ``usage_ledger``，后续调价不改历史账单；
- ``QuotaPolicy`` / ``check_user_quota`` 为后续点数钱包、会员套餐预留扩展点，默认放行。
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.agent import TaskRow, UsageLedgerRow
from app.persistence.store import new_id, utcnow

DEFAULT_OWNER_ID = "local-user"
DEFAULT_CURRENCY = "CNY"
# 混合中文场景估算基准：约 1.5 个字符折合 1 个 Token（仅在上游未返回 usage 时使用）。
CHARS_PER_ESTIMATED_TOKEN = 1.5
# 只有真正产生模型响应的调用才进入计费账本。
BILLABLE_STATUSES = frozenset({"succeeded", "degraded"})

FEATURE_VALUES = ("chat", "rewrite", "spec_extract", "audit", "export")
_PURPOSE_FEATURE_MAP = {
    "agent": "chat",
    "chat": "chat",
    "conversation": "chat",
    "rewrite": "rewrite",
    "suggestion": "rewrite",
    "suggestions": "rewrite",
    "draft": "rewrite",
    "draft_assist": "rewrite",
    "authoring": "rewrite",
    "writing": "rewrite",
    "thesis_draft": "rewrite",
    "rules_from_spec": "spec_extract",
    "spec_extract": "spec_extract",
    "specification_extract": "spec_extract",
    "audit": "audit",
    "export": "export",
}


def feature_for_purpose(purpose: str) -> str:
    """把网关的 ``purpose`` 归一为账本五类 feature 之一。"""
    key = (purpose or "").strip().lower()
    if key in _PURPOSE_FEATURE_MAP:
        return _PURPOSE_FEATURE_MAP[key]
    if "spec" in key:
        return "spec_extract"
    if (
        "rewrite" in key
        or "suggest" in key
        or "polish" in key
        or "draft" in key
        or "author" in key
        or "writing" in key
    ):
        return "rewrite"
    if "audit" in key:
        return "audit"
    if "export" in key:
        return "export"
    return "chat"


@dataclass(frozen=True, slots=True)
class ModelPrice:
    input_per_1k: float = 0.0
    output_per_1k: float = 0.0


@dataclass(frozen=True, slots=True)
class BillingConfig:
    price_table: Mapping[str, ModelPrice] = field(default_factory=dict)
    default_input_per_1k: float = 0.0
    default_output_per_1k: float = 0.0
    currency: str = DEFAULT_CURRENCY
    wallet_enforce_balance: bool = False

    def price_for(self, provider: str, model_name: str) -> ModelPrice:
        candidates = (
            f"{provider}/{model_name}",
            f"{provider}:{model_name}",
            model_name,
        )
        table = {str(key).strip().lower(): value for key, value in self.price_table.items()}
        for candidate in candidates:
            key = candidate.strip().lower()
            if key and key in table:
                return table[key]
        return ModelPrice(
            input_per_1k=self.default_input_per_1k,
            output_per_1k=self.default_output_per_1k,
        )


def _as_price_entry(entry: Any) -> ModelPrice:
    if isinstance(entry, ModelPrice):
        return entry
    if not isinstance(entry, Mapping):
        return ModelPrice()
    raw_input = entry.get("input_per_1k", entry.get("input", 0.0))
    raw_output = entry.get("output_per_1k", entry.get("output", 0.0))
    try:
        input_price = max(0.0, float(raw_input))
        output_price = max(0.0, float(raw_output))
    except (TypeError, ValueError):
        input_price = 0.0
        output_price = 0.0
    return ModelPrice(input_per_1k=input_price, output_per_1k=output_price)


def build_billing_config(settings: Any | None) -> BillingConfig:
    """从 Settings 构造计费配置；未配置单价表时全部按 0 记账（不编造费用）。"""
    if settings is None:
        return BillingConfig()
    raw_table = getattr(settings, "billing_price_table", None) or {}
    table: dict[str, ModelPrice] = {}
    for key, value in mapping_items(raw_table):
        table[str(key)] = _as_price_entry(value)
    return BillingConfig(
        price_table=table,
        default_input_per_1k=max(
            0.0, float(getattr(settings, "billing_default_input_per_1k", 0.0))
        ),
        default_output_per_1k=max(
            0.0, float(getattr(settings, "billing_default_output_per_1k", 0.0))
        ),
        currency=str(getattr(settings, "billing_currency", DEFAULT_CURRENCY) or DEFAULT_CURRENCY),
        wallet_enforce_balance=bool(getattr(settings, "wallet_enforce_balance", False)),
    )


def mapping_items(value: Any) -> list[tuple[Any, Any]]:
    if isinstance(value, Mapping):
        return list(value.items())
    return []


def estimate_tokens_from_chars(chars: int) -> int:
    """按字符数估算 Token；空文本为 0。"""
    if chars <= 0:
        return 0
    return max(1, math.ceil(chars / CHARS_PER_ESTIMATED_TOKEN))


@dataclass(frozen=True, slots=True)
class ResolvedTokens:
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    token_source: str


def resolve_call_tokens(
    *,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    prompt_chars: int,
    response_chars: int,
) -> ResolvedTokens:
    """上报优先，缺失（None 或 0）时按字符数估算并标记 estimated。"""
    estimated = False
    if prompt_tokens is not None and prompt_tokens > 0:
        resolved_prompt = int(prompt_tokens)
    else:
        resolved_prompt = estimate_tokens_from_chars(max(0, int(prompt_chars)))
        estimated = True
    if completion_tokens is not None and completion_tokens > 0:
        resolved_completion = int(completion_tokens)
    else:
        resolved_completion = estimate_tokens_from_chars(max(0, int(response_chars)))
        estimated = True
    return ResolvedTokens(
        prompt_tokens=resolved_prompt,
        completion_tokens=resolved_completion,
        total_tokens=resolved_prompt + resolved_completion,
        token_source="estimated" if estimated else "reported",
    )


def compute_cost(
    tokens: ResolvedTokens,
    price: ModelPrice,
) -> float:
    """按每千 Token 单价计算费用，保留 6 位小数。"""
    cost = (
        tokens.prompt_tokens / 1000.0 * price.input_per_1k
        + tokens.completion_tokens / 1000.0 * price.output_per_1k
    )
    return round(cost, 6)


# ------------------------------------------------------------------ 额度策略（预留）


class QuotaExceeded(Exception):
    """个人额度超限；当前默认策略关闭，不会触发。"""

    def __init__(self, message: str, *, owner_id: str, used_tokens: int, limit_tokens: int) -> None:
        super().__init__(message)
        self.owner_id = owner_id
        self.used_tokens = used_tokens
        self.limit_tokens = limit_tokens


@dataclass(frozen=True, slots=True)
class QuotaPolicy:
    """预留额度策略：后续可接点数钱包/会员套餐，当前默认 disabled 放行。"""

    enabled: bool = False
    daily_token_limit: int | None = None
    monthly_token_limit: int | None = None


DEFAULT_QUOTA_POLICY = QuotaPolicy()


def _utc_naive(value: datetime) -> datetime:
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).replace(tzinfo=None)


def check_user_quota(
    session: Session,
    owner_id: str,
    *,
    policy: QuotaPolicy | None = None,
    now: datetime | None = None,
) -> None:
    """检查个人 Token 额度；默认策略关闭时直接放行。"""
    active = policy or DEFAULT_QUOTA_POLICY
    if not active.enabled:
        return
    if active.daily_token_limit is None and active.monthly_token_limit is None:
        return
    current = _utc_naive(now or utcnow())
    day_start = current.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    if active.daily_token_limit is not None:
        used = int(
            session.execute(
                select(func.coalesce(func.sum(UsageLedgerRow.total_tokens), 0)).where(
                    UsageLedgerRow.owner_id == owner_id,
                    UsageLedgerRow.created_at >= day_start,
                )
            ).scalar_one()
        )
        if used >= active.daily_token_limit:
            raise QuotaExceeded(
                f"个人日 Token 额度已用尽（{used}/{active.daily_token_limit}）",
                owner_id=owner_id,
                used_tokens=used,
                limit_tokens=active.daily_token_limit,
            )
    if active.monthly_token_limit is not None:
        used = int(
            session.execute(
                select(func.coalesce(func.sum(UsageLedgerRow.total_tokens), 0)).where(
                    UsageLedgerRow.owner_id == owner_id,
                    UsageLedgerRow.created_at >= month_start,
                    UsageLedgerRow.created_at < month_start + timedelta(days=32),
                )
            ).scalar_one()
        )
        if used >= active.monthly_token_limit:
            raise QuotaExceeded(
                f"个人月 Token 额度已用尽（{used}/{active.monthly_token_limit}）",
                owner_id=owner_id,
                used_tokens=used,
                limit_tokens=active.monthly_token_limit,
            )


# ------------------------------------------------------------------ 自动记账


def record_usage_for_call(
    session: Session,
    call: Any,
    config: BillingConfig | None = None,
    *,
    now: datetime | None = None,
) -> UsageLedgerRow | None:
    """为一次模型调用追加 usage_ledger 记录；不符合条件时返回 None。

    不在此处 commit/flush，由调用方与 ``model_calls`` 审计记录同一事务提交。
    """
    cfg = config or BillingConfig()
    if getattr(call, "status", None) not in BILLABLE_STATUSES:
        return None
    task_id = getattr(call, "task_id", None)
    if not task_id:
        return None
    task = session.get(TaskRow, task_id)
    if task is None:
        return None
    owner_id = getattr(task, "owner_id", None) or DEFAULT_OWNER_ID
    check_user_quota(session, owner_id)
    tokens = resolve_call_tokens(
        prompt_tokens=getattr(call, "prompt_tokens", None),
        completion_tokens=getattr(call, "completion_tokens", None),
        prompt_chars=getattr(call, "prompt_chars", 0) or 0,
        response_chars=getattr(call, "response_chars", 0) or 0,
    )
    provider = str(getattr(call, "provider", "") or "")
    model_name = str(getattr(call, "model", "") or "")
    price = cfg.price_for(provider, model_name)
    row = UsageLedgerRow(
        id=new_id("usage"),
        owner_id=owner_id,
        org_id=getattr(task, "org_id", None),
        task_id=task_id,
        feature=feature_for_purpose(str(getattr(call, "purpose", "") or "")),
        provider=provider,
        model_name=model_name,
        prompt_tokens=tokens.prompt_tokens,
        completion_tokens=tokens.completion_tokens,
        total_tokens=tokens.total_tokens,
        token_source=tokens.token_source,
        unit_price_input_per_1k=price.input_per_1k,
        unit_price_output_per_1k=price.output_per_1k,
        cost_amount=compute_cost(tokens, price),
        currency=cfg.currency,
        created_at=now or utcnow(),
    )
    session.add(row)
    # M6-A：记账成功后同步扣减个人点数钱包（钱包存在或开启扣费限制时）。
    from app.services.wallet import consume_wallet_tokens, wallet_exists

    if cfg.wallet_enforce_balance or wallet_exists(session, owner_id):
        consume_wallet_tokens(
            session,
            owner_id,
            tokens.total_tokens,
            ref_id=row.id,
            note=f"{row.feature}:{provider}/{model_name}".strip("/"),
            create_if_missing=cfg.wallet_enforce_balance,
            now=row.created_at,
        )
    return row


# ------------------------------------------------------------------ 查询与汇总


def _ledger_conditions(
    *,
    owner_id: str | None = None,
    task_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[Any]:
    conditions: list[Any] = []
    if owner_id:
        conditions.append(UsageLedgerRow.owner_id == owner_id)
    if task_id:
        conditions.append(UsageLedgerRow.task_id == task_id)
    if start is not None:
        conditions.append(UsageLedgerRow.created_at >= _utc_naive(start))
    if end is not None:
        conditions.append(UsageLedgerRow.created_at <= _utc_naive(end))
    return conditions


@dataclass(frozen=True, slots=True)
class UsageTotals:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cost_amount: float = 0.0


@dataclass(frozen=True, slots=True)
class UsageBreakdown:
    key: str
    calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_amount: float


@dataclass(frozen=True, slots=True)
class UsageSummary:
    totals: UsageTotals
    by_feature: list[UsageBreakdown]
    by_model: list[UsageBreakdown]


_AGGREGATE_COLUMNS = (
    func.count(UsageLedgerRow.id),
    func.coalesce(func.sum(UsageLedgerRow.prompt_tokens), 0),
    func.coalesce(func.sum(UsageLedgerRow.completion_tokens), 0),
    func.coalesce(func.sum(UsageLedgerRow.total_tokens), 0),
    func.coalesce(func.sum(UsageLedgerRow.cost_amount), 0.0),
)


def _totals_from_row(row: Any) -> UsageTotals:
    calls, prompt_tokens, completion_tokens, total_tokens, cost_amount = row
    return UsageTotals(
        calls=int(calls or 0),
        prompt_tokens=int(prompt_tokens or 0),
        completion_tokens=int(completion_tokens or 0),
        total_tokens=int(total_tokens or 0),
        cost_amount=round(float(cost_amount or 0.0), 6),
    )


def summarize_usage(
    session: Session,
    *,
    owner_id: str | None = None,
    task_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> UsageSummary:
    conditions = _ledger_conditions(owner_id=owner_id, task_id=task_id, start=start, end=end)
    totals_row = session.execute(select(*_AGGREGATE_COLUMNS).where(*conditions)).one()
    totals = _totals_from_row(totals_row)

    def _groups(column: Any) -> list[UsageBreakdown]:
        statement = (
            select(column, *_AGGREGATE_COLUMNS).where(*conditions).group_by(column).order_by(column)
        )
        groups: list[UsageBreakdown] = []
        for row in session.execute(statement).all():
            key, calls, prompt_tokens, completion_tokens, total_tokens, cost_amount = row
            groups.append(
                UsageBreakdown(
                    key=str(key or ""),
                    calls=int(calls or 0),
                    prompt_tokens=int(prompt_tokens or 0),
                    completion_tokens=int(completion_tokens or 0),
                    total_tokens=int(total_tokens or 0),
                    cost_amount=round(float(cost_amount or 0.0), 6),
                )
            )
        return groups

    return UsageSummary(
        totals=totals,
        by_feature=_groups(UsageLedgerRow.feature),
        by_model=_groups(UsageLedgerRow.model_name),
    )


def list_usage_rows(
    session: Session,
    *,
    owner_id: str | None = None,
    task_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[UsageLedgerRow], int]:
    conditions = _ledger_conditions(owner_id=owner_id, task_id=task_id, start=start, end=end)
    total = int(
        session.execute(select(func.count(UsageLedgerRow.id)).where(*conditions)).scalar_one()
    )
    statement = (
        select(UsageLedgerRow)
        .where(*conditions)
        .order_by(UsageLedgerRow.created_at.desc(), UsageLedgerRow.id.desc())
        .limit(max(0, limit))
        .offset(max(0, offset))
    )
    rows: Sequence[UsageLedgerRow] = list(session.execute(statement).scalars())
    return list(rows), total


def all_usage_rows(
    session: Session,
    *,
    owner_id: str | None = None,
    task_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[UsageLedgerRow]:
    """导出对账单用：按时间正序返回全部命中明细（不分页）。"""
    conditions = _ledger_conditions(owner_id=owner_id, task_id=task_id, start=start, end=end)
    statement = (
        select(UsageLedgerRow)
        .where(*conditions)
        .order_by(UsageLedgerRow.created_at.asc(), UsageLedgerRow.id.asc())
    )
    return list(session.execute(statement).scalars())


__all__ = [
    "BILLABLE_STATUSES",
    "CHARS_PER_ESTIMATED_TOKEN",
    "DEFAULT_CURRENCY",
    "DEFAULT_OWNER_ID",
    "DEFAULT_QUOTA_POLICY",
    "FEATURE_VALUES",
    "BillingConfig",
    "ModelPrice",
    "QuotaExceeded",
    "QuotaPolicy",
    "ResolvedTokens",
    "UsageBreakdown",
    "UsageSummary",
    "UsageTotals",
    "all_usage_rows",
    "build_billing_config",
    "check_user_quota",
    "compute_cost",
    "estimate_tokens_from_chars",
    "feature_for_purpose",
    "list_usage_rows",
    "record_usage_for_call",
    "resolve_call_tokens",
    "summarize_usage",
]
