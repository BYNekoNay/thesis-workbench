"""导出并校验 OpenAPI 契约快照。

无需启动 HTTP 服务：直接调用 ``create_app().openapi()``，以稳定排序写出
``packages/contracts/openapi.json``。CI 使用 ``--check`` 阻止契约漂移。

用法::

    python scripts/export_openapi.py
    python scripts/export_openapi.py --check
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from itertools import islice
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "apps" / "api", ROOT / "packages"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

DEFAULT_OUTPUT = ROOT / "packages" / "contracts" / "openapi.json"


def render_openapi(schema: dict[str, Any] | None = None) -> str:
    if schema is None:
        from app.main import create_app

        schema = create_app().openapi()
    return json.dumps(schema, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导出/校验 OpenAPI 契约快照")
    parser.add_argument(
        "--check",
        action="store_true",
        help="只校验现有 openapi.json 是否与当前代码一致，不写入文件",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"输出路径（默认 {DEFAULT_OUTPUT}）",
    )
    args = parser.parse_args(argv)

    rendered = render_openapi()
    target: Path = args.output
    if args.check:
        if not target.exists():
            print(f"OpenAPI 契约文件不存在：{target}", file=sys.stderr)
            return 1
        current = target.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"OpenAPI 契约漂移：{target} 与当前代码不一致；"
                "请运行 python scripts/export_openapi.py 后提交更新。",
                file=sys.stderr,
            )
            diff = difflib.unified_diff(
                current.splitlines(keepends=True),
                rendered.splitlines(keepends=True),
                fromfile=str(target),
                tofile="rendered-openapi.json",
                n=3,
            )
            print("差异前 60 行：", file=sys.stderr)
            print("".join(islice(diff, 60)), file=sys.stderr, end="")
            return 1
        print(f"OpenAPI 契约一致：{target}")
        return 0

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8", newline="\n")
    print(f"已生成 OpenAPI 契约：{target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
