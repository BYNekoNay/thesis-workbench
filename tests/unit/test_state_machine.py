"""状态机与确认规则：白名单、全矩阵、终态、事件重放。"""

from __future__ import annotations

import itertools

import pytest

from app.domain.confirmation import (
    ConfirmationConflict,
    ConfirmationStatus,
    Decision,
    is_resolved,
    resolve,
)
from app.domain.task import (
    ALLOWED_TRANSITIONS,
    InvalidTransition,
    StepStatus,
    TaskStatus,
    allowed_targets,
    ensure_transition,
    is_terminal,
    rebuild_status,
)

ALL_STATUSES = list(TaskStatus)
ALL_PAIRS = list(itertools.product(ALL_STATUSES, ALL_STATUSES))


@pytest.mark.parametrize(("current", "target"), ALL_PAIRS)
def test_transition_matrix_is_enforced(current: TaskStatus, target: TaskStatus) -> None:
    if target in ALLOWED_TRANSITIONS[current]:
        ensure_transition(current, target)
        return
    with pytest.raises(InvalidTransition) as excinfo:
        ensure_transition(current, target)
    assert excinfo.value.code == "invalid_transition"
    assert excinfo.value.status_code == 409
    assert excinfo.value.current is current
    assert excinfo.value.target is target


def test_every_status_has_an_explicit_row() -> None:
    assert set(ALLOWED_TRANSITIONS) == set(TaskStatus)


def test_no_self_transitions() -> None:
    for status in ALL_STATUSES:
        assert status not in allowed_targets(status)


def test_terminal_states_have_no_way_out() -> None:
    assert allowed_targets(TaskStatus.completed) == frozenset()
    assert allowed_targets(TaskStatus.failed) == frozenset()
    assert is_terminal(TaskStatus.completed)
    assert is_terminal(TaskStatus.failed)
    assert not is_terminal(TaskStatus.running)


def test_awaiting_confirmation_cannot_jump_to_completed() -> None:
    """确认闸门：没确认就不能算完成。"""
    with pytest.raises(InvalidTransition):
        ensure_transition(TaskStatus.awaiting_confirmation, TaskStatus.completed)


def test_step_status_covers_the_values_used_by_the_runtime() -> None:
    assert {status.value for status in StepStatus} == {
        "pending",
        "running",
        "completed",
        "failed",
    }


def test_rebuild_status_from_events() -> None:
    events = [
        ("task.created", {"goal": "检查格式"}),
        ("task.status_changed", {"from": "created", "to": "collecting"}),
        ("task.status_changed", {"from": "collecting", "to": "planned"}),
        ("task.status_changed", {"from": "planned", "to": "running"}),
        ("step.started", {"step_id": "step_1"}),
        ("task.status_changed", {"from": "running", "to": "awaiting_confirmation"}),
        ("confirmation.requested", {"confirmation_id": "cfm_1"}),
        ("task.status_changed", {"from": "awaiting_confirmation", "to": "running"}),
        ("task.status_changed", {"from": "running", "to": "completed"}),
    ]
    assert rebuild_status(events) is TaskStatus.completed


def test_rebuild_status_ignores_non_status_events() -> None:
    assert rebuild_status([("task.created", {"goal": "x"})]) is TaskStatus.created
    assert rebuild_status([]) is TaskStatus.created


def test_rebuild_status_rejects_illegal_sequence() -> None:
    events = [("task.status_changed", {"to": "completed"})]
    with pytest.raises(InvalidTransition):
        rebuild_status(events)


def test_rebuild_status_rejects_unknown_status() -> None:
    with pytest.raises(ValueError):
        rebuild_status([("task.status_changed", {"to": "teleported"})])

    with pytest.raises(ValueError):
        rebuild_status([("task.status_changed", {})])


@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        (Decision.approved, ConfirmationStatus.approved),
        (Decision.rejected, ConfirmationStatus.rejected),
        (Decision.edited, ConfirmationStatus.edited),
    ],
)
def test_pending_confirmation_accepts_every_decision(
    decision: Decision, expected: ConfirmationStatus
) -> None:
    assert resolve(ConfirmationStatus.pending, decision) is expected
    assert is_resolved(expected)


@pytest.mark.parametrize("decision", list(Decision))
def test_repeating_the_same_decision_is_idempotent(decision: Decision) -> None:
    first = resolve(ConfirmationStatus.pending, decision)
    assert resolve(first, decision) is first


@pytest.mark.parametrize(
    ("current", "decision"),
    [
        (ConfirmationStatus.approved, Decision.rejected),
        (ConfirmationStatus.rejected, Decision.approved),
        (ConfirmationStatus.edited, Decision.approved),
        (ConfirmationStatus.approved, Decision.edited),
    ],
)
def test_conflicting_decision_is_rejected(current: ConfirmationStatus, decision: Decision) -> None:
    with pytest.raises(ConfirmationConflict) as excinfo:
        resolve(current, decision)
    assert excinfo.value.code == "confirmation_already_resolved"
    assert excinfo.value.status_code == 409
