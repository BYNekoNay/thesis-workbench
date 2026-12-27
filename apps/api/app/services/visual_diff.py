"""PDF 页级视觉对比服务（M4-C）。

职责：
- 取 ChangeSet 的基线稿与已应用派生稿，按需渲染为 PDF（已有 ``rendered_pdf``
  产物时直接复用，不重复调用 LibreOffice）；
- 调用 ``render_engine.visual_diff.compare_pdfs`` 得到逐页差异率与高亮图；
- 把缩略图/高亮图落盘（``LocalArtifactStore.save_image``）并登记为
  ``kind="visual_diff_image"`` 工件，供短期签名票据安全访问；
- LibreOffice 不可用时明确抛 ``409 render_unavailable``，绝不伪造对比结果。
"""

from __future__ import annotations

import io
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.domain.errors import ConflictError, NotFoundError
from app.models.agent import ArtifactRow, ChangeSetRow
from app.persistence.store import TaskStore, new_id, utcnow
from app.storage.local import LocalArtifactStore, StoredFile
from render_engine import RenderUnavailable, compare_pdfs, find_soffice, render_docx
from render_engine.visual_diff import VisualDiffReport

_IMAGE_ID_RE = re.compile(r"^(?:base|revised|highlight)-\d{3,}$")
IMAGE_ROLES = ("base", "revised", "highlight")


@dataclass(slots=True)
class VisualDiffResult:
    changeset_id: str
    base_artifact_id: str
    revised_artifact_id: str
    report: VisualDiffReport
    image_ids: dict[tuple[int, str], str]


class VisualDiffService:
    def __init__(
        self,
        session: Session,
        *,
        storage: LocalArtifactStore | None,
        settings: Settings | None,
        store: TaskStore | None = None,
    ) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings
        self.store = store or TaskStore(session)

    # ------------------------------------------------------------------ 对外

    def generate(self, changeset_id: str) -> VisualDiffResult:
        row = self.session.get(ChangeSetRow, changeset_id)
        if row is None:
            raise NotFoundError("变更集", changeset_id)
        if not row.applied_artifact_id:
            raise ConflictError(
                "变更集尚未应用，无法对比基线稿与修复稿", code="changeset_not_applied"
            )
        base = self.session.get(ArtifactRow, row.base_artifact_id)
        if base is None or base.storage_path is None:
            raise ConflictError("没有可对比的论文原稿", code="no_thesis_artifact")
        revised = self.session.get(ArtifactRow, row.applied_artifact_id)
        if revised is None or revised.storage_path is None:
            raise NotFoundError("派生 Artifact", row.applied_artifact_id)
        if self.storage is None or self.settings is None:
            raise ConflictError("缺少渲染能力", code="render_unavailable")
        soffice = find_soffice(self.settings.libreoffice_path)
        if soffice is None:
            raise ConflictError(
                "当前环境未安装 LibreOffice，无法生成 PDF 页级视觉对比；"
                "请使用内置 LibreOffice 的全功能 Docker 镜像",
                code="render_unavailable",
            )

        base_pdf = self._pdf_bytes(row, base, key=f"{row.id}-base", soffice=soffice)
        revised_pdf = self._pdf_bytes(row, revised, key=row.id, soffice=soffice)
        report = compare_pdfs(base_pdf, revised_pdf)
        image_ids = self._persist_images(row, report)
        return VisualDiffResult(
            changeset_id=row.id,
            base_artifact_id=base.id,
            revised_artifact_id=revised.id,
            report=report,
            image_ids=image_ids,
        )

    def image_file(self, changeset_id: str, image_id: str) -> Path:
        if not _IMAGE_ID_RE.fullmatch(image_id):
            raise NotFoundError("视觉对比图片", image_id)
        row = self.session.get(ChangeSetRow, changeset_id)
        if row is None:
            raise NotFoundError("变更集", changeset_id)
        if self.storage is None:
            raise ConflictError("缺少产物存储", code="storage_unavailable")
        name = f"visual-diff:{changeset_id}:{image_id}"
        statement = (
            select(ArtifactRow)
            .where(
                ArtifactRow.task_id == row.task_id,
                ArtifactRow.kind == "visual_diff_image",
                ArtifactRow.name == name,
            )
            .order_by(ArtifactRow.created_at.desc(), ArtifactRow.id.desc())
        )
        for candidate in self.session.execute(statement).scalars():
            if not candidate.storage_path:
                continue
            try:
                return self.storage.resolve(candidate.storage_path)
            except (FileNotFoundError, ValueError):
                continue
        raise NotFoundError("视觉对比图片", image_id)

    # ------------------------------------------------------------------ 内部

    def _pdf_bytes(
        self, row: ChangeSetRow, artifact: ArtifactRow, *, key: str, soffice: Path
    ) -> bytes:
        assert self.storage is not None and self.settings is not None
        cached = self._cached_pdf(row.task_id, artifact.id)
        if cached is not None:
            return cached
        max_bytes = int(self.settings.max_upload_mb) * 1024 * 1024
        try:
            with tempfile.TemporaryDirectory(prefix="tsw-vdiff-") as tmp:
                result = render_docx(
                    self.storage.resolve(artifact.storage_path or ""), Path(tmp), soffice=soffice
                )
                pdf_bytes = result.pdf_path.read_bytes()
                stored = self.storage.save(
                    row.task_id, f"{key}.pdf", io.BytesIO(pdf_bytes), max_bytes=max_bytes
                )
        except RenderUnavailable as exc:
            raise ConflictError(str(exc), code="render_unavailable") from exc
        pdf_artifact = ArtifactRow(
            id=new_id("art"),
            task_id=row.task_id,
            step_id=None,
            kind="rendered_pdf",
            name=f"{key}:rendered.pdf",
            sha256=stored.sha256,
            size_bytes=stored.size_bytes,
            content={
                "base_artifact_id": artifact.id,
                "pages": result.page_count,
                "source": "visual_diff",
            },
            confirmed=False,
            role=None,
            filename=f"{key}.pdf",
            media_type=stored.media_type,
            storage_path=stored.relative_path,
            origin="rendered",
            created_at=utcnow(),
        )
        self.session.add(pdf_artifact)
        self.session.flush()
        return pdf_bytes

    def _cached_pdf(self, task_id: str, artifact_id: str) -> bytes | None:
        assert self.storage is not None
        rows = [
            item
            for item in self.store.artifacts(task_id)
            if item.kind == "rendered_pdf"
            and item.storage_path
            and (item.content or {}).get("base_artifact_id") == artifact_id
        ]
        rows.sort(key=lambda item: (item.created_at, item.id))
        for candidate in reversed(rows):
            try:
                return self.storage.resolve(candidate.storage_path or "").read_bytes()
            except (FileNotFoundError, ValueError):
                continue
        return None

    def _persist_images(
        self, row: ChangeSetRow, report: VisualDiffReport
    ) -> dict[tuple[int, str], str]:
        assert self.storage is not None and self.settings is not None
        max_bytes = int(self.settings.max_upload_mb) * 1024 * 1024
        image_ids: dict[tuple[int, str], str] = {}
        for item in report.pages:
            pngs = {
                "base": item.base_image_png,
                "revised": item.revised_image_png,
                "highlight": item.highlight_image_png,
            }
            for role in IMAGE_ROLES:
                png = pngs[role]
                if png is None:
                    continue
                image_id = f"{role}-{item.page:03d}"
                stored = self.storage.save_image(
                    row.task_id, f"{row.id}-{image_id}.png", png, max_bytes=max_bytes
                )
                self._register_image(row, image_id, role, item.page, stored)
                image_ids[(item.page, role)] = image_id
        return image_ids

    def _register_image(
        self,
        row: ChangeSetRow,
        image_id: str,
        role: str,
        page: int,
        stored: StoredFile,
    ) -> None:
        assert self.storage is not None
        sha256 = stored.sha256
        relative_path = stored.relative_path
        size_bytes = stored.size_bytes
        media_type = stored.media_type
        name = f"visual-diff:{row.id}:{image_id}"
        statement = (
            select(ArtifactRow)
            .where(
                ArtifactRow.task_id == row.task_id,
                ArtifactRow.kind == "visual_diff_image",
                ArtifactRow.name == name,
            )
            .order_by(ArtifactRow.created_at.desc(), ArtifactRow.id.desc())
        )
        for existing in self.session.execute(statement).scalars():
            if existing.sha256 != sha256 or not existing.storage_path:
                continue
            try:
                self.storage.resolve(existing.storage_path)
            except (FileNotFoundError, ValueError):
                continue
            return
        self.session.add(
            ArtifactRow(
                id=new_id("art"),
                task_id=row.task_id,
                step_id=None,
                kind="visual_diff_image",
                name=name,
                sha256=sha256,
                size_bytes=size_bytes,
                content={
                    "changeset_id": row.id,
                    "image_id": image_id,
                    "role": role,
                    "page": page,
                },
                confirmed=False,
                role=None,
                filename=f"{row.id}-{image_id}.png",
                media_type=media_type,
                storage_path=relative_path,
                origin="rendered",
                created_at=utcnow(),
            )
        )
        self.session.flush()


__all__ = ["IMAGE_ROLES", "VisualDiffResult", "VisualDiffService"]
