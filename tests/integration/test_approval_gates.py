"""确认闸门：没有人工授权时，外发正文与写副本必须被拒绝。

这组用例是守卫的"承重"验证——旧测试为了测业务逻辑都补了前置授权，
如果只看它们全绿，是发现不了守卫失效的。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_gateway import MockProvider, ModelGateway
from tests.fixtures.docx_files import (
    build_bad_thesis,
    build_complex_thesis,
    build_template_docx,
)
from tests.support import build_app, grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _prepare(client: TestClient, tmp_path: Path, builder: Any = build_complex_thesis) -> str:
    """上传模板与论文，一路批准到"规则待确认"：IR 与规则包都已生成，
    但**没有任何安全授权**（rule_batch / rewrite_scope / suggestion_review 全是 pending 或不存在）。
    """
    task_id = client.post("/api/v1/tasks", json={"goal": "闸门测试"}).json()["task"]["id"]
    for path, role in (
        (build_template_docx(tmp_path / "template.docx"), "template"),
        (builder(tmp_path / "thesis.docx"), "thesis"),
    ):
        with path.open("rb") as handle:
            uploaded = client.post(
                f"/api/v1/tasks/{task_id}/artifacts",
                files={"file": (path.name, handle, DOCX_MIME)},
                data={"role": role},
            )
        assert uploaded.status_code == 201, uploaded.text

    for expected in ("task_plan", "inspection_review"):
        pending = client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
        assert pending["kind"] == expected, pending
        approved = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}", json={"decision": "approved"}
        )
        assert approved.status_code == 200, approved.text

    # 现在停在 rule_batch（pending），规则包已生成但仍为 draft。
    return task_id


def _use_mock(client: TestClient) -> None:
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(),
        allow_external=False,
        recorder=state.model_gateway.recorder,
    )


def test_sending_text_requires_rewrite_scope(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：没有发送范围授权时，绝不能把正文发给模型。"""
    task_id = _prepare(agent_client, tmp_path)
    _use_mock(agent_client)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "rewrite_scope_required"


def test_confirming_rules_requires_rule_batch(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：规则包不能不经人确认就被置为 confirmed。"""
    task_id = _prepare(agent_client, tmp_path)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "rule_approval_required"
    # 规则包必须仍是 draft：被拒之后不能出现"其实已经确认了"的副作用
    pack = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert pack["status"] != "confirmed"


def test_applying_copy_requires_changeset_review_in_prod(
    settings_factory: Any, tmp_path: Path
) -> None:
    """承重：生产环境没有 changeset_review 授权时，不能写出派生副本。"""
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    client.headers.update(headers)
    with client:
        task_id = _prepare(client, tmp_path, build_bad_thesis)
        grant_approval(client, task_id, "rule_batch")
        confirmed = client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
        assert confirmed.status_code == 200, confirmed.text

        created = client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
        assert created.status_code == 201, created.text
        changeset_id = created.json()["id"]

        response = client.post(f"/api/v1/changesets/{changeset_id}/apply")

        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "changeset_review_required"
        detail = client.get(f"/api/v1/tasks/{task_id}").json()
        assert not [item for item in detail["artifacts"] if item["origin"] == "derived"]


def test_scope_authorization_is_single_use(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：一次发送授权只能支撑一次外发，第二次必须重新授权。"""
    task_id = _prepare(agent_client, tmp_path)
    _use_mock(agent_client)
    grant_approval(agent_client, task_id, "rewrite_scope")

    first = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert first.status_code == 201, first.text

    second = agent_client.post(f"/api/v1/tasks/{task_id}/suggestions", json={})
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "rewrite_scope_required"


def test_rule_confirmation_is_consumed_once(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    grant_approval(agent_client, task_id, "rule_batch")

    first = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert first.status_code == 200, first.text

    second = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert second.status_code == 409, second.text
    assert second.json()["error"]["code"] == "rule_approval_required"


def test_export_cannot_be_forced_by_a_boolean(agent_client: TestClient, tmp_path: Path) -> None:
    """承重：客户端传 acknowledged_risks=true 不能再绕过人工批准。"""
    task_id = _prepare(agent_client, tmp_path)

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports", json={"acknowledged_risks": True}
    )

    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "export_review_required"


def test_changeset_needs_its_own_bound_approval(settings_factory: Any, tmp_path: Path) -> None:
    """承重：变更集没有绑定自身的授权时不能写副本；通用 rule_batch 授权不能顶替。"""
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    client.headers.update(headers)
    with client:
        task_id = _prepare(client, tmp_path, build_bad_thesis)
        # 批准规则，让审计真正跑出来——否则创建变更集本身就会因缺少审计而失败。
        pending = client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
        assert pending["kind"] == "rule_batch", pending
        approved = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
            json={"decision": "approved"},
        )
        assert approved.status_code == 200, approved.text

        created = client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
        assert created.status_code == 201, created.text
        changeset_id = created.json()["id"]

        # 即便另有一张已批准的 rule_batch 授权，也不能用于应用这张变更集。
        grant_approval(client, task_id, "rule_batch")
        response = client.post(f"/api/v1/changesets/{changeset_id}/apply")

        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "changeset_review_required"
