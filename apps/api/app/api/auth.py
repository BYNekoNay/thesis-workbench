"""C 端个人账号认证接口（M6-A）：注册、登录与当前用户信息。"""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.tasks import NullableUtcDateTime, SessionDep, UtcDateTime
from app.core.auth_context import get_auth_context
from app.domain.errors import DomainError, NotFoundError
from app.models.agent import UserRow
from app.services.auth import (
    AuthConfigurationError,
    authenticate_user,
    create_user,
    issue_access_token,
    normalize_email,
    validate_username,
)
from app.services.wallet import credit_wallet_tokens

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


class RegisterIn(BaseModel):
    username: str = Field(min_length=3, max_length=32, description="3-32 位字母、数字或下划线")
    password: str = Field(min_length=8, max_length=128, description="密码至少 8 位")
    email: str | None = Field(default=None, max_length=120, description="可选邮箱")

    @field_validator("username")
    @classmethod
    def _check_username(cls, value: str) -> str:
        return validate_username(value)

    @field_validator("email")
    @classmethod
    def _check_email(cls, value: str | None) -> str | None:
        return normalize_email(value)


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=120, description="用户名或邮箱")
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    email: str | None = None
    role: str
    is_active: bool
    created_at: UtcDateTime
    updated_at: UtcDateTime


class AuthTokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class MeOut(BaseModel):
    id: str
    username: str
    email: str | None = None
    role: str
    is_active: bool = True
    auth_mode: str
    created_at: NullableUtcDateTime = None
    updated_at: NullableUtcDateTime = None


def _issue_token(user: UserRow, request: Request) -> str:
    settings = request.app.state.settings
    try:
        return issue_access_token(
            user.id,
            user.username,
            user.role,
            settings,
            ttl_seconds=int(getattr(settings, "auth_jwt_ttl_seconds", 604800)),
        )
    except AuthConfigurationError as exc:
        raise DomainError(str(exc), code="auth_not_configured", status_code=503) from exc


def _token_out(user: UserRow, request: Request) -> AuthTokenOut:
    settings = request.app.state.settings
    token = _issue_token(user, request)
    return AuthTokenOut(
        access_token=token,
        token_type="bearer",
        expires_in=int(getattr(settings, "auth_jwt_ttl_seconds", 604800)),
        user=UserOut.model_validate(user),
    )


@router.post("/register", response_model=AuthTokenOut, summary="注册个人账号并领取体验 Token")
def register(payload: RegisterIn, request: Request, session: SessionDep) -> AuthTokenOut:
    settings = request.app.state.settings
    try:
        user = create_user(
            session,
            username=payload.username,
            password=payload.password,
            email=payload.email,
        )
    except ValueError as exc:
        session.rollback()
        raise DomainError(str(exc), code="invalid_registration", status_code=422) from exc
    except DomainError:
        session.rollback()
        raise
    try:
        credit_wallet_tokens(
            session,
            user.id,
            int(getattr(settings, "wallet_signup_bonus_tokens", 0)),
            kind="signup_bonus",
            note="新用户注册体验 Token",
        )
        result = _token_out(user, request)
        session.commit()
    except Exception:
        session.rollback()
        raise
    return result


@router.post("/login", response_model=AuthTokenOut, summary="用户名或邮箱登录")
def login(payload: LoginIn, request: Request, session: SessionDep) -> AuthTokenOut:
    user = authenticate_user(session, payload.username, payload.password)
    return _token_out(user, request)


@router.get("/me", response_model=MeOut, summary="当前登录用户信息（本地模式返回 local-user）")
def me(session: SessionDep) -> MeOut:
    context = get_auth_context()
    if context is None or context.auth_mode == "local":
        return MeOut(
            id="local-user",
            username="local-user",
            email=None,
            role="user",
            is_active=True,
            auth_mode="local",
        )
    if context.auth_mode == "jwt":
        user = session.get(UserRow, context.owner_id)
        if user is None:
            raise NotFoundError("用户", context.owner_id)
        return MeOut(
            id=user.id,
            username=user.username,
            email=user.email,
            role=user.role,
            is_active=user.is_active,
            auth_mode="jwt",
            created_at=user.created_at,
            updated_at=user.updated_at,
        )
    return MeOut(
        id=context.owner_id,
        username=context.username,
        email=None,
        role=context.role,
        is_active=True,
        auth_mode=context.auth_mode,
    )


__all__ = [
    "AuthTokenOut",
    "LoginIn",
    "MeOut",
    "RegisterIn",
    "UserOut",
    "router",
]
