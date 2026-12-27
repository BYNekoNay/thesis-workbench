"""M2-B 统一 ChangeSet 集成测试：全链路、子集勾选、基线漂移、幂等、风控与旧端点兼容。"""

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

DEPRECATED_OPERATIONS = [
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


def test_prod_fixes_require_changeset_review_and_apply_via_changeset(
    settings_factory: Any, tmp_path: Path
) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    app, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers)
        source = tmp_path / "structure.docx"
        from docx import Document

        document = Document()
        document.add_heading("第一章 绪论", level=1)
        document.add_paragraph("正文第一段。")
        document.add_heading("1.1研究背景", level=2)
        document.add_heading("", level=1)
        document.save(str(source))
        _upload_thesis(client, task_id, source, headers)

        blocked = client.post(
            f"/api/v1/tasks/{task_id}/fixes/structure",
            json={"apply": True},
            headers=headers,
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "changeset_review_required"
        details = blocked.json()["error"]["details"]
        changeset_id = details["changeset_id"]
        confirmation_id = details["confirmation_id"]

        changeset = client.get(f"/api/v1/changesets/{changeset_id}", headers=headers).json()
        assert changeset["status"] == "pending_review"
        assert changeset["kind"] == "edit"
        assert changeset["items"], "必须完整落库 changeset_items"
        assert blocked.headers.get("Deprecation") == "true"

        confirmation = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        pending = next(
            item for item in confirmation["confirmations"] if item["id"] == confirmation_id
        )
        assert pending["kind"] == "changeset_review"
        assert pending["payload"]["changeset_id"] == changeset_id

        with app.state.session_factory() as session:
            rows = session.query(ChangeSetRow).filter_by(task_id=task_id).all()
            assert len(rows) == 1
            assert rows[0].id == changeset_id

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


def test_prod_typography_requires_changeset_review(settings_factory: Any, tmp_path: Path) -> None:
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
        confirmed = client.post(f"/api/v1/tasks/{task_id}/rules/confirm", headers=headers)
        assert confirmed.status_code == 200, confirmed.text

        blocked = client.post(
            f"/api/v1/tasks/{task_id}/fixes/typography",
            json={"apply": True},
            headers=headers,
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "changeset_review_required"
        details = blocked.json()["error"]["details"]
        changeset = client.get(
            f"/api/v1/changesets/{details['changeset_id']}", headers=headers
        ).json()
        assert changeset["kind"] == "layout"
        assert changeset["status"] == "pending_review"
        assert changeset["items"]
        assert any(item["locator"] for item in changeset["items"])


def test_prod_auto_apply_consumes_bound_changeset_review(
    settings_factory: Any, tmp_path: Path
) -> None:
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

        blocked = client.post(
            f"/api/v1/tasks/{task_id}/auto-apply",
            json={"enabled": True},
            headers=headers,
        )
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "changeset_review_required"
        detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert detail["task"]["auto_apply_edits"] is False
        details = blocked.json()["error"]["details"]
        changeset_id = details["changeset_id"]
        confirmation_id = details["confirmation_id"]

        requested = client.post(
            f"/api/v1/tasks/{task_id}/edits/request-confirmation", headers=headers
        )
        assert requested.status_code == 200, requested.text
        assert requested.json()["id"] == confirmation_id
        assert requested.headers.get("Deprecation") == "true"

        _approve_confirmation(client, task_id, confirmation_id, headers=headers)
        enabled = client.post(
            f"/api/v1/tasks/{task_id}/auto-apply",
            json={"enabled": True},
            headers=headers,
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["auto_apply_edits"] is True
        assert enabled.json()["actions"]
        applied = client.get(f"/api/v1/changesets/{changeset_id}", headers=headers).json()
        assert applied["status"] == "applied"
        assert applied["applied_artifact_id"]


# ------------------------------------------------------------------ 19 个旧写端点兼容


def test_19_deprecated_endpoints_return_header_and_keep_dto(
    agent_client: TestClient, tmp_path: Path
) -> None:
    # ---- patch 6 端点 ----
    patch_task = _create_task(agent_client)
    _upload_thesis(agent_client, patch_task, build_bad_thesis(tmp_path / "bad-thesis.docx"))
    _confirm_rules(agent_client, patch_task)
    created_plan = agent_client.post(f"/api/v1/tasks/{patch_task}/patch-plans", json={})
    assert created_plan.status_code == 201, created_plan.text
    assert created_plan.headers.get("Deprecation") == "true"
    plan = created_plan.json()
    assert {
        "id",
        "task_id",
        "status",
        "base_artifact_id",
        "base_sha256",
        "operations",
        "skipped",
        "applied_artifact_id",
        "created_at",
        "confirmed_at",
    } <= set(plan)
    plan_id = plan["id"]

    fetched_plan = agent_client.get(f"/api/v1/patch-plans/{plan_id}")
    assert fetched_plan.status_code == 200 and fetched_plan.headers.get("Deprecation") == "true"
    assert set(fetched_plan.json()) == set(plan)

    confirmed_plan = agent_client.post(f"/api/v1/patch-plans/{plan_id}/confirm")
    assert confirmed_plan.status_code == 200, confirmed_plan.text
    assert confirmed_plan.headers.get("Deprecation") == "true"
    approval = confirmed_plan.json()
    assert set(approval) == {"plan", "confirmation_id", "confirmation_status"}
    assert approval["confirmation_status"] == "pending"
    _approve_confirmation(agent_client, patch_task, approval["confirmation_id"])

    applied_plan = agent_client.post(f"/api/v1/patch-plans/{plan_id}/apply")
    assert applied_plan.status_code == 200, applied_plan.text
    assert applied_plan.headers.get("Deprecation") == "true"
    applied_body = applied_plan.json()
    assert set(applied_body) == {"plan", "artifact", "changes", "artifact_sha256"}
    assert applied_body["plan"]["status"] == "applied"
    assert applied_body["artifact"]["kind"] == "patched_docx"

    verified_plan = agent_client.post(f"/api/v1/patch-plans/{plan_id}/verify")
    assert verified_plan.status_code == 200, verified_plan.text
    assert verified_plan.headers.get("Deprecation") == "true"
    assert set(verified_plan.json()) == {
        "plan_id",
        "resolved",
        "remaining",
        "needs_review",
        "counts",
        "checksum",
    }

    rendered_plan = agent_client.post(f"/api/v1/patch-plans/{plan_id}/render")
    assert rendered_plan.headers.get("Deprecation") == "true"
    if rendered_plan.status_code == 200:
        assert set(rendered_plan.json()) == {"artifact", "page_count"}
    else:
        assert rendered_plan.status_code == 409
        assert rendered_plan.json()["error"]["code"] == "render_unavailable"

    # ---- suggestion_plans 4 端点 + suggestions/apply ----
    suggestion_task = _create_task(agent_client)
    _upload_thesis(
        agent_client,
        suggestion_task,
        build_complex_thesis(tmp_path / "suggestion-thesis.docx"),
    )
    slices = _paragraphs(agent_client, suggestion_task)
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        suggestion = store.save_suggestion(
            task_id=suggestion_task,
            paragraph_node_id=slices[0].id,
            locator=slices[0].locator,
            original=slices[0].text,
            suggested=slices[0].text + "（旧端点润色）",
            reason="legacy endpoint test",
            risk="low",
            violations=[],
            diff=[],
        )
        store.decide_suggestion(suggestion.id, decision="accepted")
        session.commit()

    created_splan = agent_client.post(f"/api/v1/tasks/{suggestion_task}/suggestion-plans")
    assert created_splan.status_code == 201, created_splan.text
    assert created_splan.headers.get("Deprecation") == "true"
    splan = created_splan.json()
    assert set(splan) == {
        "id",
        "task_id",
        "status",
        "base_artifact_id",
        "base_sha256",
        "suggestion_ids",
        "operations",
        "skipped",
        "applied_artifact_id",
        "created_at",
        "confirmed_at",
        "applied_at",
    }
    splan_id = splan["id"]

    got_splan = agent_client.get(f"/api/v1/suggestion-plans/{splan_id}")
    assert got_splan.status_code == 200 and got_splan.headers.get("Deprecation") == "true"

    confirmed_splan = agent_client.post(f"/api/v1/suggestion-plans/{splan_id}/confirm")
    assert confirmed_splan.status_code == 200, confirmed_splan.text
    assert confirmed_splan.headers.get("Deprecation") == "true"
    assert confirmed_splan.json()["status"] == "confirmed"

    applied_splan = agent_client.post(f"/api/v1/suggestion-plans/{splan_id}/apply")
    assert applied_splan.status_code == 200, applied_splan.text
    assert applied_splan.headers.get("Deprecation") == "true"
    assert set(applied_splan.json()) == {"plan", "artifact", "changes", "reused"}
    assert applied_splan.json()["artifact"]["kind"] == "rewritten_docx"

    # suggestions/apply + request-apply-approval 在独立任务上走新绑定审批。
    apply_task = _create_task(agent_client)
    _upload_thesis(agent_client, apply_task, build_complex_thesis(tmp_path / "apply-thesis.docx"))
    apply_slices = _paragraphs(agent_client, apply_task)
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        suggestion_row = store.save_suggestion(
            task_id=apply_task,
            paragraph_node_id=apply_slices[0].id,
            locator=apply_slices[0].locator,
            original=apply_slices[0].text,
            suggested=apply_slices[0].text + "（旧接口应用）",
            reason="legacy apply test",
            risk="low",
            violations=[],
            diff=[],
        )
        store.decide_suggestion(suggestion_row.id, decision="accepted")
        session.commit()

    requested = agent_client.post(f"/api/v1/tasks/{apply_task}/suggestions/request-apply-approval")
    assert requested.status_code == 200, requested.text
    assert requested.headers.get("Deprecation") == "true"
    apply_confirmation = requested.json()
    assert apply_confirmation["kind"] == "changeset_review"
    assert set(apply_confirmation) >= {
        "id",
        "kind",
        "status",
        "title",
        "summary",
        "items",
        "payload",
    }
    _approve_confirmation(agent_client, apply_task, apply_confirmation["id"])
    applied_suggestions = agent_client.post(f"/api/v1/tasks/{apply_task}/suggestions/apply")
    assert applied_suggestions.status_code == 200, applied_suggestions.text
    assert applied_suggestions.headers.get("Deprecation") == "true"
    assert set(applied_suggestions.json()) == {
        "task_id",
        "artifact",
        "changes",
        "applied_suggestion_ids",
        "skipped",
        "reused",
    }

    # ---- edits 3 端点 ----
    edit_task = _create_task(agent_client)
    _upload_thesis(agent_client, edit_task, build_complex_thesis(tmp_path / "edit-thesis.docx"))
    edit_slices = _paragraphs(agent_client, edit_task)
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        accepted_edit = store.save_edit(
            task_id=edit_task,
            paragraph_node_id=edit_slices[0].id,
            locator=edit_slices[0].locator,
            original=edit_slices[0].text,
            suggested=edit_slices[0].text + "（已接受）",
            reason="edit accepted",
        )
        store.decide_edit(accepted_edit.id, decision="accepted")
        store.save_edit(
            task_id=edit_task,
            paragraph_node_id=edit_slices[1].id,
            locator=edit_slices[1].locator,
            original=edit_slices[1].text,
            suggested=edit_slices[1].text + "（待确认）",
            reason="edit pending",
        )
        session.commit()

    applied_edits = agent_client.post(f"/api/v1/tasks/{edit_task}/edits/apply")
    assert applied_edits.status_code == 200, applied_edits.text
    assert applied_edits.headers.get("Deprecation") == "true"
    assert set(applied_edits.json()) == {
        "task_id",
        "artifact",
        "changes",
        "applied_edit_ids",
        "skipped",
        "reused",
        "applied_locators",
    }
    assert applied_edits.json()["artifact"]["kind"] == "edited_docx"

    requested_edit = agent_client.post(f"/api/v1/tasks/{edit_task}/edits/request-confirmation")
    assert requested_edit.status_code == 200, requested_edit.text
    assert requested_edit.headers.get("Deprecation") == "true"
    assert requested_edit.json()["kind"] == "changeset_review"
    assert requested_edit.json()["payload"]["changeset_id"]

    pending_applied = agent_client.post(f"/api/v1/tasks/{edit_task}/edits/apply-pending")
    assert pending_applied.status_code == 200, pending_applied.text
    assert pending_applied.headers.get("Deprecation") == "true"
    assert pending_applied.json()["applied_edit_ids"]

    # ---- fixes 4 端点 ----
    fixes_task = _create_task(agent_client)
    _upload_thesis(agent_client, fixes_task, build_bad_thesis(tmp_path / "fixes-thesis.docx"))
    _confirm_rules(agent_client, fixes_task)

    fixes_structure = agent_client.post(
        f"/api/v1/tasks/{fixes_task}/fixes/structure", json={"apply": True}
    )
    assert fixes_structure.status_code == 200, fixes_structure.text
    assert fixes_structure.headers.get("Deprecation") == "true"
    assert set(fixes_structure.json()) == {
        "task_id",
        "created",
        "applied",
        "edits",
        "needs_review",
        "duplicates",
        "dangling",
        "artifact",
        "skipped",
        "error",
    }

    fixes_numbering = agent_client.post(
        f"/api/v1/tasks/{fixes_task}/fixes/numbering", json={"apply": True}
    )
    assert fixes_numbering.status_code == 200, fixes_numbering.text
    assert fixes_numbering.headers.get("Deprecation") == "true"

    fixes_typography = agent_client.post(
        f"/api/v1/tasks/{fixes_task}/fixes/typography", json={"apply": True}
    )
    assert fixes_typography.status_code == 200, fixes_typography.text
    assert fixes_typography.headers.get("Deprecation") == "true"
    assert set(fixes_typography.json()) == {
        "task_id",
        "created",
        "applied",
        "artifact",
        "changes",
        "op_counts",
        "skipped",
        "audit_before",
        "reused",
        "error",
    }

    fixes_run = agent_client.post(
        f"/api/v1/tasks/{fixes_task}/fixes/run",
        json={"categories": ["structure", "numbering", "typography"], "apply": True},
    )
    assert fixes_run.status_code == 200, fixes_run.text
    assert fixes_run.headers.get("Deprecation") == "true"
    assert set(fixes_run.json()) == {"task_id", "report"}

    # local/test 的 /fixes/* 直通必须完整落库 changesets + changeset_items 审计记录。
    with _state(agent_client).session_factory() as session:
        assert session.query(ChangeSetRow).filter_by(task_id=fixes_task).count() >= 1


def test_openapi_marks_19_deprecated_and_7_changeset_operations() -> None:
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[2] / "packages" / "contracts" / "openapi.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    paths = schema["paths"]
    for method, template in DEPRECATED_OPERATIONS:
        operation = paths[template][method]
        assert operation.get("deprecated") is True, f"{method} {template} 未标 deprecated"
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
