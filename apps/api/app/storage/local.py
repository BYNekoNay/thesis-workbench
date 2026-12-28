"""本地 Artifact 存储。

规则（计划 R-003 / KTD-004）：

- 原稿只读：写入后不再修改，路径按 sha256 组织，天然去重；
- 先写临时文件再原子改名，崩溃不会留下半个文件；
- 相对路径必须落在存储根内，拒绝任何 ``..`` 穿越；
- 上传先按扩展名 + 魔数校验，再按大小上限截断。
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import time
import uuid
import zipfile
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

CHUNK_SIZE = 1024 * 1024
_TASK_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_UNSAFE_FILENAME_RE = re.compile(r'[\x00-\x1f\x7f"]+')
MAX_DOCX_ENTRIES = 5000
MAX_DOCX_UNCOMPRESSED_BYTES = 200 * 1024 * 1024
DEFAULT_TEMP_MAX_AGE_SECONDS = 24 * 60 * 60
_SHA256_NAME_RE = re.compile(r"^[0-9a-f]{64}$")

MIME_TYPES: dict[str, str] = {
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pdf": "application/pdf",
}
MAGIC_PREFIXES: dict[str, bytes] = {
    ".docx": b"PK\x03\x04",
    ".pdf": b"%PDF-",
}
BUNDLE_MIME = "application/zip"
BUNDLE_MAGIC = b"PK\x03\x04"
PNG_MIME = "image/png"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class UploadRejected(Exception):
    code = "upload_rejected"
    status_code = 422

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class UnsupportedFileType(UploadRejected):
    code = "unsupported_file_type"
    status_code = 415


class InvalidFileSignature(UploadRejected):
    code = "invalid_file_signature"
    status_code = 422


class UploadTooLarge(UploadRejected):
    code = "file_too_large"
    status_code = 413


class DocxZipLimitExceeded(UploadRejected):
    code = "docx_zip_limit_exceeded"
    status_code = 422


def _validate_docx_zip(path: Path) -> None:
    """防御 ZIP 炸弹：限制 DOCX 压缩包条目数与解压后总字节数。

    损坏的 ZIP 不在这里拦截（交给文档解析阶段给出稳定的 corrupted_file 错误）。
    """
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_DOCX_ENTRIES:
                raise DocxZipLimitExceeded(
                    f"DOCX 压缩包条目数超过 {MAX_DOCX_ENTRIES} 上限",
                    details={"entries": len(entries), "max_entries": MAX_DOCX_ENTRIES},
                )
            total = sum(max(0, info.file_size) for info in entries)
            if total > MAX_DOCX_UNCOMPRESSED_BYTES:
                raise DocxZipLimitExceeded(
                    f"DOCX 解压后体积超过 {MAX_DOCX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB 上限",
                    details={
                        "uncompressed_bytes": total,
                        "max_uncompressed_bytes": MAX_DOCX_UNCOMPRESSED_BYTES,
                    },
                )
    except zipfile.BadZipFile:
        return


@dataclass(frozen=True, slots=True)
class StoredFile:
    relative_path: str
    sha256: str
    size_bytes: int
    media_type: str
    filename: str


@dataclass(frozen=True, slots=True)
class ArtifactGcReport:
    """一次产物目录扫描/回收的结果；dry-run 与 execute 使用同一结构。"""

    dry_run: bool
    scanned_files: int
    referenced_files: int
    orphan_paths: tuple[str, ...]
    expired_temp_paths: tuple[str, ...]
    orphan_bytes: int
    expired_temp_bytes: int
    deleted_paths: tuple[str, ...]

    @property
    def total_reclaimable_bytes(self) -> int:
        return self.orphan_bytes + self.expired_temp_bytes

    def to_dict(self) -> dict[str, Any]:
        return {
            "dry_run": self.dry_run,
            "scanned_files": self.scanned_files,
            "referenced_files": self.referenced_files,
            "orphan_files": list(self.orphan_paths),
            "orphan_bytes": self.orphan_bytes,
            "expired_temp_files": list(self.expired_temp_paths),
            "expired_temp_bytes": self.expired_temp_bytes,
            "total_reclaimable_bytes": self.total_reclaimable_bytes,
            "deleted_files": list(self.deleted_paths),
        }


def safe_filename(filename: str) -> str:
    base = Path(filename or "").name.strip()
    base = _UNSAFE_FILENAME_RE.sub("", base)
    if not base or base in {".", ".."}:
        raise UnsupportedFileType("文件名无效", details={"filename": filename})
    return base[:200]


def _validate_task_id(task_id: str) -> str:
    if not _TASK_ID_RE.fullmatch(task_id or "") or ".." in task_id or task_id in {".", ".."}:
        raise ValueError(f"task_id 不合法：{task_id!r}")
    return task_id


def detect_media_type(filename: str) -> tuple[str, str]:
    suffix = Path(filename).suffix.lower()
    media_type = MIME_TYPES.get(suffix)
    if media_type is None:
        allowed = "、".join(sorted(MIME_TYPES))
        raise UnsupportedFileType(
            f"只支持 {allowed}，收到 {suffix or '（无扩展名）'}",
            details={"filename": filename, "allowed": sorted(MIME_TYPES)},
        )
    return suffix, media_type


class LocalArtifactStore:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def save(
        self,
        task_id: str,
        filename: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredFile:
        clean_name = safe_filename(filename)
        suffix, media_type = detect_media_type(clean_name)
        return self._save(
            task_id,
            clean_name,
            stream,
            max_bytes=max_bytes,
            suffix=suffix,
            media_type=media_type,
            magic=MAGIC_PREFIXES[suffix],
        )

    def save_bundle(
        self,
        task_id: str,
        filename: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
    ) -> StoredFile:
        """保存内部生成的 ZIP 导出包；上传接口仍然只接受 DOCX/PDF。"""
        clean_name = safe_filename(filename)
        return self._save(
            task_id,
            clean_name,
            stream,
            max_bytes=max_bytes,
            suffix=".zip",
            media_type=BUNDLE_MIME,
            magic=BUNDLE_MAGIC,
        )

    def save_image(self, task_id: str, filename: str, data: bytes, *, max_bytes: int) -> StoredFile:
        """保存内部生成的 PNG（视觉对比缩略图/高亮图）；上传接口仍只接受 DOCX/PDF。"""
        clean_name = safe_filename(filename)
        if not clean_name.lower().endswith(".png"):
            raise UnsupportedFileType(
                "内部图片只支持 .png", details={"filename": clean_name, "allowed": [".png"]}
            )
        return self._save(
            task_id,
            clean_name,
            io.BytesIO(data),
            max_bytes=max_bytes,
            suffix=".png",
            media_type=PNG_MIME,
            magic=PNG_MAGIC,
        )

    def _save(
        self,
        task_id: str,
        clean_name: str,
        stream: BinaryIO,
        *,
        max_bytes: int,
        suffix: str,
        media_type: str,
        magic: bytes,
    ) -> StoredFile:
        _validate_task_id(task_id)
        task_dir = (self.root / task_id).resolve()
        if not task_dir.is_relative_to(self.root):
            raise ValueError(f"task_id 越界：{task_id!r}")
        tmp_dir = self.root / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = tmp_dir / f"{uuid.uuid4().hex}{suffix}"

        digest = hashlib.sha256()
        size = 0
        head = b""
        try:
            with tmp_path.open("wb") as handle:
                while True:
                    chunk = stream.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    if not head:
                        head = chunk[:8]
                    size += len(chunk)
                    if size > max_bytes:
                        raise UploadTooLarge(
                            f"文件超过 {max_bytes // (1024 * 1024)} MB 上限",
                            details={"max_bytes": max_bytes, "received_bytes": size},
                        )
                    digest.update(chunk)
                    handle.write(chunk)

            expected = magic
            if not head.startswith(expected):
                raise InvalidFileSignature(
                    f"文件头与扩展名不符（{suffix} 期望 {expected!r}）",
                    details={"filename": clean_name, "suffix": suffix},
                )
            if size == 0:
                raise InvalidFileSignature("文件为空", details={"filename": clean_name})
            if suffix == ".docx":
                _validate_docx_zip(tmp_path)

            checksum = digest.hexdigest()
            final_dir = (task_dir / checksum[:2]).resolve()
            if not final_dir.is_relative_to(self.root):
                raise ValueError(f"存储目标越界：{task_id!r}")
            final_dir.mkdir(parents=True, exist_ok=True)
            final_path = final_dir / f"{checksum}{suffix}"

            if final_path.exists():
                tmp_path.unlink(missing_ok=True)
            else:
                os.replace(tmp_path, final_path)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        return StoredFile(
            relative_path=final_path.relative_to(self.root).as_posix(),
            sha256=checksum,
            size_bytes=size,
            media_type=media_type,
            filename=clean_name,
        )

    def resolve(self, relative_path: str) -> Path:
        candidate = (self.root / relative_path).resolve()
        if not candidate.is_relative_to(self.root):
            raise ValueError(f"路径越界：{relative_path!r}")
        if not candidate.is_file():
            raise FileNotFoundError(relative_path)
        return candidate

    def delete(self, relative_path: str) -> int:
        """安全删除单个存储文件，返回释放的字节数；路径越界或不存在时拒绝。"""
        path = self.resolve(relative_path)
        size = path.stat().st_size
        path.unlink()
        return size

    def collect_garbage(
        self,
        *,
        referenced_paths: AbstractSet[str],
        referenced_sha256: AbstractSet[str] = frozenset(),
        temp_max_age_seconds: int = DEFAULT_TEMP_MAX_AGE_SECONDS,
        orphan_max_age_seconds: int = 0,
        execute: bool = False,
        now: float | None = None,
    ) -> ArtifactGcReport:
        """扫描并可选回收孤儿文件与超期临时文件。

        防误删策略：数据库 ``storage_path`` 精确匹配，或文件 ``sha256``（文件名 stem /
        内容摘要）命中仍被引用的摘要集合，均视为存活；``tmp/`` 仅回收超过保留期的文件。
        """
        current = time.time() if now is None else now
        refs = {Path(item).as_posix() for item in referenced_paths if item}
        ref_shas = {item for item in referenced_sha256 if item}
        for relative in refs:
            stem = Path(relative).stem
            if _SHA256_NAME_RE.fullmatch(stem):
                ref_shas.add(stem)

        scanned_files = 0
        referenced_files = 0
        orphan_paths: list[str] = []
        expired_temp_paths: list[str] = []
        orphan_bytes = 0
        expired_temp_bytes = 0
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.is_symlink():
                continue
            scanned_files += 1
            relative = path.relative_to(self.root).as_posix()
            stat = path.stat()
            size = stat.st_size
            if relative.startswith("tmp/"):
                if current - stat.st_mtime > temp_max_age_seconds:
                    expired_temp_paths.append(relative)
                    expired_temp_bytes += size
                continue
            stem = path.stem
            digest = stem if _SHA256_NAME_RE.fullmatch(stem) else _file_sha256(path)
            if relative in refs or digest in ref_shas:
                referenced_files += 1
                continue
            if orphan_max_age_seconds > 0 and current - stat.st_mtime <= orphan_max_age_seconds:
                continue
            orphan_paths.append(relative)
            orphan_bytes += size

        deleted: list[str] = []
        if execute:
            for relative in (*orphan_paths, *expired_temp_paths):
                try:
                    self.delete(relative)
                except FileNotFoundError:
                    continue
                deleted.append(relative)

        return ArtifactGcReport(
            dry_run=not execute,
            scanned_files=scanned_files,
            referenced_files=referenced_files,
            orphan_paths=tuple(orphan_paths),
            expired_temp_paths=tuple(expired_temp_paths),
            orphan_bytes=orphan_bytes,
            expired_temp_bytes=expired_temp_bytes,
            deleted_paths=tuple(deleted),
        )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


__all__ = [
    "DEFAULT_TEMP_MAX_AGE_SECONDS",
    "ArtifactGcReport",
    "DocxZipLimitExceeded",
    "InvalidFileSignature",
    "LocalArtifactStore",
    "StoredFile",
    "UnsupportedFileType",
    "UploadRejected",
    "UploadTooLarge",
    "detect_media_type",
    "safe_filename",
]
