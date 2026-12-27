"""短期签名票据：为 EventSource、``<img>``、``<a download>`` 等无法附带
``Authorization`` 请求头的场景提供短时效、限定作用域的访问凭证。

密钥由 ``settings.api_token`` 派生（HMAC-SHA256），票据本身就是
``payload.signature`` 的 base64url 组合，无需服务端存储；作用域与资源 ID
都写进 payload 并在校验时逐项比对，避免长效 Token 出现在 URL 中。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from typing import Any

from pydantic import BaseModel

EVENTS_TICKET_TTL_SECONDS = 300
DOWNLOAD_TICKET_TTL_SECONDS = 60
VISUAL_DIFF_TICKET_TTL_SECONDS = 120

_SCOPE_TTL = {
    "task_events": EVENTS_TICKET_TTL_SECONDS,
    "artifact_download": DOWNLOAD_TICKET_TTL_SECONDS,
    "artifact_image": DOWNLOAD_TICKET_TTL_SECONDS,
    "visual_diff_image": VISUAL_DIFF_TICKET_TTL_SECONDS,
}

_TASK_EVENTS_RE = re.compile(r"^/api/v1/tasks/([^/]+)/events$")
_ARTIFACT_DOWNLOAD_RE = re.compile(r"^/api/v1/artifacts/([^/]+)/download$")
_ARTIFACT_IMAGE_RE = re.compile(r"^/api/v1/tasks/([^/]+)/artifacts/([^/]+)/images/.+$")
_VISUAL_DIFF_IMAGE_RE = re.compile(r"^/api/v1/changesets/([^/]+)/visual-diff/images/([^/]+)$")


class TicketOut(BaseModel):
    ticket: str
    expires_in: int
    url: str


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def _signing_key(secret: str) -> bytes:
    return hashlib.sha256(f"thesis-workbench-ticket:{secret}".encode()).digest()


def ticket_secret(settings: Any) -> str:
    token = getattr(settings, "api_token", None)
    if token is None:
        return ""
    getter = getattr(token, "get_secret_value", None)
    return str(getter()) if callable(getter) else str(token)


def issue_for_settings(settings: Any, *, scope: str, **claims: Any) -> tuple[str, int]:
    """按应用配置签发票据；未配置 API Token 时返回 503，不生成弱密钥。"""
    secret = ticket_secret(settings)
    if not secret:
        from app.core.errors import ApiError

        raise ApiError(
            "ticket_unavailable",
            "当前环境未配置 API Token，无法签发访问票据",
            status_code=503,
        )
    return issue_ticket(secret, scope=scope, **claims)


def issue_ticket(
    secret: str,
    *,
    scope: str,
    ttl: int | None = None,
    now: int | None = None,
    **claims: Any,
) -> tuple[str, int]:
    """签发 ``payload.signature`` 结构的短效票据，返回 ``(ticket, ttl)``。"""
    if not secret:
        raise ValueError("ticket signing requires a non-empty API token")
    ttl_seconds = int(ttl if ttl is not None else _SCOPE_TTL.get(scope, 60))
    if ttl_seconds <= 0:
        raise ValueError("ticket ttl must be positive")
    issued_at = int(time.time() if now is None else now)
    payload = {
        "scope": scope,
        "iat": issued_at,
        "exp": issued_at + ttl_seconds,
        **claims,
    }
    body = _b64encode(
        json.dumps(payload, ensure_ascii=True, separators=(",", ":"), sort_keys=True).encode(
            "utf-8"
        )
    )
    signature = _b64encode(
        hmac.new(_signing_key(secret), body.encode("ascii"), hashlib.sha256).digest()
    )
    return f"{body}.{signature}", ttl_seconds


def verify_ticket(
    secret: str,
    token: str,
    *,
    scope: str,
    now: int | None = None,
    **expected: str,
) -> dict[str, Any] | None:
    """校验票据签名、作用域、有效期与资源声明；任一不符返回 ``None``。"""
    if not secret or not token or "." not in token:
        return None
    body, _, signature = token.partition(".")
    if not body or not signature or "." in signature:
        return None
    signed = hmac.new(
        _signing_key(secret), body.encode("ascii", errors="ignore"), hashlib.sha256
    ).digest()
    expected_sig = _b64encode(signed)
    if not hmac.compare_digest(signature, expected_sig):
        return None
    try:
        payload = json.loads(_b64decode(body).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("scope") != scope:
        return None
    current = int(time.time() if now is None else now)
    expires_raw = payload.get("exp")
    issued_raw = payload.get("iat")
    if not isinstance(expires_raw, (int, float, str)) or not isinstance(
        issued_raw, (int, float, str)
    ):
        return None
    try:
        expires_at = int(expires_raw)
        issued_at = int(issued_raw)
    except (TypeError, ValueError):
        return None
    if expires_at < current or issued_at > current + 60:
        return None
    for key, value in expected.items():
        if payload.get(key) != value:
            return None
    return payload


def authorize_ticket(secret: str, path: str, ticket: str, *, now: int | None = None) -> bool:
    """按请求路径匹配允许的票据作用域，并校验票据是否合法。"""
    if not secret or not ticket:
        return False
    match = _TASK_EVENTS_RE.match(path)
    if match:
        return (
            verify_ticket(secret, ticket, scope="task_events", now=now, task_id=match.group(1))
            is not None
        )
    match = _ARTIFACT_DOWNLOAD_RE.match(path)
    if match:
        return (
            verify_ticket(
                secret, ticket, scope="artifact_download", now=now, artifact_id=match.group(1)
            )
            is not None
        )
    match = _ARTIFACT_IMAGE_RE.match(path)
    if match:
        return (
            verify_ticket(
                secret,
                ticket,
                scope="artifact_image",
                now=now,
                task_id=match.group(1),
                artifact_id=match.group(2),
            )
            is not None
        )
    match = _VISUAL_DIFF_IMAGE_RE.match(path)
    if match:
        return (
            verify_ticket(
                secret,
                ticket,
                scope="visual_diff_image",
                now=now,
                changeset_id=match.group(1),
            )
            is not None
        )
    return False
