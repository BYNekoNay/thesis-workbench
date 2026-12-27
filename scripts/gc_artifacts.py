"""产物磁盘垃圾回收（Storage GC）。

默认 ``--dry-run`` 只扫描并输出可回收字节数；显式 ``--execute`` 才删除
数据库中无引用的孤儿文件与超期临时文件。

用法::

    python scripts/gc_artifacts.py
    python scripts/gc_artifacts.py --execute
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "apps" / "api", ROOT / "packages"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="扫描/回收 artifact_root 中无引用的产物文件")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="只统计不删除（默认）",
    )
    mode.add_argument(
        "--execute",
        action="store_true",
        help="实际删除孤儿文件与超期临时文件",
    )
    parser.add_argument("--database-url", default=None, help="覆盖 TSW_DATABASE_URL")
    parser.add_argument("--artifact-root", type=Path, default=None, help="覆盖 TSW_ARTIFACT_ROOT")
    parser.add_argument(
        "--temp-max-age-hours",
        type=float,
        default=24.0,
        help="tmp 目录文件保留时长（小时，默认 24）",
    )
    args = parser.parse_args(argv)
    execute = bool(args.execute)

    from sqlalchemy import create_engine
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.orm import Session

    from app.core.config import get_settings
    from app.persistence.store import TaskStore
    from app.storage.local import LocalArtifactStore

    settings = get_settings()
    database_url = args.database_url or settings.database_url
    artifact_root = args.artifact_root or settings.artifact_root

    engine = create_engine(database_url)
    try:
        with Session(engine) as session:
            store = TaskStore(session)
            referenced_paths = store.referenced_storage_paths()
            referenced_sha256 = store.referenced_storage_sha256()
    except SQLAlchemyError as exc:
        print(f"读取数据库引用失败：{exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()

    storage = LocalArtifactStore(artifact_root)
    report = storage.collect_garbage(
        referenced_paths=referenced_paths,
        referenced_sha256=referenced_sha256,
        temp_max_age_seconds=max(0, int(args.temp_max_age_hours * 3600)),
        execute=execute,
    )
    print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
