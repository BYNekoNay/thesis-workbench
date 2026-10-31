"""DocumentIR：稳定 ID、可序列化、schema 契约、证据挑选。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from document_ir import (
    SCHEMA_VERSION,
    DocumentIR,
    DocumentNode,
    DocumentParseError,
    NodeKind,
    SectionInfo,
    SourceInfo,
    SourceLocator,
    make_node_id,
    pick_evidence,
)

SCHEMA_PATH = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "contracts"
    / "schemas"
    / "document-ir.schema.json"
)


def _source() -> SourceInfo:
    return SourceInfo(
        filename="thesis.docx",
        sha256="a" * 64,
        size_bytes=1234,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        parser="python-docx",
        parser_version="1.1.0",
    )


def _ir() -> DocumentIR:
    return DocumentIR(
        source=_source(),
        sections=[
            SectionInfo(
                index=0,
                locator=SourceLocator("docx", "section[0]"),
                page_width_mm=210.0,
                page_height_mm=297.0,
                margins_mm={"top": 25.0, "bottom": 25.0, "left": 30.0, "right": 25.0},
                header_text="示例大学",
                footer_text="第 1 页",
            )
        ],
        styles=["Normal", "Heading 1"],
        nodes=[
            DocumentNode.create(
                NodeKind.paragraph,
                SourceLocator("docx", "body/p[0]"),
                text="第一章 绪论",
                style="Heading 1",
                level=1,
            ),
            DocumentNode.create(
                NodeKind.table,
                SourceLocator("docx", "body/tbl[0]"),
                text="项目 | 要求",
                meta={"rows": 2, "cols": 3},
            ),
            DocumentNode.create(
                NodeKind.header,
                SourceLocator("docx", "header[0]"),
                text="示例大学",
            ),
        ],
        warnings=["示例警告"],
    )


def test_node_id_is_derived_from_locator_not_memory() -> None:
    first = make_node_id(NodeKind.paragraph, "docx:body/p[12]")
    second = make_node_id(NodeKind.paragraph, "docx:body/p[12]")

    assert first == second
    assert first.startswith("par-")
    assert len(first.split("-")[1]) == 12
    assert make_node_id(NodeKind.paragraph, "docx:body/p[13]") != first
    assert make_node_id(NodeKind.table, "docx:body/p[12]") != first


def test_roundtrip_preserves_everything() -> None:
    ir = _ir()
    restored = DocumentIR.from_dict(ir.to_dict())

    assert restored.to_dict() == ir.to_dict()
    assert restored.counts == ir.counts
    assert restored.styles == ["Normal", "Heading 1"]
    assert restored.warnings == ["示例警告"]


def test_from_dict_rejects_unknown_version() -> None:
    payload = _ir().to_dict()
    payload["schema_version"] = "document-ir/v99"

    with pytest.raises(DocumentParseError) as excinfo:
        DocumentIR.from_dict(payload)
    assert excinfo.value.code == "unsupported_ir_version"


def test_from_dict_rejects_tampered_node_id() -> None:
    payload = _ir().to_dict()
    payload["nodes"][0]["id"] = "par-000000000000"

    with pytest.raises(DocumentParseError) as excinfo:
        DocumentIR.from_dict(payload)
    assert excinfo.value.code == "unstable_node_id"


def test_counts_and_summary() -> None:
    ir = _ir()
    counts = ir.counts

    assert counts["paragraph"] == 1
    assert counts["table"] == 1
    assert counts["header"] == 1
    assert counts["sections"] == 1
    assert counts["styles"] == 2
    assert counts["pages"] == 0

    summary = ir.summary()
    assert summary["filename"] == "thesis.docx"
    assert summary["counts"]["table"] == 1


def test_lookup_helpers() -> None:
    ir = _ir()
    paragraph = ir.of_kind(NodeKind.paragraph)[0]

    assert ir.by_id(paragraph.id) is paragraph
    assert ir.by_id("par-missing") is None
    assert len(ir.of_kind(NodeKind.table, NodeKind.header)) == 2


def test_pick_evidence_is_bounded_and_located() -> None:
    evidence = pick_evidence(_ir(), limit=2)

    assert len(evidence) == 2
    assert all(item["locator"].startswith(("docx:", "pdf:")) for item in evidence)
    assert evidence[0]["node_id"].startswith("hea-")


def test_schema_matches_serialized_shape() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    payload: dict[str, Any] = _ir().to_dict()

    assert set(schema["properties"]) == set(payload)
    assert schema["properties"]["schema_version"]["const"] == SCHEMA_VERSION
    assert set(schema["$defs"]["node"]["properties"]["kind"]["enum"]) == {
        kind.value for kind in NodeKind
    }

    Draft202012Validator(schema).validate(payload)


def test_schema_rejects_malformed_node() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    payload = _ir().to_dict()
    payload["nodes"][0]["kind"] = "magic"

    with pytest.raises(Exception):  # noqa: B017 - jsonschema 的异常类型随版本变化
        Draft202012Validator(schema).validate(payload)
