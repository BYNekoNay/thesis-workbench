"""请求认证上下文中间件（M6-A）。

统一处理：
- ``auth_enabled=True``：放行注册/登录，其余受保护接口校验 JWT（或静态 api_token）；
- 本地/测试且未开启认证：默认注入 ``owner_id="local-user"``，保持零配置运行；
- 非 local/test 且关闭认证：保持原有 ``api_token`` / 短期票据访问控制；
- 通过 ContextVar 暴露当前请求 owner，供任务与计费查询做跨用户 404 隔离。
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.auth_context import (
    AuthContext,
    reset_auth_context,
    set_auth_context,
)
from app.core.config import AppEnv, Settings
from app.core.tickets import authorize_ticket, ticket_secret
from app.models.agent import UserRow
from app.services.auth import (
    AuthConfigurationError,
    InvalidTokenError,
    verify_access_token,
)

_PUBLIC_PATHS = frozenset({"/api/v1/auth/register", "/api/v1/auth/login"})


def _secret_text(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return str(getter() if callable(getter) else value).strip()


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "details": {}}},
    )


class AuthContextMiddleware:
    """纯 ASGI 中间件：解析身份、写入 ContextVar，失败直接返回统一 JSON 错误。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        settings: Settings,
        session_factory: sessionmaker[Session],
        user_loader: Callable[[str], tuple[str, str, str, bool] | None] | None = None,
    ) -> None:
        self.app = app
        self.settings = settings
        self.session_factory = session_factory
        self.user_loader = user_loader

    def _load_user(self, user_id: str) -> UserRow | None:
        with self.session_factory() as session:
            return session.get(UserRow, user_id)

    def _resolve(
        self,
        *,
        method: str,
        path: str,
        headers: Headers,
        query_string: bytes,
    ) -> tuple[AuthContext | None, JSONResponse | None]:
        if not path.startswith("/api/v1/") or path.startswith("/api/v1/health"):
            return None, None
        normalized_path = path.rstrip("/") or path
        if normalized_path in _PUBLIC_PATHS:
            return None, None

        settings = self.settings
        env = settings.app_env
        header = headers.get("authorization", "") or ""
        provided = header[7:].strip() if header.lower().startswith("bearer ") else ""
        static_token = _secret_text(getattr(settings, "api_token", None))

        if settings.auth_enabled:
            if provided and static_token and hmac.compare_digest(provided, static_token):
                return (
                    AuthContext(
                        owner_id="local-user",
                        username="api-token",
                        role="admin",
                        auth_mode="api_token",
                        enforce_ownership=True,
                        is_admin=True,
                    ),
                    None,
                )
            if provided:
                try:
                    claims = verify_access_token(provided, settings)
                except AuthConfigurationError as exc:
                    return None, _error_response(503, "auth_not_configured", str(exc))
                except InvalidTokenError as exc:
                    return None, _error_response(401, "invalid_token", str(exc))
                user = self._load_user(claims.user_id)
                if user is None or not user.is_active:
                    return None, _error_response(401, "invalid_token", "用户不存在或已停用")
                role = user.role or "user"
                return (
                    AuthContext(
                        owner_id=user.id,
                        username=user.username,
                        role=role,
                        auth_mode="jwt",
                        enforce_ownership=True,
                        is_admin=role == "admin",
                    ),
                    None,
                )
            ticket = self._query_ticket(query_string)
            if (
                method == "GET"
                and ticket
                and authorize_ticket(ticket_secret(settings), path, ticket)
            ):
                return (
                    AuthContext(
                        owner_id="local-user",
                        username="ticket",
                        role="user",
                        auth_mode="ticket",
                        enforce_ownership=False,
                        is_admin=True,
                    ),
                    None,
                )
            return None, _error_response(
                401, "authentication_required", "请先登录并携带有效的 Bearer Token"
            )

        # auth_enabled=False
        if env in {AppEnv.local, AppEnv.test}:
            if provided and static_token and hmac.compare_digest(provided, static_token):
                return (
                    AuthContext(
                        owner_id="local-user",
                        username="api-token",
                        role="admin",
                        auth_mode="api_token",
                        enforce_ownership=False,
                        is_admin=True,
                    ),
                    None,
                )
            return AuthContext(auth_mode="local"), None

        # 非 local/test：保持既有 api_token / 短期票据行为
        if provided and static_token and hmac.compare_digest(provided, static_token):
            return (
                AuthContext(
                    owner_id="local-user",
                    username="api-token",
                    role="admin",
                    auth_mode="api_token",
                    enforce_ownership=False,
                    is_admin=True,
                ),
                None,
            )
        ticket = self._query_ticket(query_string)
        if method == "GET" and ticket and authorize_ticket(ticket_secret(settings), path, ticket):
            return (
                AuthContext(
                    owner_id="local-user",
                    username="ticket",
                    role="user",
                    auth_mode="ticket",
                    enforce_ownership=False,
                    is_admin=True,
                ),
                None,
            )
        return None, _error_response(401, "authentication_required", "缺少有效的 API Token")

    @staticmethod
    def _query_ticket(query_string: bytes) -> str:
        if not query_string:
            return ""
        parsed = parse_qs(query_string.decode("latin-1"))
        values = parsed.get("ticket") or []
        return str(values[0]) if values else ""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        context, error = self._resolve(
            method=str(scope.get("method", "")),
            path=str(scope.get("path", "")),
            headers=headers,
            query_string=bytes(scope.get("query_string", b"")),
        )
        if error is not None:
            await error(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        if isinstance(state, dict) and context is not None:
            state["owner_id"] = context.owner_id
            state["auth_mode"] = context.auth_mode
            state["role"] = context.role
        token = set_auth_context(context)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_auth_context(token)


__all__ = ["AuthContextMiddleware"]
