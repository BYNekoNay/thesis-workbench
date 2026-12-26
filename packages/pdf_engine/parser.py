"""PDF 解析：页码、文本块、图片、扫描页识别。

扫描页的判定是保守的：一页几乎没有可提取文本、但有图片，就标成"疑似扫描页"
并进入 ``warnings``；绝不假装读到了内容。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pymupdf

from document_ir import (
    DocumentIR,
    DocumentNode,
    DocumentParseError,
    NodeKind,
    SourceInfo,
    SourceLocator,
)

PARSER = "pymupdf"
PARSER_VERSION = getattr(pymupdf, "__version__", "1.24")
MEDIA_TYPE = "application/pdf"
MAX_PAGES = 300
MAX_NODES = 6000
MAX_TEXT = 2000
SCANNED_TEXT_THRESHOLD = 20


def parse_pdf(
    path: Path,
    *,
    filename: str,
    sha256: str,
    size_bytes: int,
    max_pages: int = MAX_PAGES,
) -> DocumentIR:
    try:
        document = pymupdf.open(str(path))
    except Exception as exc:
        raise DocumentParseError(
            "corrupted_file",
            f"PDF 解析失败：{type(exc).__name__}",
            details={"filename": filename},
        ) from exc

    try:
        if document.needs_pass:
            raise DocumentParseError(
                "encrypted_file",
                "PDF 已加密，需要密码；请提供解密后的副本",
                details={"filename": filename},
            )

        nodes: list[DocumentNode] = []
        warnings: list[str] = []
        scanned_pages: list[int] = []
        truncated = False
        page_total = min(document.page_count, max_pages)

        def add(kind: NodeKind, locator: SourceLocator, **kwargs: Any) -> None:
            nonlocal truncated
            if len(nodes) >= MAX_NODES:
                truncated = True
                return
            nodes.append(DocumentNode.create(kind, locator, **kwargs))

        for page_index in range(page_total):
            page = document[page_index]
            page_number = page_index + 1
            raw_page_text = page.get_text("text")
            text = raw_page_text.strip() if isinstance(raw_page_text, str) else ""
            images = len(page.get_images(full=True))
            add(
                NodeKind.page,
                SourceLocator("pdf", f"page[{page_number}]", page=page_number),
                text=text[:MAX_TEXT] or None,
                meta={"images": images, "chars": len(text)},
            )

            if not text and images:
                scanned_pages.append(page_number)
                continue

            blocks = page.get_text("blocks") or []
            for block_index, block in enumerate(blocks):
                if len(block) > 6 and block[6] != 0:
                    continue
                raw_text = block[4] if len(block) > 4 else None
                block_text = raw_text.strip() if isinstance(raw_text, str) else ""
                if not block_text:
                    continue
                coords = [float(value) for value in block[:4] if isinstance(value, (int, float))]
                add(
                    NodeKind.text_block,
                    SourceLocator(
                        "pdf", f"page[{page_number}]/block[{block_index}]", page=page_number
                    ),
                    text=block_text[:MAX_TEXT],
                    meta={"chars": len(block_text), "bbox": [round(v, 1) for v in coords]},
                )
            if len(text) == 0 and images:
                scanned_pages.append(page_number)

        if document.page_count > max_pages:
            warnings.append(f"PDF 共 {document.page_count} 页，本次只解析前 {max_pages} 页")
        if scanned_pages:
            preview = "、".join(str(page) for page in scanned_pages[:10])
            warnings.append(f"第 {preview} 页疑似扫描页（几乎没有可提取文本），需要 OCR 或人工复核")
        if truncated:
            warnings.append(f"节点数超过 {MAX_NODES}，IR 已截断")

        return DocumentIR(
            source=SourceInfo(
                filename=filename,
                sha256=sha256,
                size_bytes=size_bytes,
                media_type=MEDIA_TYPE,
                parser=PARSER,
                parser_version=PARSER_VERSION,
                page_count=document.page_count,
            ),
            nodes=nodes,
            warnings=warnings,
        )
    finally:
        document.close()


__all__ = ["MAX_PAGES", "MEDIA_TYPE", "PARSER", "PARSER_VERSION", "parse_pdf"]
