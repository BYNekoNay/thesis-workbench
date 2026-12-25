"""DocumentIR 与解析错误。"""

from document_ir.models import (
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
from document_ir.references import ReferenceEntry, extract_reference_entries
from document_ir.structure import (
    SECTION_KEYS,
    SectionPresence,
    find_section,
    inspect_structure,
    section_key,
)

__all__ = [
    "SCHEMA_VERSION",
    "SECTION_KEYS",
    "DocumentIR",
    "DocumentNode",
    "DocumentParseError",
    "NodeKind",
    "ReferenceEntry",
    "SectionInfo",
    "SectionPresence",
    "SourceInfo",
    "SourceLocator",
    "extract_reference_entries",
    "find_section",
    "inspect_structure",
    "make_node_id",
    "pick_evidence",
    "section_key",
]
