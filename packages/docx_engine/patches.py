"""DOCX 补丁引擎：只改计划内节点，失败不留半成品。

约束（计划 R-009 / KTD-004 / 0.4 验收）：

- 输入永远是**原稿**，输出写到给定目标路径；调用方负责原子落盘；
- 每个操作都有 locator 与旧值/新值，变更清单可逐条核对；
- 任何一步失败立即抛错并删除目标文件，原稿一个字节都不动；
- 同一份原稿 + 同一份计划 → 同一份字节（幂等，无漂移）。
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import docx
from docx.oxml.ns import qn
from docx.shared import Mm, Pt

PATCHABLE_OPS = (
    "set_margins",
    "set_run_font",
    "set_paragraph_style",
    "set_line_spacing",
    "rewrite_paragraph",
)


class PatchError(Exception):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True, slots=True)
class PatchOperation:
    op: str
    target_locator: str
    old_value: Any
    new_value: Any
    rule_id: str
    confidence: float = 1.0
    reversible: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.op,
            "target_locator": self.target_locator,
            "old_value": self.old_value,
            "new_value": self.new_value,
            "rule_id": self.rule_id,
            "confidence": self.confidence,
            "reversible": self.reversible,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> PatchOperation:
        op = str(payload["op"])
        if op not in PATCHABLE_OPS:
            raise PatchError("unsupported_operation", f"不支持的补丁操作 {op!r}")
        return cls(
            op=op,
            target_locator=str(payload["target_locator"]),
            old_value=payload.get("old_value"),
            new_value=payload.get("new_value"),
            rule_id=str(payload.get("rule_id", "")),
            confidence=float(payload.get("confidence", 1.0)),
            reversible=bool(payload.get("reversible", True)),
        )


@dataclass(frozen=True, slots=True)
class PatchOutcome:
    sha256: str
    size_bytes: int
    changes: tuple[dict[str, Any], ...]


def parse_locator(locator: str) -> tuple[str, int]:
    if not locator.startswith("docx:"):
        raise PatchError("invalid_locator", f"只支持 docx 定位符，收到 {locator!r}")
    body = locator.removeprefix("docx:")
    for prefix, kind in (("body/p[", "paragraph"), ("body/tbl[", "table"), ("section[", "section")):
        if body.startswith(prefix) and body.endswith("]"):
            try:
                return kind, int(body[len(prefix) : -1])
            except ValueError as exc:
                raise PatchError("invalid_locator", f"定位符索引不是整数：{locator!r}") from exc
    raise PatchError("invalid_locator", f"无法解析定位符：{locator!r}")


def _blocks(document: Any) -> tuple[list[Any], list[Any]]:
    """分别按"段落序号"和"表格序号"收集块。

    必须和 DocumentIR 的 locator 计数方式一致：`body/p[i]` 只数段落，
    `body/tbl[i]` 只数表格。混在一个列表里会让表格后面的段落全部错位。
    """
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    paragraphs: list[Any] = []
    tables: list[Any] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            paragraphs.append(Paragraph(child, document))
        elif tag == "tbl":
            tables.append(Table(child, document))
    return paragraphs, tables


def _set_east_asia(run: Any, font: str) -> None:
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        from docx.oxml import OxmlElement

        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    r_fonts.set(qn("w:eastAsia"), font)


def _apply_one(document: Any, operation: PatchOperation) -> dict[str, Any]:
    kind, index = parse_locator(operation.target_locator)
    value = operation.new_value

    if operation.op == "set_margins":
        if kind != "section":
            raise PatchError("invalid_locator", "set_margins 只能作用于 section")
        if index >= len(document.sections):
            raise PatchError("invalid_locator", f"section[{index}] 不存在")
        section = document.sections[index]
        for side in ("top", "bottom", "left", "right"):
            if isinstance(value, dict) and value.get(side) is not None:
                setattr(section, f"{side}_margin", Mm(float(value[side])))
        return {
            "locator": operation.target_locator,
            "op": operation.op,
            "old": operation.old_value,
            "new": value,
        }

    paragraphs, tables = _blocks(document)
    if kind == "table":
        if index >= len(tables):
            raise PatchError("invalid_locator", f"body/tbl[{index}] 不存在")
        target = tables[index]
    else:
        if index >= len(paragraphs):
            raise PatchError(
                "invalid_locator",
                f"{operation.target_locator} 超出文档范围（共 {len(paragraphs)} 段）",
            )
        target = paragraphs[index]

    if operation.op == "set_paragraph_style":
        name = str(value)
        try:
            target.style = document.styles[name]
        except KeyError as exc:
            raise PatchError("unknown_style", f"样式 {name!r} 不存在") from exc
    elif operation.op == "set_line_spacing":
        target.paragraph_format.line_spacing = float(value)
    elif operation.op == "set_run_font":
        if not hasattr(target, "runs"):
            raise PatchError("invalid_target", "set_run_font 不能作用于表格")
        spec: dict[str, Any] = value if isinstance(value, dict) else {"size_pt": value}
        for run in target.runs:
            if spec.get("size_pt") is not None:
                run.font.size = Pt(float(spec["size_pt"]))
            if spec.get("font_cn"):
                _set_east_asia(run, str(spec["font_cn"]))
            if spec.get("font_en"):
                run.font.name = str(spec["font_en"])
    elif operation.op == "rewrite_paragraph":
        if kind != "paragraph" or not hasattr(target, "runs"):
            raise PatchError("invalid_target", "rewrite_paragraph 只能作用于正文段落")
        text = str(value)
        # 保留第一个 run 的字符格式与段落样式，删除其余 run；这是有意的取舍：
        # 段落级润色不重建行内格式（引用上标等），避免把格式信息猜错。
        if target.runs:
            target.runs[0].text = text
            for run in target.runs[1:]:
                run._element.getparent().remove(run._element)
        else:
            target.add_run(text)
        if target.text != text:
            raise PatchError("rewrite_failed", "段落文本没有按预期写入")
    else:  # pragma: no cover - 构造时已校验
        raise PatchError("unsupported_operation", operation.op)

    return {
        "locator": operation.target_locator,
        "op": operation.op,
        "old": operation.old_value,
        "new": value,
    }


def _normalize_zip(path: Path) -> None:
    """重写 zip 条目时间戳，保证同一计划产出**字节稳定**的 DOCX。

    python-docx 保存时把 zip 条目时间写成"当前时间"，会让同一份补丁产出不同哈希；
    幂等（0.4 验收）要求重复执行不产生漂移，所以这里统一成固定时间。
    """
    import zipfile

    with zipfile.ZipFile(path) as source_zip:
        items = sorted(
            (info.filename, source_zip.read(info.filename)) for info in source_zip.infolist()
        )
    tmp = path.with_name(path.name + ".normalized")
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED) as target_zip:
        for name, data in items:
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            target_zip.writestr(info, data)
    os.replace(tmp, path)


def apply_patch(*, source: Path, target: Path, operations: list[PatchOperation]) -> PatchOutcome:
    """把 operations 应用到 source，写出 target。失败时删除 target。"""
    if not operations:
        raise PatchError("empty_plan", "补丁计划为空")

    document = docx.Document(str(source))
    changes = []
    try:
        for operation in operations:
            changes.append(_apply_one(document, operation))
        document.save(str(target))
        _normalize_zip(target)
        payload = target.read_bytes()
    except PatchError:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise PatchError("patch_failed", f"写入失败：{type(exc).__name__}") from exc

    return PatchOutcome(
        sha256=hashlib.sha256(payload).hexdigest(),
        size_bytes=len(payload),
        changes=tuple(changes),
    )


__all__ = [
    "PATCHABLE_OPS",
    "PatchError",
    "PatchOperation",
    "PatchOutcome",
    "apply_patch",
    "parse_locator",
]
