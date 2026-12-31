"""《导师意见逐条修改回复表》自包含 HTML 渲染（浏览器可直接阅读 / 打印存 PDF）。"""

from __future__ import annotations

from html import escape
from typing import Any

_STATUS_CLASS = {
    "已应用": "applied",
    "已接受待应用": "accepted",
    "待审阅": "pending",
    "已拒绝": "rejected",
    "未处理": "none",
}


def _h(value: Any) -> str:
    return escape(str(value if value is not None else ""))


def _cell(value: Any, *, mono: bool = False) -> str:
    text = _h(value).replace("\n", "<br />")
    return f'<td class="mono">{text}</td>' if mono else f"<td>{text}</td>"


def _row(item: dict[str, Any]) -> str:
    status = str(item.get("status_label") or "未处理")
    css = _STATUS_CLASS.get(status, "none")
    locator = item.get("locator")
    locator_html = (
        f'<div class="locator">{_h(locator)}</div>' if locator else '<div class="locator">—</div>'
    )
    author = item.get("author") or "—"
    date = item.get("date") or ""
    meta = f"{_h(author)}" + (f" · {_h(date)}" if date else "")
    return (
        f'<tr class="status-{css}">'
        f'<td class="seq">{_h(item.get("seq"))}</td>'
        f'<td class="where"><div>{_h(item.get("locator_label"))}</div>{locator_html}'
        f'<div class="author">{meta}</div></td>'
        f'<td class="comment">{_h(item.get("comment_text"))}'
        f"{_quoted(item.get('quoted_text'))}</td>"
        + _cell(item.get("before"), mono=True)
        + _cell(item.get("after"), mono=True)
        + f'<td class="status"><span class="pill">{_h(status)}</span>'
        f'<div class="note">{_h(item.get("note"))}</div></td>'
        "</tr>"
    )


def _quoted(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return f'<div class="quoted">原文片段：{_h(text)}</div>'


def render_comment_response_table_html(
    *,
    paper_name: str,
    generated_at: str,
    rows: list[dict[str, Any]],
    summary: dict[str, int],
    warnings: list[str] | None = None,
) -> str:
    """渲染单文件自包含 HTML；无外链、无脚本依赖，内置打印样式。"""

    body_rows = "".join(_row(item) for item in rows)
    if not body_rows:
        body_rows = '<tr><td colspan="6" class="muted">当前文档没有导师批注。</td></tr>'
    warning_html = "".join(f"<li>{_h(item)}</li>" for item in (warnings or []))
    warning_block = f'<ul class="warnings">{warning_html}</ul>' if warning_html else ""
    total = int(summary.get("total", len(rows)))
    handled = int(summary.get("handled", 0))
    pending = int(summary.get("pending", 0))
    manual = int(summary.get("needs_manual", 0))
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>导师意见逐条修改回复表 · {_h(paper_name)}</title>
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
    font-size: 13px; line-height: 1.6;
    -webkit-print-color-adjust: exact; print-color-adjust: exact;
  }}
  .page {{
    max-width: 980px; margin: 0 auto; background: var(--paper); border: 1px solid var(--line);
    border-radius: 14px; box-shadow: 0 18px 50px -30px rgba(15, 23, 42, .35);
    padding: 34px 40px;
  }}
  header {{
    display: flex; justify-content: space-between; gap: 24px; align-items: flex-start;
    border-bottom: 2px solid #111827; padding-bottom: 14px;
  }}
  .eyebrow {{
    font-size: 11px; letter-spacing: .12em; text-transform: uppercase;
    color: var(--indigo); font-weight: 700; margin: 0 0 4px;
  }}
  h1 {{ font-size: 23px; line-height: 1.25; margin: 0 0 6px; }}
  p {{ margin: 6px 0; }}
  .muted {{ color: var(--muted); }}
  .stamp {{ text-align: right; font-size: 11px; color: var(--muted); white-space: nowrap; }}
  .stamp strong {{ display: block; font-size: 12px; color: var(--ink); letter-spacing: .08em; }}
  .metrics {{
    display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin: 16px 0 4px;
  }}
  .metric {{
    border: 1px solid var(--line); border-radius: 8px; padding: 10px 12px;
    background: #fcfcfd;
  }}
  .metric-label {{ font-size: 11px; font-weight: 700; color: var(--muted); }}
  .metric-value {{ font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums; }}
  .warnings {{ margin: 10px 0 0; padding-left: 18px; color: var(--amber); font-size: 12px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 14px 0 4px; font-size: 12px; }}
  th {{
    text-align: left; font-size: 10.5px; color: var(--muted); font-weight: 600;
    border-bottom: 1px solid var(--line); padding: 6px 8px;
  }}
  td {{ border-bottom: 1px solid #eef1f5; padding: 8px; vertical-align: top; }}
  .seq {{ width: 32px; font-weight: 700; color: var(--muted); }}
  .where {{ width: 150px; }}
  .comment {{ width: 230px; }}
  .status {{ width: 130px; }}
  .mono {{ font-family: ui-monospace, Consolas, monospace; font-size: 11px; }}
  .locator {{
    font-family: ui-monospace, Consolas, monospace; font-size: 10.5px;
    color: var(--muted); margin-top: 2px; word-break: break-all;
  }}
  .author {{ font-size: 10.5px; color: var(--muted); margin-top: 4px; }}
  .quoted {{
    margin-top: 4px; padding-left: 8px; border-left: 2px solid var(--line);
    color: var(--muted); font-size: 11px;
  }}
  .pill {{
    display: inline-block; padding: 1px 8px; border-radius: 999px;
    font-size: 10.5px; font-weight: 700;
  }}
  .status-applied .pill {{ background: var(--green-bg); color: var(--green); }}
  .status-accepted .pill {{ background: #eef2ff; color: var(--indigo); }}
  .status-pending .pill {{ background: var(--amber-bg); color: var(--amber); }}
  .status-rejected .pill {{ background: var(--red-bg); color: var(--red); }}
  .status-none .pill {{ background: #f1f5f9; color: var(--muted); }}
  .note {{ margin-top: 4px; font-size: 10.5px; color: var(--muted); }}
  footer {{
    margin-top: 24px; padding-top: 12px; border-top: 1px solid var(--line);
    color: var(--muted); font-size: 10.5px; display: flex;
    justify-content: space-between; gap: 16px;
  }}
  @media print {{
    @page {{ size: A4 landscape; margin: 12mm 10mm; }}
    body {{ background: #fff; padding: 0; font-size: 9.5pt; }}
    .page {{
      max-width: none; margin: 0; padding: 0; border: 0; border-radius: 0; box-shadow: none;
    }}
    tr {{ break-inside: avoid; }}
    thead {{ display: table-header-group; }}
  }}
</style>
</head>
<body>
<main class="page">
  <header>
    <div>
      <p class="eyebrow">Thesis Workbench · Advisor Comments</p>
      <h1>导师意见逐条修改回复表</h1>
      <p class="muted">论文：{_h(paper_name)}</p>
    </div>
    <div class="stamp">
      <strong>修改回复表</strong>
      生成时间：{_h(generated_at)}
    </div>
  </header>

  <div class="metrics">
    <div class="metric">
      <div class="metric-label">批注总数</div><div class="metric-value">{total}</div>
    </div>
    <div class="metric">
      <div class="metric-label">已处理</div><div class="metric-value">{handled}</div>
    </div>
    <div class="metric">
      <div class="metric-label">待审阅</div><div class="metric-value">{pending}</div>
    </div>
    <div class="metric">
      <div class="metric-label">需人工补齐</div><div class="metric-value">{manual}</div>
    </div>
  </div>
  {warning_block}

  <table>
    <thead>
      <tr>
        <th>序号</th><th>定位段落</th><th>导师原意见</th>
        <th>修改前片段</th><th>修改后片段</th><th>处理状态 / 说明</th>
      </tr>
    </thead>
    <tbody>{body_rows}</tbody>
  </table>

  <footer>
    <span>Thesis Workbench 导师意见回复表 · 本文件自包含、不依赖外部资源</span>
    <span>修改提案必须经人工逐条批准后才会写入派生稿</span>
  </footer>
</main>
</body>
</html>
"""


__all__ = ["render_comment_response_table_html"]
