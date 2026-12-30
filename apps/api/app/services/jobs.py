"""持久化异步作业引擎与实时进度流（M4-B）。

设计目标：
- **零 Redis 开箱即用**：默认 ``LocalThreadJobRunner`` 用进程内线程池执行作业，
  作业状态持久化在 ``background_jobs`` 表（SQLite/PostgreSQL），进程重启仍可查询。
  配置 ``TSW_REDIS_URL`` 时预留可插拔扩展点（见 ``build_job_runner``）。
- **复用既有 SSE**：进度与终态同步写入 ``events`` 表（job.progress / job.completed /
  job.failed / job.cancelled），任务级 ``GET /tasks/{id}/events`` 轮询 events 表，
  因此 job.* 事件自动经现成 SSE 通道流出，无需新建流。
- **协作式取消**：``JobContext.is_cancelled()`` 读 ``cancel_requested``，执行器在阶段
  边界主动检查； queued 作业在启动前即被取消。
- **succeeded vs awaiting_review**：local/test 自动完成记 succeeded；非 local/test
  触发 changeset_review_required 时记 awaiting_review，等待人工审批。

既有同步端点完全不受影响：异步作业是独立 ``/jobs`` 增量能力。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import AppEnv, Settings
from app.domain.errors import ConflictError, DomainError
from app.domain.events import Actor, EventType, PendingEvent
from app.models.agent import BackgroundJobRow, TaskRow
from app.persistence.store import TaskStore, new_id, utcnow
from app.storage.local import LocalArtifactStore

logger = logging.getLogger("app.jobs")

LOCAL_ENVS = {AppEnv.local.value, AppEnv.test.value}


class JobKind(StrEnum):
    audit = "audit"
    changeset_apply = "changeset_apply"
    changeset_render = "changeset_render"
    suggestions_generate = "suggestions_generate"
    export_build = "export_build"


class JobStatus(StrEnum):
    queued = "queued"
    running = "running"
    awaiting_review = "awaiting_review"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


TERMINAL_STATUSES = {
    JobStatus.awaiting_review.value,
    JobStatus.succeeded.value,
    JobStatus.failed.value,
    JobStatus.cancelled.value,
}

# LibreOffice 渲染类重作业：走独立执行池 + 独立并发信号量（默认 1），
# 不占用 audit/apply 的主线程池，也不会并发跑多个 soffice 互相拖垮。
RENDER_JOB_KINDS = frozenset({JobKind.changeset_render.value})


class JobAwaitingReview(Exception):
    """执行器声明：作业已执行到需人工审批的边界（非 local/test）。"""

    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__("awaiting_review")
        self.result = result


class JobCancelled(Exception):
    """执行器协作式取消信号。"""


@dataclass(frozen=True, slots=True)
class JobDeps:
    """执行器共享依赖（应用装配时注入）。"""

    session_factory: sessionmaker[Session]
    settings: Settings
    storage: LocalArtifactStore
    tool_registry: Any
    model_gateway: Any


class JobContext:
    """交给执行器的进度/取消手柄；每次写入都独立提交，保证 SSE 能实时读到。"""

    def __init__(self, job_id: str, task_id: str, deps: JobDeps) -> None:
        self.job_id = job_id
        self.task_id = task_id
        self._deps = deps

    def is_cancelled(self) -> bool:
        with self._deps.session_factory() as session:
            row = session.get(BackgroundJobRow, self.job_id)
            return bool(row is not None and row.cancel_requested)

    def check_cancelled(self) -> None:
        if self.is_cancelled():
            raise JobCancelled

    def report(self, progress: int, stage: str, message: str = "") -> None:
        progress = max(0, min(100, int(progress)))
        with self._deps.session_factory() as session:
            row = session.get(BackgroundJobRow, self.job_id)
            if row is None:
                return
            row.progress = progress
            row.stage = stage
            row.message = message
            store = TaskStore(session)
            store.append_event(
                self.task_id,
                PendingEvent(
                    type=EventType.job_progress,
                    payload={
                        "job_id": self.job_id,
                        "kind": row.kind,
                        "status": row.status,
                        "progress": progress,
                        "stage": stage,
                        "message": message,
                    },
                    actor=Actor.system,
                ),
            )
            session.commit()


# ---------------------------------------------------------------- 执行器


def _exec_audit(
    ctx: JobContext, deps: JobDeps, task_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    from app.persistence.artifacts import load_active_ir
    from rule_engine import PackStatus, RulePack, audit_document

    ctx.report(10, "loading", "加载规则包与论文")
    with deps.session_factory() as session:
        store = TaskStore(session)
        store.require_task(task_id)
        pack_row = store.current_rule_pack(task_id)
        if pack_row is None:
            raise ConflictError("该任务还没有规则包", code="no_rule_pack")
        pack = RulePack.from_dict(pack_row.content)
        if pack.status is not PackStatus.confirmed:
            raise ConflictError("规则包尚未确认", code="rule_pack_not_confirmed")
        ir = load_active_ir(session, task_id, deps.storage)
    ctx.check_cancelled()
    ctx.report(50, "auditing", "正在审计文档")
    report = audit_document(ir, pack)
    ctx.report(90, "summarizing", "汇总审计结果")
    return {"report": report.to_dict(), "counts": report.counts, "checksum": report.checksum}


def _exec_changeset_apply(
    ctx: JobContext, deps: JobDeps, task_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    from app.services.changesets import ChangeSetService

    changeset_id = str(payload.get("changeset_id") or "")
    if not changeset_id:
        raise ConflictError("缺少 changeset_id", code="changeset_id_required")
    ctx.report(10, "preparing", "准备应用变更集")
    with deps.session_factory() as session:
        service = ChangeSetService(
            session, storage=deps.storage, settings=deps.settings, store=TaskStore(session)
        )
        ctx.check_cancelled()
        ctx.report(40, "applying", "正在应用变更到副本")
        try:
            result = service.apply(changeset_id)
        except ConflictError as exc:
            if exc.code == "changeset_review_required":
                # 非 local/test：生成审批确认单，作业进入 awaiting_review 等待人工批准。
                confirmation = service.confirm(changeset_id)
                session.commit()
                raise JobAwaitingReview(
                    {
                        "changeset_id": changeset_id,
                        "confirmation_id": confirmation.id,
                        "reason": "changeset_review_required",
                    }
                ) from exc
            raise
        session.commit()
        ctx.report(90, "finalizing", "应用完成")
        return {
            "changeset_id": changeset_id,
            "artifact_id": result.artifact.id,
            "applied_item_ids": result.applied_item_ids,
            "applied_edit_ids": result.applied_edit_ids,
            "applied_suggestion_ids": result.applied_suggestion_ids,
            "reused": result.reused,
            "change_count": len(result.changes),
        }


def _exec_changeset_render(
    ctx: JobContext, deps: JobDeps, task_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    from app.services.changesets import ChangeSetService

    changeset_id = str(payload.get("changeset_id") or "")
    if not changeset_id:
        raise ConflictError("缺少 changeset_id", code="changeset_id_required")
    ctx.report(20, "rendering", "正在渲染 PDF")
    with deps.session_factory() as session:
        service = ChangeSetService(
            session, storage=deps.storage, settings=deps.settings, store=TaskStore(session)
        )
        ctx.check_cancelled()
        artifact, pages = service.render(changeset_id)
        session.commit()
        ctx.report(90, "finalizing", "渲染完成")
        return {"changeset_id": changeset_id, "artifact_id": artifact.id, "pages": pages}


def _exec_suggestions_generate(
    ctx: JobContext, deps: JobDeps, task_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    from app.agent.guards import EXTERNAL_SEND_APPROVAL, require_approval
    from app.agent.suggestion_flow import generate_suggestions
    from app.persistence.artifacts import load_active_ir

    ctx.report(10, "preparing", "准备润色范围")
    local = deps.settings.app_env.value in LOCAL_ENVS
    with deps.session_factory() as session:
        store = TaskStore(session)
        store.require_task(task_id)
        if not local:
            require_approval(store, task_id, EXTERNAL_SEND_APPROVAL)
            session.commit()
        ir = load_active_ir(session, task_id, deps.storage)
        ctx.check_cancelled()
        ctx.report(40, "generating", "正在生成润色建议")
        batch = generate_suggestions(
            gateway=deps.model_gateway,
            registry=deps.tool_registry,
            store=store,
            task_id=task_id,
            ir=ir,
            max_paragraphs=int(payload.get("max_paragraphs", 5)),
            min_chars=int(payload.get("min_chars", 20)),
        )
        session.commit()
        ctx.report(90, "finalizing", "建议已生成")
        return {
            "suggestion_ids": [row.id for row in batch.saved],
            "pending": batch.pending,
            "needs_review": batch.needs_review,
        }


def _exec_export_build(
    ctx: JobContext, deps: JobDeps, task_id: str, payload: dict[str, Any]
) -> dict[str, Any]:
    from app.agent.guards import EXPORT_APPROVAL, require_approval
    from app.api.audit_export import build_audit_export
    from app.api.exports import _build_bundle, _preview

    include_pdf = bool(payload.get("include_pdf", False))
    acknowledged_risks = bool(payload.get("acknowledged_risks", False))
    local = deps.settings.app_env.value in LOCAL_ENVS
    ctx.report(10, "preparing", "准备导出包")
    with deps.session_factory() as session:
        store = TaskStore(session)
        task = store.require_task(task_id)
        if not local:
            require_approval(
                store,
                task_id,
                EXPORT_APPROVAL,
                match=lambda row: (
                    bool((row.payload or {}).get("include_pdf", False)) == include_pdf
                ),
            )
            session.commit()
        audit = build_audit_export(session, task_id, storage=deps.storage)
        preview = _preview(store, task, audit, session=session, storage=deps.storage)
        if preview.requires_acknowledgement and not acknowledged_risks:
            raise ConflictError(
                "导出包包含未确认节点或 P0/P1 风险，请显式确认 acknowledged_risks=true",
                code="export_acknowledgement_required",
            )
        ctx.check_cancelled()
        ctx.report(50, "building", "正在构建导出包")
        result = _build_bundle(
            store=store,
            session=session,
            task=task,
            audit=audit,
            include_pdf=include_pdf,
            acknowledged_risks=acknowledged_risks,
            storage=deps.storage,
            max_bytes=int(deps.settings.max_upload_mb) * 1024 * 1024,
        )
        session.commit()
        ctx.report(90, "finalizing", "导出包已生成")
        return result.model_dump(mode="json")


EXECUTORS: dict[str, Callable[[JobContext, JobDeps, str, dict[str, Any]], dict[str, Any]]] = {
    JobKind.audit.value: _exec_audit,
    JobKind.changeset_apply.value: _exec_changeset_apply,
    JobKind.changeset_render.value: _exec_changeset_render,
    JobKind.suggestions_generate.value: _exec_suggestions_generate,
    JobKind.export_build.value: _exec_export_build,
}


# ---------------------------------------------------------------- 执行器抽象与默认实现


class JobRunner:
    """作业执行器抽象。默认进程内线程实现；Redis 等可插拔扩展实现同一接口。"""

    name: str = "abstract"

    def submit(
        self, job_id: str, deps: JobDeps, *, kind: str | None = None
    ) -> None:  # pragma: no cover - 接口
        raise NotImplementedError

    def render_slot(self) -> AbstractContextManager[None]:
        """渲染类重作业的并发名额；默认不限制，LocalThreadJobRunner 用独立信号量。"""
        return nullcontext()

    def shutdown(self) -> None:  # pragma: no cover - 接口
        raise NotImplementedError


def _finalize(
    deps: JobDeps,
    job_id: str,
    task_id: str,
    *,
    status: JobStatus,
    result: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    progress: int | None = None,
    stage: str = "",
    message: str = "",
) -> None:
    event_type = {
        JobStatus.succeeded: EventType.job_completed,
        JobStatus.awaiting_review: EventType.job_completed,
        JobStatus.failed: EventType.job_failed,
        JobStatus.cancelled: EventType.job_cancelled,
    }[status]
    with deps.session_factory() as session:
        row = session.get(BackgroundJobRow, job_id)
        if row is None:
            return
        row.status = status.value
        row.finished_at = utcnow()
        if result is not None:
            row.result = result
        if error is not None:
            row.error = error
        if progress is not None:
            row.progress = max(0, min(100, progress))
        if stage:
            row.stage = stage
        if message:
            row.message = message
        store = TaskStore(session)
        store.append_event(
            task_id,
            PendingEvent(
                type=event_type,
                payload={
                    "job_id": job_id,
                    "kind": row.kind,
                    "status": status.value,
                    "progress": row.progress,
                    "stage": row.stage,
                    "message": row.message,
                    "result": result,
                    "error": error,
                },
                actor=Actor.system,
            ),
        )
        session.commit()


def _run_job(
    job_id: str, deps: JobDeps, render_slots: threading.BoundedSemaphore | None = None
) -> None:
    """线程池工作函数：推进一个作业从 queued 到终态。"""
    with deps.session_factory() as session:
        row = session.get(BackgroundJobRow, job_id)
        if row is None or row.status != JobStatus.queued.value:
            return
        task_id = row.task_id
        kind = row.kind
        payload = dict(row.payload or {})
        if row.cancel_requested:
            row.status = JobStatus.cancelled.value
            row.finished_at = utcnow()
            session.commit()
            _emit_cancelled(deps, job_id, task_id, kind)
            return
        row.status = JobStatus.running.value
        row.started_at = utcnow()
        row.stage = "starting"
        session.commit()

    ctx = JobContext(job_id, task_id, deps)
    ctx.report(0, "starting", "作业开始执行")
    executor = EXECUTORS.get(kind)
    if executor is None:
        _finalize(
            deps,
            job_id,
            task_id,
            status=JobStatus.failed,
            error={"code": "unknown_job_kind", "message": f"未知作业类型：{kind}", "details": {}},
            stage="failed",
        )
        return
    try:
        if render_slots is not None and kind in RENDER_JOB_KINDS:
            with render_slots:
                ctx.check_cancelled()
                result = executor(ctx, deps, task_id, payload)
        else:
            result = executor(ctx, deps, task_id, payload)
    except JobAwaitingReview as exc:
        _finalize(
            deps,
            job_id,
            task_id,
            status=JobStatus.awaiting_review,
            result=exc.result,
            progress=100,
            stage="awaiting_review",
            message="等待人工审批",
        )
    except JobCancelled:
        _finalize(
            deps, job_id, task_id, status=JobStatus.cancelled, stage="cancelled", message="已取消"
        )
    except DomainError as exc:
        _finalize(
            deps,
            job_id,
            task_id,
            status=JobStatus.failed,
            error={"code": exc.code, "message": exc.message, "details": exc.details},
            stage="failed",
            message=exc.message,
        )
    except Exception as exc:
        logger.exception("job.failed", extra={"check": kind})
        _finalize(
            deps,
            job_id,
            task_id,
            status=JobStatus.failed,
            error={"code": "job_failed", "message": f"{type(exc).__name__}: {exc}", "details": {}},
            stage="failed",
        )
    else:
        _finalize(
            deps,
            job_id,
            task_id,
            status=JobStatus.succeeded,
            result=result,
            progress=100,
            stage="succeeded",
            message="已完成",
        )


def _emit_cancelled(deps: JobDeps, job_id: str, task_id: str, kind: str) -> None:
    with deps.session_factory() as session:
        store = TaskStore(session)
        store.append_event(
            task_id,
            PendingEvent(
                type=EventType.job_cancelled,
                payload={"job_id": job_id, "kind": kind, "status": JobStatus.cancelled.value},
                actor=Actor.system,
            ),
        )
        session.commit()


class LocalThreadJobRunner(JobRunner):
    """零依赖默认执行器：进程内线程池 + SQLite/PostgreSQL 持久化状态。

    ``audit`` / ``apply`` 等轻量作业跑主线程池（``max_workers``）；LibreOffice 渲染类
    重作业（``RENDER_JOB_KINDS``）跑独立渲染线程池，并受独立信号量
    ``render_max_concurrency``（默认 1）约束。同步视觉对比接口通过 ``render_slot()``
    共用同一信号量，防止同步渲染绕过并发上限。
    """

    name = "local-thread"

    def __init__(self, max_workers: int = 4, *, render_max_concurrency: int = 1) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, max_workers), thread_name_prefix="tsw-job"
        )
        self.render_max_concurrency = max(1, render_max_concurrency)
        self._render_executor = ThreadPoolExecutor(
            max_workers=self.render_max_concurrency, thread_name_prefix="tsw-render"
        )
        self._render_slots = threading.BoundedSemaphore(self.render_max_concurrency)
        self._lock = threading.Lock()
        self._closed = False

    @contextmanager
    def _render_slot_cm(self) -> Iterator[None]:
        with self._render_slots:
            yield

    def render_slot(self) -> AbstractContextManager[None]:
        return self._render_slot_cm()

    def _kind_of(self, job_id: str, deps: JobDeps, kind: str | None) -> str:
        if kind is not None:
            return kind
        with deps.session_factory() as session:
            row = session.get(BackgroundJobRow, job_id)
            return row.kind if row is not None else ""

    def submit(self, job_id: str, deps: JobDeps, *, kind: str | None = None) -> None:
        resolved_kind = self._kind_of(job_id, deps, kind)
        with self._lock:
            if self._closed:
                raise RuntimeError("作业执行器已关闭")
            if resolved_kind in RENDER_JOB_KINDS:
                self._render_executor.submit(_run_job, job_id, deps, self._render_slots)
            else:
                self._executor.submit(_run_job, job_id, deps, None)

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
        self._render_executor.shutdown(wait=False, cancel_futures=True)


def build_job_runner(settings: Settings) -> JobRunner:
    """按配置选择执行器。

    默认 ``LocalThreadJobRunner``（零 Redis）。``TSW_REDIS_URL`` 是预留的可插拔扩展点：
    未来接入 Redis 队列时在此返回对应实现，调用方与路由无需改动。当前即便配置了
    Redis，也仍使用进程内执行器（扩展尚未落地），并在 probe 中如实标注。
    """
    return LocalThreadJobRunner(
        max_workers=settings.job_max_workers,
        render_max_concurrency=settings.max_render_concurrency,
    )


def recover_stale_jobs(session_factory: sessionmaker[Session]) -> int:
    """启动时回收上一次进程遗留的 queued/running 僵尸作业。

    返回被回收的作业数量。数据库不可达/尚未建表时由调用方捕获异常并不阻断启动。
    """
    now = utcnow()
    message = "服务重启导致任务中断，请重新发起"
    with session_factory() as session:
        rows = list(
            session.execute(
                select(BackgroundJobRow).where(
                    BackgroundJobRow.status.in_((JobStatus.queued.value, JobStatus.running.value))
                )
            ).scalars()
        )
        if not rows:
            return 0
        store = TaskStore(session)
        for row in rows:
            row.status = JobStatus.failed.value
            row.stage = "failed"
            row.message = message
            row.error = {
                "code": "server_restarted",
                "message": message,
                "details": {},
            }
            row.finished_at = now
            if session.get(TaskRow, row.task_id) is not None:
                store.append_event(
                    row.task_id,
                    PendingEvent(
                        type=EventType.job_failed,
                        payload={
                            "job_id": row.id,
                            "kind": row.kind,
                            "status": JobStatus.failed.value,
                            "error_code": "server_restarted",
                            "error_message": message,
                        },
                        actor=Actor.system,
                    ),
                )
        session.commit()
        return len(rows)


# ---------------------------------------------------------------- 作业 CRUD（请求事务内）


class JobService:
    """在请求会话内创建/查询/取消作业；实际执行交给 JobRunner。"""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.store = TaskStore(session)

    def create(self, task_id: str, kind: str, payload: dict[str, Any] | None) -> BackgroundJobRow:
        self.store.require_task(task_id)
        if kind not in EXECUTORS:
            raise ConflictError(f"不支持的作业类型：{kind}", code="unknown_job_kind")
        row = BackgroundJobRow(
            id=new_id("job"),
            task_id=task_id,
            kind=kind,
            status=JobStatus.queued.value,
            progress=0,
            stage="queued",
            message="已排队",
            payload=payload or {},
            created_at=utcnow(),
        )
        self.session.add(row)
        self.session.flush()
        return row

    def list_for_task(self, task_id: str) -> list[BackgroundJobRow]:
        statement = (
            select(BackgroundJobRow)
            .where(BackgroundJobRow.task_id == task_id)
            .order_by(BackgroundJobRow.created_at, BackgroundJobRow.id)
        )
        return list(self.session.execute(statement).scalars())

    def get(self, job_id: str) -> BackgroundJobRow:
        row = self.session.get(BackgroundJobRow, job_id)
        if row is None:
            from app.domain.errors import NotFoundError

            raise NotFoundError("作业", job_id)
        # 跨用户访问按任务归属校验，越权统一 404 防探测（M6-A）。
        self.store.require_task(row.task_id)
        return row

    def request_cancel(self, job_id: str) -> BackgroundJobRow:
        row = self.get(job_id)
        if row.status in TERMINAL_STATUSES:
            raise ConflictError(
                f"作业已处于终态 {row.status}，无法取消", code="job_not_cancellable"
            )
        row.cancel_requested = True
        if row.status == JobStatus.queued.value:
            # 尚未启动：直接落终态，工作线程启动前也会再检查一次。
            row.status = JobStatus.cancelled.value
            row.finished_at = utcnow()
            row.stage = "cancelled"
            row.message = "已取消"
            self.store.append_event(
                row.task_id,
                PendingEvent(
                    type=EventType.job_cancelled,
                    payload={
                        "job_id": row.id,
                        "kind": row.kind,
                        "status": JobStatus.cancelled.value,
                    },
                    actor=Actor.user,
                ),
            )
        self.session.flush()
        return row


__all__ = [
    "EXECUTORS",
    "RENDER_JOB_KINDS",
    "TERMINAL_STATUSES",
    "JobAwaitingReview",
    "JobCancelled",
    "JobContext",
    "JobDeps",
    "JobKind",
    "JobRunner",
    "JobService",
    "JobStatus",
    "LocalThreadJobRunner",
    "build_job_runner",
]
