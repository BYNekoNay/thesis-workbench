"""M4-C PDF 页级视觉对比集成测试。

渲染通过 monkeypatch ``app.services.visual_diff.render_docx`` 用 PyMuPDF 程序化生成
PDF，断言契约字段、图片落盘与短期票据访问、渲染结果复用与 render_unavailable。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pymupdf
from fastapi import FastAPI
from fastapi.testclient import TestClient

from render_engine import RenderResult
from tests.fixtures.docx_files import build_bad_thesis
from tests.support import build_app, grant_approval

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _create_task(client: TestClient, headers: dict[str, str] | None = None) -> str:
    response = client.post("/api/v1/tasks", json={"goal": "M4-C 视觉对比"}, headers=headers)
    assert response.status_code == 201, response.text
    return str(response.json()["task"]["id"])


def _upload_thesis(
    client: TestClient, task_id: str, path: Path, headers: dict[str, str] | None = None
) -> None:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
            headers=headers,
        )
    assert response.status_code == 201, response.text


def _confirm_rules(client: TestClient, task_id: str, headers: dict[str, str] | None = None) -> None:
    grant_approval(client, task_id, "rule_batch")
    seeded = client.post(
        f"/api/v1/tasks/{task_id}/rules/school",
        json={"preset": "panzhihua_thesis"},
        headers=headers,
    )
    assert seeded.status_code == 200, seeded.text
    confirmed = client.post(f"/api/v1/tasks/{task_id}/rules/confirm", headers=headers)
    assert confirmed.status_code == 200, confirmed.text


def _apply_layout(client: TestClient, task_id: str, headers: dict[str, str] | None = None) -> str:
    created = client.post(
        f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"}, headers=headers
    )
    assert created.status_code == 201, created.text
    changeset_id = str(created.json()["id"])
    confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm", headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    confirmation_id = str(confirmed.json()["confirmation_id"])
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
        headers=headers,
    )
    assert approved.status_code == 200, approved.text
    applied = client.post(f"/api/v1/changesets/{changeset_id}/apply", headers=headers)
    assert applied.status_code == 200, applied.text
    return changeset_id


def _write_pdf(path: Path, pages: list[list[str]]) -> None:
    document = pymupdf.open()
    for lines in pages:
        page = document.new_page(width=595, height=842)
        y = 72.0
        for line in lines:
            page.insert_text((72, y), line, fontsize=12)
            y += 24
    document.save(str(path))
    document.close()


def _install_fake_render(monkeypatch: Any, calls: list[str]) -> None:
    def fake_find_soffice(override: Path | None = None) -> Path:
        return Path("fake-soffice")

    def fake_render(source: Path, out_dir: Path, *, soffice: Path | None = None) -> RenderResult:
        calls.append(source.name)
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf = out_dir / f"{source.stem}.pdf"
        if len(calls) == 1:
            _write_pdf(pdf, [["Thesis Page 1", "Original layout"], ["Thesis Page 2", "Same"]])
        else:
            _write_pdf(pdf, [["Thesis Page 1", "FIXED layout"], ["Thesis Page 2", "Same"]])
        return RenderResult(pdf_path=pdf, page_images=(), page_count=2)

    monkeypatch.setattr("app.services.visual_diff.find_soffice", fake_find_soffice)
    monkeypatch.setattr("app.services.visual_diff.render_docx", fake_render)


def test_visual_diff_generates_pages_reuses_render_and_serves_ticket_images(
    settings_factory: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    settings = settings_factory(api_token="secret-token")
    _, client = build_app(settings)
    with client:
        task_id = _create_task(client)
        _upload_thesis(client, task_id, build_bad_thesis(tmp_path / "bad.docx"))
        _confirm_rules(client, task_id)
        changeset_id = _apply_layout(client, task_id)
        calls: list[str] = []
        _install_fake_render(monkeypatch, calls)

        response = client.post(f"/api/v1/changesets/{changeset_id}/visual-diff")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["changeset_id"] == changeset_id
        assert body["base_pages"] == 2
        assert body["revised_pages"] == 2
        assert body["page_delta"] == 0
        assert body["changed_pages"] == 1
        assert [page["page"] for page in body["pages"]] == [1, 2]
        first, second = body["pages"]
        assert first["status"] == "modified"
        assert 0.0 < first["diff_ratio"] < 1.0
        assert first["base_image_url"].endswith("/visual-diff/images/base-001")
        assert first["revised_image_url"].endswith("/visual-diff/images/revised-001")
        assert first["highlight_image_url"].endswith("/visual-diff/images/highlight-001")
        assert second["status"] == "unchanged"
        assert second["diff_ratio"] == 0.0
        assert second["highlight_image_url"] is None
        assert second["base_image_url"] and second["revised_image_url"]
        assert body["ticket"]
        assert body["ticket_expires_in"] == 120

        # 通过短期签名票据访问高亮图。
        image = client.get(f"{first['highlight_image_url']}?ticket={body['ticket']}")
        assert image.status_code == 200, image.text
        assert image.headers["content-type"] == "image/png"
        assert image.content.startswith(PNG_MAGIC)

        # 未授权/非法的图片 ID 被拒绝。
        bad = client.get(f"/api/v1/changesets/{changeset_id}/visual-diff/images/secret-001")
        assert bad.status_code == 404

        # 二次生成复用已落盘的 rendered_pdf，不再调用 LibreOffice。
        calls_before = len(calls)
        again = client.post(f"/api/v1/changesets/{changeset_id}/visual-diff")
        assert again.status_code == 200, again.text
        assert len(calls) == calls_before
        assert again.json()["changed_pages"] == 1


def test_visual_diff_reports_render_unavailable(
    agent_client: TestClient, tmp_path: Path, monkeypatch: Any
) -> None:
    task_id = _create_task(agent_client)
    _upload_thesis(agent_client, task_id, build_bad_thesis(tmp_path / "bad.docx"))
    _confirm_rules(agent_client, task_id)
    changeset_id = _apply_layout(agent_client, task_id)
    monkeypatch.setattr("app.services.visual_diff.find_soffice", lambda override=None: None)

    response = agent_client.post(f"/api/v1/changesets/{changeset_id}/visual-diff")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "render_unavailable"


def test_visual_diff_requires_changeset_applied(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _create_task(agent_client)
    _upload_thesis(agent_client, task_id, build_bad_thesis(tmp_path / "bad.docx"))
    _confirm_rules(agent_client, task_id)
    created = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert created.status_code == 201, created.text
    changeset_id = str(created.json()["id"])

    response = agent_client.post(f"/api/v1/changesets/{changeset_id}/visual-diff")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "changeset_not_applied"


def test_visual_diff_images_require_ticket_in_prod(
    settings_factory: Any, tmp_path: Path, monkeypatch: Any
) -> None:
    settings = settings_factory(app_env="prod", api_token="secret-token")
    _, client = build_app(settings)
    headers = {"Authorization": "Bearer secret-token"}
    with client:
        task_id = _create_task(client, headers)
        _upload_thesis(client, task_id, build_bad_thesis(tmp_path / "bad.docx"), headers)
        _confirm_rules(client, task_id, headers)
        changeset_id = _apply_layout(client, task_id, headers)
        calls: list[str] = []
        _install_fake_render(monkeypatch, calls)

        response = client.post(f"/api/v1/changesets/{changeset_id}/visual-diff", headers=headers)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["ticket"]
        image_url = body["pages"][0]["highlight_image_url"]

        # 未带票据/Token 访问图片被 401 拦截。
        denied = client.get(image_url)
        assert denied.status_code == 401
        # 带短期票据可在不携带 Authorization 的情况下读取图片。
        allowed = client.get(f"{image_url}?ticket={body['ticket']}")
        assert allowed.status_code == 200
        assert allowed.content.startswith(PNG_MAGIC)
        # 票据绑定 changeset：换个 changeset_id 路径被拒绝。
        wrong = client.get(
            f"/api/v1/changesets/other-cs/visual-diff/images/highlight-001?ticket={body['ticket']}"
        )
        assert wrong.status_code == 401
