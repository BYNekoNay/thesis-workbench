"""由 OpenAPI 契约确定性生成前端 TypeScript 类型。

纯 Python 标准库读取 ``packages/contracts/openapi.json`` 的 ``components.schemas``，
按名称排序生成 ``apps/web/lib/api.generated.ts``。``--check`` 用于 CI 漂移门禁：
现有文件与重新生成结果不一致时返回非零退出码。

用法::

    python scripts/gen_ts_types.py
    python scripts/gen_ts_types.py --check
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONTRACT = ROOT / "packages" / "contracts" / "openapi.json"
DEFAULT_OUTPUT = ROOT / "apps" / "web" / "lib" / "api.generated.ts"

_HEADER = """// 本文件由 scripts/gen_ts_types.py 从 packages/contracts/openapi.json 自动生成。
// 请勿手工编辑；运行 `python scripts/gen_ts_types.py` 重新生成。
/* eslint-disable */
// biome-ignore-all lint: generated file
"""


def _ts_name(name: str) -> str:
    """把 OpenAPI schema 名称转换为合法且稳定的 TypeScript 标识符。"""
    cleaned = re.sub(r"[^0-9A-Za-z_$]", "_", name)
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"_{cleaned}"
    return cleaned


def _ref_name(ref: str) -> str:
    return _ts_name(ref.rsplit("/", 1)[-1])


def _literal(value: Any) -> str:
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _indent(text: str, depth: int) -> str:
    pad = "  " * depth
    return "\n".join(pad + line if line else line for line in text.split("\n"))


def render_schema(schema: Any, depth: int = 0) -> str:
    """把单个 JSON Schema 节点渲染为 TypeScript 类型表达式。"""
    if schema is True or schema == {}:
        return "unknown"
    if schema is False:
        return "never"
    if not isinstance(schema, dict):
        return "unknown"

    if "$ref" in schema:
        return _ref_name(schema["$ref"])

    if "const" in schema:
        return _literal(schema["const"])

    if "enum" in schema:
        members = sorted({_literal(v) for v in schema["enum"]})
        return " | ".join(members) if members else "never"

    for combinator in ("anyOf", "oneOf"):
        if combinator in schema:
            parts = [render_schema(item, depth) for item in schema[combinator]]
            # 去重并保持稳定顺序
            seen: list[str] = []
            for part in parts:
                if part not in seen:
                    seen.append(part)
            return " | ".join(seen) if seen else "unknown"

    if "allOf" in schema:
        parts = [render_schema(item, depth) for item in schema["allOf"]]
        return " & ".join(parts) if parts else "unknown"

    schema_type = schema.get("type")
    if isinstance(schema_type, list):
        members = sorted({render_schema({**schema, "type": t}, depth) for t in schema_type})
        return " | ".join(members)

    if schema_type == "array":
        items = schema.get("items", {})
        return f"Array<{render_schema(items, depth)}>"

    if schema_type == "object" or "properties" in schema or "additionalProperties" in schema:
        return _render_object(schema, depth)

    if schema_type == "string":
        return "string"
    if schema_type in ("integer", "number"):
        return "number"
    if schema_type == "boolean":
        return "boolean"
    if schema_type == "null":
        return "null"

    return "unknown"


def _render_object(schema: dict[str, Any], depth: int) -> str:
    properties = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    additional = schema.get("additionalProperties")

    lines: list[str] = []
    for name in sorted(properties):
        prop_schema = properties[name]
        rendered = render_schema(prop_schema, depth + 1)
        optional = "" if name in required else "?"
        comment = ""
        if isinstance(prop_schema, dict) and prop_schema.get("description"):
            comment = ""  # 描述不写入类型，保持文件精简
        lines.append(f"{name}{optional}: {rendered};{comment}")

    if additional not in (None, False):
        value_type = "unknown" if additional is True else render_schema(additional, depth + 1)
        if not properties:
            return f"Record<string, {value_type}>"
        lines.append(f"[key: string]: {value_type};")

    if not lines:
        return "Record<string, unknown>"

    body = "\n".join(lines)
    return "{\n" + _indent(body, depth + 1) + "\n" + "  " * depth + "}"


def render_types(contract: dict[str, Any]) -> str:
    schemas = contract.get("components", {}).get("schemas", {}) or {}
    chunks: list[str] = [_HEADER]
    for name in sorted(schemas):
        rendered = render_schema(schemas[name], 0)
        chunks.append(f"export type {_ts_name(name)} = {rendered};\n")
    return "\n".join(chunks)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="由 OpenAPI 契约生成/校验前端 TS 类型")
    parser.add_argument("--check", action="store_true", help="只校验漂移，不写入文件")
    parser.add_argument("--contract", type=Path, default=DEFAULT_CONTRACT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    if not args.contract.exists():
        print(f"OpenAPI 契约不存在：{args.contract}", file=sys.stderr)
        return 1
    contract = json.loads(args.contract.read_text(encoding="utf-8"))
    rendered = render_types(contract)
    target: Path = args.output

    if args.check:
        if not target.exists():
            print(f"生成的 TS 类型文件不存在：{target}", file=sys.stderr)
            return 1
        current = target.read_text(encoding="utf-8")
        if current != rendered:
            print(
                f"TS 类型漂移：{target} 与 OpenAPI 契约不一致；"
                "请运行 python scripts/gen_ts_types.py 后提交更新。",
                file=sys.stderr,
            )
            return 1
        print(f"TS 类型与契约一致：{target}")
        return 0

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(rendered, encoding="utf-8", newline="\n")
    schema_count = len(contract.get("components", {}).get("schemas", {}))
    print(f"已生成 TS 类型：{target}（{schema_count} 个 schema）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
