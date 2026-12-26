"""Wave 4 回归：对话恢复/历史、确认、导出、审计、模型网关与工具幂等。"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.conversations import HISTORY_LIMIT
from app.capabilities import check_database
from app.domain.confirmation import ConfirmationKind
from app.models.agent import ArtifactRow, EventRow, MessageRow, ModelCallRow, TaskRow
from app.persistence.issues import decide_issue, sync_issues
from app.persistence.store import TaskStore, new_id, utcnow
from app.tools.contracts import ToolError, ToolResult, ToolStatus
from app.tools.registry import ToolRegistry, ToolSpec
from docx_engine.patches import PatchError, parse_locator
from model_gateway.errors import ModelInvalidOutput, ModelUnavailable, PrivacyBlocked
from model_gateway.gateway import ModelGateway
from model_gateway.providers.mock import MockProvider
from model_gateway.providers.openai_compatible import OpenAICompatibleProvider
from model_gateway.types import Message, ModelRequest, ModelResponse, ToolCall, Usage
from tests.fixtures.docx_files import build_bad_thesis, build_template_docx
from tests.support import build_app, grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _create(client: TestClient, goal: str = "wave4") -> str:
    response = client.post("/api/v1/tasks", json={"goal": goal})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _upload(
    client: TestClient, task_id: str, path: Path, role: str, media_type: str = DOCX_MIME
) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, media_type)},
            data={"role": role},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _script(client: TestClient, script: list[list[ToolCall]]) -> None:
    _state(client).model_gateway = ModelGateway(
        MockProvider(tool_call_script=script),
        allow_external=False,
        recorder=_state(client).model_gateway.recorder,
    )


def _send(client: TestClient, task_id: str, content: str) -> dict[str, Any]:
    response = client.post(f"/api/v1/tasks/{task_id}/messages", json={"content": content})
    assert response.status_code == 200, response.text
    return response.json()


def _approve_and_resume(client: TestClient, task_id: str, body: dict[str, Any]) -> dict[str, Any]:
    confirmation_id = body["pending_confirmation_id"]
    assert confirmation_id, body
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    resumed = client.post(
        f"/api/v1/tasks/{task_id}/messages/{body['reply']['id']}/resume",
        json={"confirmation_id": confirmation_id},
    )
    assert resumed.status_code == 200, resumed.text
    return resumed.json()


# ------------------------------------------------------------------ #7 #26 对话链


def test_resume_chained_write_tool_creates_new_confirmation_and_invalid_message_keeps_consumption(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create(agent_client)
    _upload(agent_client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _script(
        agent_client,
        [
            [ToolCall(id="c1", name="extract_rules_from_template", arguments={})],
            [ToolCall(id="c2", name="confirm_rules", arguments={})],
        ],
    )
    body = _send(agent_client, task_id, "提取规则")
    assert body["stopped_reason"] == "needs_confirmation"
    confirmation_id = body["pending_confirmation_id"]
    message_id = body["reply"]["id"]
    approved = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text

    # 非法 message_id 返回 404，且不消费确认单，之后仍可用正确消息恢复。
    bad = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages/msg_missing/resume",
        json={"confirmation_id": confirmation_id},
    )
    assert bad.status_code == 404, bad.text

    resumed = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages/{message_id}/resume",
        json={"confirmation_id": confirmation_id},
    )
    assert resumed.status_code == 200, resumed.text
    resumed_body = resumed.json()
    assert resumed_body["stopped_reason"] == "needs_confirmation"
    assert resumed_body["pending_tool"] == "confirm_rules"
    assert resumed_body["pending_confirmation_id"] is not None
    assert resumed_body["pending_confirmation_id"] != confirmation_id

    # 新确认单可以继续审批与恢复。
    final = _approve_and_resume(agent_client, task_id, resumed_body)
    assert final["stopped_reason"] != "needs_confirmation"


def test_single_turn_multiple_write_calls_are_all_preserved_as_confirmations(
    agent_client: TestClient,
) -> None:
    task_id = _create(agent_client)
    _script(
        agent_client,
        [
            [
                ToolCall(id="w1", name="fix_structure_issues", arguments={}),
                ToolCall(id="w2", name="fix_numbering_issues", arguments={}),
            ]
        ],
    )
    body = _send(agent_client, task_id, "一次修两个")
    assert body["stopped_reason"] == "needs_confirmation"
    assert body["pending_tool"] == "fix_structure_issues"
    ids = body["pending_confirmation_ids"]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert body["pending_confirmation_id"] == ids[0]

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    confirmations = {item["id"]: item for item in detail["confirmations"]}
    assert [confirmations[i]["payload"]["tool"] for i in ids] == [
        "fix_structure_issues",
        "fix_numbering_issues",
    ]


# ------------------------------------------------------------------ #44 #54 历史与消息


class _SpyGateway:
    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    def complete(
        self,
        request: ModelRequest,
        *,
        task_id: str | None = None,
        step_id: str | None = None,
    ) -> ModelResponse:
        self.requests.append(request)
        return ModelResponse(
            text="收到",
            provider="mock",
            model="spy",
            usage=Usage(prompt_tokens=1, completion_tokens=1),
            destination="local://spy",
        )


def test_send_message_uses_latest_history_and_rejects_blank(
    agent_client: TestClient,
) -> None:
    task_id = _create(agent_client)
    spy = _SpyGateway()
    _state(agent_client).model_gateway = spy
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        conversation = store.ensure_conversation(task_id)
        for index in range(1, 51):
            store.append_message(
                conversation.id,
                role="user" if index % 2 else "assistant",
                content=f"m{index}",
            )
        session.commit()

    sent = _send(agent_client, task_id, "新消息")
    assert sent["stopped_reason"] not in {"error"}
    assert spy.requests, "应实际请求模型"
    message_contents = [m.content for m in spy.requests[0].messages if m.role != "system"]
    assert any(content == "m11" for content in message_contents)
    assert not any(content == "m1" for content in message_contents)
    assert message_contents[-1] == "新消息"
    assert len([m for m in message_contents if m.startswith("m")]) == HISTORY_LIMIT

    blank = agent_client.post(f"/api/v1/tasks/{task_id}/messages", json={"content": "   \n\t "})
    assert blank.status_code == 422, blank.text


def test_resume_finds_target_beyond_200_messages_and_limits_history(
    agent_client: TestClient,
) -> None:
    task_id = _create(agent_client)
    spy = _SpyGateway()
    _state(agent_client).model_gateway = spy
    confirmation_id: str
    target_id: str
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        conversation = store.ensure_conversation(task_id)
        rows = []
        for index in range(1, 211):
            rows.append(
                store.append_message(
                    conversation.id,
                    role="user" if index % 2 else "assistant",
                    content=f"m{index}",
                )
            )
        target_id = rows[-1].id
        confirmation = store.create_confirmation(
            task_id=task_id,
            step_id="agent",
            kind=ConfirmationKind.agent_external_call,
            title="测试授权",
            summary="测试",
            items=[],
            payload={
                "message_id": target_id,
                "tool": "use_standard_rules",
                "arguments": {},
                "user_message": "继续",
            },
        )
        confirmation_id = confirmation.id
        confirmation.status = "approved"
        confirmation.resolved_at = utcnow()
        confirmation.resolved_by = "user"
        session.commit()

    resumed = agent_client.post(
        f"/api/v1/tasks/{task_id}/messages/{target_id}/resume",
        json={"confirmation_id": confirmation_id},
    )
    assert resumed.status_code == 200, resumed.text
    assert spy.requests
    history = [m.content for m in spy.requests[0].messages if m.role != "system"]
    assert len(history) <= HISTORY_LIMIT + 3
    assert "m1" not in history
    assert "m169" in history


def test_append_message_retries_on_seq_unique_conflict(agent_client: TestClient) -> None:
    task_id = _create(agent_client)
    state = _state(agent_client)
    with state.session_factory() as session:
        store = TaskStore(session)
        conversation = store.ensure_conversation(task_id)
        session.commit()

        injected = {"done": False}

        def _race(sess: Any, flush_context: Any, instances: Any) -> None:
            if injected["done"]:
                return
            if not any(isinstance(obj, MessageRow) and obj.seq == 1 for obj in sess.new):
                return
            injected["done"] = True
            with state.session_factory() as other:
                other_store = TaskStore(other)
                other_store.append_message(conversation.id, role="user", content="race")
                other.commit()

        from sqlalchemy import event

        event.listen(session, "before_flush", _race)
        try:
            row = store.append_message(conversation.id, role="user", content="mine")
            session.commit()
        finally:
            event.remove(session, "before_flush", _race)

        assert row.seq == 2
        assert injected["done"]
        rows = list(
            session.execute(
                select(MessageRow)
                .where(MessageRow.conversation_id == conversation.id)
                .order_by(MessageRow.seq)
            ).scalars()
        )
        assert [item.seq for item in rows] == [1, 2]


def test_negative_locators_are_rejected() -> None:
    for locator in ("docx:body/p[-1]", "docx:body/tbl[-1]", "docx:section[-1]"):
        with pytest.raises(PatchError) as exc:
            parse_locator(locator)
        assert exc.value.code == "invalid_locator"


# ------------------------------------------------------------------ #33 #40 SSE 与幂等


def test_sse_completes_250_events_and_ignores_unicode_last_event_id(
    agent_client: TestClient,
) -> None:
    task_id = _create(agent_client)
    with _state(agent_client).session_factory() as session:
        task = session.get(TaskRow, task_id)
        assert task is not None
        store = TaskStore(session)
        base_seq = len(store.events(task_id))
        for index in range(250 - base_seq - 1):
            session.add(
                EventRow(
                    id=new_id("evt"),
                    task_id=task_id,
                    seq=base_seq + index + 1,
                    type="step.started",
                    payload={"i": index},
                    occurred_at=utcnow(),
                    schema_version="event/v1",
                    actor="system",
                )
            )
        session.add(
            EventRow(
                id=new_id("evt"),
                task_id=task_id,
                seq=250,
                type="task.completed",
                payload={"status": "completed"},
                occurred_at=utcnow(),
                schema_version="event/v1",
                actor="system",
            )
        )
        task.status = "completed"
        session.commit()

    def _read(headers: Any = None) -> list[int]:
        seen: list[int] = []
        with agent_client.stream(
            "GET", f"/api/v1/tasks/{task_id}/events", headers=headers or {}
        ) as response:
            assert response.status_code == 200, response.read()
            for line in response.iter_lines():
                if line.startswith("data: "):
                    seen.append(json.loads(line[len("data: ") :])["seq"])
        return seen

    seqs = _read()
    assert len(seqs) == 250
    assert seqs[-1] == 250
    raw_header = [(b"Last-Event-ID", b"\xb2")]  # latin-1 的 "²"：Unicode 数字但非 ASCII
    assert len(_read(raw_header)) == 250


def test_tool_registry_idempotency_hash_conflict_and_failed_not_cached(
    agent_client: TestClient,
) -> None:
    _create(agent_client)
    calls: list[str] = []

    def flaky(payload: dict[str, Any]) -> ToolResult:
        calls.append("x")
        if len(calls) == 1:
            return ToolResult(
                status=ToolStatus.failed,
                error=ToolError(code="temporary", message="临时失败", retryable=True),
            )
        return ToolResult(status=ToolStatus.succeeded, data={"echo": payload["x"]})

    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="flaky_tool",
            description="测试",
            input_schema={
                "type": "object",
                "properties": {"x": {"type": "string"}},
                "required": ["x"],
                "additionalProperties": False,
            },
            handler=flaky,
        )
    )
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        first = registry.invoke(
            "flaky_tool",
            {"x": "a"},
            store=store,
            idempotency_key="k1",
        )
        assert first.status is ToolStatus.failed
        session.commit()
        second = registry.invoke(
            "flaky_tool",
            {"x": "a"},
            store=store,
            idempotency_key="k1",
        )
        assert second.status is ToolStatus.succeeded
        assert len(calls) == 2
        session.commit()
        cached = registry.invoke(
            "flaky_tool",
            {"x": "a"},
            store=store,
            idempotency_key="k1",
        )
        assert cached.status is ToolStatus.succeeded
        assert len(calls) == 2
        with pytest.raises(Exception) as exc:
            registry.invoke(
                "flaky_tool",
                {"x": "b"},
                store=store,
                idempotency_key="k1",
            )
        assert getattr(exc.value, "code", None) == "idempotency_conflict"


# ------------------------------------------------------------------ #35 #10 模型网关


def test_openai_provider_validates_url_structure_and_retry_after() -> None:
    with pytest.raises(ValueError):
        OpenAICompatibleProvider(base_url="file:///etc/passwd", model="m", api_key="k")
    with pytest.raises(ValueError):
        OpenAICompatibleProvider(base_url="https://", model="m", api_key="k")

    def bad_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    provider = OpenAICompatibleProvider(
        base_url="https://example.test/v1",
        model="m",
        api_key="k",
        transport=httpx.MockTransport(bad_handler),
    )
    with pytest.raises(ModelInvalidOutput):
        provider.complete(ModelRequest(messages=[Message(role="user", content="hi")]))
    provider.close()

    def null_choice(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [None]})

    provider = OpenAICompatibleProvider(
        base_url="https://example.test/v1",
        model="m",
        api_key="k",
        transport=httpx.MockTransport(null_choice),
    )
    with pytest.raises(ModelInvalidOutput):
        provider.complete(ModelRequest(messages=[Message(role="user", content="hi")]))
    provider.close()

    def bad_usage(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": "many"},
            },
        )

    provider = OpenAICompatibleProvider(
        base_url="https://example.test/v1",
        model="m",
        api_key="k",
        transport=httpx.MockTransport(bad_usage),
    )
    with pytest.raises(ModelInvalidOutput):
        provider.complete(ModelRequest(messages=[Message(role="user", content="hi")]))
    provider.close()

    def rate_limited(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "5"}, json={})

    provider = OpenAICompatibleProvider(
        base_url="https://example.test/v1",
        model="m",
        api_key="k",
        transport=httpx.MockTransport(rate_limited),
    )
    with pytest.raises(ModelUnavailable) as exc:
        provider.complete(ModelRequest(messages=[Message(role="user", content="hi")]))
    assert exc.value.details["retry_after_s"] == 5.0
    provider.close()


class _ExternalFallback:
    name = "external-fallback"
    destination = "https://fallback.test"
    model = "fallback-model"
    external = True
    requires_credentials = False

    def __init__(self, fail: bool = True) -> None:
        self.calls = 0
        self.fail = fail

    def has_credentials(self) -> bool:
        return True

    def complete(self, request: ModelRequest) -> ModelResponse:
        self.calls += 1
        if self.fail:
            raise ModelUnavailable("fallback down")
        return ModelResponse(
            text="fallback ok",
            provider=self.name,
            model=self.model,
            usage=Usage(prompt_tokens=1, completion_tokens=1),
            destination=self.destination,
        )


def _records(app: FastAPI) -> list[Any]:
    with app.state.session_factory() as session:
        return list(session.execute(select(ModelCallRow)).scalars())


def test_gateway_fallback_obeys_privacy_gate_and_records_failures(
    settings_factory: Any,
) -> None:
    settings = settings_factory()
    app, _ = build_app(settings)
    fallback = _ExternalFallback(fail=True)
    recorder = app.state.model_gateway.recorder
    gateway = ModelGateway(
        MockProvider(failures=[ModelUnavailable("primary down"), ModelUnavailable("primary down")]),
        allow_external=False,
        fallback=fallback,
        max_attempts=2,
        recorder=recorder,
    )
    with pytest.raises(ModelUnavailable):
        gateway.complete(ModelRequest(messages=[Message(role="user", content="正文")]))
    assert fallback.calls == 0
    records = _records(app)
    assert any(
        row.provider == "external-fallback" and row.error_code == PrivacyBlocked.code
        for row in records
    )

    fallback2 = _ExternalFallback(fail=True)
    gateway2 = ModelGateway(
        MockProvider(failures=[ModelUnavailable("primary down"), ModelUnavailable("primary down")]),
        allow_external=True,
        fallback=fallback2,
        max_attempts=2,
        recorder=recorder,
    )
    with pytest.raises(ModelUnavailable):
        gateway2.complete(ModelRequest(messages=[Message(role="user", content="正文")]))
    assert fallback2.calls == 1
    assert any(
        row.provider == "external-fallback" and row.status == "failed" for row in _records(app)
    )


# ------------------------------------------------------------------ #52 #55 人工项与健康


def test_issue_decisions_survive_absence_and_reappearance(agent_client: TestClient) -> None:
    task_id = _create(agent_client)
    item = {
        "fingerprint": "fp-1",
        "code": "manual_check",
        "severity": "P1",
        "locator": "docx:body/p[1]",
        "message": "需要人工确认",
    }
    with _state(agent_client).session_factory() as session:
        rows = sync_issues(session, task_id, [item])
        decide_issue(session, task_id, rows[0].id, status="acknowledged", note="已看")
        session.commit()

        sync_issues(session, task_id, [])
        session.commit()
        assert session.get(type(rows[0]), rows[0].id).status == "acknowledged"

        sync_issues(session, task_id, [item])
        session.commit()
        row = session.get(type(rows[0]), rows[0].id)
        assert row.status == "acknowledged"
        assert row.note == "已看"


def test_check_database_uses_timeout_and_returns_unavailable_when_locked(tmp_path: Path) -> None:
    from sqlalchemy import create_engine, text

    engine = create_engine(f"sqlite:///{tmp_path / 'lock.db'}")
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE t (id INTEGER)"))
        conn.commit()
    locker = engine.connect()
    locker.execute(text("BEGIN EXCLUSIVE"))
    try:
        result = check_database(engine, timeout_s=0.1)
        assert result.status == "unavailable"
    finally:
        locker.rollback()
        locker.close()
        engine.dispose()


# ------------------------------------------------------------------ #24 #45 #46 导出审计


def test_pdf_source_export_names_by_extension_and_reuses_pdf_without_render(
    agent_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id = _create(agent_client)
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
    stored = _state(agent_client).artifact_store.save(
        task_id, "thesis.pdf", io.BytesIO(pdf_bytes), max_bytes=1024 * 1024
    )
    with _state(agent_client).session_factory() as session:
        session.add(
            ArtifactRow(
                id=new_id("art"),
                task_id=task_id,
                kind="source_file",
                name="thesis.pdf",
                sha256=stored.sha256,
                size_bytes=stored.size_bytes,
                content={},
                role="thesis",
                filename=stored.filename,
                media_type=stored.media_type,
                storage_path=stored.relative_path,
                origin="upload",
                created_at=utcnow(),
            )
        )
        session.commit()
    grant_approval(agent_client, task_id, "export_review", payload={"include_pdf": True})

    import app.api.exports as exports_module

    def _must_not_render(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("PDF 原稿不应调用 render_docx")

    monkeypatch.setattr(exports_module, "render_docx", _must_not_render)
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True, "include_pdf": True},
    )
    assert created.status_code == 201, created.text
    artifact = created.json()["artifact"]
    bundle_response = agent_client.get(f"/api/v1/artifacts/{artifact['id']}/download")
    assert bundle_response.status_code == 200, bundle_response.text
    with zipfile.ZipFile(io.BytesIO(bundle_response.content)) as archive:
        names = set(archive.namelist())
        assert "documents/source.pdf" in names
        assert "documents/result.pdf" in names
        assert "documents/source.docx" not in names
        assert archive.read("documents/source.pdf") == pdf_bytes
        manifest = json.loads(archive.read("manifest.json"))
        manifest_names = {item["name"] for item in manifest["contents"]}
        assert "documents/source.pdf" in manifest_names
        assert "documents/result.pdf" in manifest_names
        audit = json.loads(archive.read("audit.json"))
        assert "edits" in audit and "issue_decisions" in audit
        changes = archive.read("changes.md").decode("utf-8")
        assert "润色应用计划" in changes
        assert "用户确认记录" in changes

    # 磁盘文件缺失时返回结构化 409，而不是 500。
    _state(agent_client).artifact_store.resolve(stored.relative_path).unlink()
    grant_approval(agent_client, task_id, "export_review", payload={"include_pdf": True})
    missing = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True, "include_pdf": True},
    )
    assert missing.status_code == 409, missing.text
    assert missing.json()["error"]["code"] == "artifact_file_missing"


def test_export_approval_binds_include_pdf(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create(agent_client)
    _upload(agent_client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    grant_approval(agent_client, task_id, "export_review", payload={"include_pdf": False})
    mismatched = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": False, "include_pdf": True},
    )
    assert mismatched.status_code == 409, mismatched.text
    assert mismatched.json()["error"]["code"] == "export_review_required"


def test_audit_export_traces_edits_and_issue_decisions(agent_client: TestClient) -> None:
    task_id = _create(agent_client)
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        task = store.require_task(task_id)
        task.auto_apply_edits = True
        task.active_artifact_id = "art_active"
        edit = store.save_edit(
            task_id=task_id,
            paragraph_node_id="p1",
            locator="docx:body/p[1]",
            original="旧文字",
            suggested="新文字",
            reason="对话式修改",
        )
        edit.status = "applied"
        edit.applied_artifact_id = "art_active"
        rows = sync_issues(
            session,
            task_id,
            [
                {
                    "fingerprint": "fp-audit",
                    "code": "manual",
                    "severity": "P1",
                    "locator": "docx:body/p[2]",
                    "message": "人工项",
                }
            ],
        )
        decide_issue(session, task_id, rows[0].id, status="ignored", note="本轮不改")
        session.commit()

    response = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["task"]["active_artifact_id"] == "art_active"
    assert body["task"]["auto_apply_edits"] is True
    assert body["summary"]["active_artifact_id"] == "art_active"
    assert body["summary"]["edits"]["applied"] == 1
    assert body["summary"]["issue_decisions"]["ignored"] == 1
    assert body["edits"][0]["suggested"] == "新文字"
    assert body["issue_decisions"][0]["note"] == "本轮不改"
    assert len(body["checksum"]) == 64


def test_rules_step_replay_is_idempotent_and_keeps_confirmed_pack(
    agent_client: TestClient, tmp_path: Path
) -> None:
    from sqlalchemy import func

    from app.agent.step_handlers.common import StepContext
    from app.agent.step_handlers.rules import rules_step
    from app.models.agent import RulePackRow, StepRow
    from app.tools.builtin import build_tool_registry

    task_id = _create(agent_client)
    _upload(agent_client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _upload(agent_client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")
    for _ in range(2):
        detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
        pending = detail["pending_confirmation"]
        approved = agent_client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
            json={"decision": "approved"},
        )
        assert approved.status_code == 200, approved.text

    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        task = store.require_task(task_id)
        step = session.execute(
            select(StepRow).where(StepRow.task_id == task_id, StepRow.kind == "rules")
        ).scalar_one()
        count_before = session.execute(
            select(func.count()).select_from(RulePackRow).where(RulePackRow.task_id == task_id)
        ).scalar_one()
        assert count_before == 1
        ctx = StepContext(store=store, tools=build_tool_registry())
        first = rules_step(task, step, ctx)
        second = rules_step(task, step, ctx)
        assert first.content["rule_pack"]["version"] == 1
        assert second.content["rule_pack"]["version"] == 1
        assert (
            session.execute(
                select(func.count()).select_from(RulePackRow).where(RulePackRow.task_id == task_id)
            ).scalar_one()
            == 1
        )
        session.commit()

        # 确认规则包后，再重放 rules_step 不得新写 draft / 覆盖 confirmed。
        pending = next(item for item in store.confirmations(task_id) if item.status == "pending")
        response = agent_client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending.id}",
            json={"decision": "approved"},
        )
        assert response.status_code == 200, response.text
        session.expire_all()
        task = store.require_task(task_id)
        step = session.execute(
            select(StepRow).where(StepRow.task_id == task_id, StepRow.kind == "rules")
        ).scalar_one()
        confirmed = store.current_rule_pack(task_id)
        assert confirmed is not None and confirmed.status == "confirmed"
        version = confirmed.version
        replay = rules_step(task, step, StepContext(store=store, tools=build_tool_registry()))
        assert replay.content.get("skipped") is True
        current = store.current_rule_pack(task_id)
        assert current is not None and current.status == "confirmed"
        assert current.version == version


def test_edited_rule_confirmation_applies_user_value_and_agent_confirmation_does_not_advance_task(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _create(agent_client)
    _upload(agent_client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _upload(agent_client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")
    for _ in range(2):
        pending = agent_client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
        approved = agent_client.post(
            f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
            json={"decision": "approved"},
        )
        assert approved.status_code == 200, approved.text
    rule_pending = agent_client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
    assert rule_pending["kind"] == "rule_batch"
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        pack = store.current_rule_pack(task_id)
        assert pack is not None
        rules = pack.content["rules"]
        target_path = next(
            rule["path"]
            for rule in rules
            if isinstance(rule["value"], (int, float)) and not isinstance(rule["value"], bool)
        )
    edited = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{rule_pending['id']}",
        json={
            "decision": "edited",
            "items": [{"id": target_path, "value": 321}],
            "note": "按学院要求调整",
        },
    )
    assert edited.status_code == 200, edited.text
    with _state(agent_client).session_factory() as session:
        store = TaskStore(session)
        confirmed = store.current_rule_pack(task_id)
        assert confirmed is not None and confirmed.status == "confirmed"
        confirmed_rule = next(
            rule for rule in confirmed.content["rules"] if rule["path"] == target_path
        )
        assert confirmed_rule["value"] == 321
        assert confirmed_rule["source"]["kind"] == "user"

    # agent_external_call 通过通用确认接口只记录决策，不推进任务主状态机。
    task2 = _create(agent_client)
    _script(agent_client, [[ToolCall(id="a1", name="fix_numbering_issues", arguments={})]])
    sent = _send(agent_client, task2, "编号检查")
    assert sent["stopped_reason"] == "needs_confirmation"
    before = agent_client.get(f"/api/v1/tasks/{task2}").json()
    approved = agent_client.post(
        f"/api/v1/tasks/{task2}/confirmations/{sent['pending_confirmation_id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    after = agent_client.get(f"/api/v1/tasks/{task2}").json()
    assert after["task"]["status"] == before["task"]["status"]
    assert after["task"]["current_step_id"] == before["task"]["current_step_id"]


def test_idempotent_task_concurrency_integrity_error_checks_request_hash(
    agent_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from sqlalchemy.exc import IntegrityError

    original_put = TaskStore.idempotency_put
    original_get = TaskStore.idempotency_get
    gets = {"count": 0}

    def racing_get(self: TaskStore, key: str) -> Any:
        gets["count"] += 1
        if gets["count"] == 1:
            return None
        return SimpleNamespace(request_hash="other-request-hash")

    def racing_put(self: TaskStore, **kwargs: Any) -> Any:
        raise IntegrityError("insert", {}, Exception("duplicate key"))

    monkeypatch.setattr(TaskStore, "idempotency_get", racing_get)
    monkeypatch.setattr(TaskStore, "idempotency_put", racing_put)
    response = agent_client.post(
        "/api/v1/tasks",
        json={"goal": "并发幂等冲突"},
        headers={"Idempotency-Key": "concurrent-race"},
    )
    monkeypatch.setattr(TaskStore, "idempotency_put", original_put)
    monkeypatch.setattr(TaskStore, "idempotency_get", original_get)
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "idempotency_conflict"
    assert gets["count"] >= 2
