"""Artifact 角色与文件引用。

角色由**用户**在上传或后续修正时决定，解析器不猜。
``ArtifactFile`` 是工具层能看到的全部文件信息：不含存储根路径，避免把目录结构泄露给模型。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path


class ArtifactRole(StrEnum):
    template = "template"
    guideline = "guideline"
    thesis = "thesis"
    other = "other"


def parse_role(value: str) -> ArtifactRole:
    try:
        return ArtifactRole(value)
    except ValueError as exc:
        allowed = "、".join(role.value for role in ArtifactRole)
        raise ValueError(f"未知文件角色 {value!r}，允许：{allowed}") from exc


@dataclass(frozen=True, slots=True)
class ArtifactFile:
    artifact_id: str
    path: Path
    filename: str
    media_type: str
    sha256: str
    size_bytes: int


ArtifactLookup = Callable[[str], ArtifactFile]


__all__ = ["ArtifactFile", "ArtifactLookup", "ArtifactRole", "parse_role"]
