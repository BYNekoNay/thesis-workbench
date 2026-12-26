"""批量处理论文库：逐篇建任务 → 审计 → 关系检查 → 确定性修复 → 报告。

用法（先启动 API）：

    python scripts/batch_theses.py --source "G:\\毕业论文" --out var/batch/full

产物：
    inputs/                 .doc 转换出的 .docx（原目录不动）
    <论文>/result.docx      有修改时的修复副本
    <论文>/report.json      单篇机器可读报告
    summary.md / summary.csv
    run.json                输入、转换、逐篇结果与总 checksum

退出码：0 表示总验收全部通过；1 表示有未达标项；2 表示参数/环境错误。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "apps" / "api"))
sys.path.insert(0, str(REPO_ROOT))
sys.path.insert(0, str(REPO_ROOT / "packages"))

import httpx  # noqa: E402

from app.batch.runner import PreparedInput, is_guideline, run_batch  # noqa: E402
from app.tools.legacy_doc import convert_doc_dir  # noqa: E402


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="批量处理论文库（确定性修复，不调用模型）")
    parser.add_argument(
        "--source",
        default=os.environ.get("TSW_LIBRARY_DIR"),
        help="论文库目录，例如 G:\\毕业论文；未传时读取 TSW_LIBRARY_DIR",
    )
    parser.add_argument("--out", required=True, help="产物目录，例如 var/batch/<run_id>")
    parser.add_argument("--api", default="http://127.0.0.1:8000", help="API 地址")
    parser.add_argument("--skip-doc", action="store_true", help="不转换 .doc，只处理 .docx")
    parser.add_argument("--no-apply", action="store_true", help="只生成提案，不写入副本")
    parser.add_argument("--school-pack", default=None, help="学校规则包名，例如 panzhihua_thesis")
    parser.add_argument("--limit", type=int, default=None, help="只处理前 N 篇（先做小样验证）")
    parser.add_argument("--timeout", type=float, default=180.0, help="单次请求超时（秒）")
    parser.add_argument(
        "--allow-open-manual",
        action="store_true",
        help="仍有 open 的 P0/P1 人工项也放行（报告会显式标注）",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="复用 --out 下已有 run.json：已成功且输入未变的论文跳过",
    )
    parser.add_argument(
        "--only-failed",
        action="store_true",
        help="只重跑上一次未成功的论文；已成功项原样保留",
    )
    parser.add_argument(
        "--render",
        action="store_true",
        help="用 LibreOffice 渲染 result.docx 为 PDF/PNG；缺失时标 unrendered，不阻塞批处理",
    )
    return parser.parse_args(argv)


def _probe_api(api: str, timeout: float) -> str | None:
    """批量转换前先确认 API 可达；离线时秒退，避免先跑完耗时的 .doc 转换。"""
    try:
        with httpx.Client(base_url=api, timeout=min(timeout, 5.0)) as client:
            response = client.get("/api/v1/health")
    except httpx.HTTPError as exc:
        return f"API 不可用：{api}（{type(exc).__name__}: {exc}）"
    if response.status_code != 200:
        return f"API 不可用：{api}（HTTP {response.status_code}）"
    return None


def _conversion_payload(result: object) -> dict[str, object]:
    files = [asdict(item) for item in getattr(result, "files", ())]
    return {
        "status": getattr(result, "status", "unknown"),
        "error": getattr(result, "error", None),
        "files": files,
    }


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.limit is not None and args.limit < 0:
        print("--limit 必须是非负整数", file=sys.stderr)
        return 2
    if not args.source:
        print("需要 --source 或环境变量 TSW_LIBRARY_DIR", file=sys.stderr)
        return 2
    source = Path(args.source)
    if not source.is_dir():
        print(f"输入目录不存在：{source}", file=sys.stderr)
        return 2
    offline = _probe_api(args.api, args.timeout)
    if offline is not None:
        print(offline, file=sys.stderr)
        return 2

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    prepared: list[PreparedInput] = []
    for path in sorted(source.glob("*.docx")):
        if is_guideline(path):
            print(f"跳过学校规范文件：{path.name}")
            continue
        prepared.append(PreparedInput(source=path, docx=path))

    conversion: dict[str, object] | None = None
    if not args.skip_doc:
        inputs_dir = out_dir / "inputs"
        converted = convert_doc_dir(source, inputs_dir)
        conversion = _conversion_payload(converted)
        if converted.status == "word_unavailable":
            print(f"Word 不可用，.doc 无法转换：{converted.error}", file=sys.stderr)
        for item in converted.files:
            src = Path(item.source)
            if is_guideline(src):
                continue
            docx = Path(item.target) if item.status in {"ok", "skipped"} else None
            prepared.append(PreparedInput(source=src, docx=docx, converted=True))

    prepared.sort(key=lambda item: item.source.name)
    if args.limit is not None:
        prepared = prepared[: args.limit]

    with httpx.Client(base_url=args.api, timeout=args.timeout) as client:
        health = client.get("/api/v1/health")
        if health.status_code != 200:
            print(f"API 不可用：{args.api}", file=sys.stderr)
            return 2
        result = run_batch(
            client,
            prepared,
            out_dir,
            apply=not args.no_apply,
            school_pack=args.school_pack,
            conversion=conversion,
            allow_open_manual=args.allow_open_manual,
            resume=args.resume,
            only_failed=args.only_failed,
            render=args.render,
        )

    print(
        json.dumps({"accepted": result.accepted, "checksum": result.checksum}, ensure_ascii=False)
    )
    for report in result.files:
        payload = report.payload
        checks = payload.get("verification") or {}
        print(
            f"- {payload.get('file')}: status={payload.get('status')} "
            f"applied={(payload.get('edits') or {}).get('applied', 0)} "
            f"deterministic={checks.get('deterministic_issues', '-')}"
        )
    if result.failures:
        print("未达标：" + "、".join(result.failures), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
