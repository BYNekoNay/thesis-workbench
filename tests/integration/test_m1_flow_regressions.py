"""M1 止血集成回归：IR 命名、迁移、编辑/润色授权闭环、票据鉴权、幂等事务、ZIP 炸弹。"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent.runtime import TaskRuntime
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import ArtifactRow, IdempotencyRow, TaskRow
from app.persistence.artifacts import ir_artifact_name, load_active_ir, load_task_ir
from app.persistence.store import TaskStore
from app.storage import local as local_storage
from document_ir import DocumentIR
from model_gateway import MockProvider, ModelGateway
from rule_engine.rewrite import select_paragraphs
from tests.fixtures.docx_files import build_complex_thesis, build_template_docx
from tests.support import build_app

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _create_task(client: TestClient, *, headers: dict[str, str] | None = None) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "M1 回归"}, headers=headers or {})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _upload(
    client: TestClient,
    task_id: str,
    path: Path,
    role: str,
    *,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
            headers=headers or {},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _pending(client: TestClient, task_id: str, *, headers: dict[str, str] | None = None) -> Any:
    detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers or {}).json()
    return detail["pending_confirmation"]


def _approve(
    client: TestClient,
    task_id: str,
    *,
    headers: dict[str, str] | None = None,
    expected_kind: str | None = None,
) -> dict[str, Any]:
    pending = _pending(client, task_id, headers=headers)
    assert pending is not None, "应当有待确认节点"
    if expected_kind is not None:
        assert pending["kind"] == expected_kind, pending
    response = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
        json={"decision": "approved"},
        headers=headers or {},
    )
    assert response.status_code == 200, response.text
    return response.json()


# ------------------------------------------------------------------ 1. IR 哈希前缀命名


def test_ir_hash_prefix_end_to_end_and_legacy_fallback_guard(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create_task(agent_client)
    template = _upload(
        agent_client, task_id, build_template_docx(tmp_path / "template.docx"), "template"
    )
    thesis = _upload(
        agent_client, task_id, build_complex_thesis(tmp_path / "thesis.docx"), "thesis"
    )

    _approve(agent_client, task_id, expected_kind="task_plan")
    _approve(agent_client, task_id, expected_kind="inspection_review")

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    by_name = {item["name"]: item for item in detail["artifacts"]}
    thesis_ir_name = ir_artifact_name(thesis["filename"], thesis["sha256"])
    template_ir_name = ir_artifact_name(template["filename"], template["sha256"])
    assert thesis_ir_name in by_name
    assert template_ir_name in by_name
    assert "thesis.docx.ir.json" not in by_name
    assert "template.docx.ir.json" not in by_name
    assert by_name[thesis_ir_name]["sha256"] != thesis["sha256"], "IR 哈希与源文件哈希不同"

    app = cast(FastAPI, agent_client.app)
    with app.state.session_factory() as session:  # type: ignore[attr-defined]
        store = TaskStore(session)
        rules_row = next(row for row in store.artifacts(task_id) if row.name == "rules.json")
        assert rules_row.content["template_sha256"] == template["sha256"]
        assert rules_row.content["template_sha256"] != by_name[template_ir_name]["sha256"]

        thesis_row = next(row for row in store.artifacts(task_id) if row.role == "thesis")
        hashed_ir = next(row for row in store.artifacts(task_id) if row.name == thesis_ir_name)
        content = hashed_ir.content

        # 删除带哈希 IR，放入一个比原稿更早的旧裸名 IR：受控回退必须拒绝陈旧 IR。
        session.delete(hashed_ir)
        stale = ArtifactRow(
            id="art_legacy_stale",
            task_id=task_id,
            step_id=None,
            kind="document_ir",
            name=f"{thesis_row.filename}.ir.json",
            sha256="0" * 64,
            size_bytes=10,
            content=content,
            confirmed=False,
            role=None,
            filename=None,
            media_type=None,
            storage_path=None,
            origin="inline",
            created_at=thesis_row.created_at - timedelta(minutes=5),
        )
        session.add(stale)
        session.commit()

        with pytest.raises(ConflictError) as stale_error:
            load_task_ir(session, task_id)
        assert stale_error.value.code == "document_not_parsed"

        # 旧裸名 IR 不早于当前原稿时可回退使用（兼容旧数据）。
        stale.created_at = thesis_row.created_at + timedelta(minutes=1)
        session.commit()
        loaded = load_task_ir(session, task_id)
        assert loaded.source.filename == "thesis.docx"


def test_load_active_ir_rejects_cross_task_artifact_id(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_a = _create_task(agent_client)
    task_b = _create_task(agent_client)
    template_b = _upload(
        agent_client, task_b, build_template_docx(tmp_path / "template-b.docx"), "template"
    )
    app = cast(FastAPI, agent_client.app)

    with app.state.session_factory() as session, pytest.raises(NotFoundError):  # type: ignore[attr-defined]
        load_active_ir(
            session,
            task_a,
            app.state.artifact_store,
            artifact_id=template_b["id"],
        )


# ------------------------------------------------------------------ 3. edit_batch 闭环


def test_edit_changeset_review_unblocks_apply_in_prod(settings_factory, tmp_path: Path) -> None:
    """M4-A：auto-apply 仅是偏好开关；prod 写副本仍须经绑定 ChangeSet 的 changeset_review。"""
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers=headers)
        _upload(
            client,
            task_id,
            build_complex_thesis(tmp_path / "thesis.docx"),
            "thesis",
            headers=headers,
        )
        _approve(client, task_id, headers=headers, expected_kind="task_plan")

        # auto-apply 是纯偏好开关：不写文档、不需要审批。
        enabled = client.post(
            f"/api/v1/tasks/{task_id}/auto-apply", json={"enabled": True}, headers=headers
        )
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["auto_apply_edits"] is True
        detail = client.get(f"/api/v1/tasks/{task_id}", headers=headers).json()
        assert not [item for item in detail["artifacts"] if item["origin"] == "derived"]

        # 造一条已接受的修改提案，走 kind=edit 的 ChangeSet。
        app = cast(FastAPI, client.app)
        with app.state.session_factory() as session:  # type: ignore[attr-defined]
            store = TaskStore(session)
            ir_row = next(
                row
                for row in store.artifacts(task_id)
                if row.kind == "document_ir" and row.name.endswith(".ir.json")
            )
            target = select_paragraphs(DocumentIR.from_dict(ir_row.content), max_paragraphs=1)[0]
            edit = store.save_edit(
                task_id=task_id,
                paragraph_node_id=target.id,
                locator=target.locator,
                original=target.text,
                suggested=target.text + "（已修改）",
                reason="prod edit",
            )
            store.decide_edit(edit.id, decision="accepted")
            session.commit()

        created = client.post(
            f"/api/v1/tasks/{task_id}/changesets", json={"kind": "edit"}, headers=headers
        )
        assert created.status_code == 201, created.text
        changeset_id = created.json()["id"]

        blocked = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "changeset_review_required"

        confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm", headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        confirmation_id = confirmed.json()["confirmation_id"]
        approved = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
            json={"decision": "approved"},
            headers=headers,
        )
        assert approved.status_code == 200, approved.text

        applied = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
        assert applied.status_code == 200, applied.text
        assert applied.json()["changeset"]["status"] == "applied"
        assert applied.json()["artifact"]["kind"] == "edited_docx"


# ------------------------------------------------------------------ 4. 票据鉴权


def test_short_lived_tickets_authorize_sse_download_and_images_without_bearer(
    settings_factory, tmp_path: Path
) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers=headers)
        source = _upload(
            client,
            task_id,
            build_complex_thesis(tmp_path / "thesis.docx"),
            "thesis",
            headers=headers,
        )

        # 未鉴权一律 401
        assert client.get(f"/api/v1/tasks/{task_id}/events").status_code == 401
        assert client.get(f"/api/v1/artifacts/{source['id']}/download").status_code == 401

        # 长效 API Token 不能直接拼在 URL 里
        leaked = client.get(f"/api/v1/artifacts/{source['id']}/download?token=secret-token")
        assert leaked.status_code == 401
        leaked_ticket = client.get(f"/api/v1/tasks/{task_id}/events?api_token=secret-token")
        assert leaked_ticket.status_code == 401

        # 事件流票据
        events_ticket = client.post(f"/api/v1/tasks/{task_id}/events-ticket", headers=headers)
        assert events_ticket.status_code == 200, events_ticket.text
        events_body = events_ticket.json()
        assert events_body["ticket"] and events_body["expires_in"] > 0
        assert events_body["url"].endswith(f"?ticket={events_body['ticket']}")
        with client.stream("GET", events_body["url"]) as stream_response:
            assert stream_response.status_code == 200
        # 纵深防御：短期票据只放行 GET，POST 即使路径匹配也不能凭 ticket 通过鉴权。
        post_with_ticket = client.post(events_body["url"])
        assert post_with_ticket.status_code == 401, post_with_ticket.text

        # 下载票据：带票据可下载，跨资源复用被拒绝
        download_ticket = client.post(
            f"/api/v1/artifacts/{source['id']}/download-ticket", headers=headers
        )
        assert download_ticket.status_code == 200, download_ticket.text
        download_url = download_ticket.json()["url"]
        downloaded = client.get(download_url)
        assert downloaded.status_code == 200
        assert downloaded.content.startswith(b"PK")
        wrong_artifact = client.get(
            f"/api/v1/artifacts/art_other/download?ticket={download_ticket.json()['ticket']}"
        )
        assert wrong_artifact.status_code == 401

        # 图片票据
        image_ticket = client.post(
            f"/api/v1/tasks/{task_id}/artifacts/{source['id']}/images-ticket",
            headers=headers,
        )
        assert image_ticket.status_code == 200, image_ticket.text
        image_body = image_ticket.json()
        image_url = image_body["url"].replace("{image_id}", "missing.png")
        no_ticket = client.get(
            f"/api/v1/tasks/{task_id}/artifacts/{source['id']}/images/missing.png"
        )
        assert no_ticket.status_code == 401
        with_ticket = client.get(image_url)
        assert with_ticket.status_code != 401, "合法图片票据应通过鉴权层"


# ------------------------------------------------------------------ 5. 润色建议授权闭环


def test_suggestion_confirmation_endpoints_unblock_scope_and_apply_in_prod(
    settings_factory, tmp_path: Path
) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers=headers)
        _upload(
            client,
            task_id,
            build_complex_thesis(tmp_path / "thesis.docx"),
            "thesis",
            headers=headers,
        )
        _approve(client, task_id, headers=headers, expected_kind="task_plan")

        blocked = client.post(f"/api/v1/tasks/{task_id}/suggestions", json={}, headers=headers)
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["error"]["code"] == "rewrite_scope_required"

        scope = client.post(
            f"/api/v1/tasks/{task_id}/suggestions/request-rewrite-scope",
            json={},
            headers=headers,
        )
        assert scope.status_code == 200, scope.text
        scope_body = scope.json()
        assert scope_body["kind"] == "rewrite_scope"
        assert scope_body["status"] == "pending"
        assert scope_body["items"], "润色范围确认单应列出将要发送的段落"
        again = client.post(
            f"/api/v1/tasks/{task_id}/suggestions/request-rewrite-scope",
            json={},
            headers=headers,
        )
        assert again.status_code == 200
        assert again.json()["id"] == scope_body["id"]

        scope_approved = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{scope_body['id']}",
            json={"decision": "approved"},
            headers=headers,
        )
        assert scope_approved.status_code == 200, scope_approved.text

        # 没有已接受建议时，创建 rewrite ChangeSet 直接被拒（应用门禁前移到创建期）。
        no_accepted = client.post(
            f"/api/v1/tasks/{task_id}/changesets", json={"kind": "rewrite"}, headers=headers
        )
        assert no_accepted.status_code == 409, no_accepted.text
        assert no_accepted.json()["error"]["code"] == "no_accepted_suggestions"

        # 生成并接受一条润色建议，再走 ChangeSet 应用闭环。
        app = cast(FastAPI, client.app)
        with app.state.session_factory() as session:  # type: ignore[attr-defined]
            ir_row = next(
                row
                for row in TaskStore(session).artifacts(task_id)
                if row.kind == "document_ir" and row.name.endswith(".ir.json")
            )
            target = select_paragraphs(DocumentIR.from_dict(ir_row.content), max_paragraphs=1)[0]
        suggested = target.text + "（已润色）"
        app.state.model_gateway = ModelGateway(  # type: ignore[attr-defined]
            MockProvider(
                payload={
                    "suggestions": [
                        {
                            "paragraph_id": target.id,
                            "suggested": suggested,
                            "reason": "测试",
                            "risk": "low",
                        }
                    ]
                }
            ),
            allow_external=False,
            recorder=app.state.model_gateway.recorder,  # type: ignore[attr-defined]
            max_attempts=1,
        )
        generated = client.post(f"/api/v1/tasks/{task_id}/suggestions", json={}, headers=headers)
        assert generated.status_code == 201, generated.text
        suggestion_id = generated.json()["suggestions"][0]["id"]
        decided = client.post(
            f"/api/v1/suggestions/{suggestion_id}/decision",
            json={"decision": "accepted"},
            headers=headers,
        )
        assert decided.status_code == 200, decided.text

        created = client.post(
            f"/api/v1/tasks/{task_id}/changesets", json={"kind": "rewrite"}, headers=headers
        )
        assert created.status_code == 201, created.text
        changeset_id = created.json()["id"]

        apply_blocked = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
        assert apply_blocked.status_code == 409, apply_blocked.text
        assert apply_blocked.json()["error"]["code"] == "changeset_review_required"

        confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm", headers=headers)
        assert confirmed.status_code == 200, confirmed.text
        apply_body = confirmed.json()
        assert apply_body["confirmation_id"]
        assert apply_body["changeset"]["status"] == "pending_review"

        apply_approved = client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{apply_body['confirmation_id']}",
            json={"decision": "approved"},
            headers=headers,
        )
        assert apply_approved.status_code == 200, apply_approved.text

        apply_passed = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
        assert apply_passed.status_code == 200, apply_passed.text
        assert apply_passed.json()["artifact"]["kind"] == "rewritten_docx"
        assert apply_passed.json()["applied_suggestion_ids"] == [suggestion_id]


# ------------------------------------------------------------------ 11a. 幂等与业务写同事务


def test_failed_confirmation_resolution_rolls_back_business_write_and_idempotency_record(
    settings_factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = settings_factory()
    app, client = build_app(settings)
    with client:
        task_id = _create_task(client)
        pending = _pending(client, task_id)
        assert pending is not None

        def boom(self: TaskRuntime, task_id: str, **kwargs: Any) -> Any:
            raise RuntimeError("simulated crash after resolve")

        monkeypatch.setattr(TaskRuntime, "advance_task", boom)
        loose = TestClient(app, raise_server_exceptions=False)
        with loose:
            failed = loose.post(
                f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
                json={"decision": "approved"},
                headers={"Idempotency-Key": "crash-key-1"},
            )
            assert failed.status_code == 500

        with app.state.session_factory() as session:  # type: ignore[attr-defined]
            task_row = session.get(TaskRow, task_id)
            assert task_row is not None
            assert task_row.status == "awaiting_confirmation"
            confirmation = TaskStore(session).require_confirmation(task_id, pending["id"])
            assert confirmation.status == "pending", "业务写必须随失败回滚，不能提前提交"
            records = session.query(IdempotencyRow).all()
            assert all("crash-key-1" not in row.key for row in records)


# ------------------------------------------------------------------ 11c. DOCX ZIP 炸弹


def test_upload_rejects_docx_zip_bomb_by_entry_and_size_limits(
    agent_client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id = _create_task(agent_client)
    docx_path = build_complex_thesis(tmp_path / "thesis.docx")

    monkeypatch.setattr(local_storage, "MAX_DOCX_ENTRIES", 2)
    too_many_entries = _upload_expect_error(agent_client, task_id, docx_path, "thesis")
    assert too_many_entries.status_code == 422
    assert too_many_entries.json()["error"]["code"] == "docx_zip_limit_exceeded"

    monkeypatch.setattr(local_storage, "MAX_DOCX_ENTRIES", 5000)
    monkeypatch.setattr(local_storage, "MAX_DOCX_UNCOMPRESSED_BYTES", 10)
    too_large = _upload_expect_error(agent_client, task_id, docx_path, "thesis")
    assert too_large.status_code == 422
    assert too_large.json()["error"]["code"] == "docx_zip_limit_exceeded"

    monkeypatch.setattr(local_storage, "MAX_DOCX_ENTRIES", 5000)
    monkeypatch.setattr(local_storage, "MAX_DOCX_UNCOMPRESSED_BYTES", 200 * 1024 * 1024)
    accepted = _upload(agent_client, task_id, docx_path, "thesis")
    assert accepted["origin"] == "upload"


def _upload_expect_error(client: TestClient, task_id: str, path: Path, role: str):
    with path.open("rb") as handle:
        return client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
        )
