"""异步作业 API（M4-B）：提交、查询、取消。

作业作为独立 ``/jobs`` 增量能力引入，既有同步端点完全不受影响。
提交返回 ``202 Accepted`` + ``JobOut``；进度经任务 SSE（job.* 事件）实时流出。
"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field

from app.api.tasks import NullableUtcDateTime, SessionDep, UtcDateTime
from app.models.agent import BackgroundJobRow
from app.services.jobs import JobDeps, JobService

router = APIRouter(prefix="/api/v1", tags=["jobs"])

JobKindLiteral = Literal[
    "audit", "changeset_apply", "changeset_render", "suggestions_generate", "export_build"
]
JobStatusLiteral = Literal[
    "queued", "running", "awaiting_review", "succeeded", "failed", "cancelled"
]


class CreateJobIn(BaseModel):
    kind: JobKindLiteral
    payload: dict[str, Any] = Field(default_factory=dict)


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    kind: str
    status: JobStatusLiteral
    progress: int
    stage: str
    message: str
    payload: dict[str, Any]
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    cancel_requested: bool
    created_at: UtcDateTime
    started_at: NullableUtcDateTime = None
    finished_at: NullableUtcDateTime = None


def _deps(request: Request) -> JobDeps:
    return request.app.state.job_deps


def _out(row: BackgroundJobRow) -> JobOut:
    return JobOut.model_validate(row)


@router.post(
    "/tasks/{task_id}/jobs",
    response_model=JobOut,
    status_code=202,
    summary="提交异步作业（202 Accepted；进度经任务 SSE 实时流出）",
)
def create_job(task_id: str, payload: CreateJobIn, request: Request, session: SessionDep) -> JobOut:
    service = JobService(session)
    row = service.create(task_id, payload.kind, payload.payload)
    session.commit()
    # 先持久化 queued 再投递执行器，保证工作线程能读到作业。
    request.app.state.job_runner.submit(row.id, _deps(request), kind=row.kind)
    session.refresh(row)
    return _out(row)


@router.get(
    "/tasks/{task_id}/jobs",
    response_model=list[JobOut],
    summary="列出任务下的异步作业",
)
def list_jobs(task_id: str, session: SessionDep) -> list[JobOut]:
    service = JobService(session)
    service.store.require_task(task_id)
    return [_out(row) for row in service.list_for_task(task_id)]


@router.get("/jobs/{job_id}", response_model=JobOut, summary="查询单个异步作业")
def get_job(job_id: str, session: SessionDep) -> JobOut:
    return _out(JobService(session).get(job_id))


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=JobOut,
    summary="请求取消作业（协作式：queued 立即取消，running 在阶段边界生效）",
)
def cancel_job(job_id: str, session: SessionDep) -> JobOut:
    service = JobService(session)
    row = service.request_cancel(job_id)
    session.commit()
    session.refresh(row)
    return _out(row)


__all__ = ["router"]
