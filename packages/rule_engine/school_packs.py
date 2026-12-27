"""学校规范 → 已确认规则包。

与 ``presets.py`` 的差别：

- 预设是"代码里的默认值"，刻意是 ``draft + needs_review``，不能参与审计；
- 这里加载的是**人工从学校规范原文整理出来的条目**，每条都必须带 ``quote`` 与出处，
  状态直接是 ``confirmed``——因为它就是学校规定，不是猜测。

任何一条规则缺少原文引文都在加载时直接报错，避免"没有依据的规则"混进审计。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from rule_engine.models import (
    PackStatus,
    Rule,
    RulePack,
    RuleSource,
    RuleStatus,
    SourceKind,
)

DATA_DIR = Path(__file__).resolve().parent / "data"
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class SchoolPackError(Exception):
    """学校规则包不存在或内容不合法（缺字段/缺引文）。"""


def school_pack_names(data_dir: Path | None = None) -> list[str]:
    root = (data_dir or DATA_DIR).resolve()
    return sorted(path.stem for path in root.glob("*.json") if _NAME_RE.fullmatch(path.stem))


def _load_payload(name: str, data_dir: Path | None = None) -> dict[str, Any]:
    root = (data_dir or DATA_DIR).resolve()
    if not _NAME_RE.fullmatch(name):
        raise SchoolPackError(f"学校规则包名称不合法：{name!r}")
    path = (root / f"{name}.json").resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise SchoolPackError(f"没有名为 {name!r} 的学校规则包（{path} 不存在）")

    try:
        payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SchoolPackError(f"学校规则包 {name!r} 读取失败：{exc}") from exc
    if not isinstance(payload, dict):
        raise SchoolPackError(f"学校规则包 {name!r} 顶层必须是 JSON 对象")
    return payload


def load_school_pack(name: str, *, data_dir: Path | None = None) -> RulePack:
    payload = _load_payload(name, data_dir)
    source_file = str(payload.get("source_file") or "").strip() or None
    entries = payload.get("rules")
    if not isinstance(entries, list) or not entries:
        raise SchoolPackError(f"学校规则包 {name!r} 没有任何规则")

    rules: dict[str, Rule] = {}
    for item in entries:
        rule_path = str(item.get("path") or "").strip()
        if not rule_path:
            raise SchoolPackError(f"学校规则包 {name!r} 存在缺少 path 的条目")
        quote = str(item.get("quote") or "").strip()
        if not quote:
            raise SchoolPackError(f"规则 {rule_path} 缺少原文引文（quote），不能当学校规定")
        raw_status = str(item.get("status") or RuleStatus.confirmed.value)
        try:
            status = RuleStatus(raw_status)
        except ValueError as exc:
            raise SchoolPackError(f"规则 {rule_path} 的 status={raw_status!r} 不合法") from exc
        rules[rule_path] = Rule(
            path=rule_path,
            value=item.get("value"),
            source=RuleSource(
                kind=SourceKind.guideline_doc,
                file=source_file,
                page=item.get("page"),
                quote=quote,
                confidence=1.0,
            ),
            status=status,
            scope=str(item.get("scope") or "global"),
            exceptions=tuple(item.get("exceptions") or ()),
        )

    return RulePack(
        pack_id=f"school-{name}",
        version=1,
        status=PackStatus.confirmed,
        rules=rules,
        school=str(payload.get("school") or name),
        document_type="thesis",
    )


_CATEGORY_ORDER = {"national": 0, "discipline": 1, "school": 2}


def school_pack_metadata(name: str, *, data_dir: Path | None = None) -> dict[str, Any]:
    """返回单个内置规则包的元数据（不包含规则正文，供列表/选择器展示）。"""
    payload = _load_payload(name, data_dir)
    pack = load_school_pack(name, data_dir=data_dir)
    category = str(payload.get("category") or "school")
    description = (
        str(payload.get("description") or "").strip()
        or f"{pack.school} 毕业论文格式规范（{len(pack.rules)} 条）"
    )
    return {
        "id": name,
        "name": pack.school,
        "description": description,
        "category": category,
        "rule_count": len(pack.rules),
        "document_type": pack.document_type,
    }


def school_pack_catalog(*, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """列出所有内置规则包及元数据。

    字段固定为 ``id / name / description / category / rule_count``，
    并按国标 → 学科通用 → 校级规范的顺序排列，便于前端直接渲染选择器。
    """
    items = [school_pack_metadata(name, data_dir=data_dir) for name in school_pack_names(data_dir)]
    return sorted(
        items,
        key=lambda item: (
            _CATEGORY_ORDER.get(str(item["category"]), 9),
            str(item["id"]),
        ),
    )


__all__ = [
    "DATA_DIR",
    "SchoolPackError",
    "load_school_pack",
    "school_pack_catalog",
    "school_pack_metadata",
    "school_pack_names",
]
