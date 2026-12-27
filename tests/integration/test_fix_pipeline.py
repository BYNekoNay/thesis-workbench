"""统一修复管线与排版修复：复核、收敛、人工项与幂等。

M4-A：旧 /fixes/run 与 /fixes/typography HTTP 端点已下线。统一管线直接调用
``run_fix_pipeline``（仍是 agent/批量共用的核心实现）；排版修复经 /changesets（kind=layout）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.agent.fix_pipeline import run_fix_pipeline
from app.persistence.issues import sync_issues
from app.persistence.store import TaskStore
from tests.fixtures.docx_files import build_bad_thesis

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _state(client: TestClient) -> Any:
    return cast(FastAPI, client.app).state


def _upload(client: TestClient, task_id: str, path: Path) -> dict:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    assert response.status_code == 201, response.text
    return response.json()


def _stub_pack(tmp_path: Path, monkeypatch, rules: list[dict] | None = None) -> None:
    root = tmp_path / "packs"
    root.mkdir()
    payload = {
        "school": "测试大学",
        "source_file": "要求.doc",
        "rules": rules
        or [
            {
                "path": "page.margins.top_mm",
                "value": 30.0,
                "quote": "论文上边距为 3.0 厘米",
            },
            {
                "path": "styles.body.line_spacing_pt",
                "value": 20.0,
                "quote": "正文行距为固定值 20 磅",
            },
        ],
    }
    (root / "stub.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("rule_engine.school_packs.DATA_DIR", root)


def _run_pipeline(client: TestClient, task_id: str) -> dict[str, Any]:
    state = _state(client)
    with state.session_factory() as session:
        report = run_fix_pipeline(
            session=session,
            store=TaskStore(session),
            task_id=task_id,
            storage=state.artifact_store,
            max_bytes=int(state.settings.max_upload_mb) * 1024 * 1024,
        )
        sync_issues(session, task_id, report.manual_items)
        session.commit()
    return report.to_dict()


def _apply_layout(client: TestClient, task_id: str) -> dict[str, Any]:
    created = client.post(f"/api/v1/tasks/{task_id}/changesets", json={"kind": "layout"})
    assert created.status_code == 201, created.text
    changeset = created.json()
    applied = client.post(f"/api/v1/changesets/{changeset['id']}/apply")
    assert applied.status_code == 200, applied.text
    body = applied.json()
    body["item_count"] = len(changeset["items"])
    return body


def test_fix_pipeline_reports_converged_and_is_idempotent(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    _stub_pack(tmp_path, monkeypatch)
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "统一修复"}).json()["task"]["id"]
    artifact = _upload(agent_client, task_id, build_bad_thesis(tmp_path / "bad.docx"))
    seeded = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text

    report = _run_pipeline(agent_client, task_id)
    assert report["remaining_auto_fixable"] == 0, report
    assert report["converged"] is True
    assert report["derived_artifact"] is not None
    assert report["coverage"]["unchecked_count"] == 0
    assert report["resolved"], "至少应解决 stub 规则命中的两个问题"

    again = _run_pipeline(agent_client, task_id)
    assert again["changes"] == {"structure": 0, "numbering": 0, "edits": 0, "typography": 0}
    assert again["remaining_auto_fixable"] == 0
    assert again["converged"] is True

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    thesis = next(item for item in detail["artifacts"] if item["id"] == artifact["id"])
    assert thesis["sha256"] == artifact["sha256"]

    manual = agent_client.get(f"/api/v1/tasks/{task_id}/manual-items").json()
    # 坏论文有“标题跳级”和未引用图表；它们不可自动修，必须进人工项而不是被静默吞掉。
    assert manual["issues"]
    assert all(item["status"] == "open" for item in manual["issues"])

    issue = manual["issues"][0]
    decided = agent_client.post(
        f"/api/v1/tasks/{task_id}/manual-items/{issue['id']}/decision",
        json={"status": "acknowledged", "note": "已人工确认"},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["status"] == "acknowledged"

    open_only = agent_client.get(f"/api/v1/tasks/{task_id}/manual-items?status=open").json()
    assert all(item["id"] != issue["id"] for item in open_only["issues"])


def test_typography_fixes_paragraph_alignment_and_spacing(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt

    path = tmp_path / "format.docx"
    document = Document()
    document.add_heading("1 绪论", level=1)
    body = document.add_paragraph("本文研究论文格式规范的自动化检查方法。")
    body.alignment = WD_ALIGN_PARAGRAPH.CENTER
    body.paragraph_format.space_before = Pt(12)
    body.paragraph_format.space_after = Pt(12)
    document.save(str(path))

    _stub_pack(
        tmp_path,
        monkeypatch,
        rules=[
            {
                "path": "styles.body.alignment",
                "value": "justify",
                "quote": "正文两端对齐",
            },
            {
                "path": "styles.body.space_before_pt",
                "value": 0.0,
                "quote": "正文段前 0 磅",
            },
            {
                "path": "styles.body.space_after_pt",
                "value": 0.0,
                "quote": "正文段后 0 磅",
            },
        ],
    )
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "段落格式"}).json()["task"]["id"]
    thesis = _upload(agent_client, task_id, path)
    seeded = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text

    result = _apply_layout(agent_client, task_id)
    assert result["item_count"] >= 1
    assert result["artifact"] is not None
    assert result["artifact"]["parent_artifact_id"] == thesis["id"]

    detail = agent_client.get(f"/api/v1/tasks/{task_id}").json()
    assert detail["task"]["active_artifact_id"] == result["artifact"]["id"]

    audit = agent_client.post(f"/api/v1/tasks/{task_id}/audit/run").json()
    remaining = [
        item
        for item in audit["report"]["findings"]
        if item["rule_path"]
        in {
            "styles.body.alignment",
            "styles.body.space_before_pt",
            "styles.body.space_after_pt",
        }
    ]
    assert remaining == [], remaining


def test_typography_fixes_table_layout(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    from docx import Document

    path = tmp_path / "table.docx"
    document = Document()
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("参数如下表所示。")
    table = document.add_table(rows=4, cols=2)
    for row in range(4):
        for col in range(2):
            table.cell(row, col).text = f"单元格 {row}-{col}"
    document.save(str(path))

    _stub_pack(
        tmp_path,
        monkeypatch,
        rules=[
            {"path": "tables.alignment", "value": "center", "quote": "表格居中"},
            {"path": "tables.header_repeat", "value": True, "quote": "跨页表格重复表头"},
            {"path": "tables.style.three_line", "value": True, "quote": "表格采用三线表"},
        ],
    )
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "表格版式"}).json()["task"]["id"]
    _upload(agent_client, task_id, path)
    seeded = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text

    result = _apply_layout(agent_client, task_id)
    assert result["item_count"] == 3, result
    assert result["artifact"] is not None

    audit = agent_client.post(f"/api/v1/tasks/{task_id}/audit/run").json()
    paths = {item["rule_path"] for item in audit["report"]["findings"]}
    assert not paths & {
        "tables.alignment",
        "tables.header_repeat",
        "tables.style.three_line",
    }


def test_agent_fix_typography_goes_through_changeset(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    """M4-B 收口：对话 fix_typography_issues 不再直写，统一落 layout ChangeSet。"""
    from docx import Document

    from app.models.agent import ChangeSetRow
    from model_gateway.types import ToolCall
    from tests.integration.test_agent_edits import _script, _send_and_authorize
    from tests.support import grant_approval

    path = tmp_path / "typo.docx"
    document = Document()
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("本文研究论文格式规范的自动化检查方法。")
    document.save(str(path))

    _stub_pack(
        tmp_path,
        monkeypatch,
        rules=[{"path": "page.margins.top_mm", "value": 30.0, "quote": "上边距 3.0 厘米"}],
    )
    task_id = agent_client.post("/api/v1/tasks", json={"goal": "修排版"}).json()["task"]["id"]
    thesis = _upload(agent_client, task_id, path)
    seeded = agent_client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": "stub"})
    assert seeded.status_code == 200, seeded.text
    grant_approval(agent_client, task_id, "rule_batch")
    confirmed = agent_client.post(f"/api/v1/tasks/{task_id}/rules/confirm")
    assert confirmed.status_code == 200, confirmed.text

    _script(agent_client, [[ToolCall(id="c1", name="fix_typography_issues", arguments={})]])
    resumed = _send_and_authorize(agent_client, task_id, "把排版修好")
    trace = resumed["reply"]["tool_traces"][0]
    assert trace["name"] == "fix_typography_issues"
    assert trace["status"] == "ok", trace

    # 写入经 ChangeSet：存在一条已应用的 layout 变更集，并产出派生副本。
    with _state(agent_client).session_factory() as session:
        rows = (
            session.query(ChangeSetRow)
            .filter(ChangeSetRow.task_id == task_id, ChangeSetRow.kind == "layout")
            .all()
        )
        assert rows, "fix_typography 应生成 layout ChangeSet"
        assert any(row.status == "applied" for row in rows)

    artifacts = agent_client.get(f"/api/v1/tasks/{task_id}").json()["artifacts"]
    assert any(item["kind"] == "patched_docx" for item in artifacts)
    source = next(item for item in artifacts if item["id"] == thesis["id"])
    assert source["sha256"] == thesis["sha256"], "原稿不能变"
