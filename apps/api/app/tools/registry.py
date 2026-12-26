"""工具注册表：JSON Schema 校验 + 幂等 + 统一失败形态。

约定（对应计划 KTD-002 / R-009）：

- 工具只能通过 ``invoke`` 调用，输入先过 JSON Schema，再执行；
- 工具必须返回 ``ToolResult``，返回别的类型视为契约违规；
- 工具内部抛异常不向上炸，而是变成 ``status=failed`` 的结果，保留错误类型；
- 带幂等键时，结果写进 ``idempotency_records``，重试返回同一份结果。
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from app.domain.errors import ConflictError, DomainError, NotFoundError
from app.persistence.store import TaskStore, canonical_json, sha256_text
from app.tools.contracts import ToolError, ToolResult, ToolStatus

ToolHandler = Callable[[dict[str, Any]], ToolResult]


class ToolInputError(DomainError):
    code = "tool_invalid_input"
    status_code = 422


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    handler: ToolHandler
    requires_confirmation: bool = False
    timeout_s: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    # ---------------------------------------------------------------- 注册

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"工具重复注册: {spec.name}")
        Draft202012Validator.check_schema(spec.input_schema)
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        spec = self._tools.get(name)
        if spec is None:
            raise NotFoundError("工具", name)
        return spec

    def names(self) -> list[str]:
        return sorted(self._tools)

    def catalog(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "input_schema": spec.input_schema,
                "requires_confirmation": spec.requires_confirmation,
                "metadata": spec.metadata,
            }
            for spec in sorted(self._tools.values(), key=lambda item: item.name)
        ]

    # ---------------------------------------------------------------- 调用

    def validate_input(self, name: str, payload: dict[str, Any]) -> None:
        spec = self.get(name)
        validator = Draft202012Validator(spec.input_schema)
        errors = sorted(validator.iter_errors(payload), key=lambda error: list(error.absolute_path))
        if errors:
            raise ToolInputError(
                f"工具 {name} 的输入不符合 schema",
                details={"tool": name, "errors": [_describe(error) for error in errors]},
            )

    def invoke(
        self,
        name: str,
        payload: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        store: TaskStore | None = None,
    ) -> ToolResult:
        spec = self.get(name)
        self.validate_input(name, payload)

        request_hash = sha256_text(canonical_json({"tool": name, "payload": payload}))
        if idempotency_key is not None and store is not None:
            record = store.idempotency_get(f"tool:{name}:{idempotency_key}")
            if record is not None:
                if record.request_hash != request_hash:
                    raise ConflictError(
                        "同一 Idempotency-Key 被用于了不同的工具调用参数",
                        code="idempotency_conflict",
                    )
                return ToolResult.model_validate(record.response)

        started = time.perf_counter()
        try:
            result = spec.handler(payload)
        except DomainError:
            raise
        except Exception as exc:
            result = ToolResult(
                status=ToolStatus.failed,
                error=ToolError(
                    code="tool_failed",
                    message=f"{type(exc).__name__}: {exc}"[:300],
                    retryable=False,
                ),
                warnings=[f"工具 {name} 执行失败"],
            )

        if not isinstance(result, ToolResult):
            result = ToolResult(
                status=ToolStatus.failed,
                error=ToolError(
                    code="tool_contract_violation",
                    message=f"工具 {name} 返回了 {type(result).__name__}，要求 ToolResult",
                ),
                warnings=[f"工具 {name} 违反输出契约"],
            )

        elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
        result.data.setdefault("_meta", {})["elapsed_ms"] = elapsed_ms
        result.data["_meta"]["tool"] = name

        if (
            idempotency_key is not None
            and store is not None
            and result.status is not ToolStatus.failed
        ):
            store.idempotency_put(
                key=f"tool:{name}:{idempotency_key}",
                scope=f"tool:{name}",
                request_hash=request_hash,
                status_code=200,
                response=result.model_dump(mode="json"),
            )
        return result


def _describe(error: ValidationError) -> dict[str, Any]:
    """把 jsonschema 的报错压成"路径 + 原因"。

    ``required`` 校验失败时 absolute_path 是空的，缺的字段在 validator_value 里；
    这里把它拼进路径，否则调用方只知道"输入不合法"却不知道缺哪个字段。
    """
    parts = [str(part) for part in error.absolute_path]
    if error.validator == "required" and isinstance(error.validator_value, list):
        parts.extend(str(item) for item in error.validator_value)
    path = "/".join(parts) or "<root>"
    return {"path": path, "message": error.message, "validator": str(error.validator)}


__all__ = ["ToolHandler", "ToolInputError", "ToolRegistry", "ToolSpec"]
