"""队列探测入口（不是异步 worker 消费者）。

当前版本的任务全部在 API 请求内同步执行，没有 Celery/RQ job 调度。
这里只做一件**诚实**的事——探测 Redis 配置是否可用，并把结论作为退出码，
让 CI 和脚本不会误以为“worker 已经在跑”。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from app.capabilities import check_redis
from app.core.config import get_settings


def probe() -> tuple[int, dict[str, Any]]:
    settings = get_settings()
    redis_check = check_redis(settings.redis_url, timeout_s=settings.short_timeout_s)
    payload: dict[str, Any] = {
        "stage": "sync-inline",
        "queue_driver": "synchronous-inline",
        "async_worker_enabled": False,
        "note": "任务在 API 请求内同步执行，未启用异步 worker；本入口仅探测 Redis 配置状态",
        "redis": {
            "status": redis_check.status,
            "detail": redis_check.detail,
        },
        "ok": redis_check.status in {"ok", "disabled"},
    }
    return (0 if payload["ok"] else 1), payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="论文规范工作台 worker 入口")
    parser.add_argument(
        "command",
        nargs="?",
        default="probe",
        choices=["probe"],
        help="probe: 检查队列后端可用性",
    )
    args = parser.parse_args(argv)
    if args.command == "probe":
        code, payload = probe()
        print(json.dumps(payload, ensure_ascii=False))
        return code
    parser.error(f"未知命令: {args.command}")
    return 2


if __name__ == "__main__":
    sys.exit(main())
