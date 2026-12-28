"""M5-B 在线写作与全稿色差 Diff 集成测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, text

from app.main import create_app
from app.models.agent import ArtifactRow, ThesisDraftRow
from app.persistence.store import TaskStore
from app.services.billing import FEATURE_VALUES, QuotaExceeded, feature_for_purpose
from document_ir import DocumentIR, NodeKind
from tests.support import grant_approval

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "apps" / "api" / "alembic.ini"
BUILTIN_PACKS = [
    "panzhihua_thesis",
    "gb_t_7713_1_undergrad",
    "gb_t_7713_1_master",
    "engineering_thesis_general",
    "humanities_thesis_general",
]


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _create_task(client: TestClient, goal: str = "M5-B draft") -> str:
    response = client.post("/api/v1/tasks", json={"goal": goal})
    assert response.status_code == 201, response.text
    return str(response.json()["task"]["id"])


def _seed_school_rules(client: TestClient, task_id: str, preset: str) -> None:
    seeded = client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": preset})
    assert seeded.status_code == 200, seeded.text


def _approve_confirmation(client: TestClient, task_id: str, confirmation_id: str) -> None:
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text


def _authored_ir(client: TestClient, task_id: str) -> DocumentIR:
    with _state(client).session_factory() as session:
        rows = TaskStore(session).artifacts(task_id)
        ir_row = next(
            row
            for row in reversed(rows)
            if row.kind == "document_ir" and "authored-thesis" in row.name
        )
        return DocumentIR.from_dict(ir_row.content)


def test_draft_scaffold_put_compile_audit_changeset_diff_and_export_chain(
    agent_client: TestClient,
) -> None:
    task_id = _create_task(agent_client)
    _seed_school_rules(agent_client, task_id, "engineering_thesis_general")

    # 1) scaffold
    scaffold = agent_client.post(f"/api/v1/tasks/{task_id}/draft/scaffold", json={})
    assert scaffold.status_code == 200, scaffold.text
    body = scaffold.json()
    assert body["version"] == 1
    assert body["rule_pack_id"]
    assert body["compiled_artifact_id"] is None
    assert body["draft"]["sections"][0]["title"] == "绪论"

    # 2) GET draft
    fetched = agent_client.get(f"/api/v1/tasks/{task_id}/draft")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["version"] == 1

    # 3) PUT draft（乐观锁成功 + 冲突 409）
    draft = fetched.json()["draft"]
    draft["sections"][0]["blocks"][0]["text"] = (
        "本章介绍课题的研究背景、研究内容与论文组织结构，并说明开展格式自动审查研究的现实意义。"
    )
    saved = agent_client.put(
        f"/api/v1/tasks/{task_id}/draft",
        json={"expected_version": 1, "draft": draft},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 2
    conflict = agent_client.put(
        f"/api/v1/tasks/{task_id}/draft",
        json={"expected_version": 1, "draft": draft},
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["error"]["code"] == "draft_version_conflict"
    assert conflict.json()["error"]["details"]["current_version"] == 2

    # 4) preview-audit 不覆盖 compiled_artifact_id
    preview = agent_client.post(f"/api/v1/tasks/{task_id}/draft/preview-audit")
    assert preview.status_code == 200, preview.text
    preview_body = preview.json()
    assert preview_body["total"] == 0
    assert preview_body["fixable_count"] == 0
    assert preview_body["compliant"] is True
    assert preview_body["paragraph_count"] > 10
    assert agent_client.get(f"/api/v1/tasks/{task_id}/draft").json()["compiled_artifact_id"] is None

    # 5) compile -> origin=authored 论文原稿 + 绑定哈希 IR
    compiled = agent_client.post(f"/api/v1/tasks/{task_id}/draft/compile")
    assert compiled.status_code == 200, compiled.text
    compile_body = compiled.json()
    compiled_artifact_id = compile_body["artifact_id"]
    assert compile_body["version"] == 2
    assert compile_body["reused"] is False
    assert compile_body["paragraph_count"] > 10
    assert len(compile_body["sha256"]) == 64
    draft_after_compile = agent_client.get(f"/api/v1/tasks/{task_id}/draft").json()
    assert draft_after_compile["compiled_artifact_id"] == compiled_artifact_id

    with _state(agent_client).session_factory() as session:
        row = session.get(ArtifactRow, compiled_artifact_id)
        assert row is not None
        assert row.origin == "authored"
        assert row.role == "thesis"
        assert row.kind == "source_file"
        assert row.storage_path
        draft_row = session.query(ThesisDraftRow).filter_by(task_id=task_id).one()
        assert draft_row.compiled_artifact_id == compiled_artifact_id
        assert draft_row.owner_id == "local-user"

    # origin=authored 进入审计链路（无派生稿时也返回 has_revisions=False 的全 unchanged diff）
    audit = agent_client.post(f"/api/v1/tasks/{task_id}/audit/run")
    assert audit.status_code == 200, audit.text
    assert audit.json()["counts"]["P0"] == 0
    initial_diff = agent_client.get(f"/api/v1/tasks/{task_id}/diff")
    assert initial_diff.status_code == 200, initial_diff.text
    initial_body = initial_diff.json()
    assert initial_body["has_revisions"] is False
    assert initial_body["base_artifact_id"] == compiled_artifact_id
    assert initial_body["revised_artifact_id"] is None
    assert initial_body["summary"]["unchanged_count"] == initial_body["summary"]["total_paragraphs"]
    assert initial_body["summary"]["media_integrity"]["intact"] is True

    # 6) 对在线编译原稿应用一次 ChangeSet 文本修订
    ir = _authored_ir(agent_client, task_id)
    target = next(
        node
        for node in ir.nodes
        if node.kind == NodeKind.paragraph
        and (node.text or "").startswith("本章介绍课题的研究背景")
    )
    original_text = target.text or ""
    revised_text = original_text + "同时突出规则驱动与对象保真两项设计原则。"
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/changesets",
        json={
            "kind": "mixed",
            "title": "在线写作修订",
            "items": [
                {
                    "locator": target.locator.uri,
                    "node_id": target.id,
                    "operation": "rewrite_paragraph",
                    "before": original_text,
                    "after": revised_text,
                    "reason": "在线写作修订验证",
                    "source": "manual",
                    "source_ref": "manual:draft-1",
                    "risk": "low",
                    "status": "accepted",
                }
            ],
        },
    )
    assert created.status_code == 201, created.text
    changeset_id = created.json()["id"]
    confirmed = agent_client.post(f"/api/v1/changesets/{changeset_id}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    _approve_confirmation(agent_client, task_id, confirmed.json()["confirmation_id"])
    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert applied.status_code == 200, applied.text
    derived_artifact_id = applied.json()["artifact"]["id"]
    assert applied.json()["artifact"]["origin"] == "derived"

    # 7) 默认 base=最新原稿(authored)，revised=最新派生稿
    diff = agent_client.get(f"/api/v1/tasks/{task_id}/diff")
    assert diff.status_code == 200, diff.text
    diff_body = diff.json()
    assert diff_body["has_revisions"] is True
    assert diff_body["base_artifact_id"] == compiled_artifact_id
    assert diff_body["revised_artifact_id"] == derived_artifact_id
    assert diff_body["summary"]["modified_count"] == 1
    assert diff_body["summary"]["total_inserted_chars"] == len(
        "同时突出规则驱动与对象保真两项设计原则。"
    )
    assert diff_body["summary"]["media_integrity"]["intact"] is True
    changed = next(item for item in diff_body["paragraphs"] if item["status"] == "modified")
    assert changed["base_text"] == original_text
    assert changed["revised_text"] == revised_text
    assert changed["spans"]
    assert {span["op"] for span in changed["spans"]} == {"equal", "insert"}
    assert changed["section_path"]

    only_changes = agent_client.get(f"/api/v1/tasks/{task_id}/diff?only_changes=true")
    assert only_changes.status_code == 200, only_changes.text
    only_body = only_changes.json()
    assert only_body["only_changes"] is True
    assert only_body["summary"]["total_paragraphs"] == diff_body["summary"]["total_paragraphs"]
    assert len(only_body["paragraphs"]) < len(diff_body["paragraphs"])
    assert all(item["status"] != "unchanged" for item in only_body["paragraphs"])

    # 显式指定 base/revised 同样可用
    explicit = agent_client.get(
        f"/api/v1/tasks/{task_id}/diff",
        params={
            "base_artifact_id": compiled_artifact_id,
            "revised_artifact_id": derived_artifact_id,
        },
    )
    assert explicit.status_code == 200, explicit.text
    assert explicit.json()["revised_artifact_id"] == derived_artifact_id

    # 8) origin=authored 进入导出链路（预览 + 实际 ZIP 导出）
    export_preview = agent_client.get(f"/api/v1/tasks/{task_id}/export-preview")
    assert export_preview.status_code == 200, export_preview.text
    preview_data = export_preview.json()
    assert preview_data["source"]["artifact_id"] == compiled_artifact_id
    assert preview_data["source"]["origin"] == "authored"
    assert preview_data["derived"]["artifact_id"] == derived_artifact_id

    grant_approval(
        agent_client,
        task_id,
        "export_review",
        payload={"include_pdf": False},
    )
    exported = agent_client.post(
        f"/api/v1/tasks/{task_id}/exports",
        json={"acknowledged_risks": True, "include_pdf": False},
    )
    assert exported.status_code == 201, exported.text
    assert exported.json()["artifact"]["kind"] == "export_bundle"


def test_draft_and_diff_error_codes(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create_task(agent_client, "M5-B errors")
    # 未设置规则包时 scaffold 返回 409 no_rule_pack
    no_pack = agent_client.post(f"/api/v1/tasks/{task_id}/draft/scaffold", json={})
    assert no_pack.status_code == 409, no_pack.text
    assert no_pack.json()["error"]["code"] == "no_rule_pack"
    # 草稿不存在返回 404
    assert agent_client.get(f"/api/v1/tasks/{task_id}/draft").status_code == 404
    assert agent_client.post(f"/api/v1/tasks/{task_id}/draft/compile").status_code == 404
    assert agent_client.post(f"/api/v1/tasks/{task_id}/draft/preview-audit").status_code == 404
    # 无论文原稿时 diff 返回 409 no_thesis_artifact
    no_thesis = agent_client.get(f"/api/v1/tasks/{task_id}/diff")
    assert no_thesis.status_code == 409, no_thesis.text
    assert no_thesis.json()["error"]["code"] == "no_thesis_artifact"

    # 另一个任务编译后，用其 Artifact 跨任务请求 diff 必须 404
    other_task = _create_task(agent_client, "M5-B other")
    _seed_school_rules(agent_client, other_task, "panzhihua_thesis")
    assert (
        agent_client.post(f"/api/v1/tasks/{other_task}/draft/scaffold", json={}).status_code == 200
    )
    compiled = agent_client.post(f"/api/v1/tasks/{other_task}/draft/compile")
    assert compiled.status_code == 200, compiled.text
    other_artifact = compiled.json()["artifact_id"]
    cross = agent_client.get(
        f"/api/v1/tasks/{task_id}/diff", params={"base_artifact_id": other_artifact}
    )
    assert cross.status_code == 404, cross.text
    # 不存在的任务/Artifact 均 404
    assert agent_client.get("/api/v1/tasks/task_missing/diff").status_code == 404
    assert (
        agent_client.get(
            f"/api/v1/tasks/{other_task}/diff", params={"base_artifact_id": "art_missing"}
        ).status_code
        == 404
    )
    # 显式指定当前任务但非 DOCX 的 Artifact 时返回 409 unsupported_artifact
    with _state(agent_client).session_factory() as session:
        rows = TaskStore(session).artifacts(other_task)
        ir_row = next(row for row in rows if row.kind == "document_ir")
        ir_id = ir_row.id
    unsupported = agent_client.get(
        f"/api/v1/tasks/{other_task}/diff", params={"base_artifact_id": ir_id}
    )
    assert unsupported.status_code == 409, unsupported.text
    assert unsupported.json()["error"]["code"] == "unsupported_artifact"

    # 草稿不存在但先 seed 规则再 preview/compile 返回 404；不留半截状态
    assert agent_client.get(f"/api/v1/tasks/{task_id}/draft").status_code == 404


def test_0022_migration_roundtrip_with_seed(tmp_path: Path) -> None:
    url = f"sqlite:///{(tmp_path / 'm5b-roundtrip.db').as_posix()}"
    config = Config(str(ALEMBIC_INI))
    config.attributes["sqlalchemy_url"] = url

    command.upgrade(config, "0021_billing_ledger_and_drop_legacy_tables")
    engine = create_engine(url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO tasks (id, status, goal, content_review, auto_apply_edits, "
                    "created_at, updated_at) VALUES "
                    "('t_m5b', 'created', 'm5b migration', 0, 0, "
                    "'2026-01-01 00:00:00', '2026-01-01 00:00:00')"
                )
            )
        assert "thesis_drafts" not in inspect(engine).get_table_names()

        command.upgrade(config, "head")
        with engine.begin() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "thesis_drafts" in tables
            columns = {
                row[1] for row in conn.execute(text("PRAGMA table_info('thesis_drafts')")).all()
            }
            assert {
                "id",
                "task_id",
                "owner_id",
                "rule_pack_id",
                "version",
                "draft_json",
                "compiled_artifact_id",
                "created_at",
                "updated_at",
            } <= columns
            fks = conn.execute(text("PRAGMA foreign_key_list('thesis_drafts')")).all()
            assert any(row[2] == "tasks" and row[3] == "task_id" for row in fks)
            assert conn.execute(text("SELECT owner_id FROM thesis_drafts LIMIT 1")).all() == []
            conn.execute(
                text(
                    "INSERT INTO thesis_drafts (id, task_id, draft_json, created_at, updated_at) "
                    "VALUES ('draft_1', 't_m5b', '{}', '2026-01-01 00:00:00', "
                    "'2026-01-01 00:00:00')"
                )
            )
            assert (
                conn.execute(
                    text("SELECT owner_id FROM thesis_drafts WHERE id='draft_1'")
                ).scalar_one()
                == "local-user"
            )
            assert (
                conn.execute(
                    text("SELECT version FROM thesis_drafts WHERE id='draft_1'")
                ).scalar_one()
                == 1
            )

        command.downgrade(config, "0021_billing_ledger_and_drop_legacy_tables")
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            assert "thesis_drafts" not in tables
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1
            assert conn.execute(text("SELECT count(*) FROM usage_ledger")).scalar_one() == 0

        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert "thesis_drafts" in inspect(conn).get_table_names()
            assert conn.execute(text("SELECT count(*) FROM tasks")).scalar_one() == 1
    finally:
        engine.dispose()


def test_quota_exceeded_maps_to_http_402_and_draft_purpose_mapping(settings_factory: Any) -> None:
    settings = settings_factory()
    app = create_app(settings)

    @app.get("/api/v1/_test/quota")
    def _raise_quota() -> dict[str, str]:
        raise QuotaExceeded(
            "个人日 Token 额度已用尽（120/100）",
            owner_id="local-user",
            used_tokens=120,
            limit_tokens=100,
        )

    with TestClient(app) as client:
        response = client.get("/api/v1/_test/quota")
    assert response.status_code == 402, response.text
    body = response.json()
    assert body["error"]["code"] == "quota_exceeded"
    assert body["error"]["details"]["used_tokens"] == 120
    assert body["error"]["details"]["limit_tokens"] == 100
    assert body["error"]["details"]["owner_id"] == "local-user"

    # 写作相关 purpose 映射到既有五类 feature，不破坏 FEATURE_VALUES 契约。
    assert FEATURE_VALUES == ("chat", "rewrite", "spec_extract", "audit", "export")
    assert feature_for_purpose("draft") == "rewrite"
    assert feature_for_purpose("authoring") == "rewrite"
    assert feature_for_purpose("thesis_draft") == "rewrite"
    assert feature_for_purpose("writing") == "rewrite"
    assert feature_for_purpose("unknown_purpose") == "chat"


def test_all_builtin_packs_available_for_scaffold(agent_client: TestClient) -> None:
    """快速校验 5 套规则包都能通过 scaffold 接口生成草稿（与单测矩阵同口径）。"""
    for preset in BUILTIN_PACKS:
        task_id = _create_task(agent_client, f"M5-B {preset}")
        _seed_school_rules(agent_client, task_id, preset)
        response = agent_client.post(f"/api/v1/tasks/{task_id}/draft/scaffold", json={})
        assert response.status_code == 200, response.text
        preview = agent_client.post(f"/api/v1/tasks/{task_id}/draft/preview-audit")
        assert preview.status_code == 200, preview.text
        assert preview.json()["fixable_count"] == 0, preview.text
