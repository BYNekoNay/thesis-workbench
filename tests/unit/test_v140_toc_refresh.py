"""v1.4.0-rc：目录域脏标记与实算刷新降级/安全守卫单测。"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import qn

from document_ir.models import NodeKind
from docx_engine import parse_docx, toc_refresh
from docx_engine.patches import PatchOperation, apply_patch

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_V_NS = "urn:schemas-microsoft-com:vml"


def _append_complex_field(paragraph, instruction: str, result: str) -> None:
    begin_run = paragraph.add_run()
    begin = OxmlElement("w:fldChar")
    begin.set(qn("w:fldCharType"), "begin")
    begin_run._r.append(begin)

    instr_run = paragraph.add_run()
    instr = OxmlElement("w:instrText")
    instr.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    instr.text = f" {instruction} "
    instr_run._r.append(instr)

    sep_run = paragraph.add_run()
    sep = OxmlElement("w:fldChar")
    sep.set(qn("w:fldCharType"), "separate")
    sep_run._r.append(sep)

    paragraph.add_run(result)

    end_run = paragraph.add_run()
    end = OxmlElement("w:fldChar")
    end.set(qn("w:fldCharType"), "end")
    end_run._r.append(end)


def _make_field_docx(path: Path, *, with_textbox: bool = False) -> Path:
    document = Document()
    document.add_paragraph("正文测试")
    _append_complex_field(document.add_paragraph(), 'TOC \\o "1-3" \\h \\z \\u', "目录")
    _append_complex_field(document.add_paragraph(), "PAGEREF _Toc123 \\h", "3")
    _append_complex_field(document.add_paragraph(), "REF _Ref456 \\h", "图 1")
    _append_complex_field(document.add_paragraph(), "PAGE", "1")
    if with_textbox:
        holder = document.add_paragraph()
        run = holder.add_run()
        run._r.append(
            parse_xml(
                f'<w:pict xmlns:w="{_W_NS}" xmlns:v="{_V_NS}">'
                '<v:shape style="width:100pt;height:20pt"><v:textbox>'
                "<w:txbxContent><w:p><w:r><w:t>文本框内容</w:t></w:r></w:p></w:txbxContent>"
                "</v:textbox></v:shape></w:pict>"
            )
        )
    document.save(str(path))
    return path


def test_enable_update_fields_marks_toc_pageref_ref_begin_dirty(tmp_path: Path) -> None:
    source = _make_field_docx(tmp_path / "fields.docx")
    target = tmp_path / "patched.docx"
    ir = parse_docx(source, filename=source.name, sha256="a" * 64, size_bytes=source.stat().st_size)
    para = next(
        node for node in ir.of_kind(NodeKind.paragraph) if (node.text or "").strip() == "正文测试"
    )
    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation(
                op="rewrite_paragraph",
                target_locator=para.locator.uri,
                old_value="正文测试",
                new_value="正文测试。",
                rule_id="test.toc",
            )
        ],
    )

    patched = Document(str(target))
    paragraphs = patched.paragraphs
    assert paragraphs[0].text == "正文测试。"

    toc_begin = paragraphs[1]._p.find(f".//{{{_W_NS}}}fldChar")
    pageref_begin = paragraphs[2]._p.find(f".//{{{_W_NS}}}fldChar")
    ref_begin = paragraphs[3]._p.find(f".//{{{_W_NS}}}fldChar")
    page_begin = paragraphs[4]._p.find(f".//{{{_W_NS}}}fldChar")
    assert toc_begin is not None and toc_begin.get(qn("w:dirty")) == "true"
    assert pageref_begin is not None and pageref_begin.get(qn("w:dirty")) == "true"
    assert ref_begin is not None and ref_begin.get(qn("w:dirty")) == "true"
    assert page_begin is not None and page_begin.get(qn("w:dirty")) is None

    update_fields = patched.settings.element.find(qn("w:updateFields"))
    assert update_fields is not None
    assert update_fields.get(qn("w:val")) == "true"
    assert len(list(patched.element.body.iter(qn("w:instrText")))) == 4


def test_refresh_toc_fields_degrades_without_office_and_keeps_bytes(
    tmp_path: Path, monkeypatch
) -> None:
    path = _make_field_docx(tmp_path / "fields.docx", with_textbox=True)
    original_bytes = path.read_bytes()
    before_counts, before_media, before_txbx = toc_refresh._object_snapshot(path)

    monkeypatch.setattr(toc_refresh, "_try_word_com", lambda *_a, **_k: "word_unavailable")
    monkeypatch.setattr(
        toc_refresh, "_try_libreoffice", lambda *_a, **_k: "libreoffice_unavailable"
    )
    result = toc_refresh.refresh_toc_fields(path, timeout_s=1.0)

    assert result.refreshed is False
    assert result.method == "dirty_flag_only"
    assert path.read_bytes() == original_bytes
    assert toc_refresh._object_snapshot(path) == (before_counts, before_media, before_txbx)


def test_refresh_toc_fields_rejects_object_loss_and_preserves_original(
    tmp_path: Path, monkeypatch
) -> None:
    path = _make_field_docx(tmp_path / "fields.docx", with_textbox=True)
    original_bytes = path.read_bytes()

    def corrupt_candidate(candidate: Path, _timeout: float) -> None:
        broken = Document()
        broken.add_paragraph("bad refresh without textbox")
        broken.save(str(candidate))
        return None

    monkeypatch.setattr(toc_refresh, "_try_word_com", corrupt_candidate)
    monkeypatch.setattr(
        toc_refresh, "_try_libreoffice", lambda *_a, **_k: "libreoffice_unavailable"
    )
    result = toc_refresh.refresh_toc_fields(path, timeout_s=1.0)

    assert result.refreshed is False
    assert result.method == "dirty_flag_only"
    assert "object_integrity_failed" in (result.detail or "")
    assert path.read_bytes() == original_bytes


def test_refresh_toc_fields_uses_word_com_when_safe(tmp_path: Path, monkeypatch) -> None:
    path = _make_field_docx(tmp_path / "fields.docx", with_textbox=True)
    lib_called = False

    def safe_refresh(candidate: Path, _timeout: float) -> None:
        document = Document(str(candidate))
        document.paragraphs[0].text = "正文测试·已刷新"
        document.save(str(candidate))
        return None

    def fail_if_libreoffice(*_args, **_kwargs) -> str:
        nonlocal lib_called
        lib_called = True
        return "should_not_be_called"

    monkeypatch.setattr(toc_refresh, "_try_word_com", safe_refresh)
    monkeypatch.setattr(toc_refresh, "_try_libreoffice", fail_if_libreoffice)
    result = toc_refresh.refresh_toc_fields(path, timeout_s=1.0)

    assert result.refreshed is True
    assert result.method == "word_com"
    assert lib_called is False
    refreshed = Document(str(path))
    assert refreshed.paragraphs[0].text == "正文测试·已刷新"
    assert len(list(refreshed.element.body.iter(qn("w:txbxContent")))) == 1
    assert "文本框内容" in "".join(
        node.text or "" for node in refreshed.element.body.iter(qn("w:t"))
    )
