"""确定性分析/修复接口：审计、两键修复、应用与幂等。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from docx import Document
from fastapi.testclient import TestClient

from tests.fixtures.docx_files import build_bad_thesis

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _upload(client: TestClient, task_id: str, path: Path) -> None:
    with path.open("rb") as handle:
        client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )


def _task_with(client: TestClient, tmp_path: Path, name: str, build) -> str:
    task_id = client.post("/api/v1/tasks", json={"goal": name}).json()["task"]["id"]
    _upload(client, task_id, build(tmp_path / f"{name}.docx"))
    return task_id


def _stub_school_pack(tmp_path: Path, monkeypatch) -> None:
    root = tmp_path / "packs"
    root.mkdir()
    payload = {
        "school": "测试大学",
        "source_file": "要求.doc",
        "rules": [
            {
                "path": "page.margins.top_mm",
                "value": 30.0,
                "page": 3,
                "quote": "论文上边距为 3.0 厘米",
            },
            {
                "path": "styles.body.line_spacing_pt",
                "value": 20.0,
                "page": 2,
                "quote": "正文行距为固定值 20 磅",
            },
        ],
    }
    (root / "stub.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("rule_engine.school_packs.DATA_DIR", root)


def test_audit_run_requires_rule_pack(agent_client: TestClient, tmp_path: Path) -> None:
    task_id = _task_with(agent_client, tmp_path, "no-pack", build_bad_thesis)

    response = agent_client.post(f"/api/v1/tasks/{task_id}/audit/run")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_rule_pack"


def test_audit_run_with_confirmed_school_pack(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    _stub_school_pack(tmp_path, monkeypatch)
    task_id = _task_with(agent_client, tmp_path, "with-pack", build_bad_thesis)

    seeded = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text
    assert seeded.json()["status"] == "confirmed"
    again = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert again.status_code == 200 and again.json()["checksum"] == seeded.json()["checksum"]

    audited = agent_client.post(f"/api/v1/tasks/{task_id}/audit/run")
    assert audited.status_code == 200, audited.text
    body = audited.json()
    assert body["counts"]["P1"] >= 1
    assert body["checksum"]


def test_school_pack_can_seed_multiple_tasks(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    """同一学校包写进不同任务时不能撞 (pack_id, version) 主键。"""
    _stub_school_pack(tmp_path, monkeypatch)
    first = _task_with(agent_client, tmp_path, "pack-a", build_bad_thesis)
    second = _task_with(agent_client, tmp_path, "pack-b", build_bad_thesis)

    for task_id in (first, second):
        response = agent_client.post(
            f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"}
        )
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "confirmed"


def test_layout_changeset_applies_margins_and_is_idempotent(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    """排版修复（layout ChangeSet）：按规则包把页边距/行距写进副本，重复创建无可修项。"""
    from docx_engine import parse_docx

    _stub_school_pack(tmp_path, monkeypatch)
    task_id = _task_with(agent_client, tmp_path, "typography", build_bad_thesis)
    seeded = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text

    created = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert created.status_code == 201, created.text
    changeset_id = created.json()["id"]
    assert created.json()["items"]

    applied = agent_client.post(f"/api/v1/changesets/{changeset_id}/apply")
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["artifact"]["kind"] == "patched_docx"
    assert body["changes"]

    downloaded = agent_client.get(str(body["artifact"]["download_path"]))
    fixed = tmp_path / "typography.docx"
    fixed.write_bytes(downloaded.content)
    ir = parse_docx(fixed, filename=fixed.name, sha256="0" * 64, size_bytes=fixed.stat().st_size)
    assert ir.sections[0].margins_mm["top"] == pytest.approx(30.0, abs=0.2)

    # 样式里的 1.5 倍行距也要被识别并改成固定 20 磅（不能只看段落直接格式）。
    document = Document(str(fixed))
    body_para = next(
        p
        for p in document.paragraphs
        if p.text.strip() and p.style is not None and p.style.name == "Normal"
    )
    spacing_pt = getattr(body_para.paragraph_format.line_spacing, "pt", None)
    assert spacing_pt == pytest.approx(20.0, abs=0.2)

    # 修复后基线已合规：再建 layout 草稿应无可修项。
    again = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert again.status_code == 409
    assert again.json()["error"]["code"] == "nothing_to_fix"


def test_layout_changeset_requires_parsed_thesis(agent_client: TestClient) -> None:
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "空任务"}).json()["task"]["id"]

    response = agent_client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "no_thesis_artifact"
