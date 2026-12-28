"""个人 AI Token 用量汇总与账本明细 API（M5-A）。

- ``GET /api/v1/usage/summary``：按 owner/task/时间范围汇总调用次数、Token 与金额，
  并给出按 feature、model_name 的分组统计；
- ``GET /api/v1/usage/ledger``：分页明细；``format=csv`` 导出对账单（UTF-8 BOM）。
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.api.tasks import NullableUtcDateTime, SessionDep, UtcDateTime
from app.core.auth_context import get_auth_context
from app.domain.errors import DomainError, NotFoundError
from app.models.agent import UsageLedgerRow
from app.persistence.store import TaskStore
from app.services.billing import (
    DEFAULT_CURRENCY,
    UsageBreakdown,
    all_usage_rows,
    list_usage_rows,
    summarize_usage,
)

router = APIRouter(prefix="/api/v1", tags=["billing"])

CSV_COLUMNS = (
    "id",
    "owner_id",
    "org_id",
    "task_id",
    "feature",
    "provider",
    "model_name",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "token_source",
    "unit_price_input_per_1k",
    "unit_price_output_per_1k",
    "cost_amount",
    "currency",
    "created_at",
)


class UsageFeatureBreakdownOut(BaseModel):
    feature: str
    calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_amount: float


class UsageModelBreakdownOut(BaseModel):
    model_name: str
    calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_amount: float


class UsageSummaryOut(BaseModel):
    owner_id: str | None = None
    task_id: str | None = None
    start: NullableUtcDateTime = None
    end: NullableUtcDateTime = None
    total_calls: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cost_amount: float
    currency: str = DEFAULT_CURRENCY
    by_feature: list[UsageFeatureBreakdownOut]
    by_model: list[UsageModelBreakdownOut]


class UsageLedgerItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    owner_id: str
    org_id: str | None = None
    task_id: str
    feature: str
    provider: str
    model_name: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    token_source: str
    unit_price_input_per_1k: float
    unit_price_output_per_1k: float
    cost_amount: float
    currency: str
    created_at: UtcDateTime


class UsageLedgerPageOut(BaseModel):
    items: list[UsageLedgerItemOut]
    total: int
    limit: int
    offset: int


def _feature_out(item: UsageBreakdown) -> UsageFeatureBreakdownOut:
    return UsageFeatureBreakdownOut(
        feature=item.key,
        calls=item.calls,
        prompt_tokens=item.prompt_tokens,
        completion_tokens=item.completion_tokens,
        total_tokens=item.total_tokens,
        cost_amount=item.cost_amount,
    )


def _model_out(item: UsageBreakdown) -> UsageModelBreakdownOut:
    return UsageModelBreakdownOut(
        model_name=item.key,
        calls=item.calls,
        prompt_tokens=item.prompt_tokens,
        completion_tokens=item.completion_tokens,
        total_tokens=item.total_tokens,
        cost_amount=item.cost_amount,
    )


def _validate_range(start: datetime | None, end: datetime | None) -> None:
    if start is None or end is None:
        return
    start_aware = start if start.tzinfo is not None else start.replace(tzinfo=UTC)
    end_aware = end if end.tzinfo is not None else end.replace(tzinfo=UTC)
    if start_aware > end_aware:
        raise DomainError(
            "start 不能晚于 end",
            code="invalid_time_range",
            status_code=422,
        )


def _resolve_usage_scope(
    session: Session,
    owner_id: str | None,
    task_id: str | None,
) -> tuple[str | None, str | None]:
    """登录用户强制按当前 owner 隔离；跨用户 task_id 返回 404，admin 保留全局过滤。"""
    context = get_auth_context()
    if context is None or not context.enforce_ownership or context.is_admin:
        return owner_id, task_id
    if task_id:
        TaskStore(session).require_task(task_id)
    if owner_id and owner_id != context.owner_id:
        raise NotFoundError("用量账本", owner_id)
    return context.owner_id, task_id


def _iso_utc(value: datetime | None) -> str:
    if value is None:
        return ""
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return aware.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _csv_ledger(rows: list[UsageLedgerRow]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(CSV_COLUMNS)
    for row in rows:
        writer.writerow(
            [
                row.id,
                row.owner_id,
                row.org_id or "",
                row.task_id,
                row.feature,
                row.provider,
                row.model_name,
                row.prompt_tokens,
                row.completion_tokens,
                row.total_tokens,
                row.token_source,
                f"{row.unit_price_input_per_1k:.6f}",
                f"{row.unit_price_output_per_1k:.6f}",
                f"{row.cost_amount:.6f}",
                row.currency,
                _iso_utc(row.created_at),
            ]
        )
    return "\ufeff" + buffer.getvalue()


@router.get(
    "/usage/summary",
    response_model=UsageSummaryOut,
    summary="个人 AI Token 用量汇总（支持 owner/task/时间范围过滤）",
)
def usage_summary(
    request: Request,
    session: SessionDep,
    owner_id: str | None = None,
    task_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> UsageSummaryOut:
    _validate_range(start, end)
    owner_id, task_id = _resolve_usage_scope(session, owner_id, task_id)
    summary = summarize_usage(session, owner_id=owner_id, task_id=task_id, start=start, end=end)
    currency = getattr(
        getattr(request.app.state, "billing_config", None), "currency", DEFAULT_CURRENCY
    )
    return UsageSummaryOut(
        owner_id=owner_id,
        task_id=task_id,
        start=start,
        end=end,
        total_calls=summary.totals.calls,
        prompt_tokens=summary.totals.prompt_tokens,
        completion_tokens=summary.totals.completion_tokens,
        total_tokens=summary.totals.total_tokens,
        cost_amount=summary.totals.cost_amount,
        currency=str(currency or DEFAULT_CURRENCY),
        by_feature=[_feature_out(item) for item in summary.by_feature],
        by_model=[_model_out(item) for item in summary.by_model],
    )


@router.get(
    "/usage/ledger",
    response_model=UsageLedgerPageOut,
    summary="个人 AI Token 账本明细（format=json|csv）",
    responses={
        200: {
            "content": {
                "application/json": {},
                "text/csv": {},
            },
            "description": "JSON 分页明细，或 text/csv 对账单",
        }
    },
)
def usage_ledger(
    session: SessionDep,
    owner_id: str | None = None,
    task_id: str | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    format: Literal["json", "csv"] = "json",
) -> UsageLedgerPageOut | Response:
    _validate_range(start, end)
    owner_id, task_id = _resolve_usage_scope(session, owner_id, task_id)
    if format == "csv":
        rows = all_usage_rows(session, owner_id=owner_id, task_id=task_id, start=start, end=end)
        return Response(
            content=_csv_ledger(rows),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": 'attachment; filename="usage_ledger.csv"',
                "Cache-Control": "no-store",
            },
        )
    rows, total = list_usage_rows(
        session,
        owner_id=owner_id,
        task_id=task_id,
        start=start,
        end=end,
        limit=limit,
        offset=offset,
    )
    return UsageLedgerPageOut(
        items=[UsageLedgerItemOut.model_validate(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


__all__ = ["router"]
