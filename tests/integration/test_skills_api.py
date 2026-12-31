"""v1.7：扩展技能箱 API 集成测试（导师批注 / 参考文献 / 学术体检 / 任意版本 Diff）。

红线断言：所有改字结果只进待审提案队列（``status=pending``），不写回文档、
不产生派生 Artifact；参考文献提案不得编造缺失字段。
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

from docx import Document
from fastapi.testclient import TestClient

from tests.fixtures.docx_files import build_commented_thesis
from tests.support import build_app

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _upload(client: TestClient, task_id: str, path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _setup(client: TestClient, tmp_path: Path) -> tuple[str, Path, dict[str, Any]]:
    source = build_commented_thesis(tmp_path / "commented.docx")
    created = client.post("/api/v1/tasks", json={"goal": "v1.7 扩展技能"})
    assert created.status_code == 201, created.text
    task_id = created.json()["task"]["id"]
    artifact = _upload(client, task_id, source)
    return task_id, source, artifact


def _artifact_ids(client: TestClient, task_id: str) -> list[str]:
    detail = client.get(f"/api/v1/tasks/{task_id}")
    assert detail.status_code == 200, detail.text
    return [item["id"] for item in detail.json()["artifacts"]]


def test_comment_proposals_stay_pending_and_never_touch_document(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, source, artifact = _setup(client, tmp_path)
        before_ids = _artifact_ids(client, task_id)
        source_sha = hashlib.sha256(source.read_bytes()).hexdigest()

        listed = client.get(f"/api/v1/tasks/{task_id}/skills/comments")
        assert listed.status_code == 200, listed.text
        payload = listed.json()
        assert payload["total"] == 3
        assert payload["artifact_id"] == artifact["id"]
        availability = {
            item["comment_id"]: item["deterministic_available"] for item in payload["comments"]
        }
        assert availability == {"0": True, "1": True, "2": False}
        assert payload["comments"][0]["paragraph_locator"] == "docx:body/p[7]"
        assert payload["comments"][0]["quoted_text"] == "我觉得这个方法非常好用"

        proposed = client.post(
            f"/api/v1/tasks/{task_id}/skills/comments/propose",
            json={"items": [{"comment_id": "0"}, {"comment_id": "1"}, {"comment_id": "2"}]},
        )
        assert proposed.status_code == 200, proposed.text
        body = proposed.json()
        assert len(body["created"]) == 2
        assert len(body["skipped"]) == 1
        assert body["skipped"][0]["key"] == "2"
        assert body["skipped"][0]["needs_manual"] is True
        assert "需人工补齐" in body["skipped"][0]["reason"]
        assert {row["status"] for row in body["created"]} == {"pending"}
        suggested = {row["locator"]: row["suggested"] for row in body["created"]}
        assert "本文认为该方法具有较好的适用性" in suggested["docx:body/p[7]"]
        assert "这部分内容与主题无关" not in suggested["docx:body/p[8]"]

        edits = client.get(f"/api/v1/tasks/{task_id}/edits")
        assert edits.status_code == 200, edits.text
        rows = edits.json()["edits"]
        assert len(rows) == 2
        assert {row["status"] for row in rows} == {"pending"}

        # 提案不产生派生 Artifact，也不改动原稿字节。
        assert _artifact_ids(client, task_id) == before_ids
        downloaded = client.get(artifact["download_path"])
        assert downloaded.status_code == 200
        assert hashlib.sha256(downloaded.content).hexdigest() == source_sha

        # 幂等：重复触发不会制造重复提案。
        again = client.post(
            f"/api/v1/tasks/{task_id}/skills/comments/propose",
            json={"items": [{"comment_id": "0"}, {"comment_id": "1"}]},
        )
        assert again.status_code == 200, again.text
        assert len(client.get(f"/api/v1/tasks/{task_id}/edits").json()["edits"]) == 2


def test_comment_proposal_accepts_user_supplied_text(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source, _artifact = _setup(client, tmp_path)
        proposed = client.post(
            f"/api/v1/tasks/{task_id}/skills/comments/propose",
            json={
                "items": [
                    {
                        "comment_id": "2",
                        "suggested_text": "实验数据见下表，并补充与基线方法的对比实验。",
                        "note": "按导师意见补充对比实验",
                    }
                ]
            },
        )
        assert proposed.status_code == 200, proposed.text
        body = proposed.json()
        assert len(body["created"]) == 1
        assert body["skipped"] == []
        assert body["created"][0]["suggested"].startswith("实验数据见下表，并补充")
        assert "导师批注" in body["created"][0]["reason"]


def test_comment_response_table_html_is_self_contained(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source, _artifact = _setup(client, tmp_path)
        client.post(
            f"/api/v1/tasks/{task_id}/skills/comments/propose",
            json={"items": [{"comment_id": "0"}]},
        )
        response = client.get(f"/api/v1/tasks/{task_id}/skills/comments/response-table")
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/html")
        html = response.text
        assert "导师意见逐条修改回复表" in html
        assert "@media print" in html
        assert "张老师" in html
        assert "李老师" in html
        assert "待审阅" in html
        assert "未处理" in html
        assert "本文认为该方法具有较好的适用性" in html
        assert "http://" not in html and "https://" not in html


def test_reference_proposals_never_fabricate_missing_fields(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source, _artifact = _setup(client, tmp_path)
        listed = client.get(f"/api/v1/tasks/{task_id}/skills/references")
        assert listed.status_code == 200, listed.text
        entries = listed.json()["entries"]
        assert len(entries) == 2
        first, second = entries
        codes = {issue["code"] for issue in first["issues"]}
        assert "reference_fullwidth_punctuation" in codes
        assert "reference_missing_year" in codes
        assert first["deterministic_available"] is True
        assert "出版年份" in first["missing_fields"]
        assert second["issues"] == []

        proposed = client.post(
            f"/api/v1/tasks/{task_id}/skills/references/propose",
            json={"items": [{"locator": first["locator"]}, {"locator": second["locator"]}]},
        )
        assert proposed.status_code == 200, proposed.text
        body = proposed.json()
        assert len(body["created"]) == 1
        assert len(body["skipped"]) == 1
        assert body["skipped"][0]["needs_manual"] is False
        created = body["created"][0]
        assert created["status"] == "pending"
        assert created["suggested"].startswith("[1]")
        assert "[J]" in created["suggested"]
        # 防编造：只做全角/空白规范化，不补年份、不补作者。
        assert "2023" not in created["suggested"]
        assert "2024" not in created["suggested"]
        assert "张三" in created["suggested"]
        assert "需人工补齐" in created["reason"]
        assert "出版年份" in created["reason"]


def test_academic_check_is_read_only_and_proposals_require_user_text(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source, _artifact = _setup(client, tmp_path)
        before_ids = _artifact_ids(client, task_id)
        checked = client.post(f"/api/v1/tasks/{task_id}/skills/academic-check")
        assert checked.status_code == 200, checked.text
        body = checked.json()
        alignment = body["keyword_alignment"]
        assert alignment["zh_count"] == 3
        assert alignment["en_count"] == 2
        assert alignment["count_match"] is False
        assert alignment["zh_locator"] == "docx:body/p[2]"
        assert any("数量不一致" in item for item in alignment["differences"])
        matched = {(issue["locator"], issue["matched_text"]) for issue in body["issues"]}
        assert ("docx:body/p[7]", "我觉得") in matched
        assert ("docx:body/p[7]", "非常好用") in matched
        assert ("docx:body/p[8]", "众所周知") in matched
        assert _artifact_ids(client, task_id) == before_ids

        empty = client.post(
            f"/api/v1/tasks/{task_id}/skills/academic-check/propose",
            json={"items": [{"locator": "docx:body/p[7]", "matched_text": "我觉得"}]},
        )
        assert empty.status_code == 200, empty.text
        assert empty.json()["created"] == []
        assert empty.json()["skipped"][0]["needs_manual"] is True

        filled = client.post(
            f"/api/v1/tasks/{task_id}/skills/academic-check/propose",
            json={
                "items": [
                    {
                        "locator": "docx:body/p[7]",
                        "matched_text": "我觉得",
                        "suggested_text": "本文认为该方法具有较好的适用性，值得在学院推广。",
                    }
                ]
            },
        )
        assert filled.status_code == 200, filled.text
        assert len(filled.json()["created"]) == 1
        assert filled.json()["created"][0]["status"] == "pending"
        assert _artifact_ids(client, task_id) == before_ids


def test_diff_between_two_explicit_versions(
    settings_factory: Callable[..., Any], tmp_path: Path
) -> None:
    _app, client = build_app(settings_factory())
    with client:
        task_id, _source, first = _setup(client, tmp_path)
        revised_path = tmp_path / "revised.docx"
        document = Document()
        document.add_heading("第一章 绪论", level=1)
        document.add_paragraph("本文研究论文格式规范的自动化检查方法与评价体系。")
        document.save(str(revised_path))
        second = _upload(client, task_id, revised_path)

        response = client.get(
            f"/api/v1/tasks/{task_id}/diff",
            params={
                "base_artifact_id": first["id"],
                "revised_artifact_id": second["id"],
                "only_changes": True,
            },
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["base_artifact_id"] == first["id"]
        assert payload["revised_artifact_id"] == second["id"]
        assert payload["has_revisions"] is True
        assert payload["only_changes"] is True
        assert any(item["status"] != "unchanged" for item in payload["paragraphs"])

        swapped = client.get(
            f"/api/v1/tasks/{task_id}/diff",
            params={"base_artifact_id": second["id"], "revised_artifact_id": first["id"]},
        )
        assert swapped.status_code == 200, swapped.text
        assert swapped.json()["base_artifact_id"] == second["id"]

        foreign = client.get(
            f"/api/v1/tasks/{task_id}/diff",
            params={"base_artifact_id": "artifact-not-exist"},
        )
        assert foreign.status_code == 404
