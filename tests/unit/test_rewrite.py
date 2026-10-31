"""保护项校验：数字、单位、公式、引用、专有名词不许被润色改掉。"""

from __future__ import annotations

from rule_engine.rewrite import build_suggestion, check_protected, protected_tokens, text_diff


def test_numbers_and_units_are_protected() -> None:
    original = "页边距设为 25 mm，行距 1.5 倍。"
    assert check_protected(original, "页边距设为 25 mm，行距 1.5 倍。") == []

    violations = check_protected(original, "页边距设为 30 mm，行距 1.5 倍。")
    assert any(item.startswith("number:25") for item in violations)


def test_citation_markers_are_protected() -> None:
    original = "前人研究[1]与图 1-2 均表明该结论成立。"
    assert check_protected(original, "已有研究[1]与图 1-2 均表明该结论成立。") == []

    violations = check_protected(original, "已有研究表明该结论成立。")
    assert any(item.startswith("citation:") for item in violations)


def test_formulas_and_latin_terms_are_protected() -> None:
    original = "由 E=mc2 与 Transformer 结构可知。"
    tokens = {token.text for token in protected_tokens(original)}
    assert "E=mc2" in tokens
    assert "Transformer" in tokens

    violations = check_protected(original, "由质能方程与注意力结构可知。")
    assert any(item.startswith("formula:") for item in violations)
    assert any(item.startswith("latin:") for item in violations)


def test_plain_rewording_passes() -> None:
    original = "本文针对论文格式问题进行了深入研究。"
    suggested = "本文深入研究论文格式问题。"
    assert check_protected(original, suggested) == []


def test_build_suggestion_marks_violations_as_needs_review() -> None:
    blocked = build_suggestion(
        paragraph_id="par-1",
        original="样本量为 120 例。",
        suggested="样本量较大。",
        reason="精简表达",
        risk="low",
    )
    assert blocked["status"] == "needs_review"
    assert blocked["violations"]

    clean = build_suggestion(
        paragraph_id="par-2",
        original="本文针对该问题进行了分析。",
        suggested="本文分析了该问题。",
        reason="删除冗余",
        risk="low",
    )
    assert clean["status"] == "pending"
    assert clean["violations"] == []


def test_diff_is_rendered_as_segments() -> None:
    segments = text_diff("本文进行了研究", "本文完成研究")
    ops = [segment.op for segment in segments]
    assert "equal" in ops
    assert {"delete", "insert"} <= set(ops)
    assert (
        "".join(segment.text for segment in segments if segment.op != "insert") == "本文进行了研究"
    )
    assert "".join(segment.text for segment in segments if segment.op != "delete") == "本文完成研究"


def test_every_suggestion_carries_reason_and_risk() -> None:
    suggestion = build_suggestion(
        paragraph_id="par-3",
        original="综上所述，本文认为该方法具有一定的参考价值。",
        suggested="综上，该方法具有参考价值。",
        reason="压缩套话",
        risk="medium",
    )
    assert suggestion["reason"] == "压缩套话"
    assert suggestion["risk"] == "medium"
    assert suggestion["diff"]


def test_select_paragraphs_excludes_headings_and_captions(tmp_path) -> None:
    from docx_engine import parse_docx
    from rule_engine.rewrite import select_paragraphs
    from tests.fixtures.docx_files import build_complex_thesis

    path = build_complex_thesis(tmp_path / "complex.docx")
    ir = parse_docx(path, filename="complex.docx", sha256="a" * 64, size_bytes=path.stat().st_size)

    slices = select_paragraphs(ir, max_paragraphs=10)

    assert slices, "应能选出正文段落"
    assert all(len(item.text) >= 20 for item in slices)
    locators = {item.locator for item in slices}
    assert all("body/p[" in locator for locator in locators)
    texts = " ".join(item.text for item in slices)
    assert "第一章 绪论" not in texts, "标题不参与润色"
    assert "图 1-1 系统结构" not in texts, "题注不参与润色"


def test_paragraph_selection_is_stable_and_bounded(tmp_path) -> None:
    from docx_engine import parse_docx
    from rule_engine.rewrite import select_paragraphs
    from tests.fixtures.docx_files import build_complex_thesis

    path = build_complex_thesis(tmp_path / "complex.docx")
    ir = parse_docx(path, filename="complex.docx", sha256="a" * 64, size_bytes=path.stat().st_size)

    first = select_paragraphs(ir, max_paragraphs=2)
    second = select_paragraphs(ir, max_paragraphs=2)

    assert len(first) == 2
    assert [item.id for item in first] == [item.id for item in second]


def test_paragraph_selection_carries_section_context(tmp_path) -> None:
    from docx_engine import parse_docx
    from rule_engine.rewrite import select_paragraphs
    from tests.fixtures.docx_files import build_complex_thesis

    path = build_complex_thesis(tmp_path / "complex.docx")
    ir = parse_docx(path, filename="complex.docx", sha256="a" * 64, size_bytes=path.stat().st_size)

    slices = select_paragraphs(ir, max_paragraphs=10)

    assert slices
    assert all(item.section_id for item in slices), "正文段落应能关联到最近的标题"
    assert slices[0].section_title == "第一章 绪论"
    assert slices[0].section_level == 1
    assert slices[0].to_dict()["section_id"] == slices[0].section_id


def test_rewrite_messages_only_contain_selected_text(tmp_path) -> None:
    from docx_engine import parse_docx
    from rule_engine.rewrite import build_rewrite_messages, select_paragraphs
    from tests.fixtures.docx_files import build_complex_thesis

    path = build_complex_thesis(tmp_path / "complex.docx")
    ir = parse_docx(path, filename="complex.docx", sha256="a" * 64, size_bytes=path.stat().st_size)

    slices = select_paragraphs(ir, max_paragraphs=1)
    messages = build_rewrite_messages(slices)

    assert [message["role"] for message in messages] == ["system", "user"]
    assert slices[0].text in messages[1]["content"]
    assert "图 1-1 系统结构" not in messages[1]["content"]


def test_rewrite_schema_requires_reason_and_risk() -> None:
    from rule_engine.rewrite import REWRITE_RESPONSE_SCHEMA

    item = REWRITE_RESPONSE_SCHEMA["properties"]["suggestions"]["items"]
    assert set(item["required"]) == {"paragraph_id", "suggested", "reason", "risk"}
    assert item["properties"]["risk"]["enum"] == ["low", "medium", "high"]
