"""FastAPI 应用装配。

启动只做三件事：读配置、建 Engine（懒连接）、注册中间件与路由。
数据库/LibreOffice 不可用时**不阻止启动**，而是通过 /api/v1/health 如实暴露。
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response

from app import __version__
from app.api.analysis import router as analysis_router
from app.api.artifacts import router as artifacts_router
from app.api.audit_export import router as audit_export_router
from app.api.auth import router as auth_router
from app.api.billing import router as billing_router
from app.api.catalog import router as catalog_router
from app.api.changesets import router as changesets_router
from app.api.conversations import router as conversations_router
from app.api.diff import router as diff_router
from app.api.drafts import router as drafts_router
from app.api.edits import router as edits_router
from app.api.exports import router as exports_router
from app.api.health import router as health_router
from app.api.issues import router as issues_router
from app.api.jobs import router as jobs_router
from app.api.preview import router as preview_router
from app.api.relations import router as relations_router
from app.api.rules import router as rules_router
from app.api.skills import router as skills_router
from app.api.structure import router as structure_router
from app.api.suggestions import router as suggestions_router
from app.api.tasks import router as tasks_router
from app.api.wallet import router as wallet_router
from app.core.auth_middleware import AuthContextMiddleware
from app.core.config import Settings, get_settings, unknown_env_keys
from app.core.errors import install_error_handlers
from app.core.logging import configure_logging
from app.core.rate_limit import RateLimitMiddleware, SlidingWindowRateLimiter
from app.persistence.db import create_engine_from_settings, make_session_factory
from app.persistence.model_calls import SqlModelCallRecorder
from app.services.artifact_gc import start_artifact_gc_worker
from app.services.billing import build_billing_config
from app.services.jobs import JobDeps, build_job_runner, recover_stale_jobs
from app.services.llm_budget import make_budget_guard
from app.storage.local import LocalArtifactStore
from app.wiring import build_model_gateway, build_tool_registry

logger = logging.getLogger("app.request")


class RequestContextMiddleware(BaseHTTPMiddleware):
    """request_id + 耗时 + 一条结构化访问日志。"""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception(
                "http.request.failed",
                extra={
                    "request_id": request_id,
                    "status": 500,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                },
            )
            raise
        duration_ms = round((time.perf_counter() - started) * 1000, 2)
        logger.info(
            "http.request",
            extra={
                "request_id": request_id,
                "status": response.status_code,
                "duration_ms": duration_ms,
                "check": request.url.path,
            },
        )
        response.headers["x-request-id"] = request_id
        route = request.scope.get("route")
        if getattr(route, "deprecated", False):
            response.headers["Deprecation"] = "true"
            response.headers["Sunset"] = "M2-B"
        return response


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()
    configure_logging(resolved.log_level)

    for key in unknown_env_keys():
        logger.warning("配置项未被识别，检查拼写：%s", key)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info("app.startup", extra={"status": resolved.app_env.value})
        try:
            recovered = recover_stale_jobs(app.state.session_factory)
            if recovered:
                logger.info("jobs.recovered_stale", extra={"count": recovered})
        except Exception as exc:
            logger.warning(
                "jobs.recover_failed",
                extra={"error": type(exc).__name__, "reason": str(exc)},
            )
        gc_stop = threading.Event()
        gc_thread: threading.Thread | None = None
        if resolved.artifact_gc_enabled:
            gc_thread = start_artifact_gc_worker(
                app.state.session_factory,
                app.state.artifact_store,
                retention_days=resolved.artifact_gc_retention_days,
                interval_seconds=resolved.artifact_gc_interval_seconds,
                stop_event=gc_stop,
            )
        try:
            yield
        finally:
            if gc_thread is not None:
                gc_stop.set()
                gc_thread.join(timeout=2.0)
            runner = getattr(app.state, "job_runner", None)
            if runner is not None:
                runner.shutdown()
            app.state.engine.dispose()
            logger.info("app.shutdown", extra={"status": resolved.app_env.value})

    app = FastAPI(
        title="论文规范工作台 API",
        description="把学校规范变成带证据的规则，把论文变成可审计的任务。",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = resolved
    app.state.engine = create_engine_from_settings(resolved)
    app.state.session_factory = make_session_factory(app.state.engine)
    app.state.tool_registry = build_tool_registry()
    app.state.artifact_store = LocalArtifactStore(resolved.artifact_root)
    app.state.billing_config = build_billing_config(resolved)
    app.state.model_gateway = build_model_gateway(
        resolved,
        SqlModelCallRecorder(app.state.session_factory, billing_config=app.state.billing_config),
    ).with_budget_guard(make_budget_guard(app.state.session_factory, resolved))

    # 异步作业：零 Redis 默认进程内线程执行器 + 持久化状态（M4-B）。
    app.state.job_runner = build_job_runner(resolved)
    app.state.job_deps = JobDeps(
        session_factory=app.state.session_factory,
        settings=resolved,
        storage=app.state.artifact_store,
        tool_registry=app.state.tool_registry,
        model_gateway=app.state.model_gateway,
    )

    app.add_middleware(
        RateLimitMiddleware,
        limiter=SlidingWindowRateLimiter(),
        enabled=resolved.rate_limiting_active,
    )
    app.add_middleware(
        AuthContextMiddleware,
        settings=resolved,
        session_factory=app.state.session_factory,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=resolved.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "content-type",
            "x-request-id",
            "authorization",
            "idempotency-key",
            "last-event-id",
        ],
        expose_headers=["x-request-id", "Retry-After"],
    )
    app.add_middleware(RequestContextMiddleware)
    install_error_handlers(app)

    app.include_router(health_router)
    app.include_router(tasks_router)
    app.include_router(artifacts_router)
    app.include_router(rules_router)
    app.include_router(relations_router)
    app.include_router(preview_router)
    app.include_router(suggestions_router)
    app.include_router(audit_export_router)
    app.include_router(exports_router)
    app.include_router(catalog_router)
    app.include_router(conversations_router)
    app.include_router(edits_router)
    app.include_router(analysis_router)
    app.include_router(issues_router)
    app.include_router(changesets_router)
    app.include_router(jobs_router)
    app.include_router(billing_router)
    app.include_router(drafts_router)
    app.include_router(structure_router)
    app.include_router(skills_router)
    app.include_router(diff_router)
    app.include_router(auth_router)
    app.include_router(wallet_router)

    @app.get("/", include_in_schema=False)
    def index() -> dict[str, str]:
        return {
            "name": "thesis-workbench",
            "version": __version__,
            "app_env": resolved.app_env.value,
            "docs": "/docs",
            "health": "/api/v1/health",
        }

    return app


app = create_app()
