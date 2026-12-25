"""`.doc` 转换的薄封装：不依赖真实 Word，只验证命令与 manifest 解析。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.tools.legacy_doc import convert_doc_dir


def _manifest_writer(status: str, files: list[dict[str, object]]):
    def runner(args: list[str]) -> subprocess.CompletedProcess[str]:
        manifest = Path(args[list(args).index("-ManifestPath") + 1])
        manifest.write_text(
            json.dumps({"status": status, "error": None, "files": files}, ensure_ascii=False),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(list(args), 0, "", "")

    return runner


def test_word_unavailable_is_reported(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    runner = _manifest_writer("word_unavailable", [])
    result = convert_doc_dir(tmp_path / "in", tmp_path / "out", runner=runner)

    assert result.status == "word_unavailable"
    assert not result.files


def test_converted_files_are_returned(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    source = tmp_path / "in" / "论文.doc"
    target = tmp_path / "out" / "论文.docx"
    runner = _manifest_writer(
        "ok",
        [
            {
                "source": str(source),
                "target": str(target),
                "status": "ok",
                "error": None,
                "source_sha256": "a" * 64,
                "target_sha256": "b" * 64,
            }
        ],
    )
    result = convert_doc_dir(tmp_path / "in", tmp_path / "out", runner=runner)

    assert result.status == "ok"
    assert [item.status for item in result.converted] == ["ok"]
    assert result.failures == ()


def test_partial_failure_is_not_silently_ignored(tmp_path: Path) -> None:
    (tmp_path / "in").mkdir()
    runner = _manifest_writer(
        "partial",
        [
            {
                "source": "G:/毕业论文/坏文件.doc",
                "target": "var/inputs/坏文件.docx",
                "status": "failed",
                "error": "文件被占用",
            }
        ],
    )
    result = convert_doc_dir(tmp_path / "in", tmp_path / "out", runner=runner)

    assert result.status == "partial"
    assert len(result.failures) == 1
    assert result.failures[0].status == "failed"


def test_missing_input_directory(tmp_path: Path) -> None:
    result = convert_doc_dir(tmp_path / "missing", tmp_path / "out")
    assert result.status == "input_missing"
