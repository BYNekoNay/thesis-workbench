"""建议仓储：状态机、幂等、违规建议不可直接接受。"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.domain.errors import ConflictError
from app.models.agent import Base
from app.persistence.store import TaskStore


@pytest.fixture
def store(tmp_path: Path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'suggestions.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    session = factory()
    try:
        yield TaskStore(session)
    finally:
        session.close()
        engine.dispose()


def _save(store: TaskStore, *, violations: list[str] | None = None):
    task = store.create_task("润色测试")
    return store.save_suggestion(
        task_id=task.id,
        paragraph_node_id="par-abc",
        locator="docx:body/p[3]",
        original="本文针对该问题进行了研究。",
        suggested="本文研究了该问题。",
        reason="删除冗余",
        risk="low",
        violations=violations or [],
        diff=[{"op": "equal", "text": "本文"}],
        model_provider="mock",
        model_name="mock-echo-1",
    )


def test_clean_suggestion_is_pending(store: TaskStore) -> None:
    row = _save(store)
    assert row.status == "pending"
    assert store.suggestions(row.task_id) == [row]


def test_accept_then_repeat_is_idempotent(store: TaskStore) -> None:
    row = _save(store)
    accepted = store.decide_suggestion(row.id, decision="accepted")
    assert accepted.status == "accepted"
    assert accepted.decided_at is not None
    assert store.decide_suggestion(row.id, decision="accepted").status == "accepted"


def test_conflicting_decision_is_rejected(store: TaskStore) -> None:
    row = _save(store)
    store.decide_suggestion(row.id, decision="rejected")
    with pytest.raises(ConflictError) as excinfo:
        store.decide_suggestion(row.id, decision="accepted")
    assert excinfo.value.code == "suggestion_already_decided"


def test_violating_suggestion_cannot_be_accepted(store: TaskStore) -> None:
    row = _save(store, violations=["number:120"])
    assert row.status == "needs_review"

    with pytest.raises(ConflictError) as excinfo:
        store.decide_suggestion(row.id, decision="accepted")
    assert excinfo.value.code == "suggestion_blocked"

    assert store.decide_suggestion(row.id, decision="rejected").status == "rejected"


def test_invalid_decision_is_rejected(store: TaskStore) -> None:
    row = _save(store)
    with pytest.raises(ConflictError) as excinfo:
        store.decide_suggestion(row.id, decision="maybe")
    assert excinfo.value.code == "invalid_decision"
