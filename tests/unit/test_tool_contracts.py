"""工具契约与注册表：schema 对齐、失败形态、幂等、内置工具。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.domain.errors import NotFoundError
from app.models.agent import Base
from app.persistence.store import TaskStore
from app.tools.builtin import MOCK_INSPECT_TOOL, build_tool_registry
from app.tools.contracts import (
    TOOL_RESULT_SCHEMA_VERSION,
    ToolError,
    ToolEvidence,
    ToolResult,
    ToolStatus,
)
from app.tools.registry import ToolInputError, ToolRegistry, ToolSpec

SCHEMA_PATH = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "contracts"
    / "schemas"
    / "tool-result.schema.json"
)


@pytest.fixture(scope="module")
def schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@pytest.fixture
def store(tmp_path: Path) -> Iterator[TaskStore]:
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'tools.db').as_posix()}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, class_=Session, expire_on_commit=False)
    session = factory()
    try:
        yield TaskStore(session)
    finally:
        session.close()
        engine.dispose()


# ------------------------------------------------------------------ 契约


def test_schema_matches_model(schema: dict) -> None:
    assert set(schema["properties"]) == set(ToolResult.model_fields)
    assert set(schema["required"]) == set(ToolResult.model_fields)
    assert set(schema["properties"]["status"]["enum"]) == {status.value for status in ToolStatus}
    assert schema["properties"]["schema_version"]["const"] == TOOL_RESULT_SCHEMA_VERSION

    evidence = schema["$defs"]["evidence"]
    assert set(evidence["properties"]) == set(ToolEvidence.model_fields)
    error = schema["$defs"]["error"]
    assert set(error["properties"]) == set(ToolError.model_fields)


def test_success_result_validates(schema: dict) -> None:
    result = ToolResult(
        status=ToolStatus.succeeded,
        data={"ok": True},
        evidence=[ToolEvidence(locator="docx:p1", quote="宋体", page=1, confidence=0.9)],
        confidence=0.9,
    )
    Draft202012Validator(schema).validate(result.model_dump(mode="json"))


def test_failed_requires_error() -> None:
    with pytest.raises(ValidationError):
        ToolResult(status=ToolStatus.failed)


def test_success_forbids_error() -> None:
    with pytest.raises(ValidationError):
        ToolResult(
            status=ToolStatus.succeeded,
            error=ToolError(code="x", message="不该出现"),
        )


def test_needs_review_requires_warning() -> None:
    with pytest.raises(ValidationError):
        ToolResult(status=ToolStatus.needs_review)
    ToolResult(status=ToolStatus.needs_review, warnings=["无法确认"])


def test_extra_field_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ToolResult.model_validate({"status": "succeeded", "surprise": 1})


@pytest.mark.parametrize("confidence", [-0.1, 1.1])
def test_confidence_bounds(confidence: float) -> None:
    with pytest.raises(ValidationError):
        ToolResult(status=ToolStatus.succeeded, confidence=confidence)


def test_evidence_locator_cannot_be_blank() -> None:
    with pytest.raises(ValidationError):
        ToolEvidence(locator="")


# ------------------------------------------------------------------ 注册表


def _registry_with(counter: list[int]) -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="demo.add",
            description="把两个数相加",
            input_schema={
                "type": "object",
                "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}},
                "required": ["a", "b"],
                "additionalProperties": False,
            },
            handler=lambda payload: (
                counter.append(1)  # type: ignore[func-returns-value]
                or ToolResult(
                    status=ToolStatus.succeeded,
                    data={"sum": payload["a"] + payload["b"]},
                    confidence=1.0,
                )
            ),
        )
    )
    return registry


def test_register_and_catalog() -> None:
    registry = _registry_with([])
    registry.register(
        ToolSpec(
            name="demo.zzz",
            description="排序测试用",
            input_schema={"type": "object"},
            handler=lambda payload: ToolResult(status=ToolStatus.succeeded),
        )
    )
    assert registry.names() == ["demo.add", "demo.zzz"]
    catalog = registry.catalog()
    assert [item["name"] for item in catalog] == ["demo.add", "demo.zzz"]
    assert catalog[0]["input_schema"]["type"] == "object"


def test_duplicate_registration_is_rejected() -> None:
    registry = _registry_with([])
    with pytest.raises(ValueError):
        registry.register(
            ToolSpec(
                name="demo.add",
                description="重复",
                input_schema={"type": "object"},
                handler=lambda payload: ToolResult(status=ToolStatus.succeeded),
            )
        )


def test_unknown_tool_is_not_found() -> None:
    registry = ToolRegistry()
    with pytest.raises(NotFoundError) as excinfo:
        registry.get("nope")
    assert excinfo.value.code == "not_found"


def test_invalid_input_reports_schema_path() -> None:
    registry = _registry_with([])
    with pytest.raises(ToolInputError) as excinfo:
        registry.invoke("demo.add", {"a": 1})

    assert excinfo.value.code == "tool_invalid_input"
    assert excinfo.value.status_code == 422
    errors = excinfo.value.details["errors"]
    assert any("b" in error["path"] for error in errors)


def test_unknown_input_field_is_rejected() -> None:
    registry = _registry_with([])
    with pytest.raises(ToolInputError):
        registry.invoke("demo.add", {"a": 1, "b": 2, "c": 3})


def test_invoke_returns_result_with_meta() -> None:
    registry = _registry_with([])
    result = registry.invoke("demo.add", {"a": 2, "b": 3})

    assert result.status is ToolStatus.succeeded
    assert result.data["sum"] == 5
    assert result.data["_meta"]["tool"] == "demo.add"
    assert result.data["_meta"]["elapsed_ms"] >= 0


def test_handler_exception_becomes_failed_result() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="demo.boom",
            description="必定失败",
            input_schema={"type": "object"},
            handler=lambda payload: (_ for _ in ()).throw(RuntimeError("炸了")),
        )
    )

    result = registry.invoke("demo.boom", {})
    assert result.status is ToolStatus.failed
    assert result.error is not None
    assert result.error.code == "tool_failed"
    assert "RuntimeError" in result.error.message
    assert result.warnings


def test_wrong_return_type_is_contract_violation() -> None:
    registry = ToolRegistry()
    registry.register(
        ToolSpec(
            name="demo.bad",
            description="返回错误类型",
            input_schema={"type": "object"},
            handler=lambda payload: {"status": "succeeded"},  # type: ignore[return-value]
        )
    )

    result = registry.invoke("demo.bad", {})
    assert result.status is ToolStatus.failed
    assert result.error is not None
    assert result.error.code == "tool_contract_violation"


def test_idempotent_invoke_executes_handler_once(store: TaskStore) -> None:
    counter: list[int] = []
    registry = _registry_with(counter)

    first = registry.invoke("demo.add", {"a": 1, "b": 1}, idempotency_key="k1", store=store)
    second = registry.invoke("demo.add", {"a": 1, "b": 1}, idempotency_key="k1", store=store)
    store.session.commit()

    assert len(counter) == 1
    assert first.data["sum"] == second.data["sum"] == 2

    registry.invoke("demo.add", {"a": 1, "b": 1}, idempotency_key="k2", store=store)
    assert len(counter) == 2


# ------------------------------------------------------------------ 内置


def test_builtin_registry_exposes_mock_inspect() -> None:
    registry = build_tool_registry()
    assert MOCK_INSPECT_TOOL in registry.names()

    spec = registry.get(MOCK_INSPECT_TOOL)
    assert spec.metadata["mock"] is True
    assert spec.metadata["reads_document"] is False
    assert spec.requires_confirmation is True
    assert spec.input_schema["type"] == "object"


def test_builtin_mock_inspect_is_honest() -> None:
    registry = build_tool_registry()
    result = registry.invoke(MOCK_INSPECT_TOOL, {"artifact": "thesis.docx"})

    assert result.status is ToolStatus.needs_review
    assert result.needs_confirmation is True
    assert result.confidence is None
    assert result.evidence[0].locator == "mock:not-read"
    assert any("不读取" in warning for warning in result.warnings)
    assert "checks" in result.data
