"""统一错误响应。

对外只暴露 code / message / details，不暴露堆栈、路径和密钥；详细原因进日志。
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.domain.errors import DomainError
from app.services.billing import QuotaExceeded
from model_gateway.errors import ModelGatewayError

logger = logging.getLogger(__name__)


class ApiError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 400,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.details = details or {}


def _envelope(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(DomainError)
    async def _handle_domain_error(request: Request, exc: DomainError) -> JSONResponse:
        # 领域错误是可预期的业务结果，用 info 而不是 exception，避免污染错误日志。
        logger.info(
            "domain.error",
            extra={
                "status": exc.status_code,
                "check": exc.code,
                "request_id": getattr(request.state, "request_id", ""),
            },
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(ModelGatewayError)
    async def _handle_model_gateway_error(request: Request, exc: ModelGatewayError) -> JSONResponse:
        # 模型层错误对外只给 code/message：不暴露 provider 原始响应与凭据。
        logger.warning(
            "model.gateway_error",
            extra={
                "check": exc.code,
                "status": exc.status_code,
                "request_id": getattr(request.state, "request_id", ""),
            },
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(ApiError)
    async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
        logger.warning(
            "api.error",
            extra={
                "status": exc.status_code,
                "request_id": getattr(request.state, "request_id", ""),
            },
        )
        return JSONResponse(
            status_code=exc.status_code,
            content=_envelope(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(QuotaExceeded)
    async def _handle_quota_exceeded(request: Request, exc: QuotaExceeded) -> JSONResponse:
        # 统一把个人 Token 额度超限映射为 402 Payment Required（契约固定）。
        logger.info(
            "quota.exceeded",
            extra={
                "status": 402,
                "owner_id": exc.owner_id,
                "request_id": getattr(request.state, "request_id", ""),
            },
        )
        return JSONResponse(
            status_code=402,
            content=_envelope(
                "quota_exceeded",
                str(exc),
                {
                    "owner_id": exc.owner_id,
                    "used_tokens": exc.used_tokens,
                    "limit_tokens": exc.limit_tokens,
                },
            ),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception(
            "api.unhandled",
            extra={"request_id": getattr(request.state, "request_id", "")},
        )
        return JSONResponse(
            status_code=500,
            content=_envelope("internal_error", "服务器内部错误，详情见服务端日志"),
        )


__all__ = ["ApiError", "install_error_handlers"]
