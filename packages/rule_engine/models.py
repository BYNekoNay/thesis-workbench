"""规则包模型：稳定的规则路径、来源证据、版本与比较。

设计（计划 R-004 / R-005 / KTD-003）：

- 规则用点分路径标识（``page.margins.top_mm``），学校差异只进规则包，不进代码分支；
- 每条规则必须有 ``source``：来自模板、规范 PDF、内置预设还是用户手改；模板推断值不等于学校规定，
  内置预设同样不等于学校规定（它没有原文证据），必须由用户核对后才能升级为 ``confirmed``；
- 同一路径的冲突**不覆盖**：胜出的值生效，落选的值保留为 ``conflicts`` 证据；
- 规则包内容有确定性 checksum，同一输入重复提取得到同一份包。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


class Severity(StrEnum):
    P0 = "P0"  # blocker：绝对不通过
    P1 = "P1"  # major：明显违反学校规定
    P2 = "P2"  # minor：格式细节
    P3 = "P3"  # info：提示 / 无法确定


SEVERITY_ORDER: tuple[Severity, ...] = (Severity.P0, Severity.P1, Severity.P2, Severity.P3)


class RuleStatus(StrEnum):
    inferred = "inferred"  # 从模板推断，等待用户确认
    confirmed = "confirmed"  # 用户确认过
    needs_review = "needs_review"  # 无法自动判定，必须人工确认
    disabled = "disabled"  # 用户明确禁用


class PackStatus(StrEnum):
    draft = "draft"
    confirmed = "confirmed"
    superseded = "superseded"


class SourceKind(StrEnum):
    template = "template"
    guideline_pdf = "guideline_pdf"
    # 学校规范文档（.doc/.docx 转文本后人工整理）：每条规则都必须带原文引文。
    guideline_doc = "guideline_doc"
    user = "user"
    # 内置预设：代码里的默认值，没有可引用的原文，不能冒充学校规定。
    preset = "preset"


@dataclass(frozen=True, slots=True)
class RuleSource:
    kind: SourceKind
    file: str | None = None
    page: int | None = None
    style_name: str | None = None
    quote: str | None = None
    confidence: float = 0.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "file": self.file,
            "page": self.page,
            "style_name": self.style_name,
            "quote": self.quote,
            "confidence": self.confidence,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> RuleSource:
        return cls(
            kind=SourceKind(payload["kind"]),
            file=payload.get("file"),
            page=payload.get("page"),
            style_name=payload.get("style_name"),
            quote=payload.get("quote"),
            confidence=float(payload.get("confidence", 0.5)),
        )

    def describe(self) -> str:
        parts = [self.file or "未知来源"]
        if self.page is not None:
            parts.append(f"第 {self.page} 页")
        if self.style_name:
            parts.append(f"样式 {self.style_name}")
        if self.quote:
            parts.append(f"「{self.quote[:60]}」")
        return " · ".join(parts)


@dataclass(frozen=True, slots=True)
class Rule:
    path: str
    value: Any
    source: RuleSource
    status: RuleStatus = RuleStatus.inferred
    scope: str = "global"
    exceptions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "value": self.value,
            "source": self.source.to_dict(),
            "status": self.status.value,
            "scope": self.scope,
            "exceptions": list(self.exceptions),
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> Rule:
        return cls(
            path=str(payload["path"]),
            value=payload.get("value"),
            source=RuleSource.from_dict(payload.get("source", {"kind": "user"})),
            status=RuleStatus(payload.get("status", "inferred")),
            scope=str(payload.get("scope", "global")),
            exceptions=tuple(payload.get("exceptions") or ()),
        )


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def rules_checksum(rules: Mapping[str, Rule]) -> str:
    """只对规则内容取哈希：pack_id、时间、状态变化都不影响它。"""
    material = [
        {
            "path": rule.path,
            "value": rule.value,
            "status": rule.status.value,
            "source": rule.source.to_dict(),
        }
        for rule in sorted(rules.values(), key=lambda item: item.path)
    ]
    return hashlib.sha256(canonical_json(material).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RulePack:
    pack_id: str
    version: int
    status: PackStatus
    rules: dict[str, Rule]
    school: str = ""
    college: str | None = None
    degree: str | None = None
    year: int | None = None
    document_type: str = "thesis"
    conflicts: dict[str, list[Rule]] = field(default_factory=dict)
    parent_version: int | None = None
    created_at: str = field(
        default_factory=lambda: datetime.now(UTC).isoformat().replace("+00:00", "Z")
    )

    @property
    def checksum(self) -> str:
        return rules_checksum(self.rules)

    def confirmed_rules(self) -> dict[str, Rule]:
        return {
            path: rule for path, rule in self.rules.items() if rule.status is RuleStatus.confirmed
        }

    def with_rules(self, rules: Mapping[str, Rule], *, version: int) -> RulePack:
        return replace(
            self,
            rules=dict(rules),
            version=version,
            status=PackStatus.draft,
            parent_version=self.version,
            created_at=datetime.now(UTC).isoformat().replace("+00:00", "Z"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "pack_id": self.pack_id,
            "version": self.version,
            "status": self.status.value,
            "school": self.school,
            "college": self.college,
            "degree": self.degree,
            "year": self.year,
            "document_type": self.document_type,
            "rules": [rule.to_dict() for rule in self.rules.values()],
            "conflicts": {
                path: [rule.to_dict() for rule in items] for path, items in self.conflicts.items()
            },
            "parent_version": self.parent_version,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> RulePack:
        rules = {rule.path: rule for rule in map(Rule.from_dict, payload.get("rules", []))}
        conflicts = {
            path: [Rule.from_dict(item) for item in items]
            for path, items in (payload.get("conflicts") or {}).items()
        }
        return cls(
            pack_id=str(payload["pack_id"]),
            version=int(payload["version"]),
            status=PackStatus(payload.get("status", "draft")),
            rules=rules,
            school=str(payload.get("school") or ""),
            college=payload.get("college"),
            degree=payload.get("degree"),
            year=payload.get("year"),
            document_type=str(payload.get("document_type") or "thesis"),
            conflicts=conflicts,
            parent_version=payload.get("parent_version"),
            created_at=str(payload.get("created_at") or ""),
        )


@dataclass(frozen=True, slots=True)
class RuleChange:
    path: str
    old_value: Any
    new_value: Any
    old_status: RuleStatus
    new_status: RuleStatus

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "old": self.old_value,
            "new": self.new_value,
            "old_status": self.old_status.value,
            "new_status": self.new_status.value,
        }


@dataclass(frozen=True, slots=True)
class RuleDiff:
    added: tuple[str, ...]
    removed: tuple[str, ...]
    modified: tuple[RuleChange, ...]

    @property
    def is_empty(self) -> bool:
        return not (self.added or self.removed or self.modified)

    def to_dict(self) -> dict[str, Any]:
        return {
            "added": list(self.added),
            "removed": list(self.removed),
            "modified": [change.to_dict() for change in self.modified],
            "is_empty": self.is_empty,
        }


def diff_packs(old: RulePack, new: RulePack) -> RuleDiff:
    old_paths = set(old.rules)
    new_paths = set(new.rules)
    added = tuple(sorted(new_paths - old_paths))
    removed = tuple(sorted(old_paths - new_paths))
    modified: list[RuleChange] = []
    for path in sorted(old_paths & new_paths):
        before, after = old.rules[path], new.rules[path]
        if (
            canonical_json(before.value) != canonical_json(after.value)
            or before.status is not after.status
        ):
            modified.append(
                RuleChange(
                    path=path,
                    old_value=before.value,
                    new_value=after.value,
                    old_status=before.status,
                    new_status=after.status,
                )
            )
    return RuleDiff(added=added, removed=removed, modified=tuple(modified))


def merge_layers(
    layers: Sequence[RulePack],
) -> tuple[dict[str, Rule], dict[str, list[Rule]]]:
    """按"后面的层覆盖前面的层"合并（学校 → 学院 → 学位 → 年份）。

    覆盖时落选的值不丢，作为冲突证据保留。
    """
    merged: dict[str, Rule] = {}
    conflicts: dict[str, list[Rule]] = {}
    seen: dict[str, list[Rule]] = {}
    for layer in layers:
        for path, rule in layer.rules.items():
            previous = seen.setdefault(path, [])
            previous.append(rule)
            merged[path] = rule
    for path, candidates in seen.items():
        serialized = [canonical_json(rule.value) for rule in candidates]
        distinct = [
            rule
            for rule, value in zip(candidates, serialized, strict=True)
            if serialized.count(value) == 1
        ]
        if len(set(serialized)) > 1:
            conflicts[path] = distinct
    return merged, conflicts


__all__ = [
    "SEVERITY_ORDER",
    "PackStatus",
    "Rule",
    "RuleChange",
    "RuleDiff",
    "RulePack",
    "RuleSource",
    "RuleStatus",
    "Severity",
    "SourceKind",
    "canonical_json",
    "diff_packs",
    "merge_layers",
    "rules_checksum",
]
