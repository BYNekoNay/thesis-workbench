"""领域错误。

领域层不知道 HTTP，但每个错误自带稳定的 ``code`` 与建议的 ``status_code``，
API 层只需一次映射即可输出统一错误体（见 ``app/core/errors.py``）。
"""

from __future__ import annotations

from typing import Any


class DomainError(Exception):
    code: str = "domain_error"
    status_code: int = 400

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}


class NotFoundError(DomainError):
    code = "not_found"
    status_code = 404

    def __init__(self, entity: str, entity_id: str) -> None:
        super().__init__(
            f"{entity} {entity_id} 不存在",
            details={"entity": entity, "id": entity_id},
        )


class ConflictError(DomainError):
    code = "conflict"
    status_code = 409


__all__ = ["ConflictError", "DomainError", "NotFoundError"]
