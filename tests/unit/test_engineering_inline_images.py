"""M5-A 工科论文行内公式图与大图量专项压测。

构造含 200+ 行内公式图 + OLE 公式 + VML 矢量公式 + 独立公式图 + 浮动图 + 普通插图
的工科论文样本，验证：

- 解析不丢图且自动分类正确（inline_formula / display_formula / figure）；
- 行内公式图不触发“缺图题注 / 正文未引用 / 图片对齐”等假警报；
- 固定行距自动降级为最小值（防切图）、对象 run 的 w:position 保偏移；
- 独立插图段落自动 keepNext（防图文分离）；
- 占位符抽取与原位回填 100% 保真，漏/乱占位符拒绝并回滚；
- 写盘前“数人头 + 指纹”硬校验能拦截模拟丢图。
"""

from __future__ import annotations

import hashlib
import struct
import time
import zlib
from pathlib import Path
from typing import Any

import docx
import pytest
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Mm, Pt

from document_ir import NodeKind
from document_ir.relations import build_relations
from docx_engine import parse_docx
from docx_engine.patches import (
    PatchError,
    PatchOperation,
    _rewrite_mixed_paragraph,
    apply_patch,
    extract_inline_placeholders,
)
from rule_engine import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
    audit_document,
)

INLINE_GROUPS = 21
FORMULAS_PER_GROUP = 10  # 210 张夹在正文中的行内公式图片
OLE_PARAS = 2
OLE_PER_PARA = 3  # 6 个行内 OLE 公式
VML_PARAS = 2
VML_PER_PARA = 2  # 4 个 VML 行内公式
DISPLAY_FORMULAS = 5
FLOATING_FIGURES = 2
NORMAL_FIGURES = 1

EXPECTED_INLINE_FORMULAS = (
    INLINE_GROUPS * FORMULAS_PER_GROUP + OLE_PARAS * OLE_PER_PARA + VML_PARAS * VML_PER_PARA + 2
)  # 混合段落里另有 1 张行内图 + 1 个 OLE 行内公式
EXPECTED_DISPLAY_FORMULAS = DISPLAY_FORMULAS
EXPECTED_FIGURES = FLOATING_FIGURES + NORMAL_FIGURES
EXPECTED_FIGURE_NODES = EXPECTED_INLINE_FORMULAS + EXPECTED_DISPLAY_FORMULAS + EXPECTED_FIGURES
EXPECTED_PICTURES = (
    INLINE_GROUPS * FORMULAS_PER_GROUP + DISPLAY_FORMULAS + FLOATING_FIGURES + NORMAL_FIGURES + 1
)
EXPECTED_OLE = OLE_PARAS * OLE_PER_PARA + 1
EXPECTED_VML = VML_PARAS * VML_PER_PARA
EXPECTED_OMML = 1


def _png_bytes(color: tuple[int, int, int], width: int = 4, height: int = 4) -> bytes:
    raw = b"".join(b"\x00" + bytes(color) * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _ole_run(position: int, width: int = 24, height: int = 14) -> Any:
    return parse_xml(
        f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml" '
        'xmlns:o="urn:schemas-microsoft-com:office:office">'
        f'<w:rPr><w:position w:val="{position}"/></w:rPr>'
        "<w:object>"
        f'<v:shape style="width:{width}pt;height:{height}pt"><v:imagedata/></v:shape>'
        '<o:OLEObject Type="Embed" ProgID="Equation.DSMT4"/>'
        "</w:object></w:r>"
    )


def _vml_run(position: int, width: int = 20, height: int = 12) -> Any:
    return parse_xml(
        f'<w:r {nsdecls("w")} xmlns:v="urn:schemas-microsoft-com:vml">'
        f'<w:rPr><w:position w:val="{position}"/></w:rPr>'
        f'<w:pict><v:shape style="width:{width}pt;height:{height}pt"><v:imagedata/></v:shape>'
        "</w:pict></w:r>"
    )


def _omml() -> Any:
    return parse_xml(f"<m:oMath {nsdecls('m')}><m:r><m:t>Ax=b</m:t></m:r></m:oMath>")


def _set_position(run: Any, value: int) -> None:
    r_pr = run._r.get_or_add_rPr()
    node = OxmlElement("w:position")
    node.set(qn("w:val"), str(value))
    r_pr.append(node)


def _pack(values: dict[str, Any]) -> RulePack:
    rules = {
        path: Rule(
            path=path,
            value=value,
            source=RuleSource(kind=SourceKind.user, quote="M5-A 压测", confidence=1.0),
            status=RuleStatus.confirmed,
        )
        for path, value in values.items()
    }
    return RulePack(pack_id="m5a-stress", version=1, status=PackStatus.confirmed, rules=rules)


def _parse(path: Path) -> Any:
    return parse_docx(path, filename=path.name, sha256="a" * 64, size_bytes=path.stat().st_size)


def _object_run_positions(path: Path) -> list[int]:
    document = docx.Document(str(path))
    positions: list[int] = []
    for run in document.element.body.iter(qn("w:r")):
        if not any(
            True for tag in (qn("w:drawing"), qn("w:pict"), qn("w:object")) for _ in run.iter(tag)
        ):
            continue
        r_pr = run.find(qn("w:rPr"))
        node = r_pr.find(qn("w:position")) if r_pr is not None else None
        if node is not None:
            positions.append(int(node.get(qn("w:val")) or "0"))
    return sorted(positions)


def _object_counts(path: Path) -> dict[str, int]:
    document = docx.Document(str(path))
    counts = {"picture": 0, "ole": 0, "vml": 0, "omml": 0}
    for element in document.element.body.iter():
        if element.tag == qn("pic:pic"):
            counts["picture"] += 1
        elif element.tag == qn("w:object"):
            counts["ole"] += 1
        elif element.tag == qn("w:pict"):
            counts["vml"] += 1
        elif element.tag == qn("m:oMath"):
            counts["omml"] += 1
    return counts


_BUILD_CACHE: dict[str, Any] = {}


def _build_engineering_thesis(tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    key = str(tmp_path)
    if key in _BUILD_CACHE:
        path, meta = _BUILD_CACHE[key]
        return path, meta
    images: list[Path] = []
    for index, color in enumerate(((30, 60, 90), (120, 30, 30), (20, 120, 60), (80, 80, 160))):
        image = tmp_path / f"formula_{index}.png"
        image.write_bytes(_png_bytes(color))
        images.append(image)

    document = docx.Document()
    meta: dict[str, Any] = {
        "formula_indices": [],
        "ole_indices": [],
        "vml_indices": [],
        "display_indices": [],
        "floating_indices": [],
        "normal_figure_indices": [],
        "mixed_index": None,
        "figure_caption_index": None,
        "equation_caption_index": None,
        "inline_indices": [],
    }

    def add_paragraph(**kwargs: Any) -> tuple[int, Any]:
        paragraph = document.add_paragraph(**kwargs)
        return len(document.paragraphs) - 1, paragraph

    document.add_heading("4 系统设计与实现", level=1)
    _intro_index, intro = add_paragraph()
    intro.add_run("系统总体结构如图 4-1 所示，关键参数推导如式（4-1）所示，下面给出详细实现。")

    for group in range(INLINE_GROUPS):
        index, paragraph = add_paragraph()
        paragraph.add_run("由实验数据代入可得：")
        for count in range(FORMULAS_PER_GROUP):
            paragraph.add_run("参数")
            picture_run = paragraph.add_run()
            picture_run.add_picture(
                str(images[(group * FORMULAS_PER_GROUP + count) % 3]),
                width=Pt(24),
                height=Pt(12),
            )
            if count % 3 == 0:
                _set_position(picture_run, 6)
            paragraph.add_run("与后续项共同构成推导结论，")
        paragraph.add_run("证毕。")
        meta["formula_indices"].append(index)
        meta["inline_indices"].append(index)

    for _group in range(OLE_PARAS):
        index, paragraph = add_paragraph()
        paragraph.add_run("其中老版 MathType 公式")
        for _ in range(OLE_PER_PARA):
            paragraph._p.append(_ole_run(6))
            paragraph.add_run("和")
        paragraph.add_run("共同给出约束条件。")
        meta["ole_indices"].append(index)
        meta["inline_indices"].append(index)

    for _group in range(VML_PARAS):
        index, paragraph = add_paragraph()
        paragraph.add_run("兼容 WPS 的矢量公式")
        for _ in range(VML_PER_PARA):
            paragraph._p.append(_vml_run(4))
            paragraph.add_run("与")
        paragraph.add_run("等价。")
        meta["vml_indices"].append(index)
        meta["inline_indices"].append(index)

    for index in range(DISPLAY_FORMULAS):
        display_index, paragraph = add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.add_run().add_picture(str(images[index % 3]), width=Pt(80), height=Pt(20))
        meta["display_indices"].append(display_index)

    mixed_index, mixed = add_paragraph()
    mixed.add_run("设输入变量为")
    mixed_picture_run = mixed.add_run()
    mixed_picture_run.add_picture(str(images[0]), width=Pt(24), height=Pt(12))
    _set_position(mixed_picture_run, 2)
    mixed.add_run("，老版公式")
    mixed._p.append(_ole_run(6))
    mixed.add_run("，矩阵形式为")
    mixed._p.append(_omml())
    mixed.add_run("，最终结论成立。")
    meta["mixed_index"] = mixed_index
    meta["inline_indices"].append(mixed_index)
    eq_caption_index, eq_caption = add_paragraph()
    eq_caption.add_run("式（4-1）矩阵形式")
    meta["equation_caption_index"] = eq_caption_index

    for index in range(FLOATING_FIGURES):
        _idx, paragraph = add_paragraph()
        paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        paragraph.add_run().add_picture(str(images[index % 3]), width=Mm(60), height=Mm(40))
        inline = paragraph._p.find(".//" + qn("wp:inline"))
        assert inline is not None
        inline.tag = qn("wp:anchor")
        for attr, value in (
            ("behindDoc", "0"),
            ("distT", "0"),
            ("distB", "0"),
            ("distL", "0"),
            ("distR", "0"),
            ("simplePos", "0"),
            ("locked", "0"),
            ("layoutInCell", "1"),
            ("relativeHeight", "1"),
            ("allowOverlap", "1"),
        ):
            inline.set(attr, value)
        meta["floating_indices"].append(_idx)

    normal_index, normal = add_paragraph()
    normal.alignment = WD_ALIGN_PARAGRAPH.CENTER
    normal.add_run().add_picture(str(images[0]), width=Mm(60), height=Mm(40))
    meta["normal_figure_indices"].append(normal_index)
    caption_index, caption = add_paragraph()
    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.add_run("图 4-1 系统结构")
    meta["figure_caption_index"] = caption_index

    path = tmp_path / "engineering_thesis.docx"
    document.save(str(path))
    _BUILD_CACHE[key] = (path, meta)
    return path, meta


@pytest.fixture(scope="module")
def engineering_source(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, Any]]:
    tmp_path = tmp_path_factory.mktemp("m5a_stress")
    return _build_engineering_thesis(tmp_path)


def test_parser_classifies_and_relations_audit_have_zero_false_alarms(
    engineering_source: tuple[Path, dict[str, Any]],
) -> None:
    source, meta = engineering_source
    started = time.perf_counter()
    ir = _parse(source)
    report = build_relations(ir)
    audit = audit_document(
        ir,
        _pack(
            {
                "figures.alignment": "center",
                "figures.fit_content_width": True,
                "figures.caption.position": "below",
                "figures.caption.prefix": "图",
            }
        ),
    )
    elapsed_ms = (time.perf_counter() - started) * 1000
    print(
        f"[M5-A STRESS] inline_formulas={EXPECTED_INLINE_FORMULAS} "
        f"parse+relations+audit={elapsed_ms:.1f}ms"
    )

    figures = list(ir.of_kind(NodeKind.figure))
    assert len(figures) == EXPECTED_FIGURE_NODES, "解析阶段 0 丢图"
    roles = [node.meta.get("object_role") for node in figures]
    assert roles.count("inline_formula") == EXPECTED_INLINE_FORMULAS
    assert roles.count("display_formula") == EXPECTED_DISPLAY_FORMULAS
    assert roles.count("figure") == EXPECTED_FIGURES

    inline_nodes = [node for node in figures if node.meta.get("object_role") == "inline_formula"]
    assert all(node.meta.get("inline_formula") is True for node in inline_nodes)
    assert any(
        node.meta.get("kind") == "ole" and node.meta.get("prog_id") == "Equation.DSMT4"
        for node in inline_nodes
    )
    assert any(
        node.meta.get("kind") == "vml" and node.meta.get("width_pt") == pytest.approx(20.0, abs=0.1)
        for node in inline_nodes
    )
    assert any(node.meta.get("position_half_pt") == 6 for node in inline_nodes)
    assert any(node.meta.get("width_pt") == pytest.approx(24.0, abs=0.1) for node in inline_nodes)
    floating_figure_nodes = [
        node
        for node in figures
        if node.meta.get("is_floating") and node.meta.get("object_role") == "figure"
    ]
    assert len(floating_figure_nodes) == FLOATING_FIGURES
    assert any(
        node.meta.get("object_role") == "figure" and node.meta.get("is_floating") is False
        for node in figures
    )
    assert any(
        node.meta.get("object_role") == "inline_formula" and node.meta.get("is_floating") is False
        for node in figures
    )

    # 行内公式图不计入图表对象：20 张以上行内公式图零假题注/零未引用假警报。
    assert report.counts["figures"] == EXPECTED_DISPLAY_FORMULAS + EXPECTED_FIGURES
    fake_codes = {"unreferenced_object", "caption_without_object", "image_equation_needs_review"}
    assert not [issue for issue in report.issues if issue.code in fake_codes]
    assert not report.issues, f"不应有假警报：{[issue.code for issue in report.issues]}"
    assert not audit.findings, f"行内公式图不应触发图片对齐/宽度/题注假警报：{audit.findings}"
    assert meta["mixed_index"] is not None


def test_stress_patch_line_spacing_font_placeholder_and_keep_next(
    engineering_source: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    source, meta = engineering_source
    source_positions = _object_run_positions(source)
    source_counts = _object_counts(source)

    original = docx.Document(str(source))
    operations: list[PatchOperation] = []
    original_placeholder_xml: list[bytes] = []
    for index in meta["inline_indices"]:
        paragraph = original.paragraphs[index]
        extraction = extract_inline_placeholders(paragraph)
        assert extraction.placeholders, "压测段落应含行内对象"
        original_placeholder_xml.extend(item.xml for item in extraction.placeholders)
        operations.append(
            PatchOperation(
                op="set_line_spacing",
                target_locator=f"docx:body/p[{index}]",
                old_value=18.0,
                new_value={"exact_pt": 20.0},
                rule_id="styles.body.line_spacing_pt",
            )
        )
        operations.append(
            PatchOperation(
                op="set_run_font",
                target_locator=f"docx:body/p[{index}]",
                old_value=10.5,
                new_value={"size_pt": 12.0, "font_cn": "宋体", "bold": True},
                rule_id="styles.body.size_pt",
            )
        )
        operations.append(
            PatchOperation(
                op="rewrite_paragraph",
                target_locator=f"docx:body/p[{index}]",
                old_value=extraction.text,
                new_value="修订后：" + extraction.text,
                rule_id="agent.rewrite",
            )
        )
    figure_index = meta["normal_figure_indices"][0]
    operations.append(
        PatchOperation(
            op="set_line_spacing",
            target_locator=f"docx:body/p[{figure_index}]",
            old_value=12.0,
            new_value={"exact_pt": 20.0},
            rule_id="styles.body.line_spacing_pt",
        )
    )

    target = tmp_path / "engineering_patched.docx"
    started = time.perf_counter()
    outcome = apply_patch(source=source, target=target, operations=operations)
    patch_elapsed_ms = (time.perf_counter() - started) * 1000
    print(
        f"[M5-A STRESS] ops={len(operations)} changes={len(outcome.changes)} "
        f"patch={patch_elapsed_ms:.1f}ms"
    )

    # 1) 防切图：所有含行内公式图的段落固定行距自动降级为 AT_LEAST 且记录原因。
    degraded = [change for change in outcome.changes if change.get("degraded") is True]
    assert len(degraded) == len(meta["inline_indices"])
    assert all(
        change["degrade_reason"] == "inline_formula_fixed_line_spacing" for change in degraded
    )
    assert all(change["line_spacing_rule"] == "at_least" for change in degraded)
    figure_change = next(
        change for change in outcome.changes if change["locator"] == f"docx:body/p[{figure_index}]"
    )
    assert "degraded" not in figure_change, "不含行内公式图的插图段落保持原有固定行距"
    patched = docx.Document(str(target))
    for index in meta["inline_indices"]:
        spacing = patched.paragraphs[index]._p.find(qn("w:pPr") + "/" + qn("w:spacing"))
        assert spacing is not None
        assert spacing.get(qn("w:lineRule")) == "atLeast"
        assert spacing.get(qn("w:line")) == str(20 * 20)
    figure_spacing = patched.paragraphs[figure_index]._p.find(qn("w:pPr") + "/" + qn("w:spacing"))
    assert figure_spacing is not None
    assert figure_spacing.get(qn("w:lineRule")) == "exact"

    # 2) 防图文分离：独立插图段落自动 keepNext，行内公式段落不强行设置。
    assert patched.paragraphs[figure_index].paragraph_format.keep_with_next is True
    for index in meta["floating_indices"]:
        assert patched.paragraphs[index].paragraph_format.keep_with_next is True
    assert (
        patched.paragraphs[meta["formula_indices"][0]].paragraph_format.keep_with_next is not True
    )
    keep_next = patched.paragraphs[figure_index]._p.find(qn("w:pPr") + "/" + qn("w:keepNext"))
    assert keep_next is not None
    assert (keep_next.get(qn("w:val")) or "true") not in {"0", "false"}

    # 3) 保偏移：对象 run 的 w:position 与 XML 节点数量一字不差保留。
    assert _object_run_positions(target) == source_positions
    patched_counts = _object_counts(target)
    assert patched_counts["picture"] == source_counts["picture"] == EXPECTED_PICTURES
    assert patched_counts["ole"] == source_counts["ole"] == EXPECTED_OLE
    assert patched_counts["vml"] == source_counts["vml"] == EXPECTED_VML
    assert patched_counts["omml"] == source_counts["omml"] == EXPECTED_OMML

    # 文字 run 已应用字体，对象 run 不被改字体。
    first_formula_paragraph = patched.paragraphs[meta["formula_indices"][0]]
    text_run = next(
        run for run in first_formula_paragraph.runs if not run._r.findall(".//" + qn("w:drawing"))
    )
    assert text_run.font.size is not None and text_run.font.size.pt == pytest.approx(12.0)
    object_runs = [
        run
        for run in first_formula_paragraph._p.iter(qn("w:r"))
        if any(True for _ in run.iter(qn("w:drawing")))
    ]
    assert object_runs
    for run_element in object_runs:
        r_pr = run_element.find(qn("w:rPr"))
        size = r_pr.find(qn("w:sz")) if r_pr is not None else None
        assert size is None, "对象 run 不应被 set_run_font 改写"

    # 4) 占位符 100% 保真：回填后 XML 与原始节点逐字节一致。
    reloaded = docx.Document(str(target))
    restored_placeholder_xml: list[bytes] = []
    for index in meta["inline_indices"]:
        extraction = extract_inline_placeholders(reloaded.paragraphs[index])
        restored_placeholder_xml.extend(item.xml for item in extraction.placeholders)
    assert (
        len(restored_placeholder_xml)
        == len(original_placeholder_xml)
        == EXPECTED_INLINE_FORMULAS + 1
    )
    assert [_canonical(item) for item in restored_placeholder_xml] == [
        _canonical(item) for item in original_placeholder_xml
    ], "占位符回填必须 100% 保真"

    # 5) 重新解析与审计：0 丢图、0 假警报。
    patched_ir = _parse(target)
    patched_figures = list(patched_ir.of_kind(NodeKind.figure))
    assert len(patched_figures) == EXPECTED_FIGURE_NODES
    patched_roles = [node.meta.get("object_role") for node in patched_figures]
    assert patched_roles.count("inline_formula") == EXPECTED_INLINE_FORMULAS
    patched_report = build_relations(patched_ir)
    assert not patched_report.issues
    assert patched_report.counts["figures"] == EXPECTED_DISPLAY_FORMULAS + EXPECTED_FIGURES
    patched_audit = audit_document(
        patched_ir,
        _pack(
            {
                "figures.alignment": "center",
                "figures.fit_content_width": True,
                "figures.caption.position": "below",
                "figures.caption.prefix": "图",
            }
        ),
    )
    assert not patched_audit.findings


def test_placeholder_extract_rejects_missing_or_reordered_and_rolls_back(
    engineering_source: tuple[Path, dict[str, Any]], tmp_path: Path
) -> None:
    source, meta = engineering_source
    document = docx.Document(str(source))
    mixed = document.paragraphs[int(meta["mixed_index"])]
    extraction = extract_inline_placeholders(mixed)

    assert extraction.text.startswith("设输入变量为[[OBJ_1]]")
    assert "[[OBJ_2]]" in extraction.text and "[[OBJ_3]]" in extraction.text
    assert [item.marker for item in extraction.placeholders] == [
        "[[OBJ_1]]",
        "[[OBJ_2]]",
        "[[OBJ_3]]",
    ]
    assert [item.kind for item in extraction.placeholders] == ["drawing", "ole", "formula"]
    assert extraction.placeholders[0].width_pt == pytest.approx(24.0, abs=0.1)
    assert extraction.placeholders[0].height_pt == pytest.approx(12.0, abs=0.1)
    assert extraction.placeholders[1].width_pt == pytest.approx(24.0, abs=0.1)

    original_xml = mixed._p
    before_serialized = extraction.text
    before_bytes = _serialize(original_xml)
    bad_texts = [
        "设输入变量为[[OBJ_1]]，老版公式，矩阵形式为[[OBJ_3]]，漏掉 OBJ_2。",
        "设输入变量为[[OBJ_2]]，老版公式[[OBJ_1]]，矩阵形式为[[OBJ_3]]，顺序打乱。",
        "设输入变量为[[OBJ_1]]，老版公式[[OBJ_2]]，矩阵形式为[[OBJ_3]][[OBJ_3]]，重复占位符。",
    ]
    operation = PatchOperation(
        op="rewrite_paragraph",
        target_locator=f"docx:body/p[{meta['mixed_index']}]",
        old_value=before_serialized,
        new_value="bad",
        rule_id="agent.rewrite",
    )
    for bad_text in bad_texts:
        bad_operation = PatchOperation(
            op=operation.op,
            target_locator=operation.target_locator,
            old_value=operation.old_value,
            new_value=bad_text,
            rule_id=operation.rule_id,
        )
        with pytest.raises(PatchError) as excinfo:
            _rewrite_mixed_paragraph(mixed, bad_text, bad_operation)
        assert excinfo.value.code == "rewrite_placeholder_mismatch"
        assert _serialize(original_xml) == before_bytes, "占位符不合法时必须完整回滚段落 XML"

    # 通过完整 apply_patch 路径同样拒绝并确保目标文件不落盘。
    target = tmp_path / "rejected.docx"
    source_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(PatchError) as excinfo:
        apply_patch(
            source=source,
            target=target,
            operations=[
                PatchOperation(
                    op="rewrite_paragraph",
                    target_locator=f"docx:body/p[{meta['mixed_index']}]",
                    old_value=before_serialized,
                    new_value="设输入变量为[[OBJ_1]]，缺少其余占位符。",
                    rule_id="agent.rewrite",
                )
            ],
        )
    assert excinfo.value.code == "rewrite_placeholder_mismatch"
    assert not target.exists()
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_digest


def _serialize(element: Any) -> bytes:
    from lxml.etree import tostring

    return bytes(tostring(element))


def _canonical(source: Any) -> bytes:
    from lxml.etree import fromstring, tostring

    element = fromstring(source) if isinstance(source, (bytes, bytearray)) else source
    return bytes(tostring(element, method="c14n", exclusive=True))


def test_pre_save_object_integrity_gate_blocks_simulated_image_loss(
    engineering_source: tuple[Path, dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import docx_engine.patches as patches

    source, _meta = engineering_source
    real_apply_one = patches._apply_one

    def sabotage(document: Any, operation: PatchOperation) -> dict[str, Any]:
        result = real_apply_one(document, operation)
        picture = next(document.element.body.iter(qn("pic:pic")))
        parent = picture.getparent()
        assert parent is not None
        parent.remove(picture)
        return result

    monkeypatch.setattr(patches, "_apply_one", sabotage)
    target = tmp_path / "lost_image.docx"
    with pytest.raises(PatchError) as excinfo:
        apply_patch(
            source=source,
            target=target,
            operations=[
                PatchOperation(
                    op="set_margins",
                    target_locator="docx:section[0]",
                    old_value={},
                    new_value={"top": 25, "left": 30, "bottom": 25, "right": 25},
                    rule_id="page.margins.top_mm",
                )
            ],
        )
    assert excinfo.value.code == "object_loss_detected"
    assert excinfo.value.details["lost"]
    assert not target.exists(), "硬校验拦截后不得留下半成品文件"
