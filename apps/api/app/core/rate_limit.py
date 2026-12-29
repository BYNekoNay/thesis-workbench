"""纯标准库线程安全滑动窗口限流（M6-A）。

不依赖 Redis：每个 ``(bucket, client_ip)`` 维护一个单调递增时间戳队列，
超过窗口的记录在访问时淘汰，并周期性清理长期不活跃键，避免内存泄漏。
"""

from __future__ import annotations

import math
import re
import threading
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass

from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

DEFAULT_RATE_LIMITS: dict[str, tuple[int, int]] = {
    "auth": (20, 60),
    "llm": (30, 60),
    "render": (10, 60),
    "upload": (20, 60),
}

_AUTH_PATHS = frozenset({"/api/v1/auth/login", "/api/v1/auth/register", "/api/v1/wallet/redeem"})
_UPLOAD_ARTIFACTS_RE = re.compile(r"^/api/v1/tasks/[^/]+/artifacts$")
_CLEANUP_EVERY = 128


@dataclass(frozen=True, slots=True)
class RateLimitRule:
    limit: int
    window_seconds: float


@dataclass(frozen=True, slots=True)
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    retry_after: float


def match_rate_limit_bucket(method: str, path: str) -> str | None:
    """把请求路由映射到 4 类限流策略桶；不命中返回 None。"""
    normalized = path.rstrip("/") or path
    upper_method = method.upper()
    if normalized in _AUTH_PATHS:
        return "auth"
    if (
        upper_method == "POST"
        and normalized.startswith("/api/v1/tasks/")
        and normalized.endswith("/messages")
    ):
        return "llm"
    if "/conversations" in normalized and (
        upper_method == "POST" or normalized.endswith("/messages")
    ):
        return "llm"
    if "/suggestions" in normalized:
        return "llm"
    if upper_method == "POST" and normalized.endswith("/draft/ai-assist"):
        return "llm"
    if upper_method == "POST" and normalized.endswith("/structure/diagnose"):
        return "llm"
    if normalized.endswith("/rules/extract"):
        return "llm"
    if normalized.endswith("/render") or "/visual-diff" in normalized:
        return "render"
    if upper_method == "POST" and _UPLOAD_ARTIFACTS_RE.match(normalized):
        return "upload"
    return None


class SlidingWindowRateLimiter:
    """线程安全滑动窗口限流器；时间由调用方注入便于确定性单元测试。"""

    def __init__(
        self,
        limits: Mapping[str, tuple[int, int] | RateLimitRule] | None = None,
    ) -> None:
        source: Mapping[str, tuple[int, int] | RateLimitRule] = (
            DEFAULT_RATE_LIMITS if limits is None else limits
        )
        rules: dict[str, RateLimitRule] = {}
        for bucket, raw in source.items():
            if isinstance(raw, RateLimitRule):
                rule = raw
            else:
                limit, window = raw
                rule = RateLimitRule(limit=int(limit), window_seconds=float(window))
            if rule.limit < 1 or rule.window_seconds <= 0:
                raise ValueError(f"限流规则 {bucket!r} 必须为正数")
            rules[str(bucket)] = rule
        self._rules = rules
        self._buckets: dict[tuple[str, str], deque[float]] = {}
        self._lock = threading.Lock()
        self._checks = 0

    def check(
        self,
        bucket: str,
        key: str,
        *,
        now: float | None = None,
    ) -> RateLimitDecision:
        rule = self._rules.get(bucket)
        if rule is None:
            return RateLimitDecision(allowed=True, limit=0, remaining=0, retry_after=0.0)
        current = time.monotonic() if now is None else float(now)
        storage_key = (bucket, key)
        with self._lock:
            self._checks += 1
            if self._checks % _CLEANUP_EVERY == 0:
                self._prune_all_locked(current)
            queue = self._buckets.get(storage_key)
            if queue is None:
                queue = deque()
                self._buckets[storage_key] = queue
            cutoff = current - rule.window_seconds
            while queue and queue[0] <= cutoff:
                queue.popleft()
            if len(queue) >= rule.limit:
                retry_after = max(0.0, queue[0] + rule.window_seconds - current)
                return RateLimitDecision(
                    allowed=False,
                    limit=rule.limit,
                    remaining=0,
                    retry_after=retry_after,
                )
            queue.append(current)
            return RateLimitDecision(
                allowed=True,
                limit=rule.limit,
                remaining=max(0, rule.limit - len(queue)),
                retry_after=0.0,
            )

    def allow(self, bucket: str, key: str, *, now: float | None = None) -> bool:
        return self.check(bucket, key, now=now).allowed

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()
            self._checks = 0

    def active_keys(self) -> int:
        with self._lock:
            return len(self._buckets)

    def _prune_all_locked(self, now: float) -> None:
        max_window = max((rule.window_seconds for rule in self._rules.values()), default=0.0)
        cutoff = now - max_window
        for storage_key, queue in list(self._buckets.items()):
            while queue and queue[0] <= cutoff:
                queue.popleft()
            if not queue:
                del self._buckets[storage_key]


class RateLimitMiddleware:
    """HTTP 限流中间件：超限统一返回 429 + ``Retry-After`` 响应头。"""

    def __init__(self, app: ASGIApp, *, limiter: SlidingWindowRateLimiter, enabled: bool) -> None:
        self.app = app
        self.limiter = limiter
        self.enabled = enabled

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.enabled:
            await self.app(scope, receive, send)
            return
        method = str(scope.get("method", "GET"))
        path = str(scope.get("path", ""))
        bucket = match_rate_limit_bucket(method, path)
        if bucket is None:
            await self.app(scope, receive, send)
            return
        client = scope.get("client")
        client_ip = str(client[0]) if client else "unknown"
        decision = self.limiter.check(bucket, client_ip)
        if not decision.allowed:
            retry_after = max(1, math.ceil(decision.retry_after))
            response = JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "code": "rate_limit_exceeded",
                        "message": f"请求过于频繁，请 {retry_after} 秒后重试",
                        "details": {
                            "bucket": bucket,
                            "limit": decision.limit,
                            "retry_after_seconds": retry_after,
                        },
                    }
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(decision.limit),
                    "X-RateLimit-Remaining": "0",
                },
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


__all__ = [
    "DEFAULT_RATE_LIMITS",
    "RateLimitDecision",
    "RateLimitMiddleware",
    "RateLimitRule",
    "SlidingWindowRateLimiter",
    "match_rate_limit_bucket",
]
