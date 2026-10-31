"""后台任务入口。

0.1 阶段还没有队列消费者：Celery/RQ 与真正的 job 调度在 U-002 落地。
这里只提供一件**诚实**的事——探测队列后端是否可用，并把结论作为退出码，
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
        "stage": "u-002",
        "queue_driver": "synchronous-inline",
        "note": "任务在请求内同步执行；异步队列（Celery/RQ）在长文档解析单元引入",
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
