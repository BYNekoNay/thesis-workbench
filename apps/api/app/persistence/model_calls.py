"""模型调用审计的落库实现。

网关只认 ``ModelCallRecorder`` 协议，这里把它接到 SQLite/PostgreSQL。
记录失败不影响调用本身（审计不该让模型变成不可用），但会留下 warning。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.models.agent import ModelCallRow
from app.persistence.store import new_id, utcnow
from app.services.billing import BillingConfig, record_usage_for_call
from model_gateway.types import ModelCallRecord

logger = logging.getLogger(__name__)


def _call_row(call: ModelCallRecord) -> ModelCallRow:
    return ModelCallRow(
        id=new_id("mcall"),
        task_id=call.task_id,
        step_id=call.step_id,
        provider=call.provider,
        model=call.model,
        model_version=call.model_version,
        prompt_template=call.prompt_template,
        purpose=call.purpose,
        status=call.status,
        error_code=call.error_code,
        attempts=call.attempts,
        latency_ms=call.latency_ms,
        prompt_chars=call.prompt_chars,
        response_chars=call.response_chars,
        prompt_sha256=call.prompt_sha256,
        response_sha256=call.response_sha256,
        prompt_tokens=call.prompt_tokens,
        completion_tokens=call.completion_tokens,
        cost_usd=call.cost_usd,
        destination=call.destination,
        created_at=utcnow(),
    )


class SqlModelCallRecorder:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        billing_config: BillingConfig | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._billing_config = billing_config

    def record(self, call: ModelCallRecord) -> None:
        try:
            with self._session_factory() as session:
                session.add(_call_row(call))
                # 同一事务写入个人计费账本；失败整体回滚并由 warning 暴露。
                record_usage_for_call(session, call, self._billing_config)
                session.commit()
        except Exception as exc:
            logger.warning("model_call.persist_failed", extra={"check": type(exc).__name__})


class SessionModelCallRecorder:
    """把模型调用审计写进调用方当前事务。

    步骤流在请求事务内推进时不能再开独立连接写 SQLite（会与外层写锁互斥），
    因此改用请求 session：审计记录与业务写、幂等记录同事务提交/回滚。
    """

    def __init__(self, session: Session, billing_config: BillingConfig | None = None) -> None:
        self._session = session
        self._billing_config = billing_config

    def record(self, call: ModelCallRecord) -> None:
        self._session.add(_call_row(call))
        try:
            record_usage_for_call(self._session, call, self._billing_config)
        except Exception as exc:  # 账本异常不能阻断主流程，但必须有 warning
            logger.warning("usage_ledger.persist_failed", extra={"check": type(exc).__name__})
        self._session.flush()


def model_calls_for_task(
    session: Session,
    task_id: str,
    *,
    limit: int | None = None,
    offset: int = 0,
) -> list[ModelCallRow]:
    statement = (
        select(ModelCallRow)
        .where(ModelCallRow.task_id == task_id)
        .order_by(ModelCallRow.created_at, ModelCallRow.id)
        .offset(max(0, offset))
    )
    if limit is not None:
        statement = statement.limit(max(0, limit))
    return list(session.execute(statement).scalars())


def model_call_count(session: Session) -> int:
    return int(session.execute(select(func.count(ModelCallRow.id))).scalar_one())


def call_row_to_dict(row: ModelCallRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "provider": row.provider,
        "model": row.model,
        "status": row.status,
        "attempts": row.attempts,
        "latency_ms": row.latency_ms,
        "error_code": row.error_code,
        "prompt_chars": row.prompt_chars,
        "response_chars": row.response_chars,
        "prompt_tokens": row.prompt_tokens,
        "completion_tokens": row.completion_tokens,
        "cost_usd": row.cost_usd,
        "destination": row.destination,
    }


__all__ = [
    "SessionModelCallRecorder",
    "SqlModelCallRecorder",
    "call_row_to_dict",
    "model_call_count",
    "model_calls_for_task",
]
