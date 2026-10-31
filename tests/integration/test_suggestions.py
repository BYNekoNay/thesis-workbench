"""润色建议接口：生成、非法输出、违规建议、逐条决策与只读边界。

覆盖 0.5 的四条硬验收：

1. 模型非法 JSON → 502，不落库，原稿（IR Artifact）逐字节不变；
2. 违规建议落库即 ``needs_review``，接受返回 409 ``suggestion_blocked``；
3. 拒绝建议不产生任何派生 Artifact，任务状态也不因建议而变；
4. 同一决议重复提交幂等，冲突决议 409。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.persistence.model_calls import model_calls_for_task
from app.persistence.store import TaskStore
from document_ir import DocumentIR
from model_gateway import MockProvider, ModelGateway
from rule_engine.rewrite import ParagraphSlice, select_paragraphs
from tests.fixtures.docx_files import build_complex_thesis
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ------------------------------------------------------------------ 辅助


def _state(client: TestClient) -> Any:
    """TestClient.app 的类型是 ASGIApp；测试里需要 FastAPI 的 state。"""
    return cast(FastAPI, client.app).state


def _upload_and_parse(client: TestClient, path: Path) -> str:
    task_id = client.post("/api/v1/tasks", json={"goal": "润色论文正文"}).json()["task"]["id"]
    with path.open("rb") as handle:
        uploaded = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text

    plan = client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
    assert plan is not None, "任务创建后应停在计划确认节点"
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    # 生成建议会外发正文；这些用例测的是生成与决策逻辑，前置授权按人已批准处理。
    grant_approval(client, task_id, "rewrite_scope")
    return task_id


def _slices(client: TestClient, task_id: str) -> list[ParagraphSlice]:
    with _state(client).session_factory() as session:
        ir_row = next(
            item
            for item in TaskStore(session).artifacts(task_id)
            if item.kind == "document_ir" and item.name.endswith(".ir.json")
        )
        ir = DocumentIR.from_dict(ir_row.content)
    return select_paragraphs(ir, max_paragraphs=10)


def _use_mock(
    client: TestClient,
    *,
    payload: dict[str, Any] | None = None,
    invalid_json: int = 0,
) -> None:
    """把应用里的网关换成确定性 mock；审计仍写真实数据库。"""
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(payload=payload, invalid_json=invalid_json),
        allow_external=False,
        recorder=state.model_gateway.recorder,
        max_attempts=1,
    )


def _payload(
    paragraph: ParagraphSlice,
    suggested: str,
    *,
    reason: str = "精简表达",
    risk: str = "low",
) -> dict[str, Any]:
    return {
        "suggestions": [
            {
                "paragraph_id": paragraph.id,
                "suggested": suggested,
                "reason": reason,
                "risk": risk,
            }
        ]
    }


def _task_detail(client: TestClient, task_id: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/tasks/{task_id}")
    assert response.status_code == 200, response.text
    return response.json()


def _ir_artifact(client: TestClient, task_id: str) -> dict[str, Any]:
    return next(
        item
        for item in _task_detail(client, task_id)["artifacts"]
        if item["name"].endswith(".ir.json")
    )


def _create(client: TestClient, task_id: str) -> dict[str, Any]:
    response = client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert response.status_code == 201, response.text
    return response.json()


# ------------------------------------------------------------------ 生成


def test_create_suggestions_returns_diff_scope_and_audit(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    slices = _slices(agent_client, task_id)
    target = slices[0]
    _use_mock(agent_client, payload=_payload(target, target.text + "（已校对）"))
    artifacts_before = len(_task_detail(agent_client, task_id)["artifacts"])

    body = _create(agent_client, task_id)

    assert body["pending"] == 1
    assert body["needs_review"] == 0
    assert body["degraded"] is False
    suggestion = body["suggestions"][0]
    assert suggestion["paragraph_node_id"] == target.id
    assert suggestion["locator"] == target.locator
    assert suggestion["original"] == target.text
    assert suggestion["status"] == "pending"
    assert suggestion["violations"] == []
    assert suggestion["diff"], "建议必须带可渲染的 diff"
    assert suggestion["reason"] and suggestion["risk"] == "low"
    assert suggestion["model_provider"] == "mock"
    assert suggestion["model_name"] == "mock-echo-1"

    scope = body["sending_scope"]
    assert scope["purpose"] == "rewrite"
    assert scope["external"] is False
    assert scope["destination"] == "local://mock"
    assert scope["message_count"] == 2
    assert scope["prompt_chars"] > 0
    assert scope["paragraphs"] == [item.locator for item in slices[:5]], (
        "发送范围必须与选中的段落一一对应"
    )
    assert len(scope["paragraphs"]) <= 5

    with _state(agent_client).session_factory() as session:
        calls = model_calls_for_task(session, task_id)
    assert [(call.purpose, call.status) for call in calls] == [("rewrite", "succeeded")]

    listed = agent_client.get(f"/api/v1/tasks/{task_id}/suggestions").json()
    assert [item["id"] for item in listed["suggestions"]] == [suggestion["id"]]
    assert listed["counts"] == {"pending": 1, "needs_review": 0, "accepted": 0, "rejected": 0}

    # 生成只写建议表：不派生产物，也不改原稿。
    assert len(_task_detail(agent_client, task_id)["artifacts"]) == artifacts_before


def test_invalid_model_output_is_502_and_keeps_original(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    ir_before = _ir_artifact(agent_client, task_id)
    _use_mock(agent_client, invalid_json=1)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})

    assert response.status_code == 502, response.text
    assert response.json()["error"]["code"] == "model_invalid_output"

    assert agent_client.get(f"/api/v1/tasks/{task_id}/suggestions").json()["suggestions"] == []
    assert _ir_artifact(agent_client, task_id)["sha256"] == ir_before["sha256"], (
        "模型失败不得改动原稿"
    )

    with _state(agent_client).session_factory() as session:
        calls = model_calls_for_task(session, task_id)
    assert [call.status for call in calls] == ["failed"]
    assert calls[0].error_code == "model_invalid_output"


# ------------------------------------------------------------------ 决策


def test_violating_suggestion_is_blocked_and_reject_creates_no_artifact(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    target = next(item for item in _slices(agent_client, task_id) if "[1]" in item.text)
    _use_mock(
        agent_client,
        payload=_payload(
            target,
            "系统结构清晰，前人研究已经证明，如图 1-1、表 2-3 与式（1-4）所示。",
            reason="改写引用句",
        ),
    )
    detail_before = _task_detail(agent_client, task_id)
    ir_sha_before = _ir_artifact(agent_client, task_id)["sha256"]

    suggestion = _create(agent_client, task_id)["suggestions"][0]
    assert suggestion["status"] == "needs_review"
    assert any(item.startswith("citation:") for item in suggestion["violations"])

    blocked = agent_client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "accepted"},
    )
    assert blocked.status_code == 409
    assert blocked.json()["error"]["code"] == "suggestion_blocked"

    rejected = agent_client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "rejected"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    assert rejected.json()["decided_at"] is not None

    repeated = agent_client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "rejected"},
    )
    assert repeated.status_code == 200
    assert repeated.json()["decided_at"] == rejected.json()["decided_at"]

    detail_after = _task_detail(agent_client, task_id)
    assert len(detail_after["artifacts"]) == len(detail_before["artifacts"]), (
        "拒绝建议不得产生派生 Artifact"
    )
    assert detail_after["task"]["status"] == detail_before["task"]["status"], (
        "建议决策不应改变任务状态"
    )
    assert _ir_artifact(agent_client, task_id)["sha256"] == ir_sha_before, (
        "接受/拒绝建议都不得改动原稿"
    )

    filtered = agent_client.get(
        f"/api/v1/tasks/{task_id}/suggestions", params={"status": "rejected"}
    ).json()
    assert filtered["counts"] == {"pending": 0, "needs_review": 0, "accepted": 0, "rejected": 1}
    assert all(item["status"] == "rejected" for item in filtered["suggestions"])


def test_accepting_clean_suggestion_is_idempotent(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _upload_and_parse(agent_client, build_complex_thesis(tmp_path / "thesis.docx"))
    target = _slices(agent_client, task_id)[0]
    _use_mock(agent_client, payload=_payload(target, target.text + "（已校对）"))
    artifacts_before = len(_task_detail(agent_client, task_id)["artifacts"])

    suggestion = _create(agent_client, task_id)["suggestions"][0]
    accepted = agent_client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "accepted"},
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["status"] == "accepted"

    repeated = agent_client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "accepted"},
    )
    assert repeated.status_code == 200
    assert repeated.json()["decided_at"] == accepted.json()["decided_at"]

    conflicting = agent_client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "rejected"},
    )
    assert conflicting.status_code == 409
    assert conflicting.json()["error"]["code"] == "suggestion_already_decided"

    assert len(_task_detail(agent_client, task_id)["artifacts"]) == artifacts_before
    with _state(agent_client).session_factory() as session:
        assert len(TaskStore(session).suggestions(task_id)) == 1


# ------------------------------------------------------------------ 前置条件


def test_suggestions_require_parsed_thesis(agent_client: TestClient) -> None:
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "润色论文"}).json()["task"]["id"]

    response = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_thesis_artifact"
