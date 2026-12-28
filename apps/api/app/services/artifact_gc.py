"""后台可选磁盘 GC（M6-A）：与 ``scripts/gc_artifacts.py`` 共享同一份清理逻辑。

只清理超过保留期的孤儿文件与超期临时文件；数据库仍引用的 Artifact 路径 / SHA256
始终视为存活，不会误删。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.persistence.store import TaskStore
from app.storage.local import ArtifactGcReport, LocalArtifactStore

logger = logging.getLogger("app.artifact_gc")


def run_artifact_gc(
    session_factory: sessionmaker[Session],
    storage: LocalArtifactStore,
    retention_days: int = 14,
    *,
    execute: bool = True,
    temp_max_age_seconds: int | None = None,
    now: float | None = None,
) -> ArtifactGcReport:
    """读取数据库引用并执行一次磁盘 GC；保留期内孤儿文件不删除。"""
    retention_seconds = max(0, int(retention_days * 24 * 60 * 60))
    with session_factory() as session:
        store = TaskStore(session)
        referenced_paths = store.referenced_storage_paths()
        referenced_sha256 = store.referenced_storage_sha256()
    temp_age = (
        retention_seconds if temp_max_age_seconds is None else max(0, int(temp_max_age_seconds))
    )
    return storage.collect_garbage(
        referenced_paths=referenced_paths,
        referenced_sha256=referenced_sha256,
        temp_max_age_seconds=temp_age,
        orphan_max_age_seconds=retention_seconds,
        execute=execute,
        now=now,
    )


def start_artifact_gc_worker(
    session_factory: sessionmaker[Session],
    storage: LocalArtifactStore,
    *,
    retention_days: int,
    interval_seconds: int,
    stop_event: threading.Event,
) -> threading.Thread:
    """启动守护 GC 线程：启动后立即尝试一次，之后按间隔循环；退出用 stop_event 优雅停止。"""

    def _loop() -> None:
        while not stop_event.is_set():
            started = time.monotonic()
            try:
                report = run_artifact_gc(
                    session_factory,
                    storage,
                    retention_days=retention_days,
                    execute=True,
                )
                logger.info(
                    "artifact_gc.completed",
                    extra={
                        "deleted_files": len(report.deleted_paths),
                        "reclaimable_bytes": report.total_reclaimable_bytes,
                        "referenced_files": report.referenced_files,
                        "duration_ms": round((time.monotonic() - started) * 1000, 2),
                    },
                )
            except Exception as exc:  # pragma: no cover - 防御式兜底，不拖垮主进程
                logger.warning(
                    "artifact_gc.failed",
                    extra={
                        "error": type(exc).__name__,
                        "reason": str(exc),
                        "at": datetime.now(UTC).isoformat(),
                    },
                )
            if stop_event.wait(max(1, interval_seconds)):
                break

    thread = threading.Thread(target=_loop, name="tsw-artifact-gc", daemon=True)
    thread.start()
    return thread


__all__ = ["run_artifact_gc", "start_artifact_gc_worker"]


def gc_report_summary(report: ArtifactGcReport) -> dict[str, Any]:
    """便于日志/脚本共享的摘要字段。"""
    return {
        "deleted_files": len(report.deleted_paths),
        "orphan_files": len(report.orphan_paths),
        "expired_temp_files": len(report.expired_temp_paths),
        "reclaimable_bytes": report.total_reclaimable_bytes,
    }
