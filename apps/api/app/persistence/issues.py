"""人工项台账的持久化：同步、查询、决策。

台账不是“再存一份报告”，而是给用户一个可以逐条结案的工作队列：
每次质量报告把当前仍存在的问题同步进来，已消失的标 fixed；用户可标
acknowledged（已看过、接受现状）或 ignored（明确本次不处理）。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import IssueDecisionRow
from app.persistence.store import new_id, utcnow

DECISION_STATUSES = frozenset({"acknowledged", "ignored", "fixed"})


def _as_text(value: Any) -> str:
    return str(value or "")


def list_issues(
    session: Session, task_id: str, *, status: str | None = None
) -> list[IssueDecisionRow]:
    statement = select(IssueDecisionRow).where(IssueDecisionRow.task_id == task_id)
    if status is not None:
        statement = statement.where(IssueDecisionRow.status == status)
    statement = statement.order_by(IssueDecisionRow.severity, IssueDecisionRow.locator)
    return list(session.execute(statement).scalars())


def issue_counts(rows: Iterable[IssueDecisionRow]) -> dict[str, int]:
    counts = {"open": 0, "acknowledged": 0, "ignored": 0, "fixed": 0}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    return counts


def open_p0_p1(rows: Iterable[IssueDecisionRow]) -> list[IssueDecisionRow]:
    return [row for row in rows if row.status == "open" and row.severity in {"P0", "P1"}]


def sync_issues(
    session: Session, task_id: str, items: Iterable[Mapping[str, Any]]
) -> list[IssueDecisionRow]:
    """把本轮质量报告的人工项同步进台账，返回同步后的全部行。"""
    existing = {row.fingerprint: row for row in list_issues(session, task_id)}
    current_fingerprints: set[str] = set()

    for item in items:
        fingerprint = _as_text(item.get("fingerprint"))
        if not fingerprint:
            continue
        current_fingerprints.add(fingerprint)
        row = existing.get(fingerprint)
        if row is None:
            row = IssueDecisionRow(
                id=new_id("iss"),
                task_id=task_id,
                fingerprint=fingerprint,
                category=_as_text(item.get("category")) or None,
                code=_as_text(item.get("code")) or "unknown",
                severity=_as_text(item.get("severity")) or None,
                locator=_as_text(item.get("locator")) or None,
                message=_as_text(item.get("message")) or "需要人工处理",
                current=item.get("current"),
                expected=item.get("expected"),
                suggested_action=_as_text(item.get("suggested_action")) or None,
                status="open",
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            session.add(row)
            existing[fingerprint] = row
            continue

        row.category = _as_text(item.get("category")) or row.category
        row.code = _as_text(item.get("code")) or row.code
        row.severity = _as_text(item.get("severity")) or row.severity
        row.locator = _as_text(item.get("locator")) or row.locator
        row.message = _as_text(item.get("message")) or row.message
        row.current = item.get("current")
        row.expected = item.get("expected")
        row.suggested_action = _as_text(item.get("suggested_action")) or row.suggested_action
        # 之前已经标 fixed 的问题又出现 → 重新打开；acknowledged/ignored 保持用户选择。
        if row.status == "fixed":
            row.status = "open"
        row.updated_at = utcnow()

    for fingerprint, row in existing.items():
        if (
            fingerprint in current_fingerprints
            or row.status == "fixed"
            or row.status in {"acknowledged", "ignored"}
        ):
            continue
        row.status = "fixed"
        row.updated_at = utcnow()

    session.flush()
    return list_issues(session, task_id)


def decide_issue(
    session: Session,
    task_id: str,
    issue_id: str,
    *,
    status: str,
    note: str | None = None,
) -> IssueDecisionRow:
    if status not in DECISION_STATUSES:
        raise ConflictError(
            "人工项状态只能是 acknowledged / ignored / fixed",
            code="invalid_issue_status",
        )
    row = session.get(IssueDecisionRow, issue_id)
    if row is None or row.task_id != task_id:
        raise NotFoundError("人工项", issue_id)
    row.status = status
    row.note = note
    row.updated_at = utcnow()
    session.flush()
    return row


__all__ = [
    "DECISION_STATUSES",
    "decide_issue",
    "issue_counts",
    "list_issues",
    "open_p0_p1",
    "sync_issues",
]
