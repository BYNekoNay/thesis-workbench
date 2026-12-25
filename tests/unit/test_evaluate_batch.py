"""批量回归对比：改善、回退、新增与缺失。"""

from __future__ import annotations

from typing import Any

from scripts.evaluate_batch import compare_runs


def _payload(
    name: str,
    *,
    after: int,
    remaining: int,
    manual: list[dict[str, Any]] | None = None,
    status: str = "ok",
    coverage: float = 1.0,
    node_delta: int = 0,
    converged: bool = True,
    source_unchanged: bool = True,
) -> dict[str, Any]:
    return {
        "file": name,
        "status": status,
        "audit": {
            "skipped": False,
            "counts": {"P1": 5, "P2": 3},
            "after_counts": {"P1": after, "P2": 0},
        },
        "quality": {
            "remaining_auto_fixable": remaining,
            "manual_items": manual or [],
            "coverage": {"coverage_ratio": coverage},
            "converged": converged,
        },
        "verification": {
            "node_delta": node_delta,
            "deterministic_issues": 0,
            "source_sha_unchanged": source_unchanged,
        },
        "result": {"sha256": f"{name}-sha"},
    }


def _manual(fingerprint: str) -> dict[str, Any]:
    return {"fingerprint": fingerprint, "status": "open", "code": "audit:test"}


def test_compare_reports_improved_regressed_new_and_missing() -> None:
    baseline = {
        "checksum": "base",
        "accepted": False,
        "files": [
            _payload("A.docx", after=2, remaining=1, manual=[_manual("m1")]),
            _payload("B.docx", after=1, remaining=0),
            _payload("D.docx", after=0, remaining=0),
        ],
    }
    current = {
        "checksum": "cur",
        "accepted": False,
        "files": [
            _payload("A.docx", after=1, remaining=0),
            _payload("B.docx", after=4, remaining=2, manual=[_manual("m2")]),
            _payload("C.docx", after=0, remaining=0),
        ],
    }

    report = compare_runs(baseline, current)
    assert report["summary"]["improved"] == ["A.docx"]
    assert report["summary"]["regressed"] == ["B.docx"]
    assert report["summary"]["new"] == ["C.docx"]
    assert report["summary"]["missing"] == ["D.docx"]
    assert report["summary"]["source_unchanged"] == 3
    assert report["summary"]["converged"] == 3
    assert report["summary"]["manual_by_code"] == {"audit:test": 1}
    regressed = next(row for row in report["files"] if row["file"] == "B.docx")
    assert any("改后 P1+P2" in reason for reason in regressed["reasons"])
    assert any("新增人工项" in reason for reason in regressed["reasons"])
    assert not any("原稿哈希" in reason for reason in regressed["reasons"])
