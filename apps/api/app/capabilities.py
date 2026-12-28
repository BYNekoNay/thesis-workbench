"""能力探测：数据库 / Redis / LibreOffice / 模型网关。

健康检查必须区分四种状态，因为计划要求能力缺口**可见**而不是静默降级：

- ``ok``         实测可用
- ``unavailable`` 配置了或期望存在，但当前不可用
- ``disabled``    未配置，按设计不启用（例如没有设置 redis_url）
- ``error``       探测本身抛异常（配置错误、权限问题等）
"""

from __future__ import annotations

import shutil
import subprocess
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict

import redis
from redis.exceptions import RedisError
from sqlalchemy import Engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import ModelProvider, Settings

CheckStatus = Literal["ok", "unavailable", "disabled", "error"]

SOFFICE_CANDIDATES: tuple[Path, ...] = (
    Path(r"C:\Program Files\LibreOffice\program\soffice.exe"),
    Path(r"C:\Program Files (x86)\LibreOffice\program\soffice.exe"),
    Path("/usr/bin/soffice"),
    Path("/usr/local/bin/soffice"),
    Path("/opt/libreoffice/program/soffice"),
    Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
)


class CheckPayload(TypedDict):
    status: CheckStatus
    detail: str
    required: bool
    latency_ms: float | None


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    status: CheckStatus
    detail: str
    required: bool = False
    latency_ms: float | None = None

    def as_dict(self) -> CheckPayload:
        return {
            "status": self.status,
            "detail": self.detail,
            "required": self.required,
            "latency_ms": None if self.latency_ms is None else round(self.latency_ms, 2),
        }


def find_soffice(override: Path | None = None) -> Path | None:
    if override is not None:
        return override
    found = shutil.which("soffice")
    if found:
        return Path(found)
    for candidate in SOFFICE_CANDIDATES:
        if candidate.exists():
            return candidate
    return None


def _describe_target(url: str) -> str:
    """只暴露 host/db，绝不回显口令。"""
    parsed = make_url(url)
    backend = parsed.get_backend_name()
    if backend == "sqlite":
        return f"sqlite:{parsed.database}"
    host = parsed.host or "?"
    port = parsed.port or ""
    database = parsed.database or ""
    suffix = f"{host}:{port}" if port else host
    return f"{backend}:{suffix}/{database}"


def check_database(engine: Engine, *, timeout_s: float = 5.0) -> CheckResult:
    started = time.perf_counter()
    dialect = engine.dialect.name
    try:
        with engine.connect() as conn:
            timeout_ms = max(1, int(timeout_s * 1000))
            if dialect == "sqlite":
                conn.execute(text(f"PRAGMA busy_timeout = {timeout_ms}"))
                # SELECT 1 不读取数据库文件；查询 schema 表才会真正触发锁竞争与文件可达性校验。
                conn.execute(text("SELECT 1 FROM sqlite_master LIMIT 1"))
            elif dialect.startswith("postgresql"):
                conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
                conn.execute(text("SELECT 1"))
            else:
                conn.execute(text("SELECT 1"))
        version = "?"
        try:
            with engine.connect() as conn:
                if dialect == "sqlite":
                    version = str(conn.execute(text("SELECT sqlite_version()")).scalar_one())
                    detail = f"sqlite {version} @ {engine.url.database}"
                else:
                    version = str(conn.execute(text("SELECT version()")).scalar_one()).split(",")[0]
                    detail = f"{_describe_target(str(engine.url))} ({version})"
        except SQLAlchemyError:
            detail = f"{dialect} 可达，但版本查询失败"
        return CheckResult(
            name="db",
            status="ok",
            detail=detail,
            required=True,
            latency_ms=(time.perf_counter() - started) * 1000,
        )
    except SQLAlchemyError as exc:
        return CheckResult(
            name="db",
            status="unavailable",
            detail=f"数据库不可达：{type(exc).__name__}: {exc}".strip(),
            required=True,
            latency_ms=(time.perf_counter() - started) * 1000,
        )


def check_redis(url: str | None, *, timeout_s: float = 1.0) -> CheckResult:
    if not url:
        return CheckResult(
            name="redis",
            status="disabled",
            detail="未配置 TSW_REDIS_URL，队列与缓存不启用",
        )
    started = time.perf_counter()
    try:
        client = redis.Redis.from_url(
            url, socket_timeout=timeout_s, socket_connect_timeout=timeout_s
        )
        client.ping()
        client.close()
        return CheckResult(
            name="redis",
            status="ok",
            detail=f"redis 可达 @ {_describe_target(url)}",
            latency_ms=(time.perf_counter() - started) * 1000,
        )
    except (RedisError, OSError, ValueError) as exc:
        return CheckResult(
            name="redis",
            status="unavailable",
            detail=f"redis 不可达：{type(exc).__name__}: {exc}".strip(),
            latency_ms=(time.perf_counter() - started) * 1000,
        )


def check_libreoffice(path: Path | None, *, timeout_s: float = 15.0) -> CheckResult:
    binary = find_soffice(path)
    if binary is None:
        return CheckResult(
            name="libreoffice",
            status="unavailable",
            detail="未找到 soffice：渲染复核不可用，0.4 会明确暂停而不是伪造结果",
        )
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return CheckResult(
            name="libreoffice",
            status="error",
            detail=f"soffice 探测失败：{type(exc).__name__}: {exc}",
            latency_ms=(time.perf_counter() - started) * 1000,
        )
    latency = (time.perf_counter() - started) * 1000
    if completed.returncode != 0:
        return CheckResult(
            name="libreoffice",
            status="error",
            detail=f"soffice --version 退出码 {completed.returncode}",
            latency_ms=latency,
        )
    version_line = (completed.stdout or completed.stderr or "").strip().splitlines()
    return CheckResult(
        name="libreoffice",
        status="ok",
        detail=version_line[0] if version_line else f"soffice @ {binary}",
        latency_ms=latency,
    )


def check_model(settings: Settings) -> CheckResult:
    if settings.model_provider is ModelProvider.mock:
        return CheckResult(
            name="model",
            status="ok",
            detail="mock provider：完全离线，不发起网络调用",
        )
    if settings.model_api_key is None:
        return CheckResult(
            name="model",
            status="unavailable",
            detail="provider=openai_compatible 缺 TSW_MODEL_API_KEY（不影响启动，调用前需授权）",
        )
    return CheckResult(
        name="model",
        status="ok",
        detail=f"openai_compatible · model={settings.model_name} · {settings.model_base_url}",
    )


_LIBREOFFICE_CACHE: dict[tuple[str | None, str], tuple[float, CheckResult]] = {}
_LIBREOFFICE_CACHE_TTL_S = 30.0


def reset_libreoffice_cache() -> None:
    _LIBREOFFICE_CACHE.clear()


def probe_libreoffice(path: Path | None, *, timeout_s: float = 1.0) -> CheckResult:
    """带短超时与 30 秒缓存的 LibreOffice 探测，避免拖慢 /health。"""
    binary = find_soffice(path)
    if binary is None:
        # 未安装是瞬时结论，不缓存，便于安装后立即生效。
        return CheckResult(
            name="libreoffice",
            status="unavailable",
            detail="未找到 soffice：渲染复核不可用，0.4 会明确暂停而不是伪造结果",
        )
    key = (str(path) if path is not None else None, str(binary))
    now = time.monotonic()
    cached = _LIBREOFFICE_CACHE.get(key)
    if cached is not None and now - cached[0] < _LIBREOFFICE_CACHE_TTL_S:
        return cached[1]
    result = check_libreoffice(path, timeout_s=timeout_s)
    _LIBREOFFICE_CACHE[key] = (now, result)
    return result


def capabilities_from_checks(results: Sequence[CheckResult]) -> dict[str, bool]:
    """由探测结果推导产品能力标记（前端用于提前降级提示，不猜测）。"""
    libreoffice = next((item for item in results if item.name == "libreoffice"), None)
    return {"render_pdf": bool(libreoffice is not None and libreoffice.status == "ok")}


def probe_all(engine: Engine, settings: Settings) -> list[CheckResult]:
    return [
        CheckResult(name="api", status="ok", detail="API 进程存活", required=True, latency_ms=0.0),
        check_database(engine),
        check_redis(settings.redis_url, timeout_s=settings.short_timeout_s),
        probe_libreoffice(
            settings.libreoffice_path,
            timeout_s=max(0.2, min(settings.short_timeout_s, 1.0)),
        ),
        check_model(settings),
    ]


__all__ = [
    "CheckPayload",
    "CheckResult",
    "CheckStatus",
    "capabilities_from_checks",
    "check_database",
    "check_libreoffice",
    "check_model",
    "check_redis",
    "find_soffice",
    "probe_all",
    "probe_libreoffice",
    "reset_libreoffice_cache",
]
