"""摘要/关键词/REFERENCES 区间定位：不靠 Heading 样式也能找到。"""

from __future__ import annotations

from pathlib import Path

from docx import Document

from docx_engine import parse_docx
from rule_engine.sections import locate_body_region, locate_sections


def _parse(path: Path):
    return parse_docx(path, filename=path.name, sha256="0" * 64, size_bytes=path.stat().st_size)


def test_locates_front_matter_and_references(tmp_path: Path) -> None:
    path = tmp_path / "sections.docx"
    document = Document()
    document.add_paragraph("摘  要")
    document.add_paragraph("本文研究论文格式。")
    document.add_paragraph("关键词  格式，规范，审计")
    document.add_paragraph("ABSTRACT")
    document.add_paragraph("This paper studies thesis formatting.")
    document.add_paragraph("Keywords formatting, audit")
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("正文。")
    document.add_heading("参考文献", level=1)
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 2020.")
    document.save(str(path))

    sections = locate_sections(_parse(path))

    assert {"abstract_zh", "keywords_zh", "abstract_en", "keywords_en", "references"} <= set(
        sections
    )
    assert any(node.text == "本文研究论文格式。" for node in sections["abstract_zh"].nodes)
    assert any(
        node.text and node.text.startswith("关键词") for node in sections["keywords_zh"].nodes
    )
    assert any(
        node.text == "This paper studies thesis formatting."
        for node in sections["abstract_en"].nodes
    )
    assert any(node.text and node.text.startswith("[1]") for node in sections["references"].nodes)


def test_body_region_ends_at_references_even_without_heading_style(tmp_path: Path) -> None:
    path = tmp_path / "body.docx"
    document = Document()
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("正文内容。")
    document.add_paragraph("参考文献")  # 没有 Heading 样式
    document.add_paragraph("[1] 张三. 论文格式研究[J]. 2020.")
    document.save(str(path))

    region = locate_body_region(_parse(path))
    texts = [node.text for node in region.nodes]

    assert "正文内容。" in texts
    assert "参考文献" not in texts


def test_missing_sections_are_not_faked(tmp_path: Path) -> None:
    path = tmp_path / "empty.docx"
    document = Document()
    document.add_paragraph("正文只有内容。")
    document.save(str(path))

    assert locate_sections(_parse(path)) == {}
