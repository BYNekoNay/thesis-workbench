"""M4-A 统一 ChangeSet 集成测试：全链路、子集勾选、基线漂移、幂等、风控与旧端点下线。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.agent import ArtifactRow, ChangeSetRow, ConfirmationRow, EditRow
from app.persistence.store import TaskStore
from document_ir import DocumentIR
from rule_engine.rewrite import ParagraphSlice, select_paragraphs
from tests.fixtures.docx_files import build_bad_thesis, build_complex_thesis
from tests.support import build_app, grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# M4-A 已彻底下线的 19 个旧写端点（路由不再注册，请求应返回 404/405）。
RETIRED_OPERATIONS = [
    ("post", "/api/v1/tasks/{task_id}/patch-plans"),
    ("get", "/api/v1/patch-plans/{plan_id}"),
    ("post", "/api/v1/patch-plans/{plan_id}/confirm"),
    ("post", "/api/v1/patch-plans/{plan_id}/apply"),
    ("post", "/api/v1/patch-plans/{plan_id}/verify"),
    ("post", "/api/v1/patch-plans/{plan_id}/render"),
    ("post", "/api/v1/tasks/{task_id}/suggestion-plans"),
    ("get", "/api/v1/suggestion-plans/{plan_id}"),
    ("post", "/api/v1/suggestion-plans/{plan_id}/confirm"),
    ("post", "/api/v1/suggestion-plans/{plan_id}/apply"),
    ("post", "/api/v1/tasks/{task_id}/suggestions/apply"),
    ("post", "/api/v1/tasks/{task_id}/suggestions/request-apply-approval"),
    ("post", "/api/v1/tasks/{task_id}/edits/apply"),
    ("post", "/api/v1/tasks/{task_id}/edits/apply-pending"),
    ("post", "/api/v1/tasks/{task_id}/edits/request-confirmation"),
    ("post", "/api/v1/tasks/{task_id}/fixes/structure"),
    ("post", "/api/v1/tasks/{task_id}/fixes/numbering"),
    ("post", "/api/v1/tasks/{task_id}/fixes/typography"),
    ("post", "/api/v1/tasks/{task_id}/fixes/run"),
]

NEW_OPERATIONS = [
    ("post", "/api/v1/tasks/{task_id}/changesets"),
    ("get", "/api/v1/changesets/{changeset_id}"),
    ("patch", "/api/v1/changesets/{changeset_id}/items"),
    ("post", "/api/v1/changesets/{changeset_id}/confirm"),
    ("post", "/api/v1/changesets/{changeset_id}/apply"),
    ("post", "/api/v1/changesets/{changeset_id}/verify"),
    ("post", "/api/v1/changesets/{changeset_id}/render"),
    ("post", "/api/v1/changesets/{changeset_id}/visual-diff"),
    ("get", "/api/v1/changesets/{changeset_id}/visual-diff/images/{image_id}"),
]


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _create_task(client: TestClient, headers: dict[str, str] | None = None) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "M2-B ChangeSet"}, headers=headers)
    assert response.status_code == 201, response.text
    return str(response.json()["task"]["id"])


def _upload_thesis(
    client: TestClient, task_id: str, path: Path, headers: dict[str, str] | None = None
) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
            headers=headers,
        )
    assert response.status_code == 201, response.text
    return cast(dict[str, Any], response.json())


def _paragraphs(client: TestClient, task_id: str) -> list[ParagraphSlice]:
    with _state(client).session_factory() as session:
        rows = TaskStore(session).artifacts(task_id)
        ir_row = next(row for row in reversed(rows) if row.kind == "document_ir")
        ir = DocumentIR.from_dict(ir_row.content)
    return select_paragraphs(ir, max_paragraphs=10, min_chars=5)


def _confirm_rules(client: TestClient, task_id: str) -> None:
    seeded = client.post(
        f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "panzhihua_thesis"}
    )
    assert seeded.status_code == 200, seeded.text
    grant_approval(client, task_id, "rule_batch")
    confirmed = client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert confirmed.status_code == 200, confirmed.text


def _approve_confirmation(
    client: TestClient,
    task_id: str,
    confirmation_id: str,
    *,
    headers: dict[str, str] | None = None,
) -> None:
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
        headers=headers,
    )
    assert approved.status_code == 200, approved.text


def _manual_body(
    slices: list[ParagraphSlice],
    indices: list[int],
    *,
    headers: dict[str, str] | None = None,
    client: TestClient | None = None,
) -> dict[str, Any]:
    items = []
    for index in indices:
        item = slices[index]
        items.append(
            {
                "locator": item.locator,
                "node_id": item.id,
                "operation": "rewrite_paragraph",
                "before": item.text,
                "after": item.text + f"（M2B-{index}）",
                "reason": "manual rewrite",
                "source": "manual",
                "source_ref": f"manual:{index}",
                "risk": "low",
                "status": "accepted",
            }
        )
    return {"kind": "mixed", "title": "手动变更集", "items": items}


# ------------------------------------------------------------------ 全链路


def test_changeset_full_chain_and_idempotent_apply(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create_task(agent_client)
    _upload_thesis(agent_client, task_id, build_complex_thesis(tmp_path / "thesis.docx"))
    slices = _paragraphs(agent_client, task_id)
    assert slices
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/changesets",
        json=_manual_body(slices, [0]),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    changeset_id = body["id"]
    assert body["status"] == "draft"
    assert body["kind"] == "mixed"
    assert len(body["items"]) == 1
    item_id = body["items"][0]["id"]

    confirmed = agent_client.post(f"/api/v1/changesets/{changeset_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    confirm_body = confirmed.json()
    assert confirm_body["changeset"]["status"] == "pending_review"
    confirmation_id = confirm_body["confirmation_id"]
    assert confirm_body["confirmation_status"] == "pending"

    task_detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    confirmation = next(
        item for item in task_detail["confirmations"] if item["id"] == confirmation_id
    )
    assert confirmation["kind"] == "changeset_review"
    assert confirmation["payload"]["changeset_id"] == changeset_id

    _approve_confirmation(agent_client, task_id, confirmation_id)
    fetched = agent_client.get(f"/api/v1/changesets/{changeset_id}").json()
    assert fetched["status"] == "approved"
    assert fetched["approval_id"] == confirmation_id

    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert applied.status_code == 200, applied.text
    apply_body = applied.json()
    artifact_id = apply_body["artifact"]["id"]
    assert apply_body["changeset"]["status"] == "applied"
    assert apply_body["changeset"]["applied_artifact_id"] == artifact_id
    assert apply_body["reused"] is False
    assert apply_body["changes"] and apply_body["changes"][0]["new"] == slices[0].text + "（M2B-0）"
    assert apply_body["applied_item_ids"] == [item_id]
    assert apply_body["changeset"]["items"][0]["status"] == "applied"

    task_after = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert task_after["task"]["active_artifact_id"] == artifact_id
    with _state(agent_client).session_factory() as session:
        row = session.get(ConfirmationRow, confirmation_id)
        assert row is not None and row.consumed_at is not None

    # 重复 apply 必须幂等返回同一 Artifact，不能再消费或新建副本。
    reopened = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["reused"] is True
    assert reopened.json()["artifact"]["id"] == artifact_id
    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    assert sum(1 for item in artifacts if item["id"] == artifact_id) == 1
    assert sum(1 for item in artifacts if item["kind"] == "patched_docx") == 1


def test_changeset_selective_subset_apply(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create_task(agent_client)
    _upload_thesis(agent_client, task_id, build_complex_thesis(tmp_path / "thesis.docx"))
    slices = _paragraphs(agent_client, task_id)
    assert len(slices) >= 2
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/changesets",
        json=_manual_body(slices, [0, 1]),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    changeset_id = body["id"]
    first, second = body["items"][0], body["items"][1]

    patched = agent_client.patch(
        f"/api/v1/changesets/{changeset_id}/items",
        json={"selected_item_ids": [first["id"]]},
    )
    assert patched.status_code == 200, patched.text
    statuses = {item["id"]: item["status"] for item in patched.json()["items"]}
    assert statuses[first["id"]] == "accepted"
    assert statuses[second["id"]] == "proposed"

    confirmed = agent_client.post(f"/api/v1/changesets/{changeset_id}/confirm").json()
    _approve_confirmation(agent_client, task_id, confirmed["confirmation_id"])
    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["applied_item_ids"] == [first["id"]]
    assert len(result["changes"]) == 1
    assert result["changes"][0]["new"] == slices[0].text + "（M2B-0）"
    statuses_after = {item["id"]: item["status"] for item in result["changeset"]["items"]}
    assert statuses_after[first["id"]] == "applied"
    assert statuses_after[second["id"]] == "proposed"

    preview = agent_client.get(
        f"/api/v1/tasks/{task_id}/artifacts/{result['artifact']['id']}/preview"
    ).json()
    texts = {block.get("locator"): block.get("text") for block in preview["blocks"]}
    assert texts[slices[0].locator] == slices[0].text + "（M2B-0）"
    assert texts[slices[1].locator] == slices[1].text


def test_changeset_base_drift_returns_409_and_marks_stale(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create_task(agent_client)
    uploaded = _upload_thesis(agent_client, task_id, build_complex_thesis(tmp_path / "thesis.docx"))
    slices = _paragraphs(agent_client, task_id)
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/changesets", json=_manual_body(slices, [0])
    ).json()
    changeset_id = created["id"]
    confirmed = agent_client.post(f"/api/v1/changesets/{changeset_id}/confirm").json()
    _approve_confirmation(agent_client, task_id, confirmed["confirmation_id"])

    with _state(agent_client).session_factory() as session:
        artifact = session.get(ArtifactRow, uploaded["id"])
        assert artifact is not None
        artifact.sha256 = "0" * 64
        session.commit()

    stale = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert stale.status_code == 409, stale.text
    assert stale.json()["error"]["code"] == "changeset_base_stale"
    fetched = agent_client.get(f"/api/v1/changesets/{changeset_id}").json()
    assert fetched["status"] == "stale"
    again = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "changeset_base_stale"


def test_old_unbound_confirmations_and_mismatched_binding_do_not_unlock_changeset(
    settings_factory: Any, tmp_path: Path
) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers)
        _upload_thesis(client, task_id, build_complex_thesis(tmp_path / "thesis.docx"), headers)
        slices = _paragraphs(client, task_id)
        first = client.post(
            f"/api/v1/tasks/{task_id}/changesets",
            json=_manual_body(slices, [0]),
            headers=headers,
        ).json()
        second = client.post(
            f"/api/v1/tasks/{task_id}/changesets",
            json=_manual_body(slices, [1]),
            headers=headers,
        ).json()

        # 旧未绑定 suggestion_review / edit_batch 不得放行新 ChangeSet。
        grant_approval(client, task_id, "suggestion_review")
        grant_approval(client, task_id, "edit_batch")
        blocked = client.post(f"/api/v1/changesets/{first['id']}/apply", headers=headers)
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "changeset_review_required"

        # 绑定到另一个 changeset 的 changeset_review 也不得张冠李戴。
        grant_approval(client, task_id, "changeset_review", payload={"changeset_id": second["id"]})
        mismatched = client.post(f"/api/v1/changesets/{first['id']}/apply", headers=headers)
        assert mismatched.status_code == 409
        assert mismatched.json()["error"]["code"] == "changeset_review_required"


# ------------------------------------------------------------------ 非 local/test 风控


def test_prod_edit_changeset_requires_review_and_applies_via_changeset(
    settings_factory: Any, tmp_path: Path
) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    app, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers)
        _upload_thesis(client, task_id, build_complex_thesis(tmp_path / "thesis.docx"), headers)
        slices = _paragraphs(client, task_id)
        with _state(client).session_factory() as session:
            store = TaskStore(session)
            edit = store.save_edit(
                task_id=task_id,
                paragraph_node_id=slices[0].id,
                locator=slices[0].locator,
                original=slices[0].text,
                suggested=slices[0].text + "（风控修改）",
                reason="prod edit test",
            )
            store.decide_edit(edit.id, decision="accepted")
            session.commit()

        created = client.post(
            f"/api/v1/tasks/{task_id}/changesets",
            json={"kind": "edit", "title": "批量应用修改提案"},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        changeset_id = created.json()["id"]
        assert created.json()["kind"] == "edit"
        assert created.json()["items"], "必须完整落库 changeset_items"

        blocked = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "changeset_review_required"

        confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm", headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        confirmation_id = confirmed.json()["confirmation_id"]
        assert confirmed.json()["changeset"]["status"] == "pending_review"
        detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        pending = next(item for item in detail["confirmations"] if item["id"] == confirmation_id)
        assert pending["kind"] == "changeset_review"
        assert pending["payload"]["changeset_id"] == changeset_id

        with app.state.session_factory() as session:
            rows = session.query(ChangeSetRow).filter_by(task_id=task_id).all()
            assert len(rows) == 1 and rows[0].id == changeset_id

        _approve_confirmation(client, task_id, confirmation_id, headers=headers)
        applied = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
        assert applied.status_code == 200, applied.text
        result = applied.json()
        assert result["changeset"]["status"] == "applied"
        assert result["artifact"]["kind"] == "edited_docx"
        assert result["changeset"]["approval_id"] == confirmation_id
        with app.state.session_factory() as session:
            edits = session.query(EditRow).filter_by(task_id=task_id).all()
            assert edits and all(edit.status == "applied" for edit in edits)


def test_prod_layout_changeset_requires_changeset_review(
    settings_factory: Any, tmp_path: Path
) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers)
        _upload_thesis(client, task_id, build_bad_thesis(tmp_path / "typo-thesis.docx"), headers)
        grant_approval(client, task_id, "rule_batch")
        seeded = client.post(
            f"/api/v1/tasks/{task_id}/rules/school",
            json={"preset": "panzhihua_thesis"},
            headers=headers,
        )
        assert seeded.status_code == 200, seeded.text
        grant_approval(client, task_id, "rule_batch")
        confirmed_rules = client.post(f"/api/v1/tasks/{task_id}/rules/confirm", headers=headers)
        assert confirmed_rules.status_code == 200, confirmed_rules.text

        created = client.post(
            f"/api/v1/tasks/{task_id}/changesets",
            json={"kind": "layout", "title": "排版修复草稿"},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        changeset_id = created.json()["id"]
        assert created.json()["kind"] == "layout"
        assert created.json()["items"]

        blocked = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "changeset_review_required"

        confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm", headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        changeset = client.get(f"/api/v1/changesets/{changeset_id}", headers=headers).json()
        assert changeset["kind"] == "layout"
        assert changeset["status"] == "pending_review"
        assert any(item["locator"] for item in changeset["items"])


def test_prod_auto_apply_is_preference_toggle_only(settings_factory: Any, tmp_path: Path) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers)
        _upload_thesis(client, task_id, build_complex_thesis(tmp_path / "thesis.docx"), headers)
        slices = _paragraphs(client, task_id)
        with _state(client).session_factory() as session:
            TaskStore(session).save_edit(
                task_id=task_id,
                paragraph_node_id=slices[0].id,
                locator=slices[0].locator,
                original=slices[0].text,
                suggested=slices[0].text + "（自动应用）",
                reason="auto apply test",
            )
            session.commit()

        # M4-A：auto-apply 仅是偏好开关，不再直接写文档，也不需要审批。
        enabled = client.post(
            f"/api/v1/tasks/{task_id}/auto-apply",
            json={"enabled": True},
            headers=headers,
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["auto_apply_edits"] is True
        assert enabled.json()["actions"]
        detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert detail["task"]["auto_apply_edits"] is True
        # 偏好开关不产生任何派生副本。
        assert not any(
            item["kind"] in {"edited_docx", "patched_docx", "rewritten_docx"}
            for item in detail["artifacts"]
        )

        disabled = client.post(
            f"/api/v1/tasks/{task_id}/auto-apply",
            json={"enabled": False},
            headers=headers,
        )
        assert disabled.status_code == 200, disabled.text
        assert disabled.json()["auto_apply_edits"] is False


# ------------------------------------------------------------------ 19 个旧写端点已下线


def test_19_retired_endpoints_are_gone(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create_task(agent_client)
    _upload_thesis(agent_client, task_id, build_bad_thesis(tmp_path / "bad-thesis.docx"))
    _confirm_rules(agent_client, task_id)
    for method, template in RETIRED_OPERATIONS:
        url = template.format(task_id=task_id, plan_id="plan-x", changeset_id="cs-x")
        response = agent_client.request(method.upper(), url, json={})
        assert response.status_code in {404, 405}, (
            f"{method} {url} 应已下线，实际 {response.status_code}"
        )
        assert response.headers.get("Deprecation") is None


def test_openapi_has_zero_deprecated_and_7_changeset_operations() -> None:
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "packages" / "contracts" / "openapi.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    paths = schema["paths"]
    deprecated = [
        (method, template)
        for template, item in paths.items()
        for method, operation in item.items()
        if method in {"get", "post", "put", "patch", "delete"} and operation.get("deprecated")
    ]
    assert deprecated == [], f"仍有 deprecated 操作：{deprecated}"
    for method, template in RETIRED_OPERATIONS:
        assert template not in paths or method not in paths[template], (
            f"{method} {template} 不应再出现在 OpenAPI"
        )
    for method, template in NEW_OPERATIONS:
        operation = paths[template][method]
        assert not operation.get("deprecated", False), f"{method} {template} 不应 deprecated"


# ------------------------------------------------------------------ 新端点 verify/render 与草稿类型


def test_changeset_verify_render_and_create_variants(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create_task(agent_client)
    _upload_thesis(agent_client, task_id, build_bad_thesis(tmp_path / "layout-thesis.docx"))
    _confirm_rules(agent_client, task_id)

    layout_created = agent_client.post(
        f"/api/v1/tasks/{task_id}/changesets",
        json={"kind": "layout", "title": "排版修复草稿"},
    )
    assert layout_created.status_code == 201, layout_created.text
    layout = layout_created.json()
    assert layout["status"] == "draft"
    assert layout["kind"] == "layout"
    assert layout["items"]

    # 用确认单审批后应用 layout ChangeSet，再验证 verify / render 端点。
    confirmed = agent_client.post(f"/api/v1/changesets/{layout['id']}/confirm").json()
    _approve_confirmation(agent_client, task_id, confirmed["confirmation_id"])
    applied = agent_client.post(f"/api/v1/changesets/{layout['id']}/apply")
    assert applied.status_code == 200, applied.text

    verified = agent_client.post(f"/api/v1/changesets/{layout['id']}/verify")
    assert verified.status_code == 200, verified.text
    verify_body = verified.json()
    assert verify_body["changeset_id"] == layout["id"]
    assert set(verify_body) == {
        "changeset_id",
        "resolved",
        "remaining",
        "needs_review",
        "counts",
        "checksum",
    }

    rendered = agent_client.post(f"/api/v1/changesets/{layout['id']}/render")
    if rendered.status_code == 200:
        assert set(rendered.json()) == {"changeset_id", "artifact", "page_count"}
    else:
        assert rendered.status_code == 409
        assert rendered.json()["error"]["code"] == "render_unavailable"

    # rewrite 草稿：从已接受建议创建。
    slices = _paragraphs(agent_client, task_id)
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        suggestion = store.save_suggestion(
            task_id=task_id,
            paragraph_node_id=slices[0].id,
            locator=slices[0].locator,
            original=slices[0].text,
            suggested=slices[0].text + "（新接口润色）",
            reason="new changeset rewrite",
            risk="low",
            violations=[],
            diff=[],
        )
        store.decide_suggestion(suggestion.id, decision="accepted")
        session.commit()
    rewrite_created = agent_client.post(
        f"/api/v1/tasks/{task_id}/changesets",
        json={"kind": "rewrite", "suggestion_ids": [suggestion.id]},
    )
    assert rewrite_created.status_code == 201, rewrite_created.text
    rewrite = rewrite_created.json()
    assert rewrite["kind"] == "rewrite"
    assert rewrite["items"] and rewrite["items"][0]["source"] == "suggestion"
    assert set(rewrite["source_refs"].get("suggestion_ids") or []) == {suggestion.id}

    # 草稿未审批时非 local/test 走审批；local/test 在 confirm 前 PATCH 可勾选。
    patched = agent_client.patch(
        f"/api/v1/changesets/{rewrite['id']}/items",
        json={"decisions": [{"item_id": rewrite["items"][0]["id"], "decision": "rejected"}]},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["items"][0]["status"] == "rejected"
    rejected_apply = agent_client.post(f"/api/v1/changesets/{rewrite['id']}/apply")
    assert rejected_apply.status_code == 409
    assert rejected_apply.json()["error"]["code"] == "changeset_no_accepted_items"
