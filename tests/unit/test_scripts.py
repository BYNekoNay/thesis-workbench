"""PowerShell 脚本必须带 UTF-8 BOM。

Windows PowerShell 5.1 在没有 BOM 时按系统代码页（中文机器是 GBK）解析 .ps1，
脚本里的中文注释和字符串会被拆成非法 token，直接语法报错。这条测试防止
编辑器/工具链在后续修改中默默去掉 BOM。
"""

from __future__ import annotations

from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
PS1_FILES = sorted(SCRIPTS_DIR.glob("*.ps1"), key=lambda path: path.name)


def test_scripts_directory_is_not_empty() -> None:
    assert PS1_FILES, "scripts/*.ps1 不见了"


@pytest.mark.parametrize("path", PS1_FILES, ids=[path.name for path in PS1_FILES])
def test_ps1_has_utf8_bom(path: Path) -> None:
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf"), (
        f"{path.name} 缺少 UTF-8 BOM：PowerShell 5.1 会按 GBK 解析中文并报语法错误"
    )
    assert raw.decode("utf-8-sig").strip()


def test_scripts_reference_only_existing_helpers() -> None:
    """冒烟脚本依赖 scripts/db_check.py，缺了就会在运行期才炸。"""
    assert (SCRIPTS_DIR / "db_check.py").is_file()
    assert (SCRIPTS_DIR / "common.ps1").is_file()
