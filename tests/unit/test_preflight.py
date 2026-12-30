"""DOCX 包级交稿前只读扫描：残留批注、修订、目录域、对象与版式风险。"""

from __future__ import annotations

import zipfile
from pathlib import Path

import docx
import pytest
from docx.enum.text import WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from docx_engine.preflight import (
    DocxPreflightError,
    scan_docx_bytes,
    scan_docx_package,
)
from tests.fixtures.docx_files import _PNG

COMMENTS_XML = (
    '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    '<w:comment w:id="0" w:author="测试"><w:p><w:r><w:t>请核对结论</w:t></w:r></w:p></w:comment>'
    '<w:comment w:id="1" w:author="测试"><w:p><w:r><w:t>   </w:t></w:r></w:p></w:comment>'
    "</w:comments>"
)


def _inject_zip_part(path: Path, name: str, data: bytes) -> None:
    with zipfile.ZipFile(path) as source:
        entries = {item: source.read(item) for item in source.namelist()}
    entries[name] = data
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as target:
        for item, content in entries.items():
            target.writestr(item, content)


def _append_toc_field(paragraph, *, dirty: bool) -> None:
    begin_run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    if dirty:
        begin.set(qn("w:dirty"), "true")
    begin_run._r.append(begin)

    instr_run = paragraph.add_run()
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = ' TOC \\o "1-3" \\h \\z \\u '
    instr_run._r.append(instr)

    separate_run = paragraph.add_run()
    separate = OxmlElement("w:fldChar")
    separate.set(qn("w:fldCharType"), "separate")
    separate_run._r.append(separate)

    end_run = paragraph.add_run()
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    end_run._r.append(end)


def _make_toc_docx(tmp_path: Path, *, dirty: bool) -> Path:
    path = tmp_path / f"toc-{'dirty' if dirty else 'clean'}.docx"
    document = docx.Document()
    document.add_heading("目录", level=1)
    _append_toc_field(document.add_paragraph(), dirty=dirty)
    document.add_paragraph("第一章 绪论")
    document.save(str(path))
    return path


def test_scan_detects_comments_revisions_objects_and_layout_risks(tmp_path: Path) -> None:
    image = tmp_path / "pixel.png"
    image.write_bytes(_PNG)
    path = tmp_path / "scan.docx"
    document = docx.Document()
    document.add_heading("1 绪论", level=1)
    document.add_paragraph("正文内容").add_run().add_picture(str(image))
    document.add_paragraph("修订段落")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "A"

    blank_one = document.add_paragraph()
    blank_one.add_run().add_break(WD_BREAK.PAGE)
    blank_two = document.add_paragraph()
    blank_two.add_run().add_break(WD_BREAK.PAGE)
    document.add_paragraph("空白页之后的正文")

    formula_paragraph = document.add_paragraph()
    formula_paragraph._p.append(OxmlElement("m:oMath"))
    textbox_paragraph = document.add_paragraph()
    textbox_paragraph._p.append(OxmlElement("w:txbxContent"))
    object_paragraph = document.add_paragraph()
    object_paragraph._p.append(OxmlElement("w:object"))

    revision_paragraph = document.add_paragraph()
    inserted = OxmlElement("w:ins")
    inserted.set(qn("w:id"), "1")
    inserted.set(qn("w:author"), "测试")
    inserted_run = OxmlElement("w:r")
    inserted_text = OxmlElement("w:t")
    inserted_text.text = "新增"
    inserted_run.append(inserted_text)
    inserted.append(inserted_run)
    deleted = OxmlElement("w:del")
    deleted.set(qn("w:id"), "2")
    deleted.set(qn("w:author"), "测试")
    deleted_run = OxmlElement("w:r")
    deleted_text = OxmlElement("w:delText")
    deleted_text.text = "删除"
    deleted_run.append(deleted_text)
    deleted.append(deleted_run)
    revision_paragraph._p.append(inserted)
    revision_paragraph._p.append(deleted)
    _append_toc_field(document.add_paragraph(), dirty=True)
    document.save(str(path))
    _inject_zip_part(path, "word/comments.xml", COMMENTS_XML.encode())

    scan = scan_docx_package(path)

    assert scan.comments_count == 1
    assert scan.revisions_count == 2
    assert scan.toc_status == "dirty"
    assert scan.blank_page_count >= 1
    assert scan.rows_without_cant_split == 2
    assert scan.object_counts == {
        "images": 1,
        "omml_formulas": 1,
        "textboxes": 1,
        "ole_objects": 1,
    }
    assert scan_docx_bytes(path.read_bytes()) == scan


def test_toc_status_distinguishes_none_refreshed_and_dirty(tmp_path: Path) -> None:
    plain = tmp_path / "plain.docx"
    document = docx.Document()
    document.add_paragraph("没有目录域")
    document.save(str(plain))
    assert scan_docx_package(plain).toc_status == "none"
    assert scan_docx_package(_make_toc_docx(tmp_path, dirty=False)).toc_status == "refreshed"
    assert scan_docx_package(_make_toc_docx(tmp_path, dirty=True)).toc_status == "dirty"


def test_scan_malformed_docx_raises_clear_error() -> None:
    with pytest.raises(DocxPreflightError):
        scan_docx_bytes(b"not-a-zip-package")
