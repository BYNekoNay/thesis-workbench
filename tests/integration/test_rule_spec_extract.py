"""内置规则包目录与「规范文档 → 草稿规则包」API 集成测试。"""

from __future__ import annotations

from pathlib import Path
from typing import cast

from docx import Document
from fastapi import FastAPI
from fastapi.testclient import TestClient

from model_gateway import PrivacyBlocked

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

SPEC_TEXT = """XX大学本科毕业论文格式规范
1. 纸张与页边距：A4纸；上下页边距2.5cm，左右页边距3.0cm。
2. 正文：小四号宋体，西文Times New Roman，固定行距20磅，首行缩进2字符，两端对齐。
3. 一级标题：三号黑体，居中；二级标题：四号黑体，左对齐。
4. 中文摘要：小四号宋体，300字左右；关键词3-5个，分号分隔。
5. 表格采用三线表，表题置于表格上方，五号黑体居中。
6. 参考文献：五号宋体，Times New Roman，悬挂缩进0.74cm。
7. 论文前置部分应包括中英文摘要和目录。
"""


def _task(client: TestClient) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "规范抽取规则包"})
    assert response.status_code == 201, response.text
    return response.json()["task"]["id"]


def _spec_docx(path: Path) -> Path:
    document = Document()
    for line in SPEC_TEXT.splitlines():
        document.add_paragraph(line)
    document.save(str(path))
    return path


def test_list_builtin_rule_packs_catalog(agent_client: TestClient) -> None:
    response = agent_client.get("/api/v1/rules/packs")
    assert response.status_code == 200, response.text
    body = response.json()
    packs = body["packs"]
    by_id = {item["id"]: item for item in packs}
    assert {
        "gb_t_7713_1_undergrad",
        "gb_t_7713_1_master",
        "engineering_thesis_general",
        "humanities_thesis_general",
        "panzhihua_thesis",
    } <= set(by_id)
    for item in packs:
        assert set(item) == {
            "id",
            "name",
            "description",
            "category",
            "rule_count",
            "document_type",
        }
        assert item["rule_count"] > 0
        assert item["description"]
        assert item["document_type"] == "thesis"
    categories = [str(item["category"]) for item in packs]
    assert categories[0] == "national"
    order: dict[str, int] = {"national": 0, "discipline": 1, "school": 2}
    assert categories == sorted(categories, key=lambda category: order.get(category, 9))


def test_from_spec_text_creates_draft_and_version_chain(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/from-spec",
        json={"spec_text": SPEC_TEXT, "filename": "XX大学格式规范.txt"},
    )
    assert response.status_code == 201, response.text
    body = response.json()

    pack = body["pack"]
    assert pack["pack_id"] == f"spec-{task_id[-12:]}"
    assert pack["version"] == 1
    assert pack["parent_version"] is None
    assert pack["status"] == "draft"
    assert pack["school"] == "XX大学"
    assert body["extracted_count"] == len(pack["rules"]) > 10
    assert body["used_llm"] is False
    assert body["evidence"]
    first_evidence = next(
        item for item in body["evidence"] if item["path"] == "styles.body.size_pt"
    )
    assert first_evidence["value"] == 12.0
    assert first_evidence["evidence"]
    assert 0 < first_evidence["confidence"] <= 1
    assert first_evidence["line"] is not None
    paths = {rule["path"] for rule in pack["rules"]}
    assert "styles.body.size_pt" in paths
    assert "page.margins.left_mm" in paths
    # 摘要字数已从“未识别条款”升级为真实规则（300 字左右 → 270-330 字）
    assert "abstract.zh.min_chars" in paths
    assert "abstract.zh.max_chars" in paths
    assert not any("摘要字数" in item for item in body["unresolved_clauses"])
    abstract_rules = {
        item["path"]: item for item in pack["rules"] if item["path"].startswith("abstract.zh.")
    }
    assert abstract_rules["abstract.zh.min_chars"]["value"] == 270
    assert abstract_rules["abstract.zh.max_chars"]["value"] == 330
    assert any(item["path"] == "abstract.zh.min_chars" for item in body["evidence"])

    current = agent_client.get(f"/api/v1/tasks/{task_id}/rules")
    assert current.status_code == 200, current.text
    assert current.json()["pack_id"] == pack["pack_id"]
    assert current.json()["status"] == "draft"

    second = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/from-spec",
        json={"spec_text": SPEC_TEXT, "school": "XX大学"},
    )
    assert second.status_code == 201, second.text
    second_pack = second.json()["pack"]
    assert second_pack["version"] == 2
    assert second_pack["parent_version"] == 1

    versions = agent_client.get(f"/api/v1/rule-packs/{pack['pack_id']}/versions")
    assert versions.status_code == 200, versions.text
    assert [item["version"] for item in versions.json()["versions"]] == [1, 2]
    assert all(item["status"] == "draft" for item in versions.json()["versions"])


def test_from_spec_pack_still_requires_confirmation_gate(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    created = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/from-spec", json={"spec_text": SPEC_TEXT}
    )
    assert created.status_code == 201, created.text
    draft = created.json()["pack"]
    assert draft["status"] == "draft"

    refused = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "rule_approval_required"

    requested = agent_client.post(f"/api/v1/tasks/{task_id}/rules/request-confirmation")
    assert requested.status_code == 200, requested.text
    confirmation = requested.json()
    assert confirmation["kind"] == "rule_batch"

    approved = agent_client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    confirmed = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert confirmed.status_code == 200, confirmed.text
    body = confirmed.json()
    assert body["status"] == "confirmed"
    assert body["version"] == draft["version"] + 1
    assert len(body["rules"]) == len(draft["rules"])


def test_from_spec_accepts_uploaded_guideline_artifact(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _task(agent_client)
    spec_path = _spec_docx(tmp_path / "XX大学格式规范.docx")
    with spec_path.open("rb") as handle:
        uploaded = agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (spec_path.name, handle, DOCX_MIME)},
            data={"role": "guideline"},
        )
    assert uploaded.status_code == 201, uploaded.text
    artifact = uploaded.json()

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/from-spec",
        json={"spec_artifact_id": artifact["id"]},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["extracted_count"] > 10
    rule = next(item for item in body["pack"]["rules"] if item["path"] == "styles.body.size_pt")
    assert rule["source"]["file"] == "XX大学格式规范.docx"
    assert rule["source"]["quote"]
    assert any(item["evidence"] for item in body["evidence"])
    assert body["pack"]["status"] == "draft"


def test_from_spec_rejects_invalid_input_and_empty_extraction(agent_client: TestClient) -> None:
    task_id = _task(agent_client)
    neither = agent_client.post(f"/api/v1/tasks/{task_id}/rules/from-spec", json={})
    assert neither.status_code == 422, neither.text
    assert neither.json()["error"]["code"] == "invalid_spec_input"

    both = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/from-spec",
        json={"spec_text": SPEC_TEXT, "spec_artifact_id": "art-1"},
    )
    assert both.status_code == 422, both.text
    assert both.json()["error"]["code"] == "invalid_spec_input"

    no_rules = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/from-spec",
        json={"spec_text": "今天天气很好，大家都很开心。"},
    )
    assert no_rules.status_code == 422, no_rules.text
    error = no_rules.json()["error"]
    assert error["code"] == "no_rules_extracted"
    assert "unresolved_clauses" in error["details"]
    assert "warnings" in error["details"]

    # 未抽取成功时不应写入规则包
    assert agent_client.get(f"/api/v1/tasks/{task_id}/rules").status_code == 404


def test_from_spec_llm_enhancement_blocked_by_gate_degrades(
    agent_client: TestClient, monkeypatch
) -> None:
    task_id = _task(agent_client)

    def blocked(request, *, task_id=None):
        raise PrivacyBlocked("外部模型调用需要 allow_external 授权")

    app = cast(FastAPI, agent_client.app)
    monkeypatch.setattr(app.state.model_gateway, "complete", blocked)
    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/rules/from-spec",
        json={"spec_text": SPEC_TEXT, "use_llm": True},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["used_llm"] is False
    assert body["extracted_count"] > 10
    assert any("allow_external=false" in warning for warning in body["warnings"])
