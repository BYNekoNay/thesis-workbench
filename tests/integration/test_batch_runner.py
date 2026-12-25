"""批量编排端到端：产物结构、验收不变量、可重复性。"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from docx import Document
from fastapi.testclient import TestClient

from app.batch.runner import PreparedInput, run_batch
from render_engine import RenderUnavailable
from tests.fixtures.docx_files import build_bad_thesis


def _clean(path: Path) -> Path:
    document = Document()
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("本文研究论文格式规范的自动化检查方法。")
    document.add_heading("1.1 研究背景", level=2)
    document.add_paragraph("表1-1 参数表")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "参数"
    table.cell(0, 1).text = "取值"
    document.save(str(path))
    return path


def test_batch_runner_outputs_and_is_deterministic(
    agent_client: TestClient, tmp_path: Path
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    files = [_clean(library / "A.docx"), _clean(library / "B.docx")]
    prepared = [PreparedInput(source=path, docx=path) for path in files]

    transport = agent_client
    first = run_batch(transport, prepared, tmp_path / "out1", apply=True)
    second = run_batch(transport, prepared, tmp_path / "out2", apply=True)

    assert first.accepted is True and second.accepted is True
    assert first.checksum == second.checksum, "同一输入两次运行的 checksum 必须一致"
    for name in ("summary.md", "summary.csv", "run.json"):
        assert (tmp_path / "out1" / name).is_file()

    for report in first.files:
        checks = report.payload["verification"]
        assert report.status == "ok"
        assert checks["source_sha_unchanged"] is True
        assert checks["deterministic_issues"] == 0
        folder = tmp_path / "out1" / report.payload["file"].replace(".docx", "")
        assert (folder / "report.json").is_file()
        quality = json.loads((folder / "quality.json").read_text(encoding="utf-8"))
        assert quality["quality"]["status"] == "skipped"
        assert quality["verification"]["deterministic_issues"] == 0

    summary = (tmp_path / "out1" / "summary.md").read_text(encoding="utf-8")
    assert "改前(P1/P2)" in summary
    assert "节点变化" in summary


def test_batch_resume_skips_unchanged_files(agent_client: TestClient, tmp_path: Path) -> None:
    library = tmp_path / "library"
    library.mkdir()
    files = [_clean(library / "A.docx"), _clean(library / "B.docx")]
    prepared = [PreparedInput(source=path, docx=path) for path in files]
    out = tmp_path / "resume"

    first = run_batch(agent_client, prepared, out, apply=True)
    task_ids = {report.name: report.payload["task_id"] for report in first.files}

    changed = files[1]
    document = Document(str(changed))
    document.add_paragraph("新增段落，输入哈希应发生变化。")
    document.save(str(changed))

    second = run_batch(agent_client, prepared, out, apply=True, resume=True)
    by_name = {report.name: report.payload for report in second.files}
    assert by_name["A.docx"]["task_id"] == task_ids["A.docx"], "输入未变应复用上次结果"
    assert by_name["B.docx"]["task_id"] != task_ids["B.docx"], "输入变了应重新处理"

    manifest = json.loads((out / "run.json").read_text(encoding="utf-8"))
    assert all(item.get("input_sha256") for item in manifest["files"])


def test_batch_only_failed_reprocesses_failed_entries(
    agent_client: TestClient, tmp_path: Path
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    files = [_clean(library / "A.docx"), _clean(library / "B.docx")]
    prepared = [PreparedInput(source=path, docx=path) for path in files]
    out = tmp_path / "only-failed"

    first = run_batch(agent_client, prepared, out, apply=True)
    task_ids = {report.name: report.payload["task_id"] for report in first.files}

    manifest = json.loads((out / "run.json").read_text(encoding="utf-8"))
    for item in manifest["files"]:
        if item["file"] == "B.docx":
            item["status"] = "failed"
    (out / "run.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")

    second = run_batch(agent_client, prepared, out, apply=True, only_failed=True)
    by_name = {report.name: report.payload for report in second.files}
    assert by_name["A.docx"]["task_id"] == task_ids["A.docx"]
    assert by_name["B.docx"]["task_id"] != task_ids["B.docx"]


def test_batch_render_success_and_unavailable(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    source = _clean(library / "A.docx")
    prepared = [PreparedInput(source=source, docx=source)]

    def _fake_render(docx_path: Path, out_dir: Path, **_: object) -> SimpleNamespace:
        out_dir.mkdir(parents=True, exist_ok=True)
        pdf = out_dir / "result.pdf"
        pdf.write_bytes(b"%PDF-1.4")
        return SimpleNamespace(pdf_path=pdf, page_images=(), page_count=1)

    monkeypatch.setattr("app.batch.runner.render_docx", _fake_render)
    rendered = run_batch(agent_client, prepared, tmp_path / "rendered", apply=True, render=True)
    payload = rendered.files[0].payload
    assert payload["render"]["status"] == "ok"
    assert payload["render"]["pdf"] == "result.pdf"

    def _unavailable(*_: object, **__: object) -> SimpleNamespace:
        raise RenderUnavailable("没有安装 LibreOffice")

    monkeypatch.setattr("app.batch.runner.render_docx", _unavailable)
    missing = run_batch(agent_client, prepared, tmp_path / "missing", apply=True, render=True)
    assert missing.files[0].payload["render"]["status"] == "unrendered"
    assert missing.accepted is True, "渲染失败不应阻塞批处理"


def test_batch_gate_blocks_open_p0_p1_manual_items(
    agent_client: TestClient, tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "packs"
    root.mkdir()
    payload = {
        "school": "测试大学",
        "source_file": "要求.doc",
        "rules": [
            {"path": "headings.max_level", "value": 2, "quote": "标题最多两级"},
            {
                "path": "styles.body.line_spacing_pt",
                "value": 20.0,
                "quote": "正文行距固定 20 磅",
            },
        ],
    }
    (root / "stub.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("rule_engine.school_packs.DATA_DIR", root)

    library = tmp_path / "library"
    library.mkdir()
    source = build_bad_thesis(library / "bad.docx")
    prepared = [PreparedInput(source=source, docx=source)]

    blocked = run_batch(
        agent_client, prepared, tmp_path / "blocked", school_pack="stub", allow_open_manual=False
    )
    assert blocked.accepted is False

    allowed = run_batch(
        agent_client, prepared, tmp_path / "allowed", school_pack="stub", allow_open_manual=True
    )
    assert allowed.accepted is True
    assert allowed.files[0].payload["quality"]["manual_open"] >= 1
