"""DOCX 结构解析（python-docx + OOXML）。"""

from docx_engine.parser import MAX_NODES, MEDIA_TYPE, PARSER, PARSER_VERSION, parse_docx
from docx_engine.toc_refresh import TocRefreshResult, refresh_toc_fields

__all__ = [
    "MAX_NODES",
    "MEDIA_TYPE",
    "PARSER",
    "PARSER_VERSION",
    "TocRefreshResult",
    "parse_docx",
    "refresh_toc_fields",
]
