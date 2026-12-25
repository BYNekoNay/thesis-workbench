"""把 Word 97-2003 的 ``.doc`` 批量转成 ``.docx``。

本机没有 LibreOffice 时，唯一可行的转换路径是调用已安装的 Word（COM 自动化）。
这里只做"调用脚本 + 解析 manifest"的薄封装，真正的转换在
``scripts/convert_legacy_doc.ps1``：

- 输入目录只读，输出写到独立目录；
- 每个文件的结果（``ok`` / ``failed`` / ``skipped``）都进 manifest，绝不静默跳过；
- Word 不存在时返回 ``word_unavailable``，由调用方显式报错。
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = REPO_ROOT / "scripts" / "convert_legacy_doc.ps1"
MANIFEST_NAME = "conversion-manifest.json"

Runner = Callable[[list[str]], subprocess.CompletedProcess[str]]


@dataclass(frozen=True, slots=True)
class ConvertedFile:
    source: str
    target: str
    status: str
    error: str | None = None
    source_sha256: str | None = None
    target_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class ConversionResult:
    status: str
    files: tuple[ConvertedFile, ...] = ()
    error: str | None = None

    @property
    def converted(self) -> tuple[ConvertedFile, ...]:
        return tuple(item for item in self.files if item.status in {"ok", "skipped"})

    @property
    def failures(self) -> tuple[ConvertedFile, ...]:
        return tuple(item for item in self.files if item.status == "failed")


def _default_runner(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, capture_output=True, text=True, timeout=900, check=False)


def _sha256(path: str) -> str | None:
    candidate = Path(path)
    if not candidate.is_file():
        return None
    with candidate.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _parse_manifest(path: Path) -> ConversionResult:
    payload: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    files = tuple(
        ConvertedFile(
            source=str(item.get("source") or ""),
            target=str(item.get("target") or ""),
            status=str(item.get("status") or "failed"),
            error=item.get("error"),
            source_sha256=item.get("source_sha256") or _sha256(str(item.get("source") or "")),
            target_sha256=item.get("target_sha256") or _sha256(str(item.get("target") or "")),
        )
        for item in payload.get("files") or []
    )
    return ConversionResult(
        status=str(payload.get("status") or "unknown"),
        files=files,
        error=payload.get("error"),
    )


def convert_doc_dir(
    input_dir: Path,
    output_dir: Path,
    *,
    force: bool = False,
    runner: Runner | None = None,
) -> ConversionResult:
    """把 ``input_dir`` 下的 ``.doc`` 转到 ``output_dir``，返回每个文件的结果。"""
    if not input_dir.is_dir():
        return ConversionResult(status="input_missing", error=f"输入目录不存在：{input_dir}")
    if not SCRIPT_PATH.is_file():
        return ConversionResult(status="converter_missing", error=f"缺少转换脚本：{SCRIPT_PATH}")

    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = output_dir / MANIFEST_NAME
    manifest.unlink(missing_ok=True)

    args: list[str] = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT_PATH),
        "-InputDir",
        str(input_dir),
        "-OutputDir",
        str(output_dir),
        "-ManifestPath",
        str(manifest),
    ]
    if force:
        args.append("-Force")

    run = runner or _default_runner
    try:
        completed = run(args)
    except (OSError, subprocess.SubprocessError) as exc:
        return ConversionResult(status="powershell_unavailable", error=str(exc))

    if manifest.is_file():
        return _parse_manifest(manifest)

    detail = (completed.stderr or completed.stdout or "").strip()
    return ConversionResult(
        status="conversion_manifest_missing",
        error=detail or f"转换脚本退出码 {completed.returncode}，没有产出 manifest",
    )


__all__ = [
    "MANIFEST_NAME",
    "SCRIPT_PATH",
    "ConversionResult",
    "ConvertedFile",
    "convert_doc_dir",
]
