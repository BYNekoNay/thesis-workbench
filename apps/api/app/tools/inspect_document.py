"""``inspect_document``：真实结构检查工具。

DOCX / PDF → DocumentIR → ToolResult（含证据片段）。
解析失败一律返回 ``status=failed`` 且带可读 code，不抛裸异常；IR 原样放进
``data.ir``，由步骤处理器决定是否落成 Artifact。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.domain.artifacts import ArtifactFile, ArtifactLookup
from app.tools.contracts import ToolError, ToolEvidence, ToolResult, ToolStatus
from app.tools.registry import ToolRegistry, ToolSpec
from document_ir import DocumentIR, DocumentParseError, pick_evidence
from docx_engine import parse_docx
from pdf_engine import parse_pdf

INSPECT_TOOL = "inspect_document"

INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"artifact_id": {"type": "string", "minLength": 1}},
    "required": ["artifact_id"],
    "additionalProperties": False,
}


def parse_document_file(ref: ArtifactFile) -> DocumentIR:
    suffix = Path(ref.filename).suffix.lower()
    common = {
        "filename": ref.filename,
        "sha256": ref.sha256,
        "size_bytes": ref.size_bytes,
    }
    if suffix == ".docx":
        return parse_docx(ref.path, **common)
    if suffix == ".pdf":
        return parse_pdf(ref.path, **common)
    raise DocumentParseError(
        "unsupported_format",
        f"不支持的文件类型 {suffix or '（无扩展名）'}；只支持 .docx / .pdf",
        details={"filename": ref.filename},
    )


def make_inspect_handler(lookup: ArtifactLookup | None):
    def handler(payload: dict[str, Any]) -> ToolResult:
        if lookup is None:
            return ToolResult(
                status=ToolStatus.failed,
                error=ToolError(
                    code="artifact_lookup_unavailable",
                    message="当前上下文没有绑定 Artifact 存储，无法解析文件",
                ),
                warnings=["工具可用性受上下文限制"],
            )
        artifact_id = str(payload["artifact_id"])
        ref = lookup(artifact_id)
        try:
            ir = parse_document_file(ref)
        except DocumentParseError as exc:
            return ToolResult(
                status=ToolStatus.failed,
                error=ToolError(code=exc.code, message=exc.message, details=exc.details),
                warnings=[f"解析失败：{exc.message}"],
            )

        evidence = [
            ToolEvidence(
                locator=item["locator"],
                quote=item["quote"],
                page=item["page"],
                confidence=None,
            )
            for item in pick_evidence(ir)
        ]
        return ToolResult(
            status=ToolStatus.needs_review if ir.warnings else ToolStatus.succeeded,
            data={"ir": ir.to_dict(), "summary": ir.summary()},
            evidence=evidence,
            confidence=None,
            needs_confirmation=True,
            warnings=list(ir.warnings),
        )

    return handler


def register_inspect_document(registry: ToolRegistry, lookup: ArtifactLookup | None) -> None:
    registry.register(
        ToolSpec(
            name=INSPECT_TOOL,
            description="解析上传的 DOCX/PDF，返回 DocumentIR 与证据；只读，不修改文件",
            input_schema=INPUT_SCHEMA,
            handler=make_inspect_handler(lookup),
            requires_confirmation=False,
            metadata={"reads_document": True, "mock": False},
        )
    )


__all__ = [
    "INPUT_SCHEMA",
    "INSPECT_TOOL",
    "make_inspect_handler",
    "parse_document_file",
    "register_inspect_document",
]
