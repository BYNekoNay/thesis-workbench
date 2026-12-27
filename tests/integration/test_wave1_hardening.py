"""Wave 1：安全、迁移、存储、日志与规则包版本不可变回归。"""

from __future__ import annotations

from pathlib import Path
from typing import BinaryIO, cast

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.logging import redact
from app.models.agent import TaskRow
from app.persistence.db import create_engine_from_settings, make_session_factory
from app.persistence.store import TaskStore
from app.storage.local import LocalArtifactStore
from rule_engine.school_packs import SchoolPackError, load_school_pack
from tests.fixtures.docx_files import build_bad_thesis
from tests.support import build_app, grant_approval


def test_sqlite_pragmas_and_cascade(tmp_path: Path, settings_factory) -> None:
    settings = settings_factory()
    engine = create_engine_from_settings(settings)
    try:
        from app.models.agent import Base

        Base.metadata.create_all(engine)
        with engine.connect() as conn:
            assert conn.execute(text("PRAGMA foreign_keys")).scalar_one() == 1
            assert str(conn.execute(text("PRAGMA journal_mode")).scalar_one()).lower() == "wal"
        with Session(engine) as session:
            store = TaskStore(session)
            task = store.create_task("级联删除")
            store.save_edit(
                task_id=task.id,
                paragraph_node_id="n1",
                locator="docx:body/p[1]",
                original="a",
                suggested="b",
                reason="test",
            )
            session.commit()
            session.delete(task)
            session.commit()
            assert session.get(TaskRow, task.id) is None
            remaining = session.execute(text("SELECT count(*) FROM edits")).scalar_one()
            assert remaining == 0
    finally:
        engine.dispose()


def test_edit_unique_constraint_includes_operation(settings_factory) -> None:
    settings = settings_factory()
    engine = create_engine_from_settings(settings)
    try:
        from app.models.agent import Base

        Base.metadata.create_all(engine)
        with make_session_factory(engine)() as session:
            store = TaskStore(session)
            task = store.create_task("operation 唯一约束")
            first = store.save_edit(
                task_id=task.id,
                paragraph_node_id="n1",
                locator="docx:body/p[1]",
                original="a",
                suggested="",
                reason="delete",
                operation="delete",
            )
            second = store.save_edit(
                task_id=task.id,
                paragraph_node_id="n1",
                locator="docx:body/p[1]",
                original="a",
                suggested="",
                reason="replace",
                operation="replace",
            )
            assert first.id != second.id
            session.commit()
    finally:
        engine.dispose()


def test_school_pack_rejects_traversal(tmp_path: Path) -> None:
    root = tmp_path / "packs"
    root.mkdir()
    (tmp_path / "secret.json").write_text(
        '{"rules":[{"path":"x","value":1,"quote":"q"}]}', encoding="utf-8"
    )
    for bad in ("../secret", "/abs/path", "sub/pack", "..\\secret"):
        with pytest.raises(SchoolPackError):
            load_school_pack(bad, data_dir=root)


def test_storage_rejects_traversal_before_writing(tmp_path: Path) -> None:
    store = LocalArtifactStore(tmp_path / "artifacts")
    with pytest.raises(ValueError):
        store.save_bundle(
            "../escape", "x.zip", cast(BinaryIO, _BytesStream(b"PK\x03\x04x")), max_bytes=1024
        )
    assert not (tmp_path / "escape").exists()


class _BytesStream:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self, size: int = -1) -> bytes:
        data, self._data = self._data, b""
        return data


def test_logging_redacts_strings() -> None:
    payload = redact(
        {
            "msg": "Authorization: Bearer sk-test1234 api_key=abc postgresql://u:p@h/db",
            "exc": "ValueError: Bearer tok_123 password=secret",
        }
    )
    text_value = str(payload)
    assert "sk-test1234" not in text_value
    assert "abc" not in text_value
    assert ":p@" not in text_value
    assert "tok_123" not in text_value
    assert "secret" not in text_value


def test_prod_requires_token_and_confirmation_gates(tmp_path: Path, settings_factory) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    with client:
        assert client.get("/api/v1/health").status_code == 200
        assert client.get("/api/v1/tasks").status_code == 401
        headers = {"Authorization": "Bearer secret-token"}
        created = client.post("/api/v1/tasks", headers=headers, json={"goal": "prod gate"})
        assert created.status_code == 201, created.text
        task_id = created.json()["task"]["id"]
        blocked = client.post(
            f"/api/v1/tasks/{task_id}/rules/school",
            headers=headers,
            json={"preset": "panzhihua_thesis"},
        )
        assert blocked.status_code == 409, blocked.text
        # 写副本同样受确认闸门保护：未批准 changeset_review 不能应用变更集。
        thesis_path = build_bad_thesis(tmp_path / "thesis.docx")
        with thesis_path.open("rb") as handle:
            uploaded = client.post(
                f"/api/v1/tasks/{task_id}/artifacts",
                files={
                    "file": (
                        thesis_path.name,
                        handle,
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    )
                },
                data={"role": "thesis"},
                headers=headers,
            )
        assert uploaded.status_code == 201, uploaded.text
        grant_approval(client, task_id, "rule_batch")
        seeded = client.post(
            f"/api/v1/tasks/{task_id}/rules/school",
            json={"preset": "panzhihua_thesis"},
            headers=headers,
        )
        assert seeded.status_code == 200, seeded.text
        changeset = client.post(
            f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"}, headers=headers
        )
        assert changeset.status_code == 201, changeset.text
        blocked_apply = client.post(
            f"/api/v1/changesets/{changeset.json()['id']}/apply", headers=headers
        )
        assert blocked_apply.status_code == 409, blocked_apply.text
        assert blocked_apply.json()["error"]["code"] == "changeset_review_required"


def test_cors_preflight_allows_idempotency_key(agent_client: TestClient) -> None:
    response = agent_client.options(
        "/api/v1/tasks",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type, idempotency-key",
        },
    )
    assert response.status_code == 200, response.text
    assert "idempotency-key" in response.headers["access-control-allow-headers"].lower()


def test_confirm_rule_pack_preserves_draft_version(agent_client: TestClient) -> None:
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "规则版本不可变"}).json()["task"][
        "id"
    ]
    seeded = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "panzhihua_thesis"}
    )
    assert seeded.status_code == 200
    updated = agent_client.put(
        f"/api/v1/tasks/{task_id}/rules",
        json={"rules": [{"path": "styles.body.size_pt", "value": 12.0, "status": "confirmed"}]},
    )
    assert updated.status_code == 200
    draft_version = updated.json()["version"]

    app = agent_client.app
    with app.state.session_factory() as session:  # type: ignore[attr-defined]
        store = TaskStore(session)
        task = store.require_task(task_id)
        before = [row for row in store.rule_pack_versions(task.rule_pack_id or "")]
        confirmed = store.confirm_rule_pack(task)
        session.commit()
        assert confirmed.version == draft_version + 1
        after = [row for row in store.rule_pack_versions(task.rule_pack_id or "")]
        assert len(after) == len(before) + 1
        assert after[-2].status == "draft"
