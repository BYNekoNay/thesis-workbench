"""审计记录导出：解析器、规则版本、模型调用、用户确认与所有变更都在一份 JSON 里。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.persistence.store import TaskStore
from document_ir import DocumentIR
from model_gateway import MockProvider, ModelGateway
from rule_engine.rewrite import select_paragraphs
from tests.fixtures.docx_files import build_bad_thesis, build_template_docx
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


# ------------------------------------------------------------------ 辅助


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _create(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "按模板检查并修复论文格式"})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _upload(client: TestClient, task_id: str, path: Path, role: str) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _pending(client: TestClient, task_id: str) -> dict[str, Any]:
    body = client.get(f"/api/v1/tasks/{task_id}").json()
    assert body["pending_confirmation"] is not None, body
    return body["pending_confirmation"]


def _approve(client: TestClient, task_id: str) -> None:
    confirmation = _pending(client, task_id)
    response = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation['id']}",
        json={"decision": "approved"},
    )
    assert response.status_code == 200, response.text


def _prepare_rules_task(client: TestClient, tmp_path: Path) -> str:
    task_id = _create(client)
    _upload(client, task_id, build_template_docx(tmp_path / "template.docx"), "template")
    _upload(client, task_id, build_bad_thesis(tmp_path / "thesis.docx"), "thesis")
    _approve(client, task_id)  # task_plan
    _approve(client, task_id)  # inspection_review
    assert _pending(client, task_id)["kind"] == "rule_batch"
    # 后面会生成润色建议（外发正文），前置授权按人已批准处理。
    grant_approval(client, task_id, "rewrite_scope")
    grant_approval(client, task_id, "suggestion_review")
    return task_id


def _accept_one_suggestion(client: TestClient, task_id: str) -> dict[str, Any]:
    state = _state(client)
    with state.session_factory() as session:
        ir_row = next(
            item
            for item in TaskStore(session).artifacts(task_id)
            if item.kind == "document_ir" and item.name.endswith("thesis.docx.ir.json")
        )
        ir = DocumentIR.from_dict(ir_row.content)
    target = select_paragraphs(ir, max_paragraphs=1, min_chars=5)[0]

    state.model_gateway = ModelGateway(
        MockProvider(
            payload={
                "suggestions": [
                    {
                        "paragraph_id": target.id,
                        "suggested": target.text + "（已校对）",
                        "reason": "测试用建议",
                        "risk": "low",
                    }
                ]
            }
        ),
        allow_external=False,
        recorder=state.model_gateway.recorder,
        max_attempts=1,
    )
    created = client.post(
        f"/api/v1/tasks/{task_id}/suggestions",
        json={"min_chars": 5},
    )
    assert created.status_code == 201, created.text
    suggestion = created.json()["suggestions"][0]
    decided = client.post(
        f"/api/v1/suggestions/{suggestion['id']}/decision",
        json={"decision": "accepted"},
    )
    assert decided.status_code == 200, decided.text
    return decided.json()


# ------------------------------------------------------------------ 主流程


def test_export_contains_full_audit_trail(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)
    _approve(agent_client, task_id)  # rule_batch → audit_review

    audit = agent_client.get(f"/api/v1/tasks/{task_id}/audit").json()

    plan = agent_client.post(f"/api/v1/tasks/{task_id}/patch-plans", json={})
    assert plan.status_code == 201, plan.text
    plan_id = plan.json()["id"]
    assert plan.json()["operations"], "坏论文应有可自动修复的页边距/字号问题"
    assert agent_client.post(f"/api/v1/patch-plans/{plan_id}/confirm").status_code == 200
    applied = agent_client.post(f"/api/v1/patch-plans/{plan_id}/apply")
    assert applied.status_code == 200, applied.text
    derived = applied.json()["artifact"]

    suggestion = _accept_one_suggestion(agent_client, task_id)

    response = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["schema_version"] == "task-audit-export/v1"
    assert len(body["checksum"]) == 64
    assert body["task"]["id"] == task_id
    assert body["task"]["status"] == "awaiting_confirmation"
    assert body["task"]["rule_pack_version"] == 1
    assert body["task"]["content_review"] is False

    # 解析器：模板与论文各一份 IR。
    documents = {item["filename"]: item for item in body["documents"]}
    assert set(documents) == {"template.docx", "thesis.docx"}
    for document in documents.values():
        assert document["parser"] == "python-docx"
        assert document["parser_version"]
        assert document["sha256"]
        assert document["counts"]["paragraph"] > 0
    assert documents["template.docx"]["role"] == "template"
    assert documents["thesis.docx"]["role"] == "thesis"

    # 规则版本。
    rules = agent_client.get(f"/api/v1/tasks/{task_id}/rules").json()
    assert body["rule_pack"]["version"] == rules["version"]
    assert body["rule_pack"]["status"] == "confirmed"
    assert body["rule_pack"]["checksum"] == rules["checksum"]
    assert body["rule_pack"]["content"]["rules"]

    # 用户确认。
    kinds = {item["kind"]: item for item in body["confirmations"]}
    assert {"task_plan", "inspection_review", "rule_batch", "audit_review"} <= set(kinds)
    assert kinds["rule_batch"]["status"] == "approved"
    assert kinds["rule_batch"]["items"]
    assert kinds["audit_review"]["status"] == "pending"

    # 审计报告与模型调用摘要。
    assert len(body["audit_reports"]) == 1
    assert body["audit_reports"][0]["content"]["counts"] == audit["counts"]
    assert body["summary"]["audit_counts"] == audit["counts"]
    assert len(body["model_calls"]) == 1
    call = body["model_calls"][0]
    assert call["purpose"] == "rewrite"
    assert call["status"] == "succeeded"
    assert len(call["prompt_sha256"]) == 64
    assert "content" not in call and "text" not in call

    # 所有变更：计划、应用结果、派生 Artifact。
    assert len(body["patch_plans"]) == 1
    exported_plan = body["patch_plans"][0]
    assert exported_plan["status"] == "applied"
    assert exported_plan["applied_artifact_id"] == derived["id"]
    assert exported_plan["result"]["changes"]
    assert exported_plan["confirmed_at"] and exported_plan["applied_at"]
    assert [item["id"] for item in body["derived_artifacts"]] == [derived["id"]]
    assert body["derived_artifacts"][0]["origin"] == "derived"

    # 原稿仍在，派生稿哈希与原稿不同。
    original_shas = {item["sha256"] for item in body["artifacts"] if item["role"] == "thesis"}
    assert original_shas
    assert derived["sha256"] not in original_shas
    assert derived["sha256"] in {item["sha256"] for item in body["artifacts"]}

    # 润色建议与决策。
    assert body["suggestions"][0]["id"] == suggestion["id"]
    assert body["suggestions"][0]["status"] == "accepted"
    assert body["suggestions"][0]["decided_at"]
    assert body["summary"]["suggestions"] == {"accepted": 1}

    # 事件流完整且有序。
    seqs = [item["seq"] for item in body["events"]]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs))
    event_types = {item["type"] for item in body["events"]}
    assert {"task.created", "artifact.created", "confirmation.resolved"} <= event_types
    assert body["summary"]["events"] == len(body["events"])

    assert "api_key" not in json.dumps(body, ensure_ascii=False)


def test_export_checksum_is_stable_and_downloadable(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare_rules_task(agent_client, tmp_path)

    first = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export").json()
    second = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export").json()

    assert first["checksum"] == second["checksum"]
    assert {k: v for k, v in first.items() if k != "generated_at"} == {
        k: v for k, v in second.items() if k != "generated_at"
    }

    download = agent_client.get(
        f"/api/v1/tasks/{task_id}/audit-export", params={"download": "true"}
    )
    assert download.status_code == 200
    assert "attachment" in download.headers["content-disposition"]
    assert task_id in download.headers["content-disposition"]
    assert download.json()["checksum"] == first["checksum"]


def test_export_of_bare_task_is_empty_but_valid(agent_client: TestClient) -> None:
    task_id = _create(agent_client)

    response = agent_client.get(f"/api/v1/tasks/{task_id}/audit-export")
    assert response.status_code == 200, response.text
    body = response.json()

    assert body["documents"] == []
    assert body["rule_pack"] is None
    assert body["audit_reports"] == []
    assert body["patch_plans"] == []
    assert body["rewrite_applications"] == []
    assert body["derived_artifacts"] == []
    assert body["suggestions"] == []
    assert body["model_calls"] == []
    assert body["summary"]["confirmations"] == {"pending": 1}
    assert body["events"], "创建任务至少应有 task.created"
    assert body["checksum"]


def test_export_unknown_task_is_404(agent_client: TestClient) -> None:
    response = agent_client.get("/api/v1/tasks/task_missing/audit-export")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
