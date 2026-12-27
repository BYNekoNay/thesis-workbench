"""Word 原生修订对比稿：OOXML 合法性、del/ins、复杂节点保护与版式摘要。"""

from __future__ import annotations

import base64
import zipfile
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Mm, Pt
from lxml.etree import fromstring

from docx_engine.redline import build_redline_bytes, build_redline_docx
from tests.fixtures.docx_files import build_thesis_docx

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
M_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
NS = {"w": W_NS, "m": M_NS}

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _docx_xml(path: Path) -> Any:
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        assert "word/document.xml" in names
        data = archive.read("word/document.xml")
    return fromstring(data)


def _text_of(element: Any) -> str:
    return "".join(element.itertext())


def _revision_texts(root: Any, tag: str) -> list[str]:
    return [_text_of(node) for node in root.findall(f".//w:{tag}", NS)]


def test_text_changes_produce_tracked_del_and_ins(tmp_path: Path) -> None:
    base = tmp_path / "redline-base.docx"
    revised = tmp_path / "redline-rev.docx"
    out = tmp_path / "redline-out.docx"

    document = Document()
    document.add_paragraph("原始文本。")
    document.add_paragraph("未变化段落。")
    document.save(str(base))

    document = Document()
    document.add_paragraph("修订文本。")
    document.add_paragraph("未变化段落。")
    document.save(str(revised))

    result = build_redline_docx(
        base, revised, out, author="thesis-workbench", timestamp="2026-12-27T00:00:00Z"
    )

    assert result.changed is True
    assert result.text_changes == 1
    assert result.format_changes == 0
    assert result.skipped_complex == 0
    assert result.output_path == out

    root = _docx_xml(out)
    dels = root.findall(".//w:del", NS)
    ins = root.findall(".//w:ins", NS)
    assert dels and ins
    for wrapper in [*dels, *ins]:
        assert wrapper.get(qn("w:author")) == "thesis-workbench"
        assert wrapper.get(qn("w:date")) == "2026-12-27T00:00:00Z"
        assert wrapper.get(qn("w:id"))
    assert "原始" in "".join(_revision_texts(root, "del"))
    assert "修订" in "".join(_revision_texts(root, "ins"))
    # 删除文本使用 w:delText，插入文本使用 w:t
    assert root.findall(".//w:del//w:delText", NS)
    assert root.findall(".//w:ins//w:t", NS)
    # 未变化段落保持普通 run
    plain_text = "".join(root.findall(".//w:p", NS)[1].itertext())
    assert "未变化段落。" in plain_text

    # 可被 python-docx 与 lxml 无错重开
    reopened = Document(str(out))
    assert "未变化段落。" in [p.text for p in reopened.paragraphs]
    fromstring(zipfile.ZipFile(out).read("word/document.xml"))


def test_format_changes_appended_as_tracked_note(tmp_path: Path) -> None:
    base = tmp_path / "redline-fmt-base.docx"
    revised = tmp_path / "redline-fmt-rev.docx"
    out = tmp_path / "redline-fmt-out.docx"
    document = Document()
    paragraph = document.add_paragraph("版式段落。")
    paragraph.runs[0].font.size = Pt(12)
    document.save(str(base))

    document = Document()
    paragraph = document.add_paragraph("版式段落。")
    paragraph.runs[0].font.size = Pt(14)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    document.save(str(revised))

    result = build_redline_docx(base, revised, out, timestamp="2026-12-27T01:02:03Z")

    assert result.changed is True
    assert result.text_changes == 0
    assert result.format_changes == 1
    root = _docx_xml(out)
    inserted = "".join(_revision_texts(root, "ins"))
    assert "【格式修订：" in inserted
    assert "字号 12pt → 14pt" in inserted
    assert "对齐 未设置 → 居中" in inserted
    assert root.findall(".//w:del", NS) == []


def test_section_margins_and_changeset_items_go_to_summary_page(tmp_path: Path) -> None:
    base = tmp_path / "redline-sec-base.docx"
    revised = tmp_path / "redline-sec-rev.docx"
    out = tmp_path / "redline-sec-out.docx"
    for path, left_mm in ((base, 30), (revised, 35)):
        document = Document()
        section = document.sections[0]
        section.page_width = Mm(210)
        section.page_height = Mm(297)
        section.top_margin = Mm(25)
        section.bottom_margin = Mm(25)
        section.left_margin = Mm(left_mm)
        section.right_margin = Mm(25)
        document.add_paragraph("页面边距变化段落。")
        document.save(str(path))

    result = build_redline_docx(
        base,
        revised,
        out,
        changeset_items=[
            {"locator": "P3", "operation": "set_font", "reason": "宋体→黑体"},
            {"locator": "P5", "op": "spacing", "before": "1.0倍", "after": "1.5倍"},
        ],
        timestamp="2026-12-27T00:00:00Z",
    )

    assert result.changed is True
    assert result.format_changes >= 1
    assert any("第1节·左边距 30mm → 35mm" in line for line in result.summary)
    assert any("变更集 set_font：P3（宋体→黑体）" in line for line in result.summary)
    assert any("变更集 spacing：P5" in line for line in result.summary)

    root = _docx_xml(out)
    all_text = "".join(root.itertext())
    assert "修订摘要（thesis-workbench）" in all_text
    assert "30mm → 35mm" in all_text
    assert "变更集 set_font：P3" in all_text
    # 摘要页内容全部以 w:ins 包裹，Word 中可逐条拒绝
    ins_texts = _revision_texts(root, "ins")
    assert any("修订摘要（thesis-workbench）" in item for item in ins_texts)
    assert any("30mm → 35mm" in item for item in ins_texts)
    assert any("变更集 set_font" in item for item in ins_texts)
    Document(str(out))


def test_complex_paragraph_is_not_rewritten_and_drawing_survives(tmp_path: Path) -> None:
    image_path = tmp_path / "pixel.png"
    image_path.write_bytes(_PNG)
    base = tmp_path / "complex-base.docx"
    revised = tmp_path / "complex-rev.docx"
    out = tmp_path / "complex-out.docx"

    document = Document()
    paragraph = document.add_paragraph()
    paragraph.add_run("图片说明")
    paragraph.add_run().add_picture(str(image_path))
    document.add_paragraph("普通旧文本")
    document.save(str(base))

    document = Document()
    paragraph = document.add_paragraph()
    paragraph.add_run("图片说明已修改")
    paragraph.add_run().add_picture(str(image_path))
    document.add_paragraph("普通新文本")
    document.save(str(revised))

    result = build_redline_docx(base, revised, out)

    assert result.changed is True
    assert result.skipped_complex == 1
    assert result.text_changes == 1
    assert any("含图片/公式/域等复杂节点" in line for line in result.summary)

    root = _docx_xml(out)
    drawings = root.findall(".//w:drawing", NS)
    assert len(drawings) == 1
    complex_paragraph = root.find(".//w:body/w:p[1]", NS)
    assert complex_paragraph is not None
    # 复杂段落没有破坏性重写：不包含 del/ins，文字保持修订稿原样
    assert complex_paragraph.findall(".//w:del", NS) == []
    assert complex_paragraph.findall(".//w:ins", NS) == []
    assert "图片说明已修改" in _text_of(complex_paragraph)
    # 普通段落仍正常生成修订标签
    assert root.findall(".//w:del", NS)
    assert root.findall(".//w:ins", NS)
    reopened = Document(str(out))
    assert reopened.paragraphs[0].text == "图片说明已修改"
    fromstring(zipfile.ZipFile(out).read("word/document.xml"))


def test_omml_math_and_tables_are_preserved(tmp_path: Path) -> None:
    base = build_thesis_docx(tmp_path / "thesis-base.docx")
    revised = tmp_path / "thesis-rev.docx"
    document = Document(str(base))
    for paragraph in document.paragraphs:
        if paragraph.text.startswith("本文研究"):
            paragraph.text = "本文研究论文格式规范的自动化检查与修订对比方法。"
            break
    document.save(str(revised))

    out = tmp_path / "thesis-redline.docx"
    result = build_redline_docx(base, revised, out)

    assert result.changed is True
    assert result.text_changes >= 1
    assert result.skipped_complex == 0

    root = _docx_xml(out)
    assert root.findall(".//m:oMath", NS), "原稿公式必须保留"
    assert root.findall(".//w:drawing", NS), "原稿图片必须保留"
    assert root.findall(".//w:tbl", NS), "原稿表格必须保留"
    assert root.findall(".//w:del//w:delText", NS)
    Document(str(out))
    fromstring(zipfile.ZipFile(out).read("word/document.xml"))


def test_no_differences_and_deleted_paragraph_handling(tmp_path: Path) -> None:
    base = tmp_path / "same-base.docx"
    revised = tmp_path / "same-rev.docx"
    out = tmp_path / "same-out.docx"
    document = Document()
    document.add_paragraph("内容完全一致。")
    document.save(str(base))
    Document(str(base)).save(str(revised))

    result = build_redline_docx(base, revised, out)
    assert result.changed is False
    assert result.text_changes == 0
    assert result.format_changes == 0
    assert result.summary == ()
    root = _docx_xml(out)
    assert root.findall(".//w:ins", NS) == []
    assert root.findall(".//w:del", NS) == []
    reopened = Document(str(out))
    assert reopened.paragraphs[0].text == "内容完全一致。"

    # 删除段落记入修订摘要页
    two_paragraphs = tmp_path / "two-paragraphs.docx"
    document = Document()
    document.add_paragraph("保留段落。")
    document.add_paragraph("将被删除的段落。")
    document.save(str(two_paragraphs))
    shorter = tmp_path / "shorter.docx"
    document = Document()
    document.add_paragraph("保留段落。")
    document.save(str(shorter))
    deleted_out = tmp_path / "deleted-out.docx"
    deleted_result = build_redline_docx(two_paragraphs, shorter, deleted_out)
    assert deleted_result.paragraphs_deleted == 1
    assert any("删除段落" in line for line in deleted_result.summary)
    deleted_root = _docx_xml(deleted_out)
    assert "删除段落" in "".join(deleted_root.itertext())
    Document(str(deleted_out))


def test_build_redline_bytes_returns_valid_package(tmp_path: Path) -> None:
    base = Document()
    base.add_paragraph("甲段落")
    revised = Document()
    revised.add_paragraph("乙段落")
    import io

    base_bytes = io.BytesIO()
    revised_bytes = io.BytesIO()
    base.save(base_bytes)
    revised.save(revised_bytes)

    payload, result = build_redline_bytes(
        base_bytes.getvalue(), revised_bytes.getvalue(), timestamp="2026-12-27T00:00:00Z"
    )
    assert result.changed is True
    assert payload.startswith(b"PK")
    temp = tmp_path / "redline-bytes-check.docx"
    temp.write_bytes(payload)
    root = _docx_xml(temp)
    assert root.findall(".//w:del", NS)
    assert root.findall(".//w:ins", NS)
    Document(str(temp))
