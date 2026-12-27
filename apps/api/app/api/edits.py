"""修改提案接口（旧写端点统一委托 ChangeSetService，路径/DTO 保持兼容）。"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from app.agent.layout_fix import latest_base_artifact
from app.api.tasks import (
    ArtifactOut,
    ConfirmationOut,
    NullableUtcDateTime,
    SessionDep,
    UtcDateTime,
    artifact_out,
)
from app.domain.confirmation import ConfirmationKind
from app.domain.errors import ConflictError
from app.persistence.store import TaskStore
from app.services.changesets import LOCAL_ENVS, ChangeSetApplyResult, ChangeSetService

router = APIRouter(prefix="/api/v1", tags=["edits"])

EditStatus = Literal["pending", "accepted", "rejected", "applied"]


class EditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    paragraph_node_id: str
    locator: str
    operation: str
    original: str
    suggested: str
    reason: str
    status: str
    applied_artifact_id: str | None = None
    created_at: UtcDateTime
    decided_at: NullableUtcDateTime = None
    applied_at: NullableUtcDateTime = None


class EditListOut(BaseModel):
    task_id: str
    edits: list[EditOut]
    counts: dict[str, int]


class DecideEditIn(BaseModel):
    decision: Literal["accepted", "rejected"]


class ApplyEditsOut(BaseModel):
    task_id: str
    artifact: ArtifactOut
    changes: list[dict[str, Any]]
    applied_edit_ids: list[str]
    skipped: list[dict[str, Any]]
    reused: bool
    applied_locators: list[str] = Field(default_factory=list)


@router.get(
    "/tasks/{task_id}/edits",
    response_model=EditListOut,
    summary="任务下的修改提案（预览据此标红/标绿）",
)
def list_edits(
    task_id: str,
    session: SessionDep,
    status: Annotated[EditStatus | None, Query()] = None,
) -> EditListOut:
    store = TaskStore(session)
    store.require_task(task_id)
    rows = store.edits(task_id)
    counts = {"pending": 0, "accepted": 0, "rejected": 0, "applied": 0}
    for row in rows:
        counts[row.status] = counts.get(row.status, 0) + 1
    if status is not None:
        rows = [row for row in rows if row.status == status]
    return EditListOut(
        task_id=task_id,
        edits=[EditOut.model_validate(row) for row in rows],
        counts=counts,
    )


@router.post(
    "/edits/{edit_id}/decision",
    response_model=EditOut,
    summary="接受或拒绝一条修改提案",
)
def decide_edit(edit_id: str, payload: DecideEditIn, session: SessionDep) -> EditOut:
    store = TaskStore(session)
    row = store.decide_edit(edit_id, decision=payload.decision)
    session.commit()
    return EditOut.model_validate(row)


class AutoApplyIn(BaseModel):
    enabled: bool


class AutoApplyOut(BaseModel):
    task_id: str
    auto_apply_edits: bool
    actions: list[str]


def _service(request: Request, session: Any) -> ChangeSetService:
    return ChangeSetService(
        session,
        storage=request.app.state.artifact_store,
        settings=request.app.state.settings,
    )


def _local_mode(request: Request) -> bool:
    return request.app.state.settings.app_env.value in LOCAL_ENVS


def _apply_out(task_id: str, result: ChangeSetApplyResult) -> ApplyEditsOut:
    return ApplyEditsOut(
        task_id=task_id,
        artifact=artifact_out(result.artifact),
        changes=list(result.changes),
        applied_edit_ids=list(result.applied_edit_ids),
        skipped=list(result.skipped),
        reused=result.reused,
        applied_locators=[str(item.get("locator", "")) for item in result.changes],
    )


def _applied_edit_changeset(
    service: ChangeSetService, task_id: str, active_artifact_id: str | None
) -> str | None:
    for row in reversed(service.changesets(task_id)):
        if (
            row.kind == "edit"
            and row.status == "applied"
            and row.applied_artifact_id
            and row.applied_artifact_id == active_artifact_id
        ):
            return row.id
    return None


def _empty_edit_draft(
    service: ChangeSetService,
    store: TaskStore,
    task_id: str,
    *,
    title: str,
    summary: str,
) -> str:
    base = latest_base_artifact(store, task_id)
    row = service.create_draft(
        task_id,
        kind="edit",
        title=title,
        summary=summary,
        base_artifact_id=base.id if base else "",
        base_sha256=base.sha256 if base else "",
        items=[],
        source_refs={"source": "edit", "edit_ids": [], "skipped": []},
    )
    return row.id


@router.post(
    "/tasks/{task_id}/edits/apply",
    response_model=ApplyEditsOut,
    summary="把已接受的修改写到论文副本（原稿不动，幂等）",
    deprecated=True,
)
def apply_edits(task_id: str, request: Request, session: SessionDep) -> ApplyEditsOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    service = _service(request, session)
    accepted = [row for row in store.edits(task_id) if row.status == "accepted"]

    if not accepted:
        applied_id = _applied_edit_changeset(service, task_id, task.active_artifact_id)
        if applied_id is not None:
            result = service.apply(applied_id)
            return _apply_out(task_id, result)
        if _local_mode(request):
            raise ConflictError("没有已接受的修改提案", code="no_accepted_edits")
        authorized = service.authorized_changeset(task_id, kind="edit")
        if authorized is None:
            raise ConflictError(
                "应用修改提案需要先发起并批准 changeset_review 确认单",
                code="changeset_review_required",
                details={"changeset_id": None},
            )
        raise ConflictError("没有已接受的修改提案", code="no_accepted_edits")

    if _local_mode(request):
        changeset = service.create_edit_draft(task_id, title="批量应用修改提案")
        result = service.apply(
            changeset.id,
            allow_local_bypass=True,
            approval_code="changeset_review_required",
        )
    else:
        authorized = service.authorized_changeset(task_id, kind="edit")
        if authorized is None:
            raise ConflictError(
                "应用修改提案需要先发起并批准 changeset_review 确认单",
                code="changeset_review_required",
                details={"changeset_id": None},
            )
        result = service.apply(
            authorized.id,
            allow_local_bypass=False,
            approval_code="changeset_review_required",
        )
    session.commit()
    return _apply_out(task_id, result)


@router.post(
    "/tasks/{task_id}/edits/request-confirmation",
    response_model=ConfirmationOut,
    summary="为批量应用/自动应用修改发起 changeset_review 确认单",
    deprecated=True,
)
def request_edit_batch_confirmation(
    task_id: str, request: Request, session: SessionDep
) -> ConfirmationOut:
    store = TaskStore(session)
    store.require_task(task_id)
    service = _service(request, session)
    pending = next(
        (
            item
            for item in reversed(store.confirmations(task_id))
            if item.kind == ConfirmationKind.changeset_review.value
            and item.status == "pending"
            and (item.payload or {}).get("changeset_id")
        ),
        None,
    )
    if pending is not None:
        return ConfirmationOut.model_validate(pending)

    edits = store.edits(task_id)
    pending_edits = [row for row in edits if row.status == "pending"]
    accepted_edits = [row for row in edits if row.status == "accepted"]
    actionable = bool(pending_edits or accepted_edits)
    summary_text = (
        f"批准后允许把 {len(pending_edits) + len(accepted_edits)} 条修改批量写入论文副本；"
        "原稿不变，拒绝则不改动任何文件。"
    )
    if actionable:
        changeset = service.create_edit_draft(
            task_id,
            include_pending=True,
            title="确认批量应用修改提案",
            summary=summary_text,
        )
    else:
        changeset_id = _empty_edit_draft(
            service,
            store,
            task_id,
            title="确认批量应用修改提案",
            summary="当前没有待确认或已接受的修改；批准后可用于开启自动应用。",
        )
        changeset = service.get(changeset_id)
    confirmation = service.confirm(
        changeset.id,
        step_id="edits",
        title="确认批量应用修改提案",
        summary=summary_text,
        payload_extra={"pending": len(pending_edits), "accepted": len(accepted_edits)},
    )
    session.commit()
    return ConfirmationOut.model_validate(confirmation)


@router.post(
    "/tasks/{task_id}/edits/apply-pending",
    response_model=ApplyEditsOut,
    summary="一次性接受并应用所有待确认修改（不再逐条点）",
    deprecated=True,
)
def apply_pending_edits(task_id: str, request: Request, session: SessionDep) -> ApplyEditsOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    service = _service(request, session)
    edits = [row for row in store.edits(task_id) if row.status in {"pending", "accepted"}]
    if _local_mode(request):
        if not edits:
            applied_id = _applied_edit_changeset(service, task_id, task.active_artifact_id)
            if applied_id is not None:
                result = service.apply(applied_id)
                return _apply_out(task_id, result)
            raise ConflictError("没有待应用的修改提案", code="no_accepted_edits")
        changeset = service.create_edit_draft(
            task_id,
            include_pending=True,
            title="批量应用待确认修改",
        )
        result = service.apply(changeset.id, allow_local_bypass=True)
    else:
        authorized = service.authorized_changeset(task_id, kind="edit")
        if authorized is None:
            raise ConflictError(
                "应用待确认修改需要先发起并批准 changeset_review 确认单",
                code="changeset_review_required",
                details={"changeset_id": None},
            )
        accepted_items = [
            item for item in service.items(authorized.id) if item.status == "accepted"
        ]
        if not accepted_items:
            service.consume_authorization(authorized.id)
            session.commit()
            raise ConflictError("没有待应用的修改提案", code="no_accepted_edits")
        result = service.apply(
            authorized.id,
            allow_local_bypass=False,
            approval_code="changeset_review_required",
        )
    session.commit()
    return _apply_out(task_id, result)


@router.post(
    "/tasks/{task_id}/auto-apply",
    response_model=AutoApplyOut,
    summary="开关：AI 提出的修改是否在同一轮直接写入副本",
)
def set_auto_apply(
    task_id: str, payload: AutoApplyIn, request: Request, session: SessionDep
) -> AutoApplyOut:
    store = TaskStore(session)
    task = store.require_task(task_id)
    service = _service(request, session)
    actions: list[str] = []

    if not payload.enabled:
        task.auto_apply_edits = False
        store.touch(task)
        session.commit()
        return AutoApplyOut(task_id=task_id, auto_apply_edits=False, actions=actions)

    if _local_mode(request):
        task.auto_apply_edits = True
        store.touch(task)
        for row in store.edits(task_id):
            if row.status == "pending":
                store.decide_edit(row.id, decision="accepted")
        session.flush()
        if any(row.status == "accepted" for row in store.edits(task_id)):
            changeset = service.create_edit_draft(task_id, title="自动应用修改提案")
            result = service.apply(changeset.id, allow_local_bypass=True)
            actions.append(f"已自动应用 {len(result.applied_edit_ids)} 条待确认修改")
        session.commit()
        return AutoApplyOut(
            task_id=task_id, auto_apply_edits=task.auto_apply_edits, actions=actions
        )

    # 非 local/test：必须先有用户批准的 changeset_review；任何被拒路径都不能改 task 属性。
    authorized = service.authorized_changeset(task_id, kind="edit")
    if authorized is not None:
        accepted_items = [
            item for item in service.items(authorized.id) if item.status == "accepted"
        ]
        if accepted_items:
            result = service.apply(
                authorized.id,
                allow_local_bypass=False,
                approval_code="changeset_review_required",
            )
            actions.append(f"已自动应用 {len(result.applied_edit_ids)} 条待确认修改")
        else:
            service.consume_authorization(authorized.id)
        task.auto_apply_edits = True
        store.touch(task)
        session.commit()
        return AutoApplyOut(
            task_id=task_id, auto_apply_edits=task.auto_apply_edits, actions=actions
        )

    edits = [row for row in store.edits(task_id) if row.status in {"pending", "accepted"}]
    if edits:
        changeset = service.create_edit_draft(
            task_id,
            include_pending=True,
            title="确认开启自动应用",
            summary="批准后将自动应用已接受及待确认的修改提案，并开启后续自动应用。",
        )
        changeset_row = changeset
    else:
        changeset_id = _empty_edit_draft(
            service,
            store,
            task_id,
            title="确认开启自动应用",
            summary="批准后将开启后续修改提案的自动应用。",
        )
        changeset_row = service.get(changeset_id)
    confirmation = service.confirm(
        changeset_row.id,
        step_id="edits",
        title="确认开启自动应用",
        summary="批准后将通过统一 ChangeSet 应用修改并开启后续自动应用。",
    )
    # 被拒绝的路径需要留下审计记录与待确认单，因此显式提交后再返回 409。
    session.commit()
    raise ConflictError(
        "开启自动应用需要先由用户批准 changeset_review 确认单",
        code="changeset_review_required",
        details={
            "changeset_id": changeset_row.id,
            "confirmation_id": confirmation.id,
        },
    )


def apply_task_edits(store: TaskStore, request: Request, session: Any, task_id: str) -> Any:
    """兼容旧内部调用：通过 ChangeSetService 应用已接受修改。"""
    service = _service(request, session)
    task = store.require_task(task_id)
    accepted = [row for row in store.edits(task_id) if row.status == "accepted"]
    if not accepted:
        applied_id = _applied_edit_changeset(service, task_id, task.active_artifact_id)
        if applied_id is not None:
            return service.apply(applied_id)
        raise ConflictError("没有已接受的修改提案", code="no_accepted_edits")
    changeset = service.create_edit_draft(task_id, title="批量应用修改提案")
    return service.apply(
        changeset.id,
        allow_local_bypass=_local_mode(request),
        approval_code="changeset_review_required",
    )


__all__ = ["router"]
