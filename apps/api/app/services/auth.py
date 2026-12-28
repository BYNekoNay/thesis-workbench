"""个人账号认证与安全原语（M6-A）。

零新增三方依赖：
- 密码：标准库 ``hashlib.scrypt`` + 随机盐，格式 ``scrypt$<salt_hex>$<dk_hex>``；
- 令牌：标准库 ``hmac`` + ``hashlib.sha256`` 实现的 HS256 JWT；
- 生产（非 local/test）启用认证且 ``auth_jwt_secret`` / ``api_token`` 均未配置时，
  明确拒绝签发与校验，避免用弱默认密钥裸奔。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import AppEnv
from app.domain.errors import DomainError
from app.models.agent import UserRow
from app.persistence.store import new_id, utcnow

PASSWORD_SCHEME = "scrypt"
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SCRYPT_SALT_BYTES = 16

JWT_ALG = "HS256"
JWT_TYP = "JWT"
_LOCAL_DEV_SECRET = "tsw-local-dev-jwt-secret"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class InvalidTokenError(ValueError):
    """令牌无效、过期或签名不匹配。"""


class AuthConfigurationError(RuntimeError):
    """认证配置缺失，拒绝签发/校验。"""


def _encode_b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode_b64url(segment: str) -> bytes:
    if not segment or not re.fullmatch(r"[A-Za-z0-9_-]+", segment):
        raise InvalidTokenError("令牌片段不是合法 base64url")
    padding = "=" * (-len(segment) % 4)
    try:
        return base64.urlsafe_b64decode((segment + padding).encode("ascii"))
    except (binascii.Error, ValueError) as exc:
        raise InvalidTokenError("令牌 base64url 解码失败") from exc


def hash_password(password: str) -> str:
    """用随机盐生成 scrypt 密码摘要。"""
    if not isinstance(password, str) or not password:
        raise ValueError("密码不能为空")
    salt = secrets.token_bytes(SCRYPT_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=SCRYPT_N,
        r=SCRYPT_R,
        p=SCRYPT_P,
        dklen=SCRYPT_DKLEN,
    )
    return f"{PASSWORD_SCHEME}${salt.hex()}${digest.hex()}"


def verify_password(password: str, password_hash: str) -> bool:
    """常量时间校验明文密码；格式非法时返回 False 而不是抛异常。"""
    if not isinstance(password, str) or not isinstance(password_hash, str):
        return False
    parts = password_hash.split("$")
    if len(parts) != 3 or parts[0] != PASSWORD_SCHEME:
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    if not salt or not expected:
        return False
    try:
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=SCRYPT_N,
            r=SCRYPT_R,
            p=SCRYPT_P,
            dklen=len(expected),
        )
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)


def _settings_env(settings: Any) -> str:
    raw = getattr(settings, "app_env", None)
    if isinstance(raw, AppEnv):
        return raw.value
    return str(raw or "local").strip().lower()


def _secret_value(value: Any) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    raw = getter() if callable(getter) else str(value)
    return str(raw or "").strip()


def resolve_jwt_secret(settings: Any) -> str:
    """优先 auth_jwt_secret，其次 api_token；非 local/test 两者皆空直接拒绝。"""
    for field_name in ("auth_jwt_secret", "api_token"):
        secret = _secret_value(getattr(settings, field_name, None))
        if secret:
            return secret
    if _settings_env(settings) in {AppEnv.local.value, AppEnv.test.value}:
        return _LOCAL_DEV_SECRET
    raise AuthConfigurationError(
        "未配置 TSW_AUTH_JWT_SECRET 或 TSW_API_TOKEN，非 local/test 环境拒绝签发/校验 JWT"
    )


@dataclass(frozen=True, slots=True)
class TokenClaims:
    user_id: str
    username: str
    role: str
    exp: int
    iat: int

    @property
    def sub(self) -> str:
        return self.user_id


def issue_access_token(
    user_id: str,
    username: str,
    role: str,
    settings: Any,
    *,
    ttl_seconds: int | None = None,
    now: int | None = None,
) -> str:
    """签发 HS256 JWT；``exp``/``iat`` 使用 UTC Unix 秒。"""
    if not user_id or not username:
        raise ValueError("user_id/username 不能为空")
    secret = resolve_jwt_secret(settings)
    ttl_raw = (
        ttl_seconds
        if ttl_seconds is not None
        else getattr(settings, "auth_jwt_ttl_seconds", 604800)
    )
    ttl = int(ttl_raw)
    if ttl <= 0:
        raise ValueError("ttl_seconds 必须大于 0")
    issued_at = int(datetime.now(UTC).timestamp()) if now is None else int(now)
    header = {"alg": JWT_ALG, "typ": JWT_TYP}
    payload = {
        "sub": user_id,
        "username": username,
        "role": role or "user",
        "iat": issued_at,
        "exp": issued_at + ttl,
    }
    header_segment = _encode_b64url(
        json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")
    )
    payload_segment = _encode_b64url(
        json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode(
            "utf-8"
        )
    )
    signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_segment}.{payload_segment}.{_encode_b64url(signature)}"


def verify_access_token(
    token: str,
    settings: Any,
    *,
    now: int | None = None,
) -> TokenClaims:
    """校验签名、算法、必需声明与过期时间；失败抛 ``InvalidTokenError``。"""
    secret = resolve_jwt_secret(settings)
    if not isinstance(token, str):
        raise InvalidTokenError("令牌格式无效")
    parts = token.split(".")
    if len(parts) != 3:
        raise InvalidTokenError("令牌结构无效")
    header_segment, payload_segment, signature_segment = parts
    try:
        header = json.loads(_decode_b64url(header_segment))
        payload = json.loads(_decode_b64url(payload_segment))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidTokenError("令牌 JSON 解析失败") from exc
    if not isinstance(header, dict) or header.get("alg") != JWT_ALG:
        raise InvalidTokenError("不支持的令牌算法")
    if not isinstance(payload, dict):
        raise InvalidTokenError("令牌载荷无效")
    signing_input = f"{header_segment}.{payload_segment}".encode("ascii")
    expected_signature = _encode_b64url(
        hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    )
    if not hmac.compare_digest(signature_segment, expected_signature):
        raise InvalidTokenError("令牌签名不匹配")

    sub = payload.get("sub")
    username = payload.get("username")
    role = payload.get("role")
    exp = payload.get("exp")
    iat = payload.get("iat")
    if not isinstance(sub, str) or not sub:
        raise InvalidTokenError("令牌缺少 sub")
    if not isinstance(username, str) or not username:
        raise InvalidTokenError("令牌缺少 username")
    if not isinstance(role, str) or not role:
        raise InvalidTokenError("令牌缺少 role")
    if not isinstance(exp, int) or isinstance(exp, bool):
        raise InvalidTokenError("令牌缺少有效 exp")
    if not isinstance(iat, int) or isinstance(iat, bool):
        raise InvalidTokenError("令牌缺少有效 iat")
    current = int(datetime.now(UTC).timestamp()) if now is None else int(now)
    if current >= exp:
        raise InvalidTokenError("令牌已过期")
    if iat > current + 60:
        raise InvalidTokenError("令牌签发时间晚于当前时间")
    return TokenClaims(user_id=sub, username=username, role=role, exp=int(exp), iat=int(iat))


def normalize_email(email: str | None) -> str | None:
    if email is None:
        return None
    cleaned = email.strip().lower()
    if not cleaned:
        return None
    if not _EMAIL_RE.fullmatch(cleaned) or len(cleaned) > 120:
        raise ValueError("邮箱格式无效")
    return cleaned


def validate_username(username: str) -> str:
    cleaned = (username or "").strip()
    if not USERNAME_RE.fullmatch(cleaned):
        raise ValueError("用户名需为 3-32 位字母、数字或下划线")
    return cleaned


def create_user(
    session: Session,
    *,
    username: str,
    password: str,
    email: str | None = None,
    role: str = "user",
) -> UserRow:
    """创建个人账号；用户名/邮箱冲突返回稳定 409 错误码。"""
    cleaned_username = validate_username(username)
    if not isinstance(password, str) or len(password) < 8:
        raise ValueError("密码至少 8 位")
    if len(password) > 128:
        raise ValueError("密码不能超过 128 位")
    cleaned_email = normalize_email(email)
    existing_username = session.execute(
        select(UserRow).where(UserRow.username == cleaned_username)
    ).scalar_one_or_none()
    if existing_username is not None:
        raise DomainError(
            f"用户名 {cleaned_username} 已被占用", code="username_taken", status_code=409
        )
    if cleaned_email is not None:
        existing_email = session.execute(
            select(UserRow).where(UserRow.email == cleaned_email)
        ).scalar_one_or_none()
        if existing_email is not None:
            raise DomainError("邮箱已被注册", code="email_taken", status_code=409)
    now = utcnow()
    user = UserRow(
        id=new_id("usr"),
        username=cleaned_username,
        email=cleaned_email,
        password_hash=hash_password(password),
        role=role or "user",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    session.add(user)
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        raise DomainError("用户名或邮箱已被占用", code="username_taken", status_code=409) from exc
    return user


def authenticate_user(session: Session, identifier: str, password: str) -> UserRow:
    """支持用户名或邮箱 + 密码登录；统一返回 401 避免账号枚举。"""
    cleaned = (identifier or "").strip()
    user = session.execute(
        select(UserRow).where(or_(UserRow.username == cleaned, UserRow.email == cleaned.lower()))
    ).scalar_one_or_none()
    if user is None or not verify_password(password, user.password_hash):
        raise DomainError("用户名或密码错误", code="invalid_credentials", status_code=401)
    if not user.is_active:
        raise DomainError("账号已停用", code="user_inactive", status_code=403)
    return user


__all__ = [
    "PASSWORD_SCHEME",
    "AuthConfigurationError",
    "InvalidTokenError",
    "TokenClaims",
    "authenticate_user",
    "create_user",
    "hash_password",
    "issue_access_token",
    "normalize_email",
    "resolve_jwt_secret",
    "validate_username",
    "verify_access_token",
    "verify_password",
]
