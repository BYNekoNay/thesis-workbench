"""M4-B 异步作业引擎集成测试：提交/进度事件/取消/awaiting_review 终态。

作业由进程内线程池执行，状态持久化；进度与终态写入 events 表，经任务 timeline/SSE 流出。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.agent import BackgroundJobRow
from app.persistence.store import TaskStore, utcnow
from tests.fixtures.docx_files import build_bad_thesis
from tests.support import build_app, grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TERMINAL = {"awaiting_review", "succeeded", "failed", "cancelled"}


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _create_task(client: TestClient, headers: dict[str, str] | None = None) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "M4-B 作业"}, headers=headers)
    assert response.status_code == 201, response.text
    return str(response.json()["task"]["id"])


def _upload(client: TestClient, task_id: str, path: Path, headers: dict[str, str] | None) -> None:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
            headers=headers,
        )
    assert response.status_code == 201, response.text


def _confirm_rules(client: TestClient, task_id: str, headers: dict[str, str] | None) -> None:
    # 先落一张已批准的 rule_batch：prod 的 /rules/school 需要它（consume=False），
    # /rules/confirm 再消费；test 环境 school 走本地直通，顺序同样成立。
    grant_approval(client, task_id, "rule_batch")
    seeded = client.post(
        f"/api/v1/tasks/{task_id}/rules/school",
        json={"preset": "panzhihua_thesis"},
        headers=headers,
    )
    assert seeded.status_code == 200, seeded.text
    confirmed = client.post(f"/api/v1/tasks/{task_id}/rules/confirm", headers=headers)
    assert confirmed.status_code == 200, confirmed.text


def _wait_job(
    client: TestClient, job_id: str, headers: dict[str, str] | None = None, timeout: float = 20.0
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/jobs/{job_id}", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in TERMINAL:
            return cast(dict[str, Any], body)
        time.sleep(0.05)
    raise AssertionError(f"作业 {job_id} 未在 {timeout}s 内到达终态")


def _submit(
    client: TestClient, task_id: str, kind: str, payload: dict, headers: dict[str, str] | None
) -> dict[str, Any]:
    response = client.post(
        f"/api/v1/tasks/{task_id}/jobs",
        json={"kind": kind, "payload": payload},
        headers=headers,
    )
    assert response.status_code == 202, response.text
    return cast(dict[str, Any], response.json())


def test_audit_job_succeeds_and_emits_progress_events(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create_task(agent_client)
    _upload(agent_client, task_id, build_bad_thesis(tmp_path / "bad.docx"), None)
    _confirm_rules(agent_client, task_id, None)

    job = _submit(agent_client, task_id, "audit", {}, None)
    # 提交后先持久化 queued 再投递线程池，返回前 refresh 可能读到任意阶段
    # （线程池极快时甚至已终态），故只断言是合法状态；终态正确性由 _wait_job 校验。
    assert job["status"] in {
        "queued",
        "running",
        "awaiting_review",
        "succeeded",
        "failed",
        "cancelled",
    }
    assert job["kind"] == "audit"
    final = _wait_job(agent_client, job["id"])
    assert final["status"] == "succeeded", final
    assert final["progress"] == 100
    assert final["result"]["counts"]

    timeline = agent_client.get(f"/api/v1/tasks/{task_id}/timeline").json()
    types = [event["type"] for event in timeline["events"]]
    assert "job.progress" in types
    assert "job.completed" in types
    completed = next(e for e in timeline["events"] if e["type"] == "job.completed")
    assert completed["payload"]["job_id"] == job["id"]
    assert completed["payload"]["status"] == "succeeded"

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/jobs").json()
    assert any(item["id"] == job["id"] for item in listed)


def test_changeset_apply_job_local_succeeds(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create_task(agent_client)
    _upload(agent_client, task_id, build_bad_thesis(tmp_path / "bad.docx"), None)
    _confirm_rules(agent_client, task_id, None)
    created = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert created.status_code == 201, created.text
    changeset_id = created.json()["id"]

    job = _submit(agent_client, task_id, "changeset_apply", {"changeset_id": changeset_id}, None)
    final = _wait_job(agent_client, job["id"])
    assert final["status"] == "succeeded", final
    assert final["result"]["artifact_id"]
    assert final["result"]["changeset_id"] == changeset_id


def test_cancel_queued_job_before_start(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create_task(agent_client)
    # 直接落库一个 queued 作业但不投递执行器，确定性验证 queued 取消路径。
    with _state(agent_client).session_factory() as session:
        row = BackgroundJobRow(
            id="job_cancel_test",
            task_id=task_id,
            kind="audit",
            status="queued",
            progress=0,
            stage="queued",
            message="",
            payload={},
            cancel_requested=False,
            created_at=utcnow(),
        )
        session.add(row)
        session.commit()

    cancelled = agent_client.post("/api/v1/jobs/job_cancel_test/cancel")
    assert cancelled.status_code == 200, cancelled.text
    body = cancelled.json()
    assert body["status"] == "cancelled"
    assert body["cancel_requested"] is True

    timeline = agent_client.get(f"/api/v1/tasks/{task_id}/timeline").json()
    assert any(e["type"] == "job.cancelled" for e in timeline["events"])


def test_cancel_terminal_job_rejected(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create_task(agent_client)
    _upload(agent_client, task_id, build_bad_thesis(tmp_path / "bad.docx"), None)
    _confirm_rules(agent_client, task_id, None)
    job = _submit(agent_client, task_id, "audit", {}, None)
    _wait_job(agent_client, job["id"])
    rejected = agent_client.post(f"/api/v1/jobs/{job['id']}/cancel")
    assert rejected.status_code == 409
    assert rejected.json()["error"]["code"] == "job_not_cancellable"


def test_unknown_job_kind_rejected(agent_client: TestClient) -> None:
    task_id = _create_task(agent_client)
    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/jobs", json={"kind": "bogus", "payload": {}}
    )
    assert response.status_code == 422  # Literal 校验拦截未知 kind


def test_prod_changeset_apply_job_awaits_review(settings_factory: Any, tmp_path: Path) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers)
        _upload(client, task_id, build_bad_thesis(tmp_path / "bad.docx"), headers)
        _confirm_rules(client, task_id, headers)
        created = client.post(
            f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"}, headers=headers
        )
        assert created.status_code == 201, created.text
        changeset_id = created.json()["id"]

        job = _submit(client, task_id, "changeset_apply", {"changeset_id": changeset_id}, headers)
        final = _wait_job(client, job["id"], headers)
        assert final["status"] == "awaiting_review", final
        assert final["result"]["confirmation_id"]
        assert final["result"]["reason"] == "changeset_review_required"

        # 生成了绑定该 changeset 的 changeset_review 审批单，等待人工批准。
        with _state(client).session_factory() as session:
            store = TaskStore(session)
            confirmation = store.require_confirmation(task_id, final["result"]["confirmation_id"])
            assert confirmation.kind == "changeset_review"
            assert confirmation.status == "pending"
            assert confirmation.payload is not None
            assert confirmation.payload["changeset_id"] == changeset_id


def test_render_jobs_use_isolated_concurrency_slot(
    agent_client: TestClient, monkeypatch: Any
) -> None:
    """M4-C：渲染类重作业跑独立线程池 + 独立信号量（默认 1），不挤占 audit 主线程池。"""
    from app.services import jobs as jobs_module

    task_id = _create_task(agent_client)
    runner = _state(agent_client).job_runner
    assert runner.render_max_concurrency == 1
    assert runner._render_executor._max_workers == 1

    lock = threading.Lock()
    state = {"active": 0, "max_active": 0}
    started = threading.Event()
    gate = threading.Event()

    def fake_render(ctx: Any, deps: Any, task: str, payload: dict) -> dict:
        with lock:
            state["active"] += 1
            state["max_active"] = max(state["max_active"], state["active"])
        try:
            started.set()
            # 阻塞直到测试确认 audit 已完成且同步渲染名额被挡住。
            assert gate.wait(timeout=5.0), "测试闸门未被放行"
            ctx.report(80, "rendering", "fake render done")
            return {"ok": True, "changeset_id": payload.get("changeset_id")}
        finally:
            with lock:
                state["active"] -= 1

    def fake_audit(ctx: Any, deps: Any, task: str, payload: dict) -> dict:
        return {"ok": True}

    monkeypatch.setitem(jobs_module.EXECUTORS, "changeset_render", fake_render)
    monkeypatch.setitem(jobs_module.EXECUTORS, "audit", fake_audit)

    first = _submit(agent_client, task_id, "changeset_render", {"changeset_id": "cs-first"}, None)
    second = _submit(agent_client, task_id, "changeset_render", {"changeset_id": "cs-second"}, None)
    assert started.wait(timeout=5.0), "首个渲染作业未启动"
    # 两个渲染作业排队：渲染池并发为 1，第二个尚未进入执行器。
    assert state["active"] == 1

    # 渲染作业被闸门卡住期间，audit 作业仍能在主线程池立即完成。
    audit = _submit(agent_client, task_id, "audit", {}, None)
    audit_final = _wait_job(agent_client, audit["id"], timeout=5.0)
    assert audit_final["status"] == "succeeded", audit_final
    assert state["active"] == 1

    # 同步视觉对比走同一渲染信号量：渲染作业占着名额时需等待。
    slot_acquired = threading.Event()

    def acquire_slot() -> None:
        with runner.render_slot():
            slot_acquired.set()

    worker = threading.Thread(target=acquire_slot, daemon=True)
    worker.start()
    try:
        time.sleep(0.05)
        assert not slot_acquired.is_set(), "同步渲染不应绕过渲染并发信号量"
    finally:
        gate.set()
        worker.join(timeout=5.0)
    assert slot_acquired.is_set()

    first_final = _wait_job(agent_client, first["id"], timeout=5.0)
    second_final = _wait_job(agent_client, second["id"], timeout=5.0)
    assert first_final["status"] == "succeeded", first_final
    assert second_final["status"] == "succeeded", second_final
    assert state["max_active"] == 1
