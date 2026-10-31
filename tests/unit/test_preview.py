"""阅读视图：表格全量、图片引用、题注关联与统计口径。"""

from __future__ import annotations

from pathlib import Path

from docx import Document

from docx_engine import parse_docx
from docx_engine.preview import build_preview
from tests.fixtures.docx_files import build_bad_thesis


def _ir(path: Path):
    return parse_docx(path, filename=path.name, sha256="c" * 64, size_bytes=path.stat().st_size)


def test_table_keeps_every_cell_that_ir_drops(tmp_path: Path) -> None:
    """承重：IR 只保留表格首行，阅读视图必须给出全部数据行。

    这是阅读视图存在的理由——审计用的 IR 为了体积把表格压成首行，
    直接渲染它会让论文里的表只剩表头。
    """
    path = build_bad_thesis(tmp_path / "bad.docx")
    ir_table = next(node for node in _ir(path).nodes if node.kind.value == "table")
    table = next(block for block in build_preview(path).blocks if block.kind == "table")

    assert "|" in (ir_table.text or ""), "IR 的表格文本是首行拼接"
    assert len(table.rows) == ir_table.meta["rows"], "阅读视图必须保留全部行"
    assert table.rows[1] == ("页边距", "25mm"), "第二行数据在 IR 里不存在"


def test_figure_records_package_path_and_caption(tmp_path: Path) -> None:
    preview = build_preview(build_bad_thesis(tmp_path / "bad.docx"))

    figure = next(block for block in preview.blocks if block.kind == "figure")
    assert figure.image_id == "media/image1.png"
    # 这份样例把图题写在了图片上方，属于违规写法，视图仍应就近挂上以便阅读。
    assert figure.caption == "图 1-1 系统结构示意"


def test_table_caption_is_found_when_it_follows(tmp_path: Path) -> None:
    preview = build_preview(build_bad_thesis(tmp_path / "bad.docx"))

    table = next(block for block in preview.blocks if block.kind == "table")
    assert table.caption == "表 2-1 参数表"


def test_heading_levels_come_from_the_same_rule_as_ir(tmp_path: Path) -> None:
    path = build_bad_thesis(tmp_path / "bad.docx")
    preview = build_preview(path)

    levels = {(block.text, block.level) for block in preview.blocks if block.kind == "heading"}
    assert ("第一章 绪论", 1) in levels
    assert ("1.1.1 研究背景", 3) in levels

    ir_levels = {(node.text, node.level) for node in _ir(path).nodes if node.level is not None}
    assert levels == ir_levels, "标题层级必须与审计侧保持一致"


def test_blocks_carry_sequential_ids_and_stats(tmp_path: Path) -> None:
    payload = build_preview(build_bad_thesis(tmp_path / "bad.docx")).to_dict()

    seqs = [block["seq"] for block in payload["blocks"]]
    assert seqs == list(range(len(payload["blocks"])))
    assert payload["stats"]["tables"] == 1
    assert payload["stats"]["paragraphs"] >= 1
    assert payload["stats"]["characters"] > 0


def test_empty_document_is_reported_not_invented(tmp_path: Path) -> None:
    path = tmp_path / "empty.docx"
    Document().save(str(path))

    preview = build_preview(path)

    assert preview.blocks == ()
    assert preview.warnings, "空文档必须给出提示，而不是返回一份看似正常的结果"
