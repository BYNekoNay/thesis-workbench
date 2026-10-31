"""可恢复性：进程重启、浏览器刷新、步骤中断后的续跑与幂等。"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import inspect, select

from app.core.config import Settings
from app.models.agent import Base, StepRow, TaskRow
from app.persistence.store import TaskStore
from tests.support import build_app

GOAL = "按学校模板检查论文格式"


def _create(client: TestClient, key: str | None = None) -> dict[str, Any]:
    headers = {"Idempotency-Key": key} if key else {}
    response = client.post("/api/v1/tasks", json={"goal": GOAL}, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def _session(factory: Callable[[], Any]) -> Any:
    return factory()


def test_task_survives_process_restart(
    agent_settings: Settings, settings_factory: Callable[..., Settings]
) -> None:
    """模拟进程重启：第一个应用退出后，用同一 SQLite 文件建第二个应用。"""
    _, first_client = build_app(agent_settings)
    with first_client:
        body = _create(first_client)
        task_id = body["task"]["id"]
        confirmation_id = body["pending_confirmation"]["id"]
        events_before = first_client.get(f"/api/v1/tasks/{task_id}/timeline").json()["events"]

    # 新进程：新的 Engine、新的连接池，只有磁盘上的库是共享的。
    _, second_client = build_app(agent_settings)
    with second_client:
        fresh = second_client.get(f"/api/v1/tasks/{task_id}")
        assert fresh.status_code == 200
        assert fresh.json()["task"]["status"] == "awaiting_confirmation"
        assert fresh.json()["pending_confirmation"]["id"] == confirmation_id

        events_after = second_client.get(f"/api/v1/tasks/{task_id}/timeline").json()["events"]
        assert events_after == events_before

        # 重启后继续推进：确认单仍然可用，流程能走完。
        approved = second_client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
            json={"decision": "approved"},
        )
        assert approved.status_code == 200
        assert approved.json()["pending_confirmation"]["kind"] == "inspection_review"


def test_idempotency_survives_restart(agent_settings: Settings) -> None:
    _, first_client = build_app(agent_settings)
    with first_client:
        first = _create(first_client, key="restart-key")

    _, second_client = build_app(agent_settings)
    with second_client:
        replay = _create(second_client, key="restart-key")
        assert replay["task"]["id"] == first["task"]["id"]
        tasks = second_client.get("/api/v1/tasks").json()["tasks"]
        assert len(tasks) == 1


def test_step_artifacts_are_not_duplicated_when_replayed(agent_settings: Settings) -> None:
    """同一任务重放步骤不会产出第二份同名产物（唯一约束 + 复用逻辑）。"""
    app, client = build_app(agent_settings)
    with client:
        body = _create(client)
        task_id = body["task"]["id"]

        with app.state.session_factory() as session:
            store = TaskStore(session)
            task = store.require_task(task_id)
            from app.agent.steps import DEMO_STEPS, STEP_HANDLERS, StepContext
            from app.tools.builtin import build_tool_registry

            plan_step = store.steps(task_id)[0]
            ctx = StepContext(store=store, tools=build_tool_registry())
            outcome = STEP_HANDLERS["plan"](task, plan_step, ctx)
            first, created_first = store.record_artifact(
                task_id=task_id,
                step_id=plan_step.id,
                kind=outcome.artifact_kind,
                name=outcome.artifact_name,
                content=outcome.content,
            )
            again, created_again = store.record_artifact(
                task_id=task_id,
                step_id=plan_step.id,
                kind=outcome.artifact_kind,
                name=outcome.artifact_name,
                content=outcome.content,
            )
            session.commit()

            assert created_first is False  # create 阶段已经产出 plan.json
            assert created_again is False
            assert first.id == again.id
            assert len(DEMO_STEPS) == 6


def test_stale_running_step_is_recovered(agent_settings: Settings) -> None:
    """进程在步骤执行中退出：卡在 running 的步骤会被改回 pending 并写进事件。"""
    app, client = build_app(agent_settings)
    with client:
        body = _create(client)
        task_id = body["task"]["id"]
        confirmation_id = body["pending_confirmation"]["id"]

        approved = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
            json={"decision": "approved"},
        )
        assert approved.status_code == 200
        assert approved.json()["pending_confirmation"]["kind"] == "inspection_review"

        # 人为制造"上次进程死在步骤里"的现场：任务 running，下一个步骤也 running。
        with app.state.session_factory() as session:
            task = session.get(TaskRow, task_id)
            assert task is not None
            task.status = "running"
            step = (
                session.execute(
                    select(StepRow)
                    .where(StepRow.task_id == task_id, StepRow.status == "pending")
                    .order_by(StepRow.seq)
                )
                .scalars()
                .first()
            )
            if step is None:
                step = (
                    session.execute(
                        select(StepRow)
                        .where(StepRow.task_id == task_id)
                        .order_by(StepRow.seq.desc())
                    )
                    .scalars()
                    .first()
                )
            assert step is not None
            step.status = "running"
            stale_step_id = step.id
            session.commit()

        resumed = client.post(f"/api/v1/tasks/{task_id}/run")
        assert resumed.status_code == 200
        assert resumed.json()["task"]["status"] in {"awaiting_confirmation", "completed"}

        events = client.get(f"/api/v1/tasks/{task_id}/timeline").json()["events"]
        recoveries = [
            event
            for event in events
            if event["type"] == "task.resumed"
            and stale_step_id in event["payload"].get("recovered_steps", [])
        ]
        assert recoveries, f"没有记录 stale step 恢复事件: {stale_step_id}"

        # 产物没有因为续跑而重复。
        names = [artifact["name"] for artifact in resumed.json()["artifacts"]]
        assert len(names) == len(set(names))


def test_database_schema_is_created_for_all_runtime_tables(agent_settings: Settings) -> None:
    app, client = build_app(agent_settings)
    with client:
        actual = set(inspect(app.state.engine).get_table_names())

    assert {
        "tasks",
        "steps",
        "artifacts",
        "confirmations",
        "events",
        "idempotency_records",
    } <= actual
    assert set(Base.metadata.tables) <= actual
