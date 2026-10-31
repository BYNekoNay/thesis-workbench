"""只读目录接口：告诉界面"有哪些工具、模型网关当前是什么状态"。

两者都不接受用户输入，也不触发任何外部调用，因此没有幂等与确认问题。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1", tags=["catalog"])


class ToolCatalogItem(BaseModel):
    name: str
    description: str
    input_schema: dict[str, Any]
    requires_confirmation: bool
    metadata: dict[str, Any] = Field(default_factory=dict)


class ToolCatalogOut(BaseModel):
    tools: list[ToolCatalogItem]


class ModelInfoOut(BaseModel):
    provider: str
    model: str | None = None
    external: bool
    destination: str
    allow_external: bool
    configured: bool
    max_attempts: int
    fallback: str | None = None


@router.get("/tools", response_model=ToolCatalogOut, summary="已注册工具与输入 schema")
def list_tools(request: Request) -> ToolCatalogOut:
    registry = request.app.state.tool_registry
    return ToolCatalogOut(tools=[ToolCatalogItem(**item) for item in registry.catalog()])


@router.get("/model/info", response_model=ModelInfoOut, summary="模型网关状态（不含凭据）")
def model_info(request: Request) -> ModelInfoOut:
    return ModelInfoOut(**request.app.state.model_gateway.info)
