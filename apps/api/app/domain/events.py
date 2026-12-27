"""事件契约：类型、schema 版本、payload 构造函数。

事件是 append-only 的审计主干（计划 R-014）。每个事件必须带
``event_id`` / ``task_id`` / ``occurred_at`` / ``schema_version``，payload 落库前脱敏。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from app.core.logging import redact

EVENT_SCHEMA_VERSION = "agent-event/v1"


class EventType(StrEnum):
    task_created = "task.created"
    task_status_changed = "task.status_changed"
    task_paused = "task.paused"
    task_resumed = "task.resumed"
    task_completed = "task.completed"
    task_failed = "task.failed"
    step_started = "step.started"
    step_completed = "step.completed"
    step_failed = "step.failed"
    confirmation_requested = "confirmation.requested"
    confirmation_resolved = "confirmation.resolved"
    artifact_created = "artifact.created"
    artifact_activated = "artifact.activated"
    artifact_role_updated = "artifact.role_updated"
    tool_called = "tool.called"
    audit_updated = "audit.updated"
    job_progress = "job.progress"
    job_completed = "job.completed"
    job_failed = "job.failed"
    job_cancelled = "job.cancelled"


class Actor(StrEnum):
    user = "user"
    agent = "agent"
    system = "system"


@dataclass(frozen=True, slots=True)
class PendingEvent:
    type: EventType
    payload: dict[str, Any]
    actor: Actor = Actor.agent
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def redacted_payload(self) -> dict[str, Any]:
        payload = redact(self.payload)
        assert isinstance(payload, dict)
        return payload


__all__ = ["EVENT_SCHEMA_VERSION", "Actor", "EventType", "PendingEvent"]
