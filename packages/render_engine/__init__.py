"""渲染引擎：DOCX → PDF → 页面图。

LibreOffice 未安装时**明确报不可用**，绝不用伪造的渲染结果充数（0.4 验收要求
"渲染能力缺失时任务必须暂停"）。
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from render_engine.visual_diff import (
    PageDiffItem,
    VisualDiffError,
    VisualDiffReport,
    compare_pdfs,
    render_page_png,
)

CANDIDATES: tuple[Path, ...] = (
    Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
    Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
    Path("/usr/bin/soffice"),
    Path("/usr/local/bin/soffice"),
    Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
)


class RenderUnavailable(Exception):
    code = "render_unavailable"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True, slots=True)
class RenderResult:
    pdf_path: Path
    page_images: tuple[Path, ...]
    page_count: int


def find_soffice(override: Path | None = None) -> Path | None:
    if override is not None:
        return override if override.exists() else None
    found = shutil.which("soffice")
    if found:
        return Path(found)
    for candidate in CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def convert_to_pdf(
    source: Path,
    out_dir: Path,
    *,
    soffice: Path | None = None,
    timeout_s: float = 120.0,
) -> Path:
    binary = find_soffice(soffice)
    if binary is None:
        raise RenderUnavailable("未找到 LibreOffice(soffice)，无法把 DOCX 渲染成 PDF")

    out_dir.mkdir(parents=True, exist_ok=True)
    pdf_path = out_dir / f"{source.stem}.pdf"
    pdf_path.unlink(missing_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="tsw-lo-profile-") as profile_dir:
            completed = subprocess.run(
                [
                    str(binary),
                    f"-env:UserInstallation={Path(profile_dir).resolve().as_uri()}",
                    "--headless",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(out_dir),
                    str(source),
                ],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        pdf_path.unlink(missing_ok=True)
        raise RenderUnavailable(
            f"LibreOffice 转换超时（>{timeout_s:.0f}s），未生成页面预览"
        ) from exc
    except OSError as exc:
        pdf_path.unlink(missing_ok=True)
        raise RenderUnavailable(f"LibreOffice 无法启动：{type(exc).__name__}") from exc
    if completed.returncode != 0 or not pdf_path.exists():
        pdf_path.unlink(missing_ok=True)
        raise RenderUnavailable(
            f"LibreOffice 转换失败（exit={completed.returncode}），未生成页面预览"
        )
    return pdf_path


def pdf_to_pngs(pdf_path: Path, out_dir: Path, *, dpi: int = 110) -> tuple[Path, ...]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pages: list[Path] = []
    with pymupdf.open(str(pdf_path)) as document:
        for index in range(document.page_count):
            page = document[index]
            pixmap = page.get_pixmap(dpi=dpi)
            target = out_dir / f"page-{index + 1:03d}.png"
            pixmap.save(str(target))
            pages.append(target)
    return tuple(pages)


def render_docx(source: Path, out_dir: Path, *, soffice: Path | None = None) -> RenderResult:
    pdf_path = convert_to_pdf(source, out_dir, soffice=soffice)
    images = pdf_to_pngs(pdf_path, out_dir / "pages")
    return RenderResult(pdf_path=pdf_path, page_images=images, page_count=len(images))


__all__ = [
    "PageDiffItem",
    "RenderResult",
    "RenderUnavailable",
    "VisualDiffError",
    "VisualDiffReport",
    "compare_pdfs",
    "convert_to_pdf",
    "find_soffice",
    "pdf_to_pngs",
    "render_docx",
    "render_page_png",
]
