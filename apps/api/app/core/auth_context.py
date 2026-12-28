"""请求级认证上下文（M6-A）。

通过 ContextVar 把当前请求的 owner 身份传递到持久层与计费查询层：
- 本地免登录模式：owner_id=``local-user``，不做归属校验；
- 显式开启 ``auth_enabled=True``：JWT 用户按 ``users.id`` 做任务/草稿/账本隔离，
  ``role=admin`` 或静态 ``api_token`` 放行全局查看。

后台线程没有显式上下文时默认使用 ``local-user`` 且不做请求级隔离，避免破坏
后台作业与历史数据的兼容性。
"""

from __future__ import annotations

from contextvars import ContextVar, Token
from dataclasses import dataclass

DEFAULT_OWNER_ID = "local-user"


@dataclass(frozen=True, slots=True)
class AuthContext:
    owner_id: str = DEFAULT_OWNER_ID
    username: str = DEFAULT_OWNER_ID
    role: str = "user"
    auth_mode: str = "local"
    enforce_ownership: bool = False
    is_admin: bool = False


_CURRENT_AUTH: ContextVar[AuthContext | None] = ContextVar("tsw_current_auth", default=None)


def get_auth_context() -> AuthContext | None:
    return _CURRENT_AUTH.get()


def set_auth_context(context: AuthContext | None) -> Token[AuthContext | None]:
    return _CURRENT_AUTH.set(context)


def reset_auth_context(token: Token[AuthContext | None]) -> None:
    _CURRENT_AUTH.reset(token)


def current_owner_id() -> str:
    context = get_auth_context()
    return context.owner_id if context is not None else DEFAULT_OWNER_ID


def ownership_enforced() -> bool:
    context = get_auth_context()
    return bool(context is not None and context.enforce_ownership and not context.is_admin)


def is_admin_context(context: AuthContext | None = None) -> bool:
    active = get_auth_context() if context is None else context
    if active is None:
        return False
    return bool(active.is_admin or active.role == "admin")


__all__ = [
    "DEFAULT_OWNER_ID",
    "AuthContext",
    "current_owner_id",
    "get_auth_context",
    "is_admin_context",
    "ownership_enforced",
    "reset_auth_context",
    "set_auth_context",
]
