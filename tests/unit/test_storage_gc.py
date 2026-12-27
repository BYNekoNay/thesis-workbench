"""Storage GC：有引用不删、孤儿与超期临时文件可回收、记录删除后同步回收文件。"""

from __future__ import annotations

import os
import time
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models.agent import ArtifactRow, Base, TaskRow
from app.persistence.store import TaskStore, utcnow
from app.storage.local import LocalArtifactStore


def _write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def test_gc_keeps_referenced_and_reclaims_orphans_and_expired_temps(tmp_path: Path) -> None:
    root = tmp_path / "artifacts"
    store = LocalArtifactStore(root)
    referenced_payload = b"live-file"
    referenced_sha = _file_sha256_bytes(referenced_payload)
    referenced_path = f"task1/{referenced_sha[:2]}/{referenced_sha}.docx"
    _write(root / referenced_path, referenced_payload)

    # 与存活文件内容相同的别名文件：按 sha256 引用计数保护，避免误删。
    alias_path = f"task2/{referenced_sha[:2]}/{referenced_sha}.docx"
    _write(root / alias_path, referenced_payload)

    orphan_payload = b"orphan-file"
    orphan_path = "task1/aa/" + "a" * 64 + ".docx"
    _write(root / orphan_path, orphan_payload)

    old_temp = root / "tmp" / "old.docx"
    _write(old_temp, b"old-temp")
    fresh_temp = root / "tmp" / "fresh.docx"
    _write(fresh_temp, b"fresh-temp")
    now = time.time()
    old_time = now - 48 * 3600
    os.utime(old_temp, (old_time, old_time))

    dry = store.collect_garbage(
        referenced_paths={referenced_path},
        referenced_sha256=set(),
        temp_max_age_seconds=24 * 3600,
        execute=False,
        now=now,
    )
    assert dry.dry_run is True
    assert dry.referenced_files == 2
    assert dry.orphan_paths == (orphan_path,)
    assert dry.expired_temp_paths == ("tmp/old.docx",)
    assert dry.orphan_bytes == len(orphan_payload)
    assert dry.expired_temp_bytes == len(b"old-temp")
    assert dry.total_reclaimable_bytes == len(orphan_payload) + len(b"old-temp")
    assert dry.deleted_paths == ()
    assert (root / orphan_path).exists()

    executed = store.collect_garbage(
        referenced_paths={referenced_path},
        referenced_sha256=set(),
        temp_max_age_seconds=24 * 3600,
        execute=True,
        now=now,
    )
    assert executed.dry_run is False
    assert set(executed.deleted_paths) == {orphan_path, "tmp/old.docx"}
    assert (root / referenced_path).exists()
    assert (root / alias_path).exists()
    assert not (root / orphan_path).exists()
    assert not old_temp.exists()
    assert fresh_temp.exists()


def _file_sha256_bytes(payload: bytes) -> str:
    import hashlib

    return hashlib.sha256(payload).hexdigest()


def test_store_reference_counting_and_delete_artifact_file(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{(tmp_path / 'gc.db').as_posix()}")
    Base.metadata.create_all(engine)
    storage = LocalArtifactStore(tmp_path / "artifacts")
    storage_root = storage.root
    shared_path = "task1/ab/" + "b" * 64 + ".docx"
    _write(storage_root / shared_path, b"shared")

    with Session(engine) as session:
        now = utcnow()
        session.add(
            TaskRow(
                id="task1",
                status="created",
                goal="gc",
                content_review=False,
                auto_apply_edits=False,
                created_at=now,
                updated_at=now,
            )
        )
        session.add_all(
            [
                ArtifactRow(
                    id="art1",
                    task_id="task1",
                    kind="source_file",
                    name="a.docx",
                    sha256="b" * 64,
                    size_bytes=6,
                    content={},
                    confirmed=False,
                    role="thesis",
                    filename="a.docx",
                    storage_path=shared_path,
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    origin="upload",
                    created_at=now,
                ),
                ArtifactRow(
                    id="art2",
                    task_id="task1",
                    kind="source_file",
                    name="b.docx",
                    sha256="b" * 64,
                    size_bytes=6,
                    content={},
                    confirmed=False,
                    role="thesis",
                    filename="b.docx",
                    storage_path=shared_path,
                    media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    origin="upload",
                    created_at=now,
                ),
            ]
        )
        session.flush()
        store = TaskStore(session)
        assert store.referenced_storage_paths() == {shared_path}
        assert store.referenced_storage_sha256() == {"b" * 64}

        # 两条记录引用同一路径：删除第一条后文件仍被引用，不能删磁盘文件。
        assert store.delete_artifact("art1") is None
        assert (storage_root / shared_path).exists()

        # 删除最后一条引用后返回孤儿路径，并同步回收磁盘文件。
        freed = store.delete_artifact_file("art2", storage)
        assert freed == 6
        assert not (storage_root / shared_path).exists()
        assert store.referenced_storage_paths() == set()
        session.commit()
    engine.dispose()
