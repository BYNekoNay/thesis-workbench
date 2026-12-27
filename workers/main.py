"""队列探测入口（不是独立的异步 worker 消费者进程）。

M4-B 起异步作业由 API 进程内的 ``LocalThreadJobRunner``（线程池）执行，作业状态
持久化在 ``background_jobs`` 表，**零 Redis 开箱即用**。``TSW_REDIS_URL`` 是预留的
可插拔扩展点（尚未落地独立队列消费者）。这里只做一件**诚实**的事——如实报告默认
执行器与 Redis 扩展状态，并把结论作为退出码，让 CI 和脚本不会误判执行器形态。
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from app.capabilities import check_redis, find_soffice, probe_libreoffice
from app.core.config import get_settings


def probe() -> tuple[int, dict[str, Any]]:
    settings = get_settings()
    redis_check = check_redis(settings.redis_url, timeout_s=settings.short_timeout_s)
    redis_configured = settings.redis_url is not None
    render_check = probe_libreoffice(
        settings.libreoffice_path,
        timeout_s=max(0.2, min(settings.short_timeout_s, 1.0)),
    )
    render_pdf = render_check.status == "ok"
    soffice = find_soffice(settings.libreoffice_path)
    payload: dict[str, Any] = {
        "stage": "local-thread",
        "queue_driver": "local-thread",
        "async_worker_enabled": True,
        "executor": "LocalThreadJobRunner",
        "job_max_workers": settings.job_max_workers,
        "max_render_concurrency": settings.max_render_concurrency,
        "render_pdf": render_pdf,
        "render": {
            "status": render_check.status,
            "detail": render_check.detail,
            "soffice": str(soffice) if soffice is not None else None,
            "note": (
                "render_pdf=true 表示已具备 LibreOffice+中文字体渲染能力（全功能 Docker 镜像 "
                "docker-compose.full.yml）；false 时视觉对比返回 409 render_unavailable"
            ),
        },
        "note": (
            "异步作业由 API 进程内线程池执行，状态持久化于 background_jobs 表，零 Redis 开箱即用；"
            "TSW_REDIS_URL 为可插拔扩展点（独立队列消费者尚未落地）；"
            "LibreOffice 渲染类重作业使用独立并发信号量（默认 max_render_concurrency=1）"
        ),
        "redis": {
            "status": redis_check.status,
            "detail": redis_check.detail,
            "configured": redis_configured,
            "extension": "pluggable-not-active",
        },
        # 默认 local-thread 执行器不依赖 Redis：无论 Redis 是否可用都应判 ok。
        "ok": True,
    }
    return 0, payload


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
