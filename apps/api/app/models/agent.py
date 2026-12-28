"""ORM 模型：任务运行期（Task / Step / Artifact / Confirmation / Event / Idempotency）。

约定：
- 所有时间是 UTC；SQLite 不保存时区，读回时按 naive 处理，展示层统一补 Z。
- 复合唯一约束承担幂等性（同一 task 的 step seq、artifact name、event seq），
  这样即使上游重试也不会写出第二条记录。
- payload / content 用 JSON 列存结构化数据；文件型 Artifact 在 U-004 引入。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class TaskRow(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    # 个人归属（M5-A）：默认单机本用户；org_id 为未来机构/团队扩展预留。
    owner_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="local-user", server_default="local-user", index=True
    )
    org_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    current_step_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    pause_reason: Mapped[str | None] = mapped_column(String(200), nullable=True)
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 上传到本任务的文件 Artifact ID 列表；解析步骤据此决定解析哪些文件。
    source_artifact_ids: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    # 当前生效的规则包（U-005）。
    rule_pack_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    rule_pack_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 当前生效的派生稿（版本回退）：后续修复、预览、导出都基于它。
    active_artifact_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    # 是否把润色建议纳入步骤流（默认 false：不自动把正文发给模型）。
    content_review: Mapped[bool] = mapped_column(default=False, nullable=False)
    # 对话式修改是否自动应用：默认关闭，先生成提案等逐条/批量确认；
    # 开启后授权批准写入类工具时会把新提案直接写入派生副本。
    auto_apply_edits: Mapped[bool] = mapped_column(default=False, nullable=False)
    # 单任务 LLM 预算上限；为空时回落到全局默认配置（M4-B）。
    max_llm_calls: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_llm_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class StepRow(Base):
    __tablename__ = "steps"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    output: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (UniqueConstraint("task_id", "seq", name="uq_steps_task_seq"),)


class ArtifactRow(Base):
    __tablename__ = "artifacts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    confirmed: Mapped[bool] = mapped_column(default=False, nullable=False)
    # 文件型 Artifact（U-004）：role/filename/storage_path/media_type/origin。
    role: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # 派生稿谱系：新版本指向它的直接来源。原稿为 None。
    parent_artifact_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    media_type: Mapped[str | None] = mapped_column(String(120), nullable=True)
    storage_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    origin: Mapped[str] = mapped_column(String(20), nullable=False, default="inline")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (UniqueConstraint("task_id", "name", name="uq_artifacts_task_name"),)


class ConfirmationRow(Base):
    __tablename__ = "confirmations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    step_id: Mapped[str] = mapped_column(String(40), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    items: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    # 确认单的上下文（如导出范围预览）与副作用结果（如导出的 Artifact）。
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(80), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # 授权单被"用掉"的时刻。单独一列而不是塞进 result：JSON 列把 None 存成
    # 字符串 'null'，`result IS NULL` 永远匹配不到，条件更新会静默失效。
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


Index("ix_confirmations_task_status", ConfirmationRow.task_id, ConfirmationRow.status)


class EventRow(Base):
    __tablename__ = "events"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(48), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    actor: Mapped[str] = mapped_column(String(16), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    __table_args__ = (UniqueConstraint("task_id", "seq", name="uq_events_task_seq"),)


class IdempotencyRow(Base):
    __tablename__ = "idempotency_records"

    key: Mapped[str] = mapped_column(String(240), primary_key=True)
    scope: Mapped[str] = mapped_column(String(60), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status_code: Mapped[int] = mapped_column(Integer, nullable=False)
    response: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ModelCallRow(Base):
    """一次逻辑模型调用的审计记录。

    只存哈希与长度：正文、Key、完整提示词都不入库、不进日志（R-013）。
    """

    __tablename__ = "model_calls"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="local-user", server_default="local-user", index=True
    )
    org_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    task_id: Mapped[str | None] = mapped_column(String(40), nullable=True, index=True)
    step_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    provider: Mapped[str] = mapped_column(String(60), nullable=False)
    model: Mapped[str] = mapped_column(String(120), nullable=False)
    model_version: Mapped[str | None] = mapped_column(String(120), nullable=True)
    prompt_template: Mapped[str] = mapped_column(String(120), nullable=False)
    purpose: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    error_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, nullable=False)
    prompt_chars: Mapped[int] = mapped_column(Integer, nullable=False)
    response_chars: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    response_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    destination: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RulePackRow(Base):
    """版本化规则包。同一 pack_id 的多行构成版本历史，旧版本永不覆盖。"""

    __tablename__ = "rule_packs"

    pack_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    task_id: Mapped[str | None] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    content: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    parent_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SuggestionRow(Base):
    """段落润色建议。建议本身不可变，只改 status（pending/needs_review/accepted/rejected）。"""

    __tablename__ = "suggestions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    paragraph_node_id: Mapped[str] = mapped_column(String(40), nullable=False)
    locator: Mapped[str] = mapped_column(String(200), nullable=False)
    original: Mapped[str] = mapped_column(Text, nullable=False)
    suggested: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    risk: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    violations: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    diff: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False)
    model_provider: Mapped[str | None] = mapped_column(String(60), nullable=True)
    model_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EditRow(Base):
    """对话式 Agent 提出的逐条修改提案（标红 → 确认 → 应用到副本 → 标绿）。

    与 ``suggestions`` 的区别：建议是"模型改写整段文字"，修改是"按 locator 精确替换
    一段文字（含空标题补文字、题注改编号）"。行本身不可变，只改 status。
    """

    __tablename__ = "edits"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    paragraph_node_id: Mapped[str] = mapped_column(String(40), nullable=False)
    locator: Mapped[str] = mapped_column(String(200), nullable=False)
    # replace：把段落文字换成 suggested；delete：删除该段落（suggested 为空串）。
    operation: Mapped[str] = mapped_column(String(16), nullable=False, default="replace")
    original: Mapped[str] = mapped_column(Text, nullable=False)
    suggested: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    applied_artifact_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "task_id", "locator", "operation", "suggested", name="uq_edits_task_locator_new"
        ),
    )


class IssueDecisionRow(Base):
    """人工项台账：不可自动修、被跳过或被安全守卫拦下的问题。

    指纹由“问题代码 + locator + 当前值 + 期望值”稳定生成；同一任务同一指纹只有一行，
    状态在多次运行之间保留，避免每次重跑都重新冒出同一批人工项。
    """

    __tablename__ = "issue_decisions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    category: Mapped[str | None] = mapped_column(String(40), nullable=True)
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    severity: Mapped[str | None] = mapped_column(String(8), nullable=True)
    locator: Mapped[str | None] = mapped_column(String(240), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    current: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    expected: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    suggested_action: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open", index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("task_id", "fingerprint", name="uq_issue_decisions_task_fp"),
    )


class ChangeSetRow(Base):
    """统一变更集聚合根：所有写副本动作的唯一审批与应用单元。"""

    __tablename__ = "changesets"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    base_artifact_id: Mapped[str] = mapped_column(String(40), nullable=False)
    base_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    approval_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    applied_artifact_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    source_refs: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (Index("ix_changesets_task_status", "task_id", "status"),)


class ChangeSetItemRow(Base):
    """ChangeSet 内的单条变更：before/after 创建即冻结，仅 status 可变。"""

    __tablename__ = "changeset_items"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    changeset_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey("changesets.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    locator: Mapped[str] = mapped_column(String(200), nullable=False)
    node_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    operation: Mapped[str] = mapped_column(String(40), nullable=False)
    target: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    before: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    after: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    source_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    severity: Mapped[str | None] = mapped_column(String(8), nullable=True)
    risk: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    diff: Mapped[Any | None] = mapped_column(JSON, nullable=True)
    order_no: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "changeset_id",
            "source",
            "source_ref",
            "locator",
            "operation",
            name="uq_changeset_items_identity",
        ),
    )


Index("ix_changeset_items_changeset_status", ChangeSetItemRow.changeset_id, ChangeSetItemRow.status)


class ConversationRow(Base):
    """一个任务一条对话。

    刻意与 ``model_calls`` 分开：那张表是"对外调用的审计"，按铁律不存正文；
    这张表是"用户自己的对话记录"，存正文，用户可见、可读、可删。
    """

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (UniqueConstraint("task_id", name="uq_conversations_task"),)


class MessageRow(Base):
    """对话里的一条消息，只存用户实际看到的内容。

    工具原始返回值**不入库**：它可能很大，且能由 artifacts 重算。
    这里只留 ``tool_traces`` 摘要（调了哪个工具、成功与否），
    足够界面展示"AI 做了什么"，也足够下一轮重建上下文——
    工具得出的结论已经写在 assistant 的回复正文里。
    """

    __tablename__ = "messages"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        String(40),
        ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    tool_traces: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON, nullable=True)
    stopped_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (UniqueConstraint("conversation_id", "seq", name="uq_messages_conv_seq"),)


class BackgroundJobRow(Base):
    """持久化异步作业（M4-B）。

    状态机：queued → running → (awaiting_review | succeeded | failed | cancelled)。
    进度与终态同步写入 ``events`` 表（job.progress / job.completed / job.failed /
    job.cancelled），复用任务 SSE 通道。``awaiting_review`` 表示非 local/test 触发
    changeset_review_required，等待人工审批；``succeeded`` 表示已自动完成。
    """

    __tablename__ = "background_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="queued", nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    stage: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    message: Mapped[str] = mapped_column(Text, default="", nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_background_jobs_status", "status"),
        Index("ix_background_jobs_task_status", "task_id", "status"),
    )

    @property
    def error_code(self) -> str | None:
        return self.error.get("code") if isinstance(self.error, dict) else None

    @property
    def error_message(self) -> str | None:
        return self.error.get("message") if isinstance(self.error, dict) else None


class UsageLedgerRow(Base):
    """个人 AI Token 计量与扣费账本（M5-A）。

    一条记录对应一次真实获得模型响应的调用（succeeded / degraded）。
    ``unit_price_*`` 与 ``cost_amount`` 在写入时按当时单价表快照锁死，
    后续调价不会改写历史账单；``token_source`` 标记 Token 是模型上报还是按字符估算。
    """

    __tablename__ = "usage_ledger"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="local-user", server_default="local-user", index=True
    )
    org_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feature: Mapped[str] = mapped_column(String(24), nullable=False)
    provider: Mapped[str] = mapped_column(String(60), nullable=False)
    model_name: Mapped[str] = mapped_column(String(120), nullable=False)
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    token_source: Mapped[str] = mapped_column(String(16), nullable=False, default="reported")
    unit_price_input_per_1k: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    unit_price_output_per_1k: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    cost_amount: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    currency: Mapped[str] = mapped_column(
        String(8), nullable=False, default="CNY", server_default="CNY"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        Index("ix_usage_ledger_owner_feature", "owner_id", "feature"),
        Index("ix_usage_ledger_owner_created", "owner_id", "created_at"),
    )


class ThesisDraftRow(Base):
    """在线结构化论文草稿（M5-B）：一个任务一份活跃草稿，PUT 以 version 做乐观锁。"""

    __tablename__ = "thesis_drafts"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(
        String(40), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    owner_id: Mapped[str] = mapped_column(
        String(64), nullable=False, default="local-user", server_default="local-user", index=True
    )
    rule_pack_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    draft_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    compiled_artifact_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (UniqueConstraint("task_id", name="uq_thesis_drafts_task_id"),)


class UserRow(Base):
    """C 端个人账号（M6-A）：scrypt 密码摘要 + HS256 JWT 登录。"""

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    email: Mapped[str | None] = mapped_column(String(120), nullable=True, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(256), nullable=False)
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="user", server_default="user"
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UserWalletRow(Base):
    """个人点数钱包（M6-A）：每个 owner_id 一行，余额扣减最低归零。"""

    __tablename__ = "user_wallets"

    owner_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    token_balance: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_granted_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    total_consumed_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WalletTransactionRow(Base):
    """钱包流水（M6-A）：赠送、兑换、消费等每一笔变动都留痕。"""

    __tablename__ = "wallet_transactions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    delta_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    balance_after: Mapped[int] = mapped_column(Integer, nullable=False)
    ref_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_wallet_transactions_owner_created", "owner_id", "created_at"),)


class RedemptionCodeRow(Base):
    """点数兑换码（M6-A）：支持批量生成、次数上限与过期时间。"""

    __tablename__ = "redemption_codes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    grant_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    used_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


__all__ = [
    "ArtifactRow",
    "BackgroundJobRow",
    "Base",
    "ChangeSetItemRow",
    "ChangeSetRow",
    "ConfirmationRow",
    "ConversationRow",
    "EditRow",
    "EventRow",
    "IdempotencyRow",
    "IssueDecisionRow",
    "MessageRow",
    "ModelCallRow",
    "RedemptionCodeRow",
    "RulePackRow",
    "StepRow",
    "SuggestionRow",
    "TaskRow",
    "ThesisDraftRow",
    "UsageLedgerRow",
    "UserRow",
    "UserWalletRow",
    "WalletTransactionRow",
]
