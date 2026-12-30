"""自包含《论文规范体检与修复审计报告》HTML 渲染（可浏览器阅读 / 打印存 PDF）。"""

from __future__ import annotations

from html import escape
from typing import Any

_STATUS_TEXT = {"pass": "通过", "warn": "提醒", "fail": "阻断"}
_STATUS_ICON = {"pass": "✓", "warn": "!", "fail": "✕"}


def _h(value: Any) -> str:
    return escape(str(value if value is not None else ""))


def _short_sha(value: str | None) -> str:
    if not value:
        return "—"
    return _h(value)


def _check_row(check: dict[str, Any]) -> str:
    status = str(check.get("status") or "warn")
    if status not in _STATUS_TEXT:
        status = "warn"
    count = check.get("count")
    count_badge = f'<span class="count">{_h(count)}</span>' if count else ""
    locator = check.get("locator")
    locator_html = f'<div class="locator">定位：{_h(locator)}</div>' if locator else ""
    return (
        f'<tr class="check-row status-{status}">'
        f'<td class="check-icon"><span class="badge">{_STATUS_ICON[status]}</span></td>'
        f'<td><div class="label">{_h(check.get("label"))}{count_badge}</div>'
        f'<div class="detail">{_h(check.get("detail"))}</div>{locator_html}</td>'
        f'<td class="check-status">{_STATUS_TEXT[status]}</td>'
        "</tr>"
    )


def _summary_cards(counts: dict[str, Any]) -> str:
    cards = []
    for key in ("P0", "P1", "P2", "P3"):
        value = counts.get(key, 0)
        cards.append(
            f'<div class="metric metric-{key.lower()}"><div class="metric-label">{key}</div>'
            f'<div class="metric-value">{_h(value)}</div></div>'
        )
    return "".join(cards)


def _plan_rows(audit: dict[str, Any]) -> str:
    plans = list(audit.get("patch_plans") or []) + list(audit.get("suggestion_plans") or [])
    applied = [plan for plan in plans if plan.get("status") == "applied"]
    if not applied:
        return '<p class="muted">本次尚无已应用的 ChangeSet。</p>'
    rows = []
    for plan in applied:
        operations = list(plan.get("operations") or [])
        op_items = []
        for operation in operations[:20]:
            op_items.append(
                f"<li><code>{_h(operation.get('op'))}</code> · "
                f"{_h(operation.get('target_locator'))}</li>"
            )
        if len(operations) > 20:
            op_items.append(f"<li>… 其余 {len(operations) - 20} 项略</li>")
        rows.append(
            "<tr>"
            f"<td><code>{_h(plan.get('id'))}</code></td>"
            f"<td>{_STATUS_TEXT.get(str(plan.get('status')), _h(plan.get('status')))}</td>"
            f'<td class="ops"><ul>{"".join(op_items) or "<li>无操作项</li>"}</ul></td>'
            f"<td>{_h(plan.get('applied_at') or '—')}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr><th>ChangeSet</th><th>状态</th><th>已应用操作</th>"
        "<th>应用时间</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def _confirmation_rows(audit: dict[str, Any]) -> str:
    confirmations = list(audit.get("confirmations") or [])
    if not confirmations:
        return '<p class="muted">尚无确认或审批记录。</p>'
    rows = []
    for row in confirmations:
        rows.append(
            "<tr>"
            f"<td>{_h(row.get('kind'))}</td>"
            f"<td>{_h(row.get('title') or row.get('summary') or '—')}</td>"
            f"<td>{_h(row.get('status'))}</td>"
            f"<td>{_h(row.get('resolved_by') or '—')}</td>"
            f"<td>{_h(row.get('resolved_at') or '—')}</td>"
            "</tr>"
        )
    return (
        "<table><thead><tr><th>类型</th><th>摘要</th><th>状态</th><th>处理人</th>"
        "<th>处理时间</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def _edit_rows(audit: dict[str, Any]) -> str:
    edits = [row for row in list(audit.get("edits") or []) if row.get("status") == "applied"]
    if not edits:
        return ""
    rows = []
    for edit in edits[:50]:
        rows.append(
            "<tr>"
            f"<td>{_h(edit.get('locator'))}</td>"
            f"<td><code>{_h(edit.get('operation'))}</code></td>"
            f"<td>{_h(edit.get('reason') or '—')}</td>"
            f"<td>{_h(edit.get('applied_at') or '—')}</td>"
            "</tr>"
        )
    return (
        "<h3>其他已应用修改</h3><table><thead><tr><th>定位</th><th>操作</th>"
        "<th>说明</th><th>应用时间</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
    )


def render_audit_report_html(
    *,
    audit: Any,
    preflight_checks: list[dict[str, Any]],
    source_meta: dict[str, Any] | None = None,
    derived_meta: dict[str, Any] | None = None,
    redline_info: dict[str, Any] | None = None,
) -> str:
    """渲染单文件自包含 HTML 报告；无外链、无脚本依赖，内置打印样式。"""
    data = audit.model_dump(mode="json") if hasattr(audit, "model_dump") else dict(audit)
    task = data.get("task") or {}
    rule_pack = data.get("rule_pack") or {}
    summary = data.get("summary") or {}
    counts = summary.get("audit_counts") or {}
    source_meta = source_meta or {}
    derived_meta = derived_meta or {}
    paper_name = (
        source_meta.get("filename")
        or source_meta.get("name")
        or task.get("goal")
        or task.get("id")
        or "未命名论文"
    )
    source_sha = source_meta.get("sha256")
    derived_sha = derived_meta.get("sha256")
    pack_label = (
        f"{rule_pack.get('pack_id') or '未选择'} · v{rule_pack.get('version') or '—'}"
        if rule_pack
        else "未选择规则包"
    )
    checks = list(preflight_checks or [])
    check_rows = "".join(_check_row(item) for item in checks)
    if not check_rows:
        check_rows = '<tr><td colspan="3" class="muted">尚无可用的终审扫描结果。</td></tr>'
    objects_check = next(
        (item for item in checks if item.get("key") == "object_integrity"),
        None,
    )
    objects_detail = (
        _h(objects_check.get("detail")) if objects_check else "尚未执行对象完整性扫描。"
    )
    objects_status = _STATUS_TEXT.get(str((objects_check or {}).get("status")), "提醒")
    redline_html = ""
    if redline_info is not None:
        if redline_info.get("included"):
            redline_html = (
                f'<p class="muted">Word 修订对比稿：已生成 {_h(redline_info.get("path"))}，'
                f"文字变更 {_h(redline_info.get('text_changes', 0))} 处，"
                f"格式变更 {_h(redline_info.get('format_changes', 0))} 处，"
                f"复杂结构跳过 {_h(redline_info.get('skipped_complex', 0))} 处。</p>"
            )
        else:
            redline_html = (
                f'<p class="muted">Word 修订对比稿未生成（{_h(redline_info.get("reason"))}）。</p>'
            )
    checksum = data.get("checksum") or ""
    generated_at = data.get("generated_at") or ""
    derived_note = _short_sha(derived_sha) if derived_sha else "未应用派生稿（与原稿同一指纹）"
    report = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>论文规范体检与修复审计报告 · {_h(paper_name)}</title>
<style>
  :root {{
    --ink: #111827; --muted: #5b6472; --line: #dfe4ec; --bg: #eef1f6;
    --paper: #ffffff; --indigo: #4338ca; --green: #047857; --green-bg: #ecfdf5;
    --amber: #b45309; --amber-bg: #fffbeb; --red: #b91c1c; --red-bg: #fef2f2;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 28px 16px; background: var(--bg); color: var(--ink);
    font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", system-ui, sans-serif;
    font-size: 13px; line-height: 1.65;
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
  }}
  .page {{
    max-width: 920px; margin: 0 auto; background: var(--paper); border: 1px solid var(--line);
    border-radius: 14px; box-shadow: 0 18px 50px -30px rgba(15, 23, 42, .35);
    padding: 36px 42px;
  }}
  header {{
    display: flex; justify-content: space-between; gap: 24px; align-items: flex-start;
    border-bottom: 2px solid #111827; padding-bottom: 16px;
  }}
  .eyebrow {{
    font-size: 11px; letter-spacing: .12em; text-transform: uppercase;
    color: var(--indigo); font-weight: 700; margin: 0 0 4px;
  }}
  h1 {{ font-size: 24px; line-height: 1.25; margin: 0 0 6px; letter-spacing: -.01em; }}
  h2 {{
    font-size: 15px; margin: 28px 0 10px; padding-left: 9px;
    border-left: 3px solid var(--indigo);
  }}
  h3 {{ font-size: 13px; margin: 18px 0 8px; color: #374151; }}
  p {{ margin: 6px 0; }}
  .muted {{ color: var(--muted); }}
  .stamp {{ text-align: right; font-size: 11px; color: var(--muted); white-space: nowrap; }}
  .stamp strong {{
    display: block; font-size: 12px; color: var(--ink); letter-spacing: .08em;
  }}
  .meta {{
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 8px 24px;
    margin: 14px 0 0; padding: 12px 14px; background: #f8fafc;
    border: 1px solid var(--line); border-radius: 8px; font-size: 12px;
  }}
  .meta dt {{ color: var(--muted); margin: 0; font-size: 10.5px; letter-spacing: .04em; }}
  .meta dd {{
    margin: 1px 0 0; word-break: break-all;
    font-family: ui-monospace, Consolas, monospace;
  }}
  .metrics {{
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin: 12px 0 4px;
  }}
  .metric {{
    border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px; background: #fcfcfd;
  }}
  .metric-label {{ font-size: 11px; font-weight: 700; color: var(--muted); }}
  .metric-value {{
    font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; line-height: 1.25;
  }}
  .metric-p0 .metric-value {{ color: var(--red); }}
  .metric-p1 .metric-value {{ color: var(--amber); }}
  table {{ width: 100%; border-collapse: collapse; margin: 6px 0 4px; font-size: 12px; }}
  th {{
    text-align: left; font-size: 10.5px; color: var(--muted); font-weight: 600;
    border-bottom: 1px solid var(--line); padding: 6px 8px;
  }}
  td {{ border-bottom: 1px solid #eef1f5; padding: 8px; vertical-align: top; }}
  .check-icon {{ width: 34px; }}
  .badge {{
    display: inline-flex; width: 20px; height: 20px; border-radius: 50%;
    align-items: center; justify-content: center; font-size: 11px; font-weight: 700;
  }}
  .status-pass .badge {{ background: var(--green-bg); color: var(--green); }}
  .status-warn .badge {{ background: var(--amber-bg); color: var(--amber); }}
  .status-fail .badge {{ background: var(--red-bg); color: var(--red); }}
  .status-pass .check-status {{ color: var(--green); }}
  .status-warn .check-status {{ color: var(--amber); }}
  .status-fail .check-status {{ color: var(--red); }}
  .label {{ font-weight: 600; }}
  .detail {{ color: var(--muted); font-size: 11.5px; margin-top: 1px; }}
  .locator {{
    font-family: ui-monospace, Consolas, monospace; font-size: 10.5px;
    color: var(--muted); margin-top: 2px;
  }}
  .count {{
    display: inline-block; margin-left: 6px; padding: 0 6px; border-radius: 999px;
    background: #eef2ff; color: var(--indigo); font-size: 10px; font-weight: 700;
  }}
  .check-status {{ white-space: nowrap; font-weight: 600; font-size: 11px; width: 44px; }}
  code {{
    font-family: ui-monospace, Consolas, monospace; font-size: 10.5px;
    background: #f1f5f9; padding: 1px 4px; border-radius: 3px;
  }}
  .ops ul {{ margin: 0; padding-left: 16px; }}
  .proof {{
    border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px;
    background: #fafafa;
  }}
  footer {{
    margin-top: 28px; padding-top: 12px; border-top: 1px solid var(--line);
    color: var(--muted); font-size: 10.5px; display: flex;
    justify-content: space-between; gap: 16px;
  }}
  @media print {{
    @page {{ size: A4; margin: 14mm 12mm; }}
    body {{ background: #fff; padding: 0; font-size: 10.5pt; }}
    .page {{
      max-width: none; margin: 0; padding: 0; border: 0;
      border-radius: 0; box-shadow: none;
    }}
    h2 {{ break-after: avoid; }}
    tr {{ break-inside: avoid; }}
    .no-print {{ display: none !important; }}
    .meta {{ background: #f8fafc; }}
  }}
</style>
</head>
<body>
<main class="page">
  <header>
    <div>
      <p class="eyebrow">Thesis Workbench · Preflight Audit</p>
      <h1>论文规范体检与修复审计报告</h1>
      <p class="muted">交稿前终审凭证 · 规则只读执行 · 可打印存档</p>
    </div>
    <div class="stamp">
      <strong>终审报告</strong>
      生成时间：{_h(generated_at)}
    </div>
  </header>

  <dl class="meta">
    <div><dt>论文</dt><dd>{_h(paper_name)}</dd></div>
    <div><dt>规则包版本</dt><dd>{_h(pack_label)}</dd></div>
    <div><dt>原稿 SHA-256</dt><dd>{_short_sha(source_sha)}</dd></div>
    <div><dt>派生稿 SHA-256</dt><dd>{_h(derived_note)}</dd></div>
  </dl>

  <h2>一、P0–P3 体检汇总</h2>
  <div class="metrics">{_summary_cards(counts)}</div>
  <p class="muted">规则包校验和：{_h(rule_pack.get("checksum") or "—")}</p>

  <h2>二、交稿前 60 秒终审 Checklist（7 项）</h2>
  <table>
    <thead><tr><th></th><th>核验项</th><th>结论</th></tr></thead>
    <tbody>{check_rows}</tbody>
  </table>

  <h2>三、对象零丢失凭证</h2>
  <div class="proof">
    <p><strong>图片 / 公式 / 文本框 / 嵌入对象：{objects_status}</strong></p>
    <p class="muted">{objects_detail}</p>
    {redline_html}
  </div>

  <h2>四、已应用 ChangeSet 变更与审批记录</h2>
  <h3>已应用变更</h3>
  {_plan_rows(data)}
  {_edit_rows(data)}
  <h3>审批与确认记录</h3>
  {_confirmation_rows(data)}

  <footer>
    <span>Thesis Workbench 审计报告 · 本文件自包含、不依赖外部资源</span>
    <span>Schema {_h(data.get("schema_version") or "—")} · 审计校验和 {_h(checksum)}</span>
  </footer>
</main>
</body>
</html>
"""
    return report


__all__ = ["render_audit_report_html"]
