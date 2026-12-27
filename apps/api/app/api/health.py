"""健康检查：把“进程活着”“依赖可用”“能力缺失”分开报告。

- ``GET /api/v1/health``        完整报告，始终 200（便于人工与监控读取细节）
- ``GET /api/v1/health/live``   仅证明进程存活
- ``GET /api/v1/health/ready``  必检项不通过时返回 503
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app import __version__
from app.capabilities import CheckResult, CheckStatus, capabilities_from_checks, probe_all

OverallStatus = Literal["ok", "degraded", "unavailable"]

router = APIRouter(prefix="/api/v1/health", tags=["health"])


class CheckOut(BaseModel):
    status: CheckStatus
    detail: str
    required: bool = False
    latency_ms: float | None = None


class HealthCapabilitiesOut(BaseModel):
    render_pdf: bool = False


class HealthOut(BaseModel):
    status: OverallStatus
    version: str
    app_env: str
    checked_at: datetime
    checks: dict[str, CheckOut] = Field(default_factory=dict)
    capabilities: HealthCapabilitiesOut = Field(default_factory=HealthCapabilitiesOut)


class LivenessOut(BaseModel):
    status: Literal["ok"] = "ok"
    version: str


def _overall(checks: dict[str, CheckOut]) -> OverallStatus:
    required = [check for check in checks.values() if check.required]
    if any(check.status != "ok" for check in required):
        return "unavailable"
    # disabled 是“按设计不启用”，不算降级；其余非 ok 都算能力缺口。
    if any(check.status not in {"ok", "disabled"} for check in checks.values()):
        return "degraded"
    return "ok"


def build_report(results: list[CheckResult], app_env: str) -> HealthOut:
    checks = {result.name: CheckOut(**result.as_dict()) for result in results}
    capabilities = capabilities_from_checks(results)
    return HealthOut(
        status=_overall(checks),
        version=__version__,
        app_env=app_env,
        checked_at=datetime.now(UTC),
        checks=checks,
        capabilities=HealthCapabilitiesOut(**capabilities),
    )


@router.get("", response_model=HealthOut, summary="完整健康报告")
def health(request: Request) -> HealthOut:
    state = request.app.state
    results = probe_all(state.engine, state.settings)
    return build_report(results, state.settings.app_env.value)


@router.get("/live", response_model=LivenessOut, summary="存活探针")
def live() -> LivenessOut:
    return LivenessOut(version=__version__)


@router.get("/ready", response_model=HealthOut, summary="就绪探针")
def ready(request: Request) -> HealthOut | JSONResponse:
    state = request.app.state
    report = build_report(probe_all(state.engine, state.settings), state.settings.app_env.value)
    if report.status == "unavailable":
        return JSONResponse(status_code=503, content=report.model_dump(mode="json"))
    return report


__all__ = ["HealthOut", "build_report", "router"]
