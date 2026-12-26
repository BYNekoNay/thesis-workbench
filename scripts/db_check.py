"""迁移产物检查（冒烟脚本使用）。

独立成文件而不是内联 ``python -c``：Windows PowerShell 5.1 向原生命令传参时会吃掉
引号，内联脚本里的 SQL 字符串会被撕碎。

用法::

    python scripts/db_check.py var/smoke/smoke.db

输出一行 JSON；``app_meta`` / alembic 版本戳 / schema_version 三者齐全才返回 0。
"""

from __future__ import annotations

import json
import sqlite3
import sys


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: db_check.py <sqlite-file>", file=sys.stderr)
        return 2

    connection = sqlite3.connect(argv[1])
    tables: list[str] = []
    stamp: tuple[str] | None = None
    meta: tuple[str] | None = None
    try:
        tables = sorted(
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        )
        # 空库/未迁移库没有这些表；直接 SELECT 会抛 OperationalError 破坏 JSON 契约。
        if "alembic_version" in tables:
            stamp = connection.execute("SELECT version_num FROM alembic_version").fetchone()
        if "app_meta" in tables:
            meta = connection.execute(
                "SELECT value FROM app_meta WHERE key='schema_version'"
            ).fetchone()
    except sqlite3.Error as exc:
        print(
            json.dumps(
                {
                    "tables": tables,
                    "alembic_version": stamp[0] if stamp else None,
                    "schema_version": meta[0] if meta else None,
                    "error": str(exc),
                },
                ensure_ascii=False,
            )
        )
        return 1
    finally:
        connection.close()

    payload = {
        "tables": tables,
        "alembic_version": stamp[0] if stamp else None,
        "schema_version": meta[0] if meta else None,
    }
    print(json.dumps(payload, ensure_ascii=False))

    ok = (
        "app_meta" in tables
        and bool(payload["alembic_version"])
        and bool(payload["schema_version"])
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
