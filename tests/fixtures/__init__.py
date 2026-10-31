"""测试夹具：按需生成 DOCX/PDF 样例，避免把二进制大文件塞进仓库。"""

from docx_engine import parse_docx
from pdf_engine import parse_pdf

__all__ = ["parse_docx", "parse_pdf"]
