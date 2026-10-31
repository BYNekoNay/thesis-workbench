"""PDF 解析（PyMuPDF），带页码定位与扫描页识别。"""

from pdf_engine.parser import MAX_PAGES, MEDIA_TYPE, PARSER, PARSER_VERSION, parse_pdf

__all__ = ["MAX_PAGES", "MEDIA_TYPE", "PARSER", "PARSER_VERSION", "parse_pdf"]
