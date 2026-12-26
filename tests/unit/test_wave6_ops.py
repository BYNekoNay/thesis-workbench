"""Wave 6 运维/批处理回归：容器持久化配置、断点续跑、脚本边界。"""

from __future__ import annotations

import contextlib
import json
import subprocess
import sys
from pathlib import Path

from app.agent import layout_fix
from app.batch import runner
from app.models.agent import ArtifactRow


def test_docker_and_repo_hygiene_configuration() -> None:
    root = Path(__file__).resolve().parents[2]
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    assert "artifacts:/app/var/artifacts" in compose
    assert "TSW_ARTIFACT_ROOT: /app/var/artifacts" in compose
    assert "NEXT_PUBLIC_TSW_API_BASE_URL" in compose
    assert "127.0.0.1:8000:8000" in compose
    assert "127.0.0.1:3000:3000" in compose
    assert "127.0.0.1:5432:5432" in compose
    assert "127.0.0.1:6379:6379" in compose

    api_dockerfile = (root / "apps/api/Dockerfile").read_text(encoding="utf-8")
    web_dockerfile = (root / "apps/web/Dockerfile").read_text(encoding="utf-8")
    assert "USER appuser" in api_dockerfile
    assert "USER node" in web_dockerfile
    assert "ARG NEXT_PUBLIC_TSW_API_BASE_URL" in web_dockerfile

    assert not (root / "apps/web/lib/api.ts").exists()
    assert not (root / "示例论文-修复结果-最终.docx").exists()
    assert (root / "pyproject.toml").read_text(encoding="utf-8").count('"workers"') >= 1


def test_latest_edited_includes_rewritten_docx() -> None:
    detail = {
        "task": {"active_artifact_id": "rewritten-1"},
        "artifacts": [
            {"id": "rewritten-1", "kind": "rewritten_docx", "created_at": "2026-01-01"},
            {"id": "edited-1", "kind": "edited_docx", "created_at": "2026-01-02"},
        ],
    }
    picked = runner._latest_edited(detail)
    assert picked is not None and picked["id"] == "rewritten-1"

    detail["task"]["active_artifact_id"] = None
    picked = runner._latest_edited(detail)
    assert picked is not None and picked["id"] == "edited-1"


def test_layout_fix_base_prefers_rewritten_docx(monkeypatch) -> None:
    row = ArtifactRow(
        id="rewritten-1",
        task_id="task-1",
        kind="rewritten_docx",
        name="润色稿.docx",
        sha256="a" * 64,
        size_bytes=1,
        storage_path="x.docx",
    )

    class FakeStore:
        def active_artifact(self, task_id: str):
            return None

        def artifacts(self, task_id: str):
            return [row]

    assert layout_fix.latest_base_artifact(FakeStore(), "task-1") is row  # type: ignore[arg-type]


def test_run_batch_writes_manifest_incrementally_and_resume_skips_done(
    tmp_path: Path, monkeypatch
) -> None:
    source_a = tmp_path / "a.docx"
    source_b = tmp_path / "b.docx"
    source_a.write_bytes(b"a")
    source_b.write_bytes(b"b")
    prepared = [
        runner.PreparedInput(source=source_a, docx=source_a),
        runner.PreparedInput(source=source_b, docx=source_b),
    ]
    out_dir = tmp_path / "out"

    calls: list[str] = []

    def fake_process(client, item, out, *, apply, school_pack, render):
        calls.append(item.source.name)
        if item.source.name == "b.docx" and len(calls) == 2:
            raise KeyboardInterrupt
        return runner.FileReport(
            name=item.source.name,
            payload={
                "file": item.source.name,
                "status": "ok",
                "checksum": f"sum-{item.source.name}",
                "input_sha256": runner._input_sha(item),
                "quality": {"status": "skipped"},
            },
        )

    monkeypatch.setattr(runner, "_process_one", fake_process)

    with contextlib.suppress(KeyboardInterrupt):
        runner.run_batch(object(), prepared, out_dir, apply=True)  # type: ignore[arg-type]

    partial = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
    assert partial["partial"] is True
    assert [item["file"] for item in partial["files"]] == ["a.docx"]

    resumed_calls: list[str] = []

    def fake_process_resume(client, item, out, *, apply, school_pack, render):
        resumed_calls.append(item.source.name)
        return runner.FileReport(
            name=item.source.name,
            payload={
                "file": item.source.name,
                "status": "ok",
                "checksum": f"sum-{item.source.name}",
                "input_sha256": runner._input_sha(item),
                "quality": {"status": "skipped"},
            },
        )

    monkeypatch.setattr(runner, "_process_one", fake_process_resume)
    result = runner.run_batch(object(), prepared, out_dir, apply=True, resume=True)  # type: ignore[arg-type]
    assert resumed_calls == ["b.docx"]
    assert [item.name for item in result.files] == ["a.docx", "b.docx"]
    final = json.loads((out_dir / "run.json").read_text(encoding="utf-8"))
    assert final["partial"] is False


def test_db_check_empty_sqlite_emits_json_and_returns_one(tmp_path: Path) -> None:
    db = tmp_path / "empty.db"
    process = subprocess.run(
        [sys.executable, "scripts/db_check.py", str(db)],
        capture_output=True,
        text=True,
        check=False,
    )
    payload = json.loads(process.stdout)
    assert process.returncode == 1
    assert payload["tables"] == []
    assert payload["alembic_version"] is None


def test_batch_theses_rejects_negative_limit_and_probes_api(tmp_path: Path) -> None:
    import scripts.batch_theses as batch

    source = tmp_path / "library"
    source.mkdir()
    code = batch.main(["--source", str(source), "--out", str(tmp_path / "out"), "--limit", "-1"])
    assert code == 2
    offline = batch._probe_api("http://127.0.0.1:9", 0.3)
    assert offline is not None and "API 不可用" in offline
