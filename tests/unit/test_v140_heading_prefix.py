"""v1.4.0-rc：缺编号标题补编号放行、正文防篡改仍拒绝单测。"""

from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from app.domain.errors import DomainError
from app.services.structure import _validate_heading_change
from docx_engine.patches import PatchOperation, apply_patch


def test_validate_heading_change_allows_adding_missing_number_prefix() -> None:
    _validate_heading_change(
        "课题研究背景、意义、现状",
        "1.1 课题研究背景、意义、现状",
        "docx:body/p[46]",
    )


def test_validate_heading_change_rejects_non_numbered_target_free_text() -> None:
    with pytest.raises(DomainError) as exc_info:
        _validate_heading_change("课题研究背景", "课题研究背景补充", "docx:body/p[46]")
    assert exc_info.value.code == "structure_text_tampering"


def test_validate_heading_change_rejects_changed_text_when_adding_number() -> None:
    with pytest.raises(DomainError) as exc_info:
        _validate_heading_change("课题研究背景", "1.1 其他标题", "docx:body/p[46]")
    assert exc_info.value.code == "structure_text_tampering"
    assert "核心文字" in exc_info.value.message


def test_rewrite_heading_text_inserts_missing_prefix_and_preserves_bookmark(
    tmp_path: Path,
) -> None:
    source = tmp_path / "source.docx"
    target = tmp_path / "target.docx"
    document = Document()
    paragraph = document.add_paragraph()
    begin = OxmlElement("w:bookmarkStart")
    begin.set(qn("w:id"), "7")
    begin.set(qn("w:name"), "_Toc200")
    paragraph._p.append(begin)
    paragraph.add_run("不同域上的不可约多项式基本理论")
    end = OxmlElement("w:bookmarkEnd")
    end.set(qn("w:id"), "7")
    paragraph._p.append(end)
    document.save(str(source))

    apply_patch(
        source=source,
        target=target,
        operations=[
            PatchOperation.from_dict(
                {
                    "op": "rewrite_heading_text",
                    "target_locator": "docx:body/p[0]",
                    "old_value": "不同域上的不可约多项式基本理论",
                    "new_value": "2 不同域上的不可约多项式基本理论",
                    "rule_id": "structure.heading_text",
                    "confidence": 1.0,
                }
            )
        ],
    )
    patched = Document(str(target)).paragraphs[0]
    assert patched.text == "2 不同域上的不可约多项式基本理论"
    assert patched._p.find(qn("w:bookmarkStart")) is not None
    assert patched._p.find(qn("w:bookmarkEnd")) is not None
