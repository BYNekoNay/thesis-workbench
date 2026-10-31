"""工具结果契约（``tool-result/v1``）。

这是 Agent 与工具之间的唯一通道：模型/编排层只消费结构化结果，不解析文本。
``status=failed`` 必须带 ``error``，``status=succeeded`` 不允许带 ``error``，
用模型校验把这条规则钉死在类型层。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

TOOL_RESULT_SCHEMA_VERSION = "tool-result/v1"


class ToolStatus(StrEnum):
    succeeded = "succeeded"
    failed = "failed"
    needs_review = "needs_review"
    rejected = "rejected"


class ToolEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locator: str = Field(min_length=1, description="稳定定位，例如 docx:styles/正文 或 pdf:p7#b3")
    quote: str | None = None
    page: int | None = Field(default=None, ge=1)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class ToolError(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    retryable: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class ToolResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: ToolStatus
    schema_version: Literal["tool-result/v1"] = TOOL_RESULT_SCHEMA_VERSION
    data: dict[str, Any] = Field(default_factory=dict)
    evidence: list[ToolEvidence] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    changes: list[dict[str, Any]] = Field(default_factory=list)
    needs_confirmation: bool = False
    warnings: list[str] = Field(default_factory=list)
    error: ToolError | None = None

    @model_validator(mode="after")
    def _error_matches_status(self) -> ToolResult:
        if self.status is ToolStatus.failed:
            if self.error is None:
                raise ValueError("status=failed 时必须提供 error")
        elif self.error is not None:
            raise ValueError(f"status={self.status.value} 时不应携带 error")
        if self.status is ToolStatus.needs_review and not self.warnings:
            raise ValueError("status=needs_review 时应说明原因（warnings 不能为空）")
        return self


__all__ = [
    "TOOL_RESULT_SCHEMA_VERSION",
    "ToolError",
    "ToolEvidence",
    "ToolResult",
    "ToolStatus",
]
