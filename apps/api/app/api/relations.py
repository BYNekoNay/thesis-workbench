"""图表/公式/引用关系接口（只读分析，不产生 Artifact）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.api.tasks import SessionDep
from app.persistence.artifacts import load_active_ir
from app.persistence.store import TaskStore
from document_ir.relations import build_relations

router = APIRouter(prefix="/api/v1", tags=["relations"])


class RelationsOut(BaseModel):
    task_id: str
    counts: dict[str, int]
    objects: list[dict[str, Any]]
    captions: list[dict[str, Any]]
    citations: list[dict[str, Any]]
    reference_markers: list[int]
    reference_entries: list[int]
    issues: list[dict[str, Any]]
    checksum: str


@router.post(
    "/tasks/{task_id}/relations", response_model=RelationsOut, summary="图表/公式/引用关系图"
)
def build_task_relations(task_id: str, request: Request, session: SessionDep) -> RelationsOut:
    store = TaskStore(session)
    store.require_task(task_id)
    report = build_relations(load_active_ir(session, task_id, request.app.state.artifact_store))
    return RelationsOut(task_id=task_id, **report.to_dict())


__all__ = ["router"]
