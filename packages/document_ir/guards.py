"""段落删除安全判定（基于解析器写入的 meta 事实）。

同一套判定同时用于：
- 对话 Agent 生成空标题删除提案前（避免提案本身就不安全）；
- DOCX 补丁引擎执行删除前（兜底）；
- 批量报告区分“可安全删除的空标题”和“不能删、必须人工”的空标题。
"""

from __future__ import annotations

from collections.abc import Mapping

UNSAFE_DELETE_FACTS: tuple[tuple[str, str], ...] = (
    ("has_section_break", "含分节符"),
    ("has_page_break", "含分页符"),
    ("has_object", "含图片/公式"),
    ("has_field", "含域/交叉引用"),
    ("has_bookmark", "含书签"),
    ("has_textbox", "含文本框"),
    ("has_footnote", "含脚注/尾注"),
    ("has_comment", "含批注"),
    ("has_tracked_change", "含修订痕迹"),
    ("has_hyperlink", "含超链接"),
    ("has_sdt", "含内容控件"),
    ("has_non_whitespace_run", "仍有非空文字"),
)


def unsafe_empty_paragraph_reason(meta: Mapping[str, object] | None) -> str | None:
    """空段落能否安全删除；返回原因，安全时返回 None。

    旧版本解析的 IR 没有这些键：无法确认是否含分节符/分页符，按“不安全”处理。
    """
    payload = meta if isinstance(meta, Mapping) else {}
    for key, label in UNSAFE_DELETE_FACTS:
        if payload.get(key) is True:
            return label
    if "has_section_break" not in payload or "has_page_break" not in payload:
        return "解析结果缺少删除安全检查所需的元数据，需人工确认"
    return None


__all__ = ["UNSAFE_DELETE_FACTS", "unsafe_empty_paragraph_reason"]
