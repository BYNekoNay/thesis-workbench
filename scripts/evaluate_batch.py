"""对比两次批量 run.json，输出回归指标。

用法：

    python scripts/evaluate_batch.py --baseline var/batch/a/run.json --current var/batch/b/run.json

产物：终端 Markdown + 可选 ``--json`` 文件。默认有回退项时退出码 1，
便于在本机评测循环里直接当门禁；只看报告时加 ``--no-fail``。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _p1p2(counts: Any) -> int | None:
    if not isinstance(counts, dict) or not counts:
        return None
    return int(counts.get("P1", 0)) + int(counts.get("P2", 0))


def _open_items(items: Any) -> list[dict[str, Any]]:
    if not isinstance(items, list):
        return []
    return [
        item
        for item in items
        if isinstance(item, dict) and str(item.get("status") or "open") == "open"
    ]


def _open_fingerprints(items: Any) -> list[str]:
    values = [str(item.get("fingerprint") or item.get("code") or "") for item in _open_items(items)]
    return sorted(value for value in values if value)


def _metrics(payload: dict[str, Any]) -> dict[str, Any]:
    audit = payload.get("audit") or {}
    quality = payload.get("quality") or {}
    verification = payload.get("verification") or {}
    coverage = quality.get("coverage") or {}
    manual = quality.get("manual_items") or payload.get("manual_items") or []
    resolved = quality.get("resolved")
    return {
        "status": payload.get("status"),
        "checksum": payload.get("checksum"),
        "p1p2_before": _p1p2(audit.get("counts")),
        "p1p2_after": _p1p2(audit.get("after_counts")),
        "resolved": len(resolved) if isinstance(resolved, list) else audit.get("resolved"),
        "remaining_auto_fixable": quality.get("remaining_auto_fixable"),
        "manual_open": len(_open_fingerprints(manual)),
        "manual_total": len(manual) if isinstance(manual, list) else 0,
        "manual_fingerprints": _open_fingerprints(manual),
        "manual_codes": sorted(
            {str(item.get("code") or "") for item in _open_items(manual) if item.get("code")}
        ),
        "converged": quality.get("converged"),
        "source_sha_unchanged": verification.get("source_sha_unchanged"),
        "coverage_ratio": coverage.get("coverage_ratio"),
        "node_delta": verification.get("node_delta"),
        "deterministic_issues": verification.get("deterministic_issues"),
        "result_sha256": (payload.get("result") or {}).get("sha256"),
    }


def _number(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _verdict(before: dict[str, Any], after: dict[str, Any]) -> tuple[str, list[str]]:
    reasons: list[str] = []
    if before.get("status") == "ok" and after.get("status") != "ok":
        reasons.append("状态由 ok 变为失败")
    for key, label in (
        ("p1p2_after", "改后 P1+P2"),
        ("remaining_auto_fixable", "自动可修残余"),
        ("deterministic_issues", "确定性缺陷"),
        ("manual_open", "open 人工项"),
    ):
        old, new = _number(before.get(key)), _number(after.get(key))
        if old is not None and new is not None and new > old:
            reasons.append(f"{label} {old:g}→{new:g}")
    old_ratio = _number(before.get("coverage_ratio"))
    new_ratio = _number(after.get("coverage_ratio"))
    if old_ratio is not None and new_ratio is not None and new_ratio < old_ratio:
        reasons.append(f"覆盖率 {old_ratio:.0%}→{new_ratio:.0%}")
    if before.get("converged") is True and after.get("converged") is not True:
        reasons.append("修复未收敛")
    if before.get("source_sha_unchanged") is True and after.get("source_sha_unchanged") is not True:
        reasons.append("原稿哈希发生变化")
    new_manual = set(after.get("manual_fingerprints") or []) - set(
        before.get("manual_fingerprints") or []
    )
    if new_manual:
        reasons.append(f"新增人工项 {len(new_manual)} 条")
    return ("regressed" if reasons else "ok", reasons)


def compare_runs(baseline: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    before_by_name = {
        str(item.get("file")): item for item in baseline.get("files") or [] if item.get("file")
    }
    rows: list[dict[str, Any]] = []
    for payload in current.get("files") or []:
        name = str(payload.get("file") or "")
        old = before_by_name.get(name)
        before = _metrics(old) if old is not None else {}
        after = _metrics(payload)
        verdict, reasons = _verdict(before, after) if old is not None else ("new", [])
        rows.append(
            {
                "file": name,
                "before": before,
                "after": after,
                "verdict": verdict,
                "reasons": reasons,
            }
        )
    regressed = [row["file"] for row in rows if row["verdict"] == "regressed"]
    improved = [
        row["file"]
        for row in rows
        if row["verdict"] == "ok"
        and _number(row["after"].get("p1p2_after")) is not None
        and _number(row["before"].get("p1p2_after")) is not None
        and float(row["after"]["p1p2_after"]) < float(row["before"]["p1p2_after"])
    ]
    missing = sorted(set(before_by_name) - {row["file"] for row in rows})
    manual_by_code: dict[str, int] = {}
    for row in rows:
        for code in row["after"].get("manual_codes") or []:
            manual_by_code[code] = manual_by_code.get(code, 0) + 1
    converged = sum(1 for row in rows if row["after"].get("converged") is True)
    source_unchanged = sum(1 for row in rows if row["after"].get("source_sha_unchanged") is True)
    return {
        "baseline": {
            "checksum": baseline.get("checksum"),
            "accepted": baseline.get("accepted"),
            "files": len(before_by_name),
        },
        "current": {
            "checksum": current.get("checksum"),
            "accepted": current.get("accepted"),
            "files": len(current.get("files") or []),
        },
        "files": rows,
        "summary": {
            "regressed": regressed,
            "improved": improved,
            "new": [row["file"] for row in rows if row["verdict"] == "new"],
            "missing": missing,
            "converged": converged,
            "source_unchanged": source_unchanged,
            "manual_by_code": manual_by_code,
        },
    }


def _markdown(report: dict[str, Any]) -> str:
    summary = report["summary"]
    lines = [
        "# 批量回归对比",
        "",
        f"- 基线 checksum：{report['baseline']['checksum']}",
        f"- 当前 checksum：{report['current']['checksum']}",
        f"- 回退：{len(summary['regressed'])} · 改善：{len(summary['improved'])} · "
        f"新增：{len(summary['new'])} · 缺失：{len(summary['missing'])}",
        f"- 原稿未变：{summary['source_unchanged']}/{report['current']['files']} · "
        f"收敛：{summary['converged']}/{report['current']['files']}",
        *(
            [
                "- 人工项按规则："
                + "、".join(f"{code}={count}" for code, count in summary["manual_by_code"].items())
            ]
            if summary["manual_by_code"]
            else []
        ),
        "",
        "| 文件 | 状态 | 改前 P1+P2 | 改后 P1+P2 | 剩余自动可修 | open 人工项 "
        "| 覆盖率 | 节点变化 | 结论 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for row in report["files"]:
        before, after = row["before"], row["after"]
        ratio = after.get("coverage_ratio")
        coverage = "-" if ratio is None else f"{float(ratio):.0%}"
        verdict = {"regressed": "回退", "new": "新增", "ok": "正常"}[row["verdict"]]
        reason = "；".join(row["reasons"])
        lines.append(
            "| {file} | {status} | {before} | {after} | {auto} | {manual} | {coverage} "
            "| {nodes} | {verdict}{reason} |".format(
                file=row["file"],
                status=after.get("status"),
                before="-" if before.get("p1p2_after") is None else before["p1p2_after"],
                after="-" if after.get("p1p2_after") is None else after["p1p2_after"],
                auto=(
                    "-"
                    if after.get("remaining_auto_fixable") is None
                    else after["remaining_auto_fixable"]
                ),
                manual=after.get("manual_open", 0),
                coverage=coverage,
                nodes="-" if after.get("node_delta") is None else after["node_delta"],
                verdict=verdict,
                reason=f"：{reason}" if reason else "",
            )
        )
    if summary["regressed"]:
        lines.extend(["", "## 回退文件", *[f"- {name}" for name in summary["regressed"]]])
    return "\n".join(lines) + "\n"


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="对比两次批量 run.json")
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--current", required=True, type=Path)
    parser.add_argument("--json", type=Path, default=None, help="把完整对比写成 JSON")
    parser.add_argument("--no-fail", action="store_true", help="有回退也返回 0")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    report = compare_runs(_load(args.baseline), _load(args.current))
    print(_markdown(report))
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    if report["summary"]["regressed"] and not args.no_fail:
        return 1
    return 0


__all__ = ["compare_runs", "main"]


if __name__ == "__main__":
    sys.exit(main())
