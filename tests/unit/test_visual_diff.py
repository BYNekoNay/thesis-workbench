"""M4-C 页级视觉 Diff 单元测试。

直接用 PyMuPDF 程序化生成两份测试 PDF 实测像素差异，不依赖本机 LibreOffice，
确保在无 LibreOffice 环境与 CI 下 100% 稳定通过。
"""

from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from render_engine.visual_diff import VisualDiffError, compare_pdfs

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _write_pdf(path: Path, pages: list[list[str]]) -> Path:
    document = pymupdf.open()
    for lines in pages:
        page = document.new_page(width=595, height=842)
        y = 72.0
        for line in lines:
            page.insert_text((72, y), line, fontsize=12)
            y += 24
    document.save(str(path))
    document.close()
    return path


BASE_PAGES: list[list[str]] = [
    ["Chapter 1 Introduction", "Line A layout paragraph"],
    ["Chapter 2 Method", "Shared unchanged text"],
]


def test_compare_pdfs_detects_modified_unchanged_and_added_pages(tmp_path: Path) -> None:
    base = _write_pdf(tmp_path / "base.pdf", BASE_PAGES)
    revised = _write_pdf(
        tmp_path / "revised.pdf",
        [
            ["Chapter 1 Introduction", "Line A CHANGED paragraph"],
            ["Chapter 2 Method", "Shared unchanged text"],
            ["Appendix Extra Page"],
        ],
    )

    report = compare_pdfs(base, revised)

    assert report.base_pages == 2
    assert report.revised_pages == 3
    assert report.page_delta == 1
    assert report.changed_pages == 2
    assert [item.status for item in report.pages] == ["modified", "unchanged", "added"]

    modified, unchanged, added = report.pages
    assert modified.page == 1
    assert modified.base_page == 1
    assert modified.revised_page == 1
    assert 0.0 < modified.diff_ratio < 0.5
    assert modified.base_image_png is not None and modified.base_image_png.startswith(PNG_MAGIC)
    assert modified.revised_image_png is not None
    assert modified.revised_image_png.startswith(PNG_MAGIC)
    assert modified.highlight_image_png is not None
    assert modified.highlight_image_png.startswith(PNG_MAGIC)

    assert unchanged.status == "unchanged"
    assert unchanged.diff_ratio == 0.0
    assert unchanged.highlight_image_png is None
    assert unchanged.base_image_png is not None
    assert unchanged.revised_image_png is not None

    assert added.status == "added"
    assert added.base_page is None
    assert added.revised_page == 3
    assert added.diff_ratio == 1.0
    assert added.base_image_png is None
    assert added.revised_image_png is not None
    assert added.highlight_image_png is not None

    data = report.to_dict()
    assert data["page_delta"] == 1
    assert data["changed_pages"] == 2
    assert [page["page"] for page in data["pages"]] == [1, 2, 3]


def test_compare_pdfs_detects_removed_page_and_identical_bytes(tmp_path: Path) -> None:
    base = _write_pdf(tmp_path / "base.pdf", BASE_PAGES)
    revised = _write_pdf(tmp_path / "revised.pdf", BASE_PAGES[:1])

    report = compare_pdfs(base.read_bytes(), revised.read_bytes())

    assert report.base_pages == 2
    assert report.revised_pages == 1
    assert report.page_delta == -1
    assert report.changed_pages == 1
    assert [item.status for item in report.pages] == ["unchanged", "removed"]
    removed = report.pages[1]
    assert removed.base_page == 2
    assert removed.revised_page is None
    assert removed.diff_ratio == 1.0
    assert removed.revised_image_png is None
    assert removed.base_image_png is not None
    assert removed.highlight_image_png is not None

    same = compare_pdfs(base.read_bytes(), base.read_bytes())
    assert same.page_delta == 0
    assert same.changed_pages == 0
    assert all(item.status == "unchanged" and item.diff_ratio == 0.0 for item in same.pages)


def test_compare_pdfs_rejects_invalid_pdf_and_dpi() -> None:
    with pytest.raises(VisualDiffError):
        compare_pdfs(b"not-a-pdf", b"not-a-pdf")
    with pytest.raises(VisualDiffError):
        compare_pdfs(b"not-a-pdf", b"not-a-pdf", dpi=0)


def test_visual_diff_ticket_scope_is_bound_to_changeset() -> None:
    from app.core.tickets import authorize_ticket, issue_ticket

    secret = "test-secret"
    ticket, ttl = issue_ticket(secret, scope="visual_diff_image", changeset_id="cs-1", now=1000)
    assert ttl == 120
    path = "/api/v1/changesets/cs-1/visual-diff/images/base-001"
    assert authorize_ticket(secret, path, ticket, now=1001) is True
    # 票据绑定 changeset_id：换一个变更集访问被拒绝。
    other = "/api/v1/changesets/cs-2/visual-diff/images/base-001"
    assert authorize_ticket(secret, other, ticket, now=1001) is False
    # 过期后失效（now > exp）。
    assert authorize_ticket(secret, path, ticket, now=1200) is False
