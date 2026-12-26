"""结构化日志。

约束来自计划的 Security Gates：日志、异常和模型调用记录不包含 API Key、全文原文或上传文件内容。
这里只做两件事：JSON 行输出 + 敏感字段脱敏，其余交给调用方显式传字段。
"""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import UTC, datetime
from typing import Any

_SENSITIVE = re.compile(
    r"(api[_-]?key|apikey|authorization|bearer|token|secret|password|passwd|credential)",
    re.IGNORECASE,
)
_REDACTED = "***redacted***"
_EXTRA_FIELDS = ("request_id", "task_id", "event_id", "step_id", "duration_ms", "status", "check")

_STRING_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+"), r"\1" + _REDACTED),
    (
        re.compile(
            r"(?i)((?:api[_-]?key|access[_-]?token|token|secret|password|passwd|pwd)\s*[:=]\s*)"
            r"([^\s&,;]+)"
        ),
        r"\1" + _REDACTED,
    ),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{4,}\b"), _REDACTED),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{8,}\b"), _REDACTED),
    (re.compile(r"(://[^/\s:@]+:)([^@\s/]+)(@)"), r"\1" + _REDACTED + r"\3"),
)


def _redact_string(value: str) -> str:
    result = value
    for pattern, replacement in _STRING_SECRET_PATTERNS:
        result = pattern.sub(replacement, result)
    return result


def redact(value: Any) -> Any:
    """递归脱敏；对 dict 的键名判断，对字符串做密钥形态的遮蔽。"""
    if isinstance(value, dict):
        return {
            key: (_REDACTED if _SENSITIVE.search(str(key)) else redact(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _redact_string(value)
    return value


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for field in _EXTRA_FIELDS:
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(redact(payload), ensure_ascii=False, default=str)


def configure_logging(level: str = "info") -> None:
    """幂等：重复调用不会叠加 handler。"""
    root = logging.getLogger()
    root.setLevel(level.upper())
    for handler in list(root.handlers):
        if getattr(handler, "_tsw_json", False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    handler._tsw_json = True  # type: ignore[attr-defined]
    root.addHandler(handler)
    # 访问日志交给 uvicorn 自己的中间件，避免重复行。
    logging.getLogger("uvicorn.access").propagate = False


__all__ = ["JsonFormatter", "configure_logging", "redact"]
