"""M5-B 全稿结构化重度色差 Diff 引擎单测。"""

from __future__ import annotations

import hashlib
import struct
import time
import zlib
from pathlib import Path
from typing import Any

import docx
from docx.oxml.ns import qn
from docx.shared import Pt

from document_ir import DocumentIR
from docx_engine import parse_docx
from docx_engine.text_diff import diff_document_ir


def _png_bytes() -> bytes:
    raw = b"".join(b"\x00" + bytes((0, 0, 0)) * 2 for _ in range(2))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


_PNG = _png_bytes()


def _set_cn_font(run: Any, name: str, size: float = 12.0) -> None:
    run.font.name = "Times New Roman"
    run.font.size = Pt(size)
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        from docx.oxml import OxmlElement

        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:eastAsia"), name)


def _build_docx(path: Path, paragraphs: list[dict[str, Any]], *, png: bytes | None = None) -> None:
    document = docx.Document()
    for spec in paragraphs:
        paragraph = document.add_paragraph()
        text = str(spec.get("text") or "")
        if text:
            run = paragraph.add_run(text)
            _set_cn_font(run, str(spec.get("font") or "宋体"))
        for _ in range(int(spec.get("images") or 0)):
            assert png is not None
            paragraph.add_run().add_picture(
                __import__("io").BytesIO(png), width=Pt(24), height=Pt(14)
            )
    document.save(str(path))


def _parse(path: Path) -> DocumentIR:
    return parse_docx(
        path,
        filename=path.name,
        sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        size_bytes=path.stat().st_size,
    )


def test_character_spans_format_only_deleted_and_large_deletion(tmp_path: Path) -> None:
    base_path = tmp_path / "base.docx"
    revised_path = tmp_path / "revised.docx"
    _build_docx(
        base_path,
        [
            {"text": "第一段保持完全不变用于锚定。"},
            {"text": "本系统采用分层架构并严格执行全部格式检查规则以提升论文质量与可复现性。"},
            {"text": "这一段会被整段删除以触发高危告警并统计删除字符数。"},
        ],
    )
    _build_docx(
        revised_path,
        [
            {"text": "第一段保持完全不变用于锚定。"},
            {"text": "本系统采用分层架构。"},
        ],
    )
    diff = diff_document_ir(_parse(base_path), _parse(revised_path))
    assert diff.summary.total_paragraphs == 3
    assert diff.summary.unchanged_count == 1
    assert diff.summary.modified_count == 1
    assert diff.summary.deleted_count == 1
    assert diff.summary.danger_count == 2

    modified = diff.paragraphs[1]
    assert modified.status == "modified"
    assert any(span.op == "equal" for span in modified.spans)
    assert any(span.op == "delete" for span in modified.spans)
    deleted_text = "".join(span.text for span in modified.spans if span.op == "delete")
    assert "严格执行全部格式检查规则" in deleted_text
    assert "large_deletion" in modified.danger_flags
    assert diff.summary.total_deleted_chars >= len(deleted_text)
    assert diff.summary.total_inserted_chars == 0

    deleted = diff.paragraphs[2]
    assert deleted.status == "deleted"
    assert deleted.spans and all(span.op == "delete" for span in deleted.spans)
    assert "whole_paragraph_deleted" in deleted.danger_flags
    assert deleted.base_paragraph_id is not None and deleted.revised_paragraph_id is None


def test_inserted_paragraph_and_section_path_tracking(tmp_path: Path) -> None:
    base_path = tmp_path / "base2.docx"
    revised_path = tmp_path / "revised2.docx"
    _build_docx(base_path, [{"text": "绪论章节的原始正文段落。"}])
    _build_docx(
        revised_path,
        [
            {"text": "绪论章节的原始正文段落。"},
            {"text": "这是一段全新的插入内容用于验证插入片段与章节挂载。"},
        ],
    )
    diff = diff_document_ir(_parse(base_path), _parse(revised_path))
    assert diff.summary.inserted_count == 1
    inserted = next(item for item in diff.paragraphs if item.status == "inserted")
    assert inserted.revised_paragraph_id is not None
    assert inserted.base_paragraph_id is None
    assert inserted.spans and all(span.op == "insert" for span in inserted.spans)
    assert diff.summary.total_inserted_chars == len(
        "这是一段全新的插入内容用于验证插入片段与章节挂载。"
    )


def test_format_only_change_records_format_changes_and_count(tmp_path: Path) -> None:
    base_path = tmp_path / "fmt-base.docx"
    revised_path = tmp_path / "fmt-rev.docx"
    _build_docx(base_path, [{"text": "格式变化但文字完全相同的段落。", "font": "宋体"}])
    _build_docx(revised_path, [{"text": "格式变化但文字完全相同的段落。", "font": "仿宋"}])
    diff = diff_document_ir(_parse(base_path), _parse(revised_path))
    assert diff.summary.modified_count == 1
    assert diff.summary.format_only_count == 1
    assert diff.summary.unchanged_count == 0
    item = diff.paragraphs[0]
    assert item.status == "modified"
    assert item.base_text == item.revised_text
    assert item.format_changes and any(
        change.startswith("font: 宋体→仿宋") for change in item.format_changes
    )
    assert item.spans and all(span.op == "equal" for span in item.spans)


def test_200_plus_inline_formula_diff_media_integrity_and_performance(tmp_path: Path) -> None:
    groups = 201
    per_group = 1  # 201 个段落 + 201 张行内公式图，覆盖 200+ 段落与 200+ 公式图双压测
    base_paragraphs: list[dict[str, Any]] = []
    revised_paragraphs: list[dict[str, Any]] = []
    for group in range(groups):
        text = f"第{group + 1}组工科正文含有多张行内公式图片用于推导。"
        base_paragraphs.append({"text": text, "images": per_group})
        revised_text = text if group != 0 else text.replace("用于推导", "用于严格推导")
        revised_paragraphs.append({"text": revised_text, "images": per_group})
    base_path = tmp_path / "formula-base.docx"
    revised_path = tmp_path / "formula-revised.docx"
    _build_docx(base_path, base_paragraphs, png=_PNG)
    _build_docx(revised_path, revised_paragraphs, png=_PNG)
    base_ir = _parse(base_path)
    revised_ir = _parse(revised_path)

    started = time.perf_counter()
    diff = diff_document_ir(base_ir, revised_ir)
    elapsed = time.perf_counter() - started
    # 慢机/并发测试下允许 500ms 亚秒级上限，避免 200ms 偶发抖动误报。
    assert elapsed < 0.5, f"200+ 段落/公式图全稿 Diff 耗时 {elapsed * 1000:.1f}ms 超过 500ms"

    media = diff.summary.media_integrity
    assert media.base_inline_formulas == groups * per_group
    assert media.revised_inline_formulas == groups * per_group
    assert media.lost_objects_count == 0
    assert media.intact is True
    assert diff.summary.modified_count == 1
    assert diff.summary.unchanged_count == groups - 1
    assert diff.summary.danger_count == 0
    assert diff.paragraphs[0].status == "modified"
    assert "object_count_changed" not in diff.paragraphs[0].danger_flags

    # 修订稿删掉一半含公式段落时，媒体完整性必须报丢并给出精确丢失数。
    truncated_path = tmp_path / "formula-truncated.docx"
    _build_docx(truncated_path, revised_paragraphs[: groups // 2], png=_PNG)
    lost = diff_document_ir(base_ir, _parse(truncated_path))
    expected_lost = (groups - groups // 2) * per_group
    assert lost.summary.media_integrity.lost_objects_count == expected_lost
    assert lost.summary.media_integrity.intact is False
    assert lost.summary.deleted_count == groups - groups // 2
    assert "whole_paragraph_deleted" in lost.paragraphs[-1].danger_flags


def test_object_count_changed_danger_flag(tmp_path: Path) -> None:
    base_path = tmp_path / "obj-base.docx"
    revised_path = tmp_path / "obj-rev.docx"
    _build_docx(base_path, [{"text": "包含一个内嵌图片对象的段落。", "images": 1}], png=_PNG)
    _build_docx(revised_path, [{"text": "包含一个内嵌图片对象的段落。"}])
    diff = diff_document_ir(_parse(base_path), _parse(revised_path))
    item = diff.paragraphs[0]
    assert item.status == "modified"
    assert "object_count_changed" in item.danger_flags
    assert diff.summary.danger_count == 1
    assert diff.summary.media_integrity.base_inline_formulas >= 1
    assert diff.summary.media_integrity.revised_inline_formulas == 0
    assert diff.summary.media_integrity.intact is False
