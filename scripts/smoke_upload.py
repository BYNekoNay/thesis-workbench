"""冒烟脚本用：模板 + 论文 → 规则确认 → 审计报告。

复用 tests/fixtures 的 DOCX 生成器（PYTHONPATH 已包含仓库根），
对本地 API 发真实 HTTP 请求，路径与用户在 Swagger 里点的一致。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import httpx

from tests.fixtures.docx_files import build_bad_thesis, build_template_docx

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


def _sign(ax_client: httpx.Client, task_id: str, path: Path, role: str) -> dict:
    with path.open("rb") as handle:
        response = ax_client.post(
            f"/api/v1/tasks/{task_id}/artifacts",
            files={"file": (path.name, handle, DOCX_MIME)},
            data={"role": role},
        )
    response.raise_for_status()
    return response.json()


def main(base_url: str) -> int:
    kinds: list[str] = []
    audit: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        template = build_template_docx(root / "template.docx")
        thesis = build_bad_thesis(root / "thesis.docx")

        with httpx.Client(base_url=base_url, timeout=60.0) as client:
            created = client.post("/api/v1/tasks", json={"goal": "按模板检查论文格式"})
            created.raise_for_status()
            body = created.json()
            task_id = body["task"]["id"]

            template_artifact = _sign(client, task_id, template, "template")
            thesis_artifact = _sign(client, task_id, thesis, "thesis")

            # plan → inspection → rules
            for _ in range(3):
                pending = body["pending_confirmation"]
                if pending is None:
                    break
                kinds.append(pending["kind"])
                resolved = client.post(
                    f"/api/v1/tasks/{task_id}/confirmations/{pending['id']}",
                    json={"decision": "approved"},
                )
                resolved.raise_for_status()
                body = resolved.json()

            pack_response = client.get(f"/api/v1/tasks/{task_id}/rules")
            pack_response.raise_for_status()
            pack = pack_response.json()

            audit_response = client.get(f"/api/v1/tasks/{task_id}/audit")
            audit = audit_response.json() if audit_response.status_code == 200 else {}

            detail = client.get(f"/api/v1/tasks/{task_id}")
            detail.raise_for_status()
            artifacts = sorted(item["name"] for item in detail.json()["artifacts"])

    counts = audit.get("counts") or {}
    ok = bool(
        kinds[:3] == ["task_plan", "inspection_review", "rule_batch"]
        and pack["status"] == "confirmed"
        and len(pack["rules"]) >= 10
        and counts.get("P1", 0) >= 4
        and counts.get("P2", 0) >= 1
        and audit.get("checksum")
        and all(finding["locator"].startswith("docx:") for finding in audit["findings"])
        and template_artifact["sha256"]
        and thesis_artifact["sha256"]
    )
    print(
        json.dumps(
            {
                "ok": ok,
                "task_id": task_id,
                "status": body["task"]["status"],
                "pending_confirmation": (body["pending_confirmation"] or {}).get("kind"),
                "confirmations": kinds,
                "rule_pack": {
                    "id": pack["pack_id"],
                    "version": pack["version"],
                    "status": pack["status"],
                    "rules": len(pack["rules"]),
                },
                "audit_counts": counts,
                "audit_checksum": audit.get("checksum"),
                "findings": len(audit.get("findings") or []),
                "artifacts": artifacts,
            },
            ensure_ascii=False,
        )
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"))
