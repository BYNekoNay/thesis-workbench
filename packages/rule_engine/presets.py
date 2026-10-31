"""内置的高校与国标规则包预设。

预设的定位是**参考模板，不是学校规定**。它没有可引用的规范原文，所以：

- 包状态恒为 ``draft``：``audit_document`` 只接受 ``confirmed`` 的包，预设不能直接参与审计；
- 每条规则为 ``needs_review`` + ``confidence=0.0``：即使包被误标为 confirmed，规则层也不会放行；
- ``source.kind`` 为 ``SourceKind.preset``，``file``/``page``/``quote`` 不得携带伪造的原文证据。

用户拿到自己学校的规范 PDF 核对后，再逐条确认升为 ``confirmed``。
"""

from __future__ import annotations

from typing import Any

from rule_engine.models import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
)

# 预设规则的统一说明。它不是规范原文，不能当作 citation。
PRESET_QUOTE = "内置预设默认值，未经学校规范原文核对，需人工确认"

# GB/T 7713.2 的常用排版取值，作为其他预设的基线。
GB_T_7713_2_VALUES: dict[str, Any] = {
    "page.size": "A4",
    "page.margins.top_mm": 30.0,
    "page.margins.bottom_mm": 25.0,
    "page.margins.left_mm": 30.0,
    "page.margins.right_mm": 25.0,
    "styles.body.size_pt": 12.0,
    "styles.body.font_cn": "宋体",
}

TSINGHUA_THESIS_VALUES: dict[str, Any] = {
    **GB_T_7713_2_VALUES,
    "page.margins.top_mm": 25.0,
    "styles.body.size_pt": 10.5,
}

BUAA_THESIS_VALUES: dict[str, Any] = {
    **GB_T_7713_2_VALUES,
    "page.margins.left_mm": 32.0,
}


def preset_rule(path: str, value: Any) -> Rule:
    """构造一条预设规则：无证据、需人工确认。"""
    return Rule(
        path=path,
        value=value,
        source=RuleSource(
            kind=SourceKind.preset,
            quote=PRESET_QUOTE,
            confidence=0.0,
        ),
        status=RuleStatus.needs_review,
    )


def _preset_pack(
    pack_id: str,
    school: str,
    values: dict[str, Any],
    *,
    degree: str | None = None,
) -> RulePack:
    return RulePack(
        pack_id=pack_id,
        version=1,
        status=PackStatus.draft,
        rules={path: preset_rule(path, value) for path, value in values.items()},
        school=school,
        degree=degree,
        document_type="thesis",
    )


BUILTIN_RULE_PACKS: dict[str, RulePack] = {
    "gb_t_7713_2": _preset_pack("preset-gb-7713-2", "国家标准", GB_T_7713_2_VALUES),
    "tsinghua_thesis": _preset_pack(
        "preset-tsinghua", "清华大学", TSINGHUA_THESIS_VALUES, degree="研究生"
    ),
    "buaa_thesis": _preset_pack(
        "preset-buaa", "北京航空航天大学", BUAA_THESIS_VALUES, degree="研究生"
    ),
}


def get_preset_rule_pack(name: str) -> RulePack | None:
    return BUILTIN_RULE_PACKS.get(name)


__all__ = [
    "BUAA_THESIS_VALUES",
    "BUILTIN_RULE_PACKS",
    "GB_T_7713_2_VALUES",
    "PRESET_QUOTE",
    "TSINGHUA_THESIS_VALUES",
    "get_preset_rule_pack",
    "preset_rule",
]
