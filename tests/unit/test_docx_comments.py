"""v1.7：导师 Word 批注解析（``docx_engine.comments``）单元测试。"""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest
from docx import Document

from document_ir.models import NodeKind
from docx_engine.comments import (
    DocxCommentsError,
    count_comments,
    parse_comments_bytes,
    parse_comments_package,
)
from docx_engine.parser import parse_docx
from tests.fixtures.docx_files import build_commented_thesis, build_good_thesis


def _ir(path: Path):
    data = path.read_bytes()
    return parse_docx(
        path,
        filename=path.name,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
    )


def test_parse_comments_matches_ir_paragraph_locators(tmp_path: Path) -> None:
    path = build_commented_thesis(tmp_path / "commented.docx")
    comments = parse_comments_package(path)
    assert [item.comment_id for item in comments] == ["0", "1", "2"]
    assert [item.author for item in comments] == ["张老师", "张老师", "李老师"]
    assert comments[0].date == "2026-12-20T09:00:00Z"
    assert comments[0].comment_text.startswith("此处表述口语化")
    assert not any(item.in_table for item in comments)

    ir = _ir(path)
    paragraphs = {node.locator.uri: node.text for node in ir.of_kind(NodeKind.paragraph)}
    for comment in comments:
        assert comment.paragraph_locator in paragraphs
        assert comment.paragraph_text == paragraphs[comment.paragraph_locator]


def test_quoted_text_spans_multiple_runs(tmp_path: Path) -> None:
    path = build_commented_thesis(tmp_path / "commented.docx")
    first = parse_comments_package(path)[0]
    # 批注区间覆盖两个 run，拼接后必须完整。
    assert first.quoted_text == "我觉得这个方法非常好用"
    assert first.quoted_text in first.paragraph_text


def test_document_without_comments_returns_empty(tmp_path: Path) -> None:
    path = build_good_thesis(tmp_path / "good.docx")
    assert parse_comments_package(path) == []
    assert count_comments(path) == 0


def test_comment_inside_table_maps_to_table_locator(tmp_path: Path) -> None:
    path = tmp_path / "table-comment.docx"
    document = Document()
    document.add_paragraph("表格前的正文段落。")
    table = document.add_table(rows=1, cols=1)
    cell_paragraph = table.cell(0, 0).paragraphs[0]
    run = cell_paragraph.add_run("单元格内需要修改的表述")
    document.add_comment(run, text="请补充数据来源", author="王老师", initials="WS")
    document.save(str(path))

    comments = parse_comments_package(path)
    assert len(comments) == 1
    assert comments[0].in_table is True
    assert comments[0].paragraph_locator == "docx:body/tbl[0]"
    assert comments[0].quoted_text == "单元格内需要修改的表述"


def test_non_docx_bytes_raise_readable_error() -> None:
    with pytest.raises(DocxCommentsError):
        parse_comments_bytes(b"not-a-zip")


def test_missing_document_part_raises(tmp_path: Path) -> None:
    path = tmp_path / "broken.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
    with pytest.raises(DocxCommentsError):
        parse_comments_package(path)
    assert count_comments(path) == 0
