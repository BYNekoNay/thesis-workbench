"""内置预设规则包的门禁：预设是参考模板，不得冒充学校规定。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from app.tools.audit_document import AUDIT_TOOL
from app.tools.builtin import build_tool_registry
from docx_engine import parse_docx
from rule_engine import (
    BUILTIN_RULE_PACKS,
    PRESET_QUOTE,
    PackStatus,
    RuleStatus,
    SourceKind,
    audit_document,
    get_preset_rule_pack,
)
from tests.fixtures.docx_files import build_bad_thesis


def _ir(path: Path):
    return parse_docx(
        path,
        filename=path.name,
        sha256="b" * 64,
        size_bytes=path.stat().st_size,
    )


def _pack(name: str):
    pack = get_preset_rule_pack(name)
    assert pack is not None
    return pack


def test_preset_packs_stay_draft() -> None:
    for name, pack in BUILTIN_RULE_PACKS.items():
        assert pack.status is PackStatus.draft, f"{name} 预设只能是 draft"
        assert pack.confirmed_rules() == {}, f"{name} 不得存在 confirmed 规则"


def test_preset_rules_need_review() -> None:
    for name, pack in BUILTIN_RULE_PACKS.items():
        for path, rule in pack.rules.items():
            assert rule.status is RuleStatus.needs_review, f"{name}:{path}"
            assert rule.source.kind is SourceKind.preset, f"{name}:{path}"


def test_preset_sources_carry_no_fabricated_evidence() -> None:
    """预设没有原文可引：不得声称来源文件、页码或高置信度。"""
    for name, pack in BUILTIN_RULE_PACKS.items():
        for path, rule in pack.rules.items():
            source = rule.source
            assert source.file is None, f"{name}:{path} 不得声称有来源文件"
            assert source.page is None, f"{name}:{path} 不得声称有页码"
            assert source.style_name is None, f"{name}:{path}"
            assert source.quote == PRESET_QUOTE, f"{name}:{path}"
            assert source.confidence == 0.0, f"{name}:{path} 无证据不得声明置信度"


def test_preset_values_are_stable() -> None:
    gb = _pack("gb_t_7713_2")
    assert gb.school == "国家标准"
    assert gb.rules["page.size"].value == "A4"
    assert gb.rules["styles.body.size_pt"].value == 12.0

    tsinghua = _pack("tsinghua_thesis")
    assert tsinghua.school == "清华大学"
    assert tsinghua.rules["page.margins.top_mm"].value == 25.0
    assert tsinghua.rules["styles.body.size_pt"].value == 10.5

    buaa = _pack("buaa_thesis")
    assert buaa.rules["page.margins.left_mm"].value == 32.0

    assert get_preset_rule_pack("missing") is None


def test_forged_confirmation_still_produces_no_findings(tmp_path: Path) -> None:
    """承重验证：即使有人把预设包误标为 confirmed，规则层仍然不放行。"""
    pack = replace(_pack("gb_t_7713_2"), status=PackStatus.confirmed)

    report = audit_document(_ir(build_bad_thesis(tmp_path / "bad.docx")), pack)

    assert report.findings == ()


def test_preset_pack_is_refused_by_audit_tool(tmp_path: Path) -> None:
    """承重验证：工具层对未确认的预设包直接拒绝，并给出明确错误码。"""
    ir = _ir(build_bad_thesis(tmp_path / "bad.docx"))

    result = build_tool_registry().invoke(
        AUDIT_TOOL,
        {"ir": ir.to_dict(), "rule_pack": _pack("gb_t_7713_2").to_dict()},
    )

    assert result.status.value == "failed"
    assert result.error is not None
    assert result.error.code == "rule_pack_not_confirmed"
