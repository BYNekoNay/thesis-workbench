"""润色候选与范围选择：按章节 / 指定段落，发送范围必须随之收敛。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.persistence.store import TaskStore
from document_ir import DocumentIR
from model_gateway import MockProvider, ModelGateway
from rule_engine.rewrite import select_paragraphs
from tests.fixtures.docx_files import (
    build_complex_thesis,
    build_long_paragraph_thesis,
    build_multi_section_thesis,
)
from tests.support import grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _prepare(client: TestClient, tmp_path: Path, builder: Any = build_complex_thesis) -> str:
    task_id = client.post("/api/v1/tasks", json={"goal": "按章节润色"}).json()["task"]["id"]
    path = builder(tmp_path / "thesis.docx")
    with path.open("rb") as handle:
        uploaded = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert uploaded.status_code == 201, uploaded.text
    plan = client.get(f"/api/v1/tasks/{task_id}").json()["pending_confirmation"]
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{plan['id']}",
        json={"decision": "approved"},
    )
    assert approved.status_code == 200, approved.text
    # 生成润色会把段落发给外部模型，需要一张已批准的发送范围确认单。
    grant_approval(client, task_id, "rewrite_scope")
    return task_id


def _candidates(client: TestClient, task_id: str) -> dict[str, Any]:
    response = client.get(f"/api/v1/tasks/{task_id}/rewrite-candidates")
    assert response.status_code == 200, response.text
    return response.json()


def _use_mock(client: TestClient, paragraph_id: str, text: str) -> None:
    state = _state(client)
    state.model_gateway = ModelGateway(
        MockProvider(
            payload={
                "suggestions": [
                    {
                        "paragraph_id": paragraph_id,
                        "suggested": text + "（已校对）",
                        "reason": "范围测试",
                        "risk": "low",
                    }
                ]
            }
        ),
        allow_external=False,
        recorder=state.model_gateway.recorder,
        max_attempts=1,
    )


def _slices(client: TestClient, task_id: str):
    with _state(client).session_factory() as session:
        ir_row = next(
            item
            for item in TaskStore(session).artifacts(task_id)
            if item.kind == "document_ir" and item.name.endswith(".ir.json")
        )
        ir = DocumentIR.from_dict(ir_row.content)
    return select_paragraphs(ir, max_paragraphs=50)


def test_candidates_expose_sections_and_paragraphs(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare(agent_client, tmp_path)

    body = _candidates(agent_client, task_id)

    assert body["paragraphs"], "应能列出可润色段落"
    assert body["sections"], "应能按章节分组"
    section_ids = {item["id"] for item in body["sections"]}
    assert all(item["section_id"] in section_ids for item in body["paragraphs"])
    assert body["sections"][0]["title"] == "第一章 绪论"
    assert body["sections"][0]["level"] == 1

    expected = {item.id: item.text for item in _slices(agent_client, task_id)}
    assert all(item["text"] == expected[item["id"]] for item in body["paragraphs"])


def test_section_filter_limits_sending_scope(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    body = _candidates(agent_client, task_id)
    section = body["sections"][0]
    section_paragraphs = [
        item for item in body["paragraphs"] if item["section_id"] == section["id"]
    ]
    target = section_paragraphs[0]
    _use_mock(agent_client, target["id"], target["text"])

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/suggestions",
        json={"section_ids": [section["id"]]},
    )

    assert response.status_code == 201, response.text
    result = response.json()
    scope_locators = set(result["sending_scope"]["paragraphs"])
    section_locators = {item["locator"] for item in section_paragraphs[:5]}
    assert scope_locators <= section_locators
    assert target["locator"] in scope_locators
    assert result["suggestions"][0]["paragraph_node_id"] == target["id"]


def test_paragraph_id_filter_limits_sending_scope(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)
    target = _candidates(agent_client, task_id)["paragraphs"][0]
    _use_mock(agent_client, target["id"], target["text"])

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/suggestions",
        json={"paragraph_ids": [target["id"]]},
    )

    assert response.status_code == 201, response.text
    assert response.json()["sending_scope"]["paragraphs"] == [target["locator"]]


def test_unknown_section_is_rejected(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path)

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/suggestions",
        json={"section_ids": ["par_not-a-real-section"]},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_rewritable_paragraph"


def test_candidates_require_parsed_thesis(agent_client: TestClient) -> None:
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "润色"}).json()["task"]["id"]

    response = agent_client.get(f"/api/v1/tasks/{task_id}/rewrite-candidates")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_thesis_artifact"


def test_candidates_beyond_first_five_can_be_selected(
    agent_client: TestClient, tmp_path: Path
) -> None:
    task_id = _prepare(agent_client, tmp_path, builder=build_multi_section_thesis)
    paragraphs = _candidates(agent_client, task_id)["paragraphs"]
    assert len(paragraphs) == 8

    target = paragraphs[-1]  # 第 8 段：不在默认前 5 段内
    _use_mock(agent_client, target["id"], target["text"])

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/suggestions",
        json={"paragraph_ids": [target["id"]]},
    )

    assert response.status_code == 201, response.text
    assert response.json()["sending_scope"]["paragraphs"] == [target["locator"]]


def test_section_filter_keeps_max_paragraphs(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path, builder=build_multi_section_thesis)
    body = _candidates(agent_client, task_id)
    assert [section["title"] for section in body["sections"]] == ["第一章 绪论", "第二章 方法"]
    second = body["sections"][1]
    second_paragraphs = [item for item in body["paragraphs"] if item["section_id"] == second["id"]]
    assert len(second_paragraphs) == 4
    _use_mock(agent_client, second_paragraphs[0]["id"], second_paragraphs[0]["text"])

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/suggestions",
        json={"section_ids": [second["id"]], "max_paragraphs": 2},
    )

    assert response.status_code == 201, response.text
    scope = response.json()["sending_scope"]["paragraphs"]
    assert len(scope) == 2
    assert set(scope) <= {item["locator"] for item in second_paragraphs}


def test_candidates_carry_estimated_pages(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path, builder=build_long_paragraph_thesis)
    paragraphs = _candidates(agent_client, task_id)["paragraphs"]

    assert paragraphs
    pages = [item["estimated_page"] for item in paragraphs]
    assert all(isinstance(page, int) and page >= 1 for page in pages)
    assert pages == sorted(pages)
    assert max(pages) > 1, "30 个长段落应估算出多页"


def test_page_range_filter_limits_sending_scope(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _prepare(agent_client, tmp_path, builder=build_long_paragraph_thesis)
    paragraphs = _candidates(agent_client, task_id)["paragraphs"]
    page_two = [item for item in paragraphs if item["estimated_page"] == 2]
    assert page_two, "应存在估算第 2 页的候选段落"

    target = page_two[0]
    _use_mock(agent_client, target["id"], target["text"])

    response = agent_client.post(
        f"/api/v1/tasks/{task_id}/suggestions",
        json={"page_from": 2, "page_to": 2},
    )

    assert response.status_code == 201, response.text
    scope = response.json()["sending_scope"]["paragraphs"]
    assert target["locator"] in scope
    assert set(scope) <= {item["locator"] for item in page_two}
