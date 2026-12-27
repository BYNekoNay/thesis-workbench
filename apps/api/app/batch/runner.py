"""批量处理编排：逐篇建任务、审计、关系检查、确定性修复、导出报告。

只做编排，不修改文件本身；所有写入都发生在 API 侧（派生副本）以及本目录的报告。
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from document_ir import DocumentIR
from document_ir.guards import unsafe_empty_paragraph_reason
from document_ir.relations import build_relations
from docx_engine import parse_docx
from render_engine import RenderUnavailable, render_docx
from rule_engine import audit_document
from rule_engine.audit import heading_numbers, is_plausible_heading
from rule_engine.school_packs import SchoolPackError, load_school_pack

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
GUIDELINE_HINTS = ("规范化要求", "格式要求", "撰写规范", "格式规范")


@dataclass(frozen=True, slots=True)
class PreparedInput:
    source: Path
    docx: Path | None
    converted: bool = False


@dataclass(slots=True)
class FileReport:
    name: str
    payload: dict[str, Any]

    @property
    def status(self) -> str:
        return str(self.payload.get("status") or "failed")


@dataclass(slots=True)
class BatchResult:
    files: list[FileReport] = field(default_factory=list)
    conversion: dict[str, Any] | None = None
    checksum: str = ""
    accepted: bool = False
    failures: list[str] = field(default_factory=list)


def is_guideline(path: Path) -> bool:
    return any(hint in path.stem for hint in GUIDELINE_HINTS)


def slugify(name: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", name).strip("._")
    return cleaned[:80] or "document"


def _parse(path: Path) -> DocumentIR:
    return parse_docx(path, filename=path.name, sha256="0" * 64, size_bytes=path.stat().st_size)


def _heading_anomalies(ir: DocumentIR) -> tuple[dict[str, int], list[dict[str, str]]]:
    empty = missing_space = sequence = level_mismatch = unsafe_empty = 0
    manual: list[dict[str, str]] = []
    last: dict[tuple[int, ...], int] = {}
    for node in ir.nodes:
        if node.level is None:
            continue
        text = (node.text or "").strip()
        if not text:
            reason = unsafe_empty_paragraph_reason(node.meta)
            if reason is None:
                empty += 1
            else:
                unsafe_empty += 1
                manual.append(
                    {
                        "code": "unsafe_empty_heading",
                        "locator": node.locator.uri,
                        "message": f"空标题未删除：{reason}",
                    }
                )
            continue
        if not is_plausible_heading(text):
            # 目录行/长句被误套标题样式，不算标题编号问题。
            continue
        parsed = heading_numbers(text)
        if parsed is None:
            continue
        numbers, spaced = parsed
        if not spaced:
            missing_space += 1
        if len(numbers) != node.level:
            level_mismatch += 1
            continue
        prefix = tuple(numbers[:-1])
        previous = last.get(prefix)
        # 章号（H1）是作者自己定的（可能缺章、可能重排），不参与"必须连续"的判定。
        if node.level > 1 and previous is not None and numbers[-1] != previous + 1:
            sequence += 1
        last[prefix] = numbers[-1]
    return (
        {
            "empty": empty,
            "missing_space": missing_space,
            "sequence": sequence,
            "level_mismatch": level_mismatch,
            "unsafe_empty": unsafe_empty,
        },
        manual,
    )


def _reference_gaps(ir: DocumentIR) -> list[str]:
    """字面 ``[n]`` 条目是否连续 1..N；没有字面条目时返回空（交给 needs_review）。"""
    from document_ir.relations import REF_ENTRY_RE

    numbers = [
        int(match.group(1))
        for node in ir.nodes
        if node.kind.value == "paragraph"
        for match in [REF_ENTRY_RE.match(node.text or "")]
        if match is not None
    ]
    if not numbers:
        return []
    expected = list(range(1, len(numbers) + 1))
    if numbers == expected:
        return []
    return [f"参考文献字面条目不连续：{numbers}"]


def _relation_defects(
    ir: DocumentIR,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    report = build_relations(ir)
    # 可自动修复的编号类缺陷；dangling_citation 需要人决定改题注还是改引用，归"人工项"。
    fixable_codes = {"duplicate_number", "numbering_gap", "caption_chapter_mismatch"}
    fixable = [
        {"code": item.code, "locator": item.locator, "message": item.message}
        for item in report.issues
        if item.code in fixable_codes
    ]
    manual = [
        {"code": item.code, "locator": item.locator, "message": item.message}
        for item in report.issues
        if item.code not in fixable_codes and item.severity in {"P0", "P1"}
    ]
    return report.to_dict(), fixable, manual


def _verify(
    source_ir: DocumentIR,
    result_ir: DocumentIR,
    *,
    source_sha: str,
    latest_source_sha: str,
) -> dict[str, Any]:
    relations, fixable, relation_manual = _relation_defects(result_ir)
    reference_gaps = _reference_gaps(result_ir)
    headings, heading_manual = _heading_anomalies(result_ir)
    manual = [*relation_manual, *heading_manual]
    deterministic = (
        len(fixable)
        + headings["missing_space"]
        + headings["empty"]
        + headings["sequence"]
        + len(reference_gaps)
    )
    return {
        "parse_ok": True,
        "source_sha_unchanged": source_sha == latest_source_sha,
        "node_count_before": len(source_ir.nodes),
        "node_count_after": len(result_ir.nodes),
        "node_delta": len(result_ir.nodes) - len(source_ir.nodes),
        "relation_defects": fixable,
        "manual_defects": manual,
        "manual_issue_count": len(manual),
        "reference_gaps": reference_gaps,
        "heading_anomalies": headings,
        "deterministic_issues": deterministic,
        "relations": relations["counts"],
    }


def _canonical(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _report_checksum(payload: dict[str, Any]) -> str:
    stable = {
        key: value
        for key, value in payload.items()
        if key
        not in {
            "timings",
            "task_id",
            "checksum",
            "result",
            "manual_items",
            "needs_review",
            # 渲染结果依赖目标机是否安装 LibreOffice，不能影响可复现 checksum。
            "render",
        }
    }
    result = payload.get("result")
    if isinstance(result, dict):
        # 派生文件名由"随机 edit id"参与生成，每次运行必然不同；只比较内容哈希与大小。
        stable["result"] = {key: result.get(key) for key in ("sha256", "size") if key in result}
    quality = stable.get("quality")
    if isinstance(quality, dict):
        # 人工项的数据库 id/状态会随任务不同而变化；checksum 只比较问题指纹。
        stable["quality"] = {key: value for key, value in quality.items() if key != "manual_items"}
        stable["quality"]["manual_fingerprints"] = sorted(
            (
                str(item.get("fingerprint") or ""),
                str(item.get("severity") or ""),
                str(item.get("locator") or ""),
            )
            for item in quality.get("manual_items") or []
        )
    return hashlib.sha256(_canonical(stable).encode()).hexdigest()


def _upload(client: httpx.Client, task_id: str, path: Path) -> dict[str, Any]:
    with path.open("rb") as handle:
        response = client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": "thesis"},
        )
    response.raise_for_status()
    return response.json()


def _latest_edited(detail: dict[str, Any]) -> dict[str, Any] | None:
    active_id = (detail.get("task") or {}).get("active_artifact_id")
    active = next(
        (
            item
            for item in detail.get("artifacts") or []
            if item["id"] == active_id
            and item["kind"] in {"edited_docx", "patched_docx", "rewritten_docx"}
        ),
        None,
    )
    if active is not None:
        return active
    edited = [
        item
        for item in detail.get("artifacts") or []
        if item["kind"] in {"edited_docx", "patched_docx", "rewritten_docx"}
    ]
    if not edited:
        return None
    return sorted(edited, key=lambda item: item["created_at"])[-1]


def _render_result(
    docx_path: Path,
    folder: Path,
    payload: dict[str, Any],
    *,
    source: bool = False,
) -> None:
    """渲染 DOCX 为 PDF/PNG；失败只记录 ``unrendered``，不影响批处理结果。"""
    try:
        rendered = render_docx(docx_path, folder / "rendered")
        payload["render"] = {
            "status": "ok",
            "pdf": rendered.pdf_path.name,
            "pages": [image.name for image in rendered.page_images],
            "page_count": rendered.page_count,
            "source": source,
        }
    except RenderUnavailable as exc:
        payload["render"] = {"status": "unrendered", "error": str(exc), "source": source}
    except Exception as exc:  # 渲染器崩溃不能吞掉整批结果
        payload["render"] = {
            "status": "unrendered",
            "error": f"{type(exc).__name__}: {exc}",
            "source": source,
        }


def _layout_via_changeset(client: httpx.Client, task_id: str, *, apply: bool) -> dict[str, Any]:
    """统一 ChangeSet 契约：创建排版草稿 → 确认 → 批准 → 应用 → 复核。"""
    out: dict[str, Any] = {
        "created": 0,
        "applied": 0,
        "reused": False,
        "artifact_id": None,
        "verify": {},
        "error": None,
    }
    created = client.post(
        f"/api/v1/tasks/{task_id}/changesets",
        json={"kind": "layout", "title": "批量排版修复"},
    )
    if created.status_code >= 400:
        out["error"] = _error_code(created)
        return out
    changeset = created.json()
    changeset_id = changeset["id"]
    out["created"] = len(changeset.get("items") or [])
    if not apply:
        return out
    confirmed = client.post(f"/api/v1/changesets/{changeset_id}/confirm")
    if confirmed.status_code >= 400:
        out["error"] = _error_code(confirmed)
        return out
    confirmation_id = confirmed.json()["confirmation_id"]
    approved = client.post(
        f"/api/v1/tasks/{task_id}/confirmations/{confirmation_id}",
        json={"decision": "approved"},
    )
    if approved.status_code >= 400:
        out["error"] = _error_code(approved)
        return out
    applied = client.post(f"/api/v1/changesets/{changeset_id}/apply")
    if applied.status_code >= 400:
        out["error"] = _error_code(applied)
        return out
    body = applied.json()
    out["applied"] = len(body.get("applied_item_ids") or [])
    out["reused"] = bool(body.get("reused"))
    out["artifact_id"] = (body.get("artifact") or {}).get("id")
    verified = client.post(f"/api/v1/changesets/{changeset_id}/verify")
    if verified.status_code < 400:
        out["verify"] = verified.json()
    return out


def _process_one(
    client: httpx.Client,
    item: PreparedInput,
    out_dir: Path,
    *,
    apply: bool,
    school_pack: str | None,
    render: bool = False,
) -> FileReport:
    if item.docx is None:
        return FileReport(
            name=item.source.name,
            payload={
                "file": item.source.name,
                "status": "failed",
                "error": "转换失败：没有得到可解析的 .docx",
            },
        )

    # 转换稿与源文件共用同一篇的输出目录，避免 .doc 转出的 .docx 产物目录分裂。
    folder = out_dir / slugify(item.source.stem)
    folder.mkdir(parents=True, exist_ok=True)
    source_ir = _parse(item.docx)
    source_sha = hashlib.sha256(item.docx.read_bytes()).hexdigest()

    task = client.post("/api/v1/tasks", json={"goal": f"批量处理：{item.source.name}"}).json()[
        "task"
    ]
    task_id = task["id"]
    artifact = _upload(client, task_id, item.docx)
    payload: dict[str, Any] = {
        "file": item.source.name,
        "converted_from": item.source.name if item.converted else None,
        "task_id": task_id,
        "input_sha256": source_sha,
        "status": "ok",
        "source": {"sha256": artifact["sha256"], "size": artifact["size_bytes"]},
        "audit": {"skipped": True, "reason": "no_rule_pack"},
        "relations": {},
        "edits": {"created": 0, "applied": 0, "by_reason": {}},
        "layout": {"created": 0, "applied": 0, "reused": False, "audit_before": {}},
        "result": None,
        "needs_review": [],
        "error": None,
    }

    if school_pack:
        seeded = client.post(f"/api/v1/tasks/{task_id}/rules/school", json={"preset": school_pack})
        if seeded.status_code >= 400:
            payload["audit"] = {"skipped": True, "reason": _error_code(seeded)}
        else:
            audited = client.post(f"/api/v1/tasks/{task_id}/audit/run")
            if audited.status_code < 400:
                body = audited.json()
                payload["audit"] = {
                    "skipped": False,
                    "counts": body["counts"],
                    "checksum": body["checksum"],
                    "findings": len(body["report"]["findings"]),
                }
            else:
                payload["audit"] = {"skipped": True, "reason": _error_code(audited)}

    relations = client.post(f"/api/v1/tasks/{task_id}/relations")
    if relations.status_code < 400:
        body = relations.json()
        payload["relations"] = {"counts": body["counts"], "checksum": body["checksum"]}

    reasons: dict[str, int] = {}
    applied_total = 0
    artifacts = [artifact["id"]]
    payload["quality"] = {"status": "skipped", "reason": "no_rule_pack"}

    if school_pack and not payload["audit"].get("skipped"):
        # M4-A：统一走 ChangeSet 契约（创建排版草稿 → 确认 → 批准 → 应用 → 复核）。
        layout = _layout_via_changeset(client, task_id, apply=apply)
        if layout.get("error") and layout["error"] != "nothing_to_fix":
            payload["status"] = "failed"
            payload["error"] = f"changeset: {layout['error']}"
        verify = layout.get("verify") or {}
        remaining = verify.get("remaining") or []
        remaining_fixable = [item for item in remaining if item.get("fixable")]
        remaining_manual = [item for item in remaining if not item.get("fixable")]
        before = payload["audit"].get("counts") or {}
        after = verify.get("counts") or {}
        manual_items: list[dict[str, Any]] = list(verify.get("needs_review") or [])
        for finding in remaining_manual:
            if finding.get("severity") in {"P0", "P1"}:
                manual_items.append(
                    {
                        "fingerprint": f"audit:{finding.get('rule_path')}:{finding.get('locator')}",
                        "code": finding.get("rule_path"),
                        "severity": finding.get("severity"),
                        "locator": finding.get("locator"),
                        "message": finding.get("message"),
                        "suggested_action": finding.get("suggested_action")
                        or "该问题不可自动修复，需人工处理",
                        "status": "open",
                    }
                )
        open_manual = [
            item
            for item in manual_items
            if str(item.get("status") or "open") == "open" and item.get("severity") in {"P0", "P1"}
        ]
        payload["quality"] = {
            "status": "ok",
            "passes": 1,
            "converged": not remaining_fixable,
            "remaining_auto_fixable": len(remaining_fixable),
            "remaining_manual": len(remaining_manual),
            "manual_open": len(open_manual),
            "manual_items": manual_items,
            "coverage": {},
            "resolved": verify.get("resolved") or [],
            "errors": [],
        }
        payload["manual_items"] = manual_items
        payload["edits"] = {"created": 0, "applied": 0, "by_reason": reasons}
        payload["layout"] = {
            "created": layout["created"],
            "applied": layout["applied"],
            "reused": layout["reused"],
            "audit_before": before,
            "error": layout.get("error"),
        }
        payload["audit"] = {
            "skipped": False,
            "counts": before,
            "after_counts": after,
            "checksum": verify.get("checksum") or payload["audit"].get("checksum"),
            "findings": payload["audit"].get("findings", 0),
        }
        payload["needs_review"].extend(manual_items)
        if layout.get("artifact_id"):
            artifacts.append(layout["artifact_id"])
    else:
        # 没有规则包（或审计被跳过）时不做排版修复；结构/编号类问题交由关系检查与
        # 标题异常检测记录为人工项（M4-A 起旧的 /fixes/* 确定性 HTTP 端点已下线）。
        payload["edits"] = {"created": 0, "applied": applied_total, "by_reason": reasons}
        payload["layout"] = {
            "created": 0,
            "applied": 0,
            "reused": False,
            "audit_before": {},
            "error": None,
        }

    detail = client.get(f"/api/v1/tasks/{task_id}").json()
    latest = _latest_edited(detail)
    latest_source = next(
        (row for row in detail.get("artifacts") or [] if row["id"] == artifact["id"]), None
    )
    latest_source_sha = str((latest_source or artifact)["sha256"])

    if latest is not None:
        content = client.get(str(latest["download_path"]))
        content.raise_for_status()
        result_path = folder / "result.docx"
        result_path.write_bytes(content.content)
        payload["result"] = {
            "name": latest["name"],
            "sha256": latest["sha256"],
            "size": latest["size_bytes"],
            "path": str(result_path),
        }
        if render:
            _render_result(result_path, folder, payload)
        result_ir = _parse(result_path)
    else:
        result_ir = source_ir
        if render and item.docx is not None:
            # 没有派生稿时也渲染原稿，供人工做视觉抽查；不冒充“修复结果”。
            _render_result(item.docx, folder, payload, source=True)

    verification = _verify(
        source_ir, result_ir, source_sha=source_sha, latest_source_sha=latest_source_sha
    )
    payload["verification"] = verification
    if verification.get("manual_defects"):
        payload.setdefault("manual_items", [])
        existing_locators = {str(item.get("locator") or "") for item in payload["manual_items"]}
        for defect in verification["manual_defects"]:
            locator = str(defect.get("locator") or "")
            # 同一段空标题可能已经被 structure 的 needs_review 收进来，不再重复。
            if locator in existing_locators:
                continue
            code = str(defect.get("code") or "")
            payload["manual_items"].append(
                {
                    "fingerprint": f"unsafe:{code}:{locator}",
                    "code": code,
                    "severity": "P2",
                    "locator": locator,
                    "message": defect.get("message"),
                    "suggested_action": "该空段落含分节符/分页符/对象，删除会破坏版式，需人工处理",
                    "status": "open",
                }
            )
    if school_pack and not payload["audit"].get("skipped"):
        try:
            pack = load_school_pack(school_pack)
            after = audit_document(result_ir, pack)
            before = payload["layout"].get("audit_before") or payload["audit"].get("counts") or {}
            payload["audit"]["after_counts"] = after.counts
            payload["audit"]["resolved"] = max(
                0,
                int(before.get("P1", 0))
                + int(before.get("P2", 0))
                - int(after.counts.get("P1", 0))
                - int(after.counts.get("P2", 0)),
            )
        except (SchoolPackError, ValueError) as exc:
            payload["audit"]["after_error"] = str(exc)
    payload["checksum"] = _report_checksum(payload)
    return FileReport(name=item.source.name, payload=payload)


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"HTTP {response.status_code}"
    error = body.get("error")
    if isinstance(error, dict):
        return str(error.get("code") or f"HTTP {response.status_code}")
    return str(error or body.get("code") or f"HTTP {response.status_code}")


def _previous_runs(out_dir: Path) -> dict[str, dict[str, Any]]:
    """读取上一次 run.json 的逐篇结果，供 --resume / --only-failed 跳过已成功项。"""
    path = out_dir / "run.json"
    if not path.exists():
        return {}
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        str(item.get("file")): item
        for item in manifest.get("files") or []
        if isinstance(item, dict) and item.get("file")
    }


def _input_sha(item: PreparedInput) -> str:
    target = item.docx if item.docx is not None else item.source
    if not target.exists():
        return ""
    return hashlib.sha256(target.read_bytes()).hexdigest()


def run_batch(
    client: httpx.Client,
    prepared: list[PreparedInput],
    out_dir: Path,
    *,
    apply: bool = True,
    school_pack: str | None = None,
    conversion: dict[str, Any] | None = None,
    allow_open_manual: bool = False,
    resume: bool = False,
    only_failed: bool = False,
    render: bool = False,
) -> BatchResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    result = BatchResult(conversion=conversion)
    previous = _previous_runs(out_dir) if (resume or only_failed) else {}
    for item in prepared:
        item_sha = _input_sha(item)
        old = previous.get(item.source.name)
        skip = False
        if old is not None and str(old.get("status")) == "ok":
            if only_failed:
                # 只重跑失败项：成功项原样保留，不重复消耗修复与模型调用。
                skip = True
            elif resume and str(old.get("input_sha256") or "") == item_sha:
                skip = True
        if skip and old is not None:
            result.files.append(FileReport(name=item.source.name, payload=dict(old)))
            continue

        try:
            report = _process_one(
                client, item, out_dir, apply=apply, school_pack=school_pack, render=render
            )
        except Exception as exc:  # 单篇失败不阻断整批，但必须显式记录
            report = FileReport(
                name=item.source.name,
                payload={
                    "file": item.source.name,
                    "status": "failed",
                    "error": f"{type(exc).__name__}: {exc}",
                },
            )
        report.payload.setdefault("input_sha256", item_sha)
        result.files.append(report)
        folder = out_dir / slugify(item.source.stem)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.json").write_text(
            json.dumps(report.payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (folder / "quality.json").write_text(
            json.dumps(
                {
                    "file": report.payload.get("file"),
                    "status": report.payload.get("status"),
                    "quality": report.payload.get("quality"),
                    "audit": report.payload.get("audit"),
                    "verification": report.payload.get("verification"),
                    "manual_items": report.payload.get("manual_items") or [],
                    "result": report.payload.get("result"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        # 每篇结束即原子落盘 manifest：中途崩溃或超时也能用 --resume / --only-failed 续跑。
        _write_manifest(out_dir, result, final=False)

    for report in result.files:
        checks = report.payload.get("verification") or {}
        quality = report.payload.get("quality") or {}
        failed = report.status != "ok" or checks.get("deterministic_issues", 1) != 0
        if quality.get("status") == "ok":
            coverage = quality.get("coverage") or {}
            failed = failed or not quality.get("converged")
            failed = failed or int(quality.get("remaining_auto_fixable") or 0) != 0
            failed = failed or int(coverage.get("unchecked_count") or 0) != 0
            if not allow_open_manual:
                failed = failed or int(quality.get("manual_open") or 0) != 0
        if failed:
            result.failures.append(report.name)
    result.accepted = not result.failures
    result.checksum = hashlib.sha256(
        _canonical(
            {
                "files": [
                    {"file": item.name, "checksum": item.payload.get("checksum")}
                    for item in result.files
                ],
                "conversion": (conversion or {}).get("status"),
            }
        ).encode()
    ).hexdigest()
    _write_outputs(result, out_dir)
    _write_manifest(out_dir, result, final=True)
    return result


def _write_manifest(out_dir: Path, result: BatchResult, *, final: bool) -> None:
    payload = {
        "checksum": result.checksum if final else "",
        "accepted": result.accepted if final else False,
        "partial": not final,
        "conversion": result.conversion,
        "files": [item.payload for item in result.files],
    }
    target = out_dir / "run.json"
    temporary = out_dir / "run.json.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(target)


def _issue_total(payload: dict[str, Any], key: str) -> int | str:
    """改前/改后的 P1+P2 总数；没有规则包或没有复核结果时返回 ``-``。"""
    audit = payload.get("audit") or {}
    if audit.get("skipped"):
        return "-"
    counts = audit.get(key) or {}
    if not counts:
        return "-"
    return int(counts.get("P1", 0)) + int(counts.get("P2", 0))


def _resolved_total(payload: dict[str, Any]) -> int | str:
    quality = payload.get("quality") or {}
    resolved = quality.get("resolved")
    if isinstance(resolved, list):
        return len(resolved)
    audit = payload.get("audit") or {}
    return audit.get("resolved", "-")


def _write_outputs(result: BatchResult, out_dir: Path) -> None:
    lines = ["# 毕业论文批量处理报告", ""]
    lines.append(f"- 文件数：{len(result.files)}")
    lines.append(f"- 未达标：{len(result.failures)}")
    lines.append("")
    lines.append(
        "| 文件 | 状态 | 改前(P1/P2) | 改后(P1/P2) | 已解决 | 编辑 | 已应用 | 排版修复 "
        "| 确定性缺陷 | 自动可修残余 | 人工项(open) | 覆盖率 | 标题问题 | 参考文献缺口 "
        "| 节点变化 | 渲染 |"
    )
    lines.append("| " + " | ".join(["---"] * 16) + " |")
    for report in result.files:
        payload = report.payload
        checks = payload.get("verification") or {}
        headings = checks.get("heading_anomalies") or {}
        quality = payload.get("quality") or {}
        coverage = quality.get("coverage") or {}
        ratio = coverage.get("coverage_ratio")
        coverage_text = "-" if ratio is None else f"{float(ratio):.0%}"
        manual_open = quality.get("manual_open")
        if manual_open is None:
            manual_open = checks.get("manual_issue_count", 0)
        lines.append(
            "| {file} | {status} | {before} | {after} | {resolved} | {created} | {applied} "
            "| {layout} | {issues} | {auto} | {manual} | {coverage} | {head} | {refs} "
            "| {nodes} | {render} |".format(
                file=payload.get("file"),
                status=payload.get("status"),
                before=_issue_total(payload, "counts"),
                after=_issue_total(payload, "after_counts"),
                resolved=_resolved_total(payload),
                created=(payload.get("edits") or {}).get("created", 0),
                applied=(payload.get("edits") or {}).get("applied", 0),
                layout=(payload.get("layout") or {}).get("applied", 0),
                issues=checks.get("deterministic_issues", "-"),
                auto=quality.get("remaining_auto_fixable", "-"),
                manual=manual_open,
                coverage=coverage_text,
                head="/".join(
                    f"{key}={headings.get(key)}"
                    for key in ("missing_space", "empty", "sequence", "level_mismatch")
                ),
                refs=len(checks.get("reference_gaps") or []),
                nodes=checks.get("node_delta", "-"),
                render=(payload.get("render") or {}).get("status", "-"),
            )
        )
    if result.failures:
        lines.extend(["", "## 未达标文件", *[f"- {name}" for name in result.failures]])
    manual_rows: list[str] = []
    for report in result.files:
        checks = report.payload.get("verification") or {}
        defects = report.payload.get("manual_items") or checks.get("manual_defects") or []
        if not defects:
            continue
        manual_rows.append(f"### {report.payload.get('file')}")
        for item in defects:
            severity = item.get("severity") or "-"
            status = item.get("status") or "open"
            manual_rows.append(
                f"- [{severity}][{status}] `{item.get('locator')}` {item.get('message')}"
                f"（{item.get('code')}）"
            )
        manual_rows.append("")
    if manual_rows:
        lines.extend(["", "## 需要人工处理的项（工具不猜）", *manual_rows])
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    header = [
        "file,status,before_p1p2,after_p1p2,resolved,created,applied,layout_applied,"
        "deterministic_issues,remaining_auto_fixable,manual_open,coverage_ratio,"
        "missing_space,empty,sequence,level_mismatch,node_delta,render"
    ]
    for report in result.files:
        payload = report.payload
        checks = payload.get("verification") or {}
        headings = checks.get("heading_anomalies") or {}
        quality = payload.get("quality") or {}
        coverage = quality.get("coverage") or {}
        ratio = coverage.get("coverage_ratio")
        header.append(
            ",".join(
                [
                    str(payload.get("file")),
                    str(payload.get("status")),
                    str(_issue_total(payload, "counts")),
                    str(_issue_total(payload, "after_counts")),
                    str(_resolved_total(payload)),
                    str((payload.get("edits") or {}).get("created", 0)),
                    str((payload.get("edits") or {}).get("applied", 0)),
                    str((payload.get("layout") or {}).get("applied", 0)),
                    str(checks.get("deterministic_issues", -1)),
                    str(quality.get("remaining_auto_fixable", -1)),
                    str(quality.get("manual_open", -1)),
                    "" if ratio is None else f"{float(ratio):.4f}",
                    str(headings.get("missing_space", -1)),
                    str(headings.get("empty", -1)),
                    str(headings.get("sequence", -1)),
                    str(headings.get("level_mismatch", -1)),
                    str(checks.get("node_delta", "")),
                    str((payload.get("render") or {}).get("status", "")),
                ]
            )
        )
    (out_dir / "summary.csv").write_text("\n".join(header) + "\n", encoding="utf-8")


__all__ = [
    "BatchResult",
    "FileReport",
    "PreparedInput",
    "is_guideline",
    "run_batch",
    "slugify",
]
