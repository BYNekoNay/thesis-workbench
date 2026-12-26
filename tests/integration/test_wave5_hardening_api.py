"""Wave 5 API 行为：PDF 审计必须显式提示版式能力降级。"""

from __future__ import annotations

import json
from pathlib import Path

import pymupdf
from fastapi.testclient import TestClient


def test_pdf_audit_returns_explicit_warnings(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    packs = tmp_path / "packs"
    packs.mkdir()
    (packs / "stub.json").write_text(
        json.dumps(
            {
                "school": "测试大学",
                "source_file": "要求.doc",
                "rules": [
                    {
                        "path": "page.margins.top_mm",
                        "value": 30.0,
                        "page": 1,
                        "quote": "上边距 30mm",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr("rule_engine.school_packs.DATA_DIR", packs)

    pdf_path = tmp_path / "thesis.pdf"
    pdf = pymupdf.open()
    page = pdf.new_page()
    page.insert_text((72, 72), "1 绪论\nThis is a PDF thesis.")
    pdf.save(str(pdf_path))
    pdf.close()

    task_id = agent_client.post("/api/v1/tasks", json={"goal": "pdf-audit"}).json()["task"]["id"]
    with pdf_path.open("rb") as handle:
        uploaded = agent_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (pdf_path.name, handle, "application/pdf")},
            data={"role": "thesis"},
        )
    assert uploaded.status_code in (200, 201), uploaded.text
    seeded = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text

    response = agent_client.post(f"/api/v1/tasks/{task_id}/audit/run")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["warnings"], "PDF 审计必须返回能力降级提示"
    assert any("PDF" in warning for warning in body["warnings"])
    assert body["report"]["warnings"] == body["warnings"]
