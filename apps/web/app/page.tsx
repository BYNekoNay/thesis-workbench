"use client";

import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";

import {
  type Artifact,
  type AuditReport,
  apiBaseUrl,
  type ChatMessage,
  type Confirmation,
  type DiffSegment,
  type ExportBundle,
  fileUrl,
  type HealthReport,
  type PreviewBlock,
  type PreviewDocument,
  type RelationsReport,
  type Suggestion,
  type TaskDetail,
  type ToolTrace,
  workbench,
} from "@/lib/workbench";

const DEFAULT_GOAL = "按学校模板检查并润色我的论文";

const TASK_STATUS: Record<string, string> = {
  created: "已创建",
  collecting: "收集材料",
  planned: "已计划",
  running: "执行中",
  awaiting_confirmation: "等待确认",
  paused: "已暂停",
  completed: "已完成",
  failed: "失败",
};

const STEP_STATUS: Record<string, string> = {
  pending: "待执行",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
};

const SUGGESTION_STATUS: Record<string, string> = {
  pending: "待决定",
  needs_review: "需人工复核",
  accepted: "已接受",
  rejected: "已拒绝",
};

type Tone = "slate" | "blue" | "green" | "amber" | "red";

const TONE_CLASS: Record<Tone, string> = {
  slate: "bg-slate-100 text-slate-700",
  blue: "bg-sky-100 text-sky-700",
  green: "bg-emerald-100 text-emerald-700",
  amber: "bg-amber-100 text-amber-800",
  red: "bg-rose-100 text-rose-700",
};

function Pill({ tone = "slate", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span
      className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${TONE_CLASS[tone]}`}
    >
      {children}
    </span>
  );
}

function taskTone(status: string): Tone {
  if (status === "completed") return "green";
  if (status === "failed") return "red";
  if (status === "paused") return "amber";
  if (status === "awaiting_confirmation") return "blue";
  return "slate";
}

function suggestionTone(status: string): Tone {
  if (status === "accepted") return "green";
  if (status === "rejected") return "red";
  if (status === "needs_review") return "amber";
  return "blue";
}

function severityTone(severity: string): Tone {
  if (severity === "P0" || severity === "P1") return "red";
  if (severity === "P2") return "amber";
  return "slate";
}

function DiffText({ segments }: { segments: DiffSegment[] }) {
  return (
    <p className="text-sm leading-7 text-slate-700">
      {segments.map((segment, index) => {
        const key = `${segment.op}-${index}`;
        if (segment.op === "insert") {
          return (
            <ins key={key} className="rounded bg-emerald-50 px-0.5 text-emerald-800 no-underline">
              {segment.text}
            </ins>
          );
        }
        if (segment.op === "delete") {
          return (
            <del key={key} className="rounded bg-rose-50 px-0.5 text-rose-700">
              {segment.text}
            </del>
          );
        }
        return <span key={key}>{segment.text}</span>;
      })}
    </p>
  );
}

const HEADING_SIZE = ["text-xl", "text-lg", "text-base", "text-sm"];

/** 优先展示论文原稿；刷新恢复与上传完成都走这里。 */
function previewThesisOf(detail: TaskDetail): Artifact | undefined {
  return detail.artifacts.find((item) => item.kind === "source_file" && item.role === "thesis");
}

function PreviewBlockView({
  block,
  taskId,
  artifactId,
}: {
  block: PreviewBlock;
  taskId: string;
  artifactId: string;
}) {
  if (block.kind === "heading") {
    const level = Math.min(Math.max(block.level ?? 1, 1), HEADING_SIZE.length);
    if (!block.text) {
      // 空标题占位：原稿里真实存在的段落，也是审计发现的对象
      return (
        <p
          className={`mb-1 mt-5 font-semibold italic text-slate-400 first:mt-1 ${HEADING_SIZE[level - 1]}`}
        >
          （空标题）
        </p>
      );
    }
    return (
      <p className={`mb-1 mt-5 font-semibold text-slate-900 first:mt-1 ${HEADING_SIZE[level - 1]}`}>
        {block.text}
      </p>
    );
  }

  if (block.kind === "table") {
    const rows = block.rows ?? [];
    if (rows.length === 0) {
      return <p className="my-2 text-xs text-slate-400">（空表格）</p>;
    }
    return (
      <div className="my-3 overflow-x-auto">
        <table className="w-full border-collapse text-xs">
          <tbody>
            {rows.map((row, rowIndex) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: 表格行无天然标识，位置即标识
              <tr key={rowIndex} className={rowIndex === 0 ? "bg-slate-50 font-medium" : ""}>
                {row.map((cell, cellIndex) => (
                  <td
                    // biome-ignore lint/suspicious/noArrayIndexKey: 单元格位置即标识
                    key={cellIndex}
                    className="border border-slate-300 px-2 py-1 align-top text-slate-700"
                  >
                    {cell || "\u00a0"}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    );
  }

  if (block.kind === "figure") {
    if (!block.image_id) {
      return <p className="my-2 text-xs text-slate-400">（此处有图，但未取到图像数据）</p>;
    }
    return (
      <div className="my-3 text-center">
        {/* biome-ignore lint/performance/noImgElement: 图片来自后端动态端点，尺寸未知，不走 next/image */}
        <img
          src={workbench.previewImageUrl(taskId, artifactId, block.image_id)}
          alt={block.caption ?? "论文插图"}
          className="mx-auto max-h-80 max-w-full border border-slate-200"
        />
      </div>
    );
  }

  if (!block.text) {
    // 公式/空段落占位：保证 equation 类 locator 的回退链有落点
    return <p className="my-2 text-sm italic text-slate-400">（公式或空段落）</p>;
  }
  return <p className="my-2 text-sm leading-7 text-slate-700">{block.text}</p>;
}

function ArtifactRow({
  artifact,
  onPreview,
}: {
  artifact: Artifact;
  onPreview: (artifact: Artifact) => void;
}) {
  const previewable =
    artifact.kind === "source_file" && (artifact.filename ?? "").toLowerCase().endsWith(".docx");
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 py-2">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium text-slate-800">{artifact.name}</p>
        <p className="text-xs text-slate-500">
          {artifact.kind} · {artifact.origin} · {artifact.sha256.slice(0, 12)} ·{" "}
          {artifact.size_bytes} B{artifact.role ? ` · 角色 ${artifact.role}` : ""}
        </p>
      </div>
      <div className="flex items-center gap-2">
        {previewable ? (
          <button
            type="button"
            onClick={() => onPreview(artifact)}
            className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
          >
            阅读
          </button>
        ) : null}
        {artifact.download_path ? (
          <a
            className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
            href={fileUrl(artifact.download_path)}
          >
            下载
          </a>
        ) : null}
      </div>
    </li>
  );
}

function _ConfirmationCard({
  confirmation,
  busy,
  onResolve,
}: {
  confirmation: Confirmation;
  busy: boolean;
  onResolve: (decision: "approved" | "rejected") => void;
}) {
  return (
    <section className="rounded-xl border border-sky-200 bg-sky-50/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{confirmation.title}</h2>
          <p className="mt-1 text-sm text-slate-600">{confirmation.summary}</p>
        </div>
        <Pill tone="blue">{confirmation.kind}</Pill>
      </div>
      {confirmation.items.length > 0 ? (
        <ul className="mt-3 max-h-64 space-y-2 overflow-auto rounded-lg border border-sky-100 bg-white p-3">
          {confirmation.items.map((item, index) => (
            <li key={item.id ?? `item-${index}`} className="text-sm">
              <span className="font-medium text-slate-800">{item.label ?? item.id ?? "条目"}</span>
              {item.risk ? (
                <span className="ml-2 text-xs text-slate-500">风险 {item.risk}</span>
              ) : null}
              <p className="text-slate-600">{item.detail}</p>
            </li>
          ))}
        </ul>
      ) : null}
      <div className="mt-4 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onResolve("approved")}
          className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-700 disabled:opacity-50"
        >
          批准
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onResolve("rejected")}
          className="rounded-lg border border-rose-300 bg-white px-4 py-2 text-sm font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
        >
          拒绝
        </button>
      </div>
    </section>
  );
}

function _SuggestionCard({
  suggestion,
  busy,
  onDecide,
}: {
  suggestion: Suggestion;
  busy: boolean;
  onDecide: (suggestionId: string, decision: "accepted" | "rejected") => void;
}) {
  const canAccept = suggestion.status === "pending";
  const canReject = suggestion.status === "pending" || suggestion.status === "needs_review";
  return (
    <li className="rounded-lg border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone={suggestionTone(suggestion.status)}>
          {SUGGESTION_STATUS[suggestion.status] ?? suggestion.status}
        </Pill>
        <span className="text-xs text-slate-500">{suggestion.locator}</span>
        <span className="text-xs text-slate-500">风险 {suggestion.risk}</span>
        {suggestion.model_provider ? (
          <span className="text-xs text-slate-400">
            {suggestion.model_provider}/{suggestion.model_name}
          </span>
        ) : null}
      </div>
      <p className="mt-2 text-xs text-slate-500">原文</p>
      <p className="text-sm text-slate-600">{suggestion.original}</p>
      <p className="mt-2 text-xs text-slate-500">建议（绿色新增 / 红色删除）</p>
      <DiffText segments={suggestion.diff} />
      <p className="mt-2 text-sm text-slate-600">理由：{suggestion.reason}</p>
      {suggestion.violations.length > 0 ? (
        <p className="mt-2 rounded bg-amber-50 px-2 py-1 text-xs text-amber-800">
          保护项违规：{suggestion.violations.join("、")}
        </p>
      ) : null}
      <div className="mt-3 flex gap-2">
        <button
          type="button"
          disabled={busy || !canAccept}
          onClick={() => onDecide(suggestion.id, "accepted")}
          className="rounded border border-emerald-300 px-3 py-1 text-xs font-medium text-emerald-700 hover:bg-emerald-50 disabled:opacity-40"
        >
          接受
        </button>
        <button
          type="button"
          disabled={busy || !canReject}
          onClick={() => onDecide(suggestion.id, "rejected")}
          className="rounded border border-rose-300 px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-40"
        >
          拒绝
        </button>
      </div>
    </li>
  );
}

const TOOL_STATUS_LABEL: Record<string, string> = {
  ok: "完成",
  error: "报错",
  unknown_tool: "未知工具",
  needs_confirmation: "待授权",
};

function ToolTraceChips({ traces }: { traces: ToolTrace[] }) {
  return (
    <div className="mt-2 flex flex-wrap gap-1">
      {traces.map((trace) => (
        <span
          key={`${trace.name}-${trace.status}-${JSON.stringify(trace.arguments)}`}
          title={trace.detail || undefined}
          className={`rounded px-1.5 py-0.5 text-[11px] ${
            trace.status === "ok"
              ? "bg-slate-100 text-slate-600"
              : trace.status === "needs_confirmation"
                ? "bg-amber-100 text-amber-800"
                : "bg-rose-50 text-rose-700"
          }`}
        >
          {trace.name} · {TOOL_STATUS_LABEL[trace.status] ?? trace.status}
        </span>
      ))}
    </div>
  );
}

function AgentAuthorization({
  confirmation,
  busy,
  onDecide,
}: {
  confirmation: Confirmation;
  busy: boolean;
  onDecide: (decision: "approved" | "rejected") => void;
}) {
  const payload = (confirmation.payload ?? {}) as Record<string, unknown>;
  return (
    <div className="mt-3 rounded-lg border border-amber-300 bg-amber-50 p-3">
      <p className="text-xs font-medium text-amber-900">这一步需要你授权</p>
      <p className="mt-1 text-xs leading-5 text-amber-800">{confirmation.summary}</p>
      <ul className="mt-2 space-y-0.5 text-[11px] text-amber-800">
        {confirmation.items.map((item) => (
          <li key={String(item.label ?? "")}>
            {String(item.label ?? "")}：{String(item.detail ?? "")}
          </li>
        ))}
      </ul>
      <p className="mt-2 text-[11px] text-amber-700">
        发送目的地：{String(payload.destination ?? "未知")}
      </p>
      <div className="mt-2 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide("approved")}
          className="rounded bg-amber-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-800 disabled:opacity-50"
        >
          授权并继续
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide("rejected")}
          className="rounded border border-amber-300 bg-white px-3 py-1.5 text-xs text-amber-800 hover:bg-amber-100 disabled:opacity-50"
        >
          拒绝
        </button>
      </div>
    </div>
  );
}

/** locator 全集（封闭）：8 种，来自 docx_engine/parser 与 relations。 */
const LOCATOR_PATTERN =
  /^docx:(?:body\/(?:p\[\d+\](?:\/(?:figure|equation)\[\d+\])?|tbl\[\d+\])|section\[\d+\]|header\[\d+\]|footer\[\d+\]|references)$/;
/** 预览里可能有落点的子集：节属性/页眉页脚/参考文献无法定位。 */
const LOCATABLE_PATTERN = /^docx:body\/(?:p\[\d+\](?:\/(?:figure|equation)\[\d+\])?|tbl\[\d+\])$/;

function LocatorChip({
  locator,
  onLocate,
}: {
  locator: string;
  onLocate?: (locator: string) => void;
}) {
  if (!LOCATABLE_PATTERN.test(locator) || onLocate === undefined) {
    return (
      <code
        title="该位置无法在预览中定位（可能是节属性、页眉页脚或参考文献区）"
        className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[12px] text-slate-400"
      >
        {locator}
      </code>
    );
  }
  return (
    <button
      type="button"
      onClick={() => onLocate(locator)}
      title="点击在预览中定位"
      className="rounded bg-sky-50 px-1 py-0.5 font-mono text-[12px] text-sky-700 underline decoration-dotted hover:bg-sky-100"
    >
      {locator}
    </button>
  );
}

/** 行内 markdown：**粗体** 与 `代码`。刻意不渲染链接——AI 输出里的 URL 一律不可点；
 * locator 是例外：它是受控格式的原稿位置，点击后在预览中定位。 */
function renderInline(
  text: string,
  keyPrefix: string,
  onLocate?: (locator: string) => void,
): ReactNode[] {
  const parts: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|docx:[^\s`*，。；：）】"'“”]+)/g;
  let last = 0;
  let index = 0;
  let match = pattern.exec(text);
  while (match !== null) {
    if (match.index > last) parts.push(text.slice(last, match.index));
    const token = match[0];
    if (token.startsWith("**")) {
      parts.push(
        <strong key={`${keyPrefix}-b${index}`} className="font-semibold text-slate-900">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith("`")) {
      const inner = token.slice(1, -1);
      if (LOCATOR_PATTERN.test(inner)) {
        parts.push(
          <LocatorChip key={`${keyPrefix}-c${index}`} locator={inner} onLocate={onLocate} />,
        );
      } else {
        // 普通行内代码：不是位置引用，保持原样式
        parts.push(
          <code
            key={`${keyPrefix}-c${index}`}
            className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[12px] text-slate-700"
          >
            {inner}
          </code>,
        );
      }
    } else {
      parts.push(
        <LocatorChip key={`${keyPrefix}-l${index}`} locator={token} onLocate={onLocate} />,
      );
    }
    last = match.index + token.length;
    index += 1;
    match = pattern.exec(text);
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

/** 轻量 markdown：覆盖 AI 回复实际用到的子集（表格 / 标题 / 列表 / 段落）。 */
function MarkdownText({
  content,
  onLocate,
}: {
  content: string;
  onLocate?: (locator: string) => void;
}) {
  const lines = content.split("\n");
  const blocks: ReactNode[] = [];
  let cursor = 0;

  const isTableDivider = (line: string) =>
    /^\s*\|/.test(line) && line.replace(/[|\s:-]/g, "").length === 0;

  while (cursor < lines.length) {
    const line = lines[cursor] ?? "";

    if (line.trim().startsWith("|")) {
      const rows: string[][] = [];
      while (cursor < lines.length) {
        const rowLine = lines[cursor] ?? "";
        if (!rowLine.trim().startsWith("|")) break;
        const cells = rowLine
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((cell) => cell.trim());
        if (!isTableDivider(rowLine)) rows.push(cells);
        cursor += 1;
      }
      const header = rows[0];
      const body = rows.slice(1);
      if (header !== undefined && header.length > 0) {
        blocks.push(
          <div key={`t${cursor}`} className="my-2 overflow-x-auto">
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr>
                  {header.map((cell, cellIndex) => (
                    <th
                      // biome-ignore lint/suspicious/noArrayIndexKey: 表头位置即标识
                      key={`th${cursor}-${cellIndex}`}
                      className="border border-slate-300 bg-slate-50 px-2 py-1 text-left font-medium text-slate-700"
                    >
                      {renderInline(cell, `th${cursor}-${cellIndex}`, onLocate)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {body.map((cells, rowIndex) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: 表格行位置即标识
                  <tr key={`tr${cursor}-${rowIndex}`}>
                    {cells.map((cell, cellIndex) => (
                      <td
                        // biome-ignore lint/suspicious/noArrayIndexKey: 单元格位置即标识
                        key={`td${cursor}-${rowIndex}-${cellIndex}`}
                        className="border border-slate-200 px-2 py-1 align-top text-slate-700"
                      >
                        {renderInline(cell, `td${cursor}-${rowIndex}-${cellIndex}`, onLocate)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>,
        );
      }
      continue;
    }

    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading !== null) {
      const depth = heading[1] ?? "1";
      const headingText = heading[2] ?? "";
      const sizes = ["text-base", "text-sm", "text-sm", "text-xs"];
      blocks.push(
        <p
          key={`h${cursor}`}
          className={`mt-3 mb-1 font-semibold text-slate-900 ${sizes[depth.length - 1] ?? "text-sm"}`}
        >
          {renderInline(headingText, `h${cursor}`, onLocate)}
        </p>,
      );
      cursor += 1;
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (cursor < lines.length) {
        const itemLine = lines[cursor] ?? "";
        if (!/^\s*[-*]\s+/.test(itemLine)) break;
        items.push(itemLine.replace(/^\s*[-*]\s+/, ""));
        cursor += 1;
      }
      blocks.push(
        <ul key={`l${cursor}`} className="my-1.5 ml-4 list-disc space-y-0.5">
          {items.map((item, itemIndex) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: 列表项位置即标识
            <li key={`li${cursor}-${itemIndex}`}>
              {renderInline(item, `li${cursor}-${itemIndex}`, onLocate)}
            </li>
          ))}
        </ul>,
      );
      continue;
    }

    if (!line.trim()) {
      cursor += 1;
      continue;
    }
    blocks.push(
      <p key={`p${cursor}`} className="my-1 leading-6">
        {renderInline(line, `p${cursor}`, onLocate)}
      </p>,
    );
    cursor += 1;
  }

  return <div>{blocks}</div>;
}

function ChatBubble({
  message,
  confirmation,
  busy,
  onDecide,
  onLocate,
}: {
  message: ChatMessage;
  confirmation?: Confirmation | null;
  busy: boolean;
  onDecide: (decision: "approved" | "rejected") => void;
  onLocate?: (locator: string) => void;
}) {
  if (message.role === "system") {
    return (
      <p className="mx-auto rounded-full bg-slate-100 px-3 py-1 text-xs text-slate-500">
        {message.content}
      </p>
    );
  }

  const isUser = message.role === "user";
  if (isUser) {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-slate-900 px-4 py-2 text-sm leading-6 text-white">
          {message.content}
        </div>
      </div>
    );
  }

  return (
    <div className="flex justify-start">
      <div className="max-w-full rounded-2xl rounded-bl-sm border border-slate-200 bg-white px-4 py-3 text-sm text-slate-800 shadow-sm">
        <MarkdownText content={message.content} onLocate={onLocate} />
        {message.tool_traces && message.tool_traces.length > 0 ? (
          <ToolTraceChips traces={message.tool_traces} />
        ) : null}
        {confirmation ? (
          <AgentAuthorization confirmation={confirmation} busy={busy} onDecide={onDecide} />
        ) : null}
      </div>
    </div>
  );
}

const CONFIRMATION_KIND_LABEL: Record<string, string> = {
  export_review: "导出确认",
  patch_plan: "修复计划确认",
};

function PendingCard({
  confirmation,
  busy,
  onResolve,
}: {
  confirmation: Confirmation;
  busy: boolean;
  onResolve: (decision: "approved" | "rejected") => void;
}) {
  return (
    <div className="rounded-lg border border-amber-300 bg-amber-50 p-3">
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-medium text-amber-900">{confirmation.title}</p>
        <span className="text-[11px] text-amber-700">
          {CONFIRMATION_KIND_LABEL[confirmation.kind] ?? confirmation.kind}
        </span>
      </div>
      {confirmation.summary ? (
        <p className="mt-1 text-xs leading-5 text-amber-800">{confirmation.summary}</p>
      ) : null}
      {confirmation.items.length > 0 ? (
        <ul className="mt-2 space-y-0.5 text-[11px] text-amber-800">
          {confirmation.items.map((item) => (
            <li key={String(item.id ?? item.label ?? "")}>
              {String(item.label ?? "")}：{String(item.detail ?? "")}
            </li>
          ))}
        </ul>
      ) : null}
      <div className="mt-2 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onResolve("approved")}
          className="rounded bg-amber-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-800 disabled:opacity-50"
        >
          批准
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onResolve("rejected")}
          className="rounded border border-amber-300 bg-white px-3 py-1.5 text-xs text-amber-800 hover:bg-amber-100 disabled:opacity-50"
        >
          拒绝
        </button>
      </div>
    </div>
  );
}

function FileField({
  label,
  accept,
  file,
  onPick,
}: {
  label: string;
  accept: string;
  file: File | null;
  onPick: (file: File | null) => void;
}) {
  return (
    <div>
      <p className="mb-1 text-[11px] text-slate-500">{label}</p>
      <label className="inline-flex max-w-full cursor-pointer items-center gap-2 rounded-lg border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-700 hover:border-slate-400">
        <input
          type="file"
          accept={accept}
          className="hidden"
          onChange={(event) => onPick(event.target.files?.[0] ?? null)}
        />
        <span className="rounded bg-slate-100 px-1.5 py-0.5 font-medium">选择文件</span>
        <span className="max-w-[160px] truncate">{file ? file.name : "未选择"}</span>
      </label>
    </div>
  );
}

export default function Page() {
  const [health, setHealth] = useState<HealthReport | null>(null);
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [chatBusy, setChatBusy] = useState(false);
  const [preview, setPreview] = useState<PreviewDocument | null>(null);
  const [audit, setAudit] = useState<AuditReport | null>(null);
  const [relations, setRelations] = useState<RelationsReport | null>(null);
  const [exported, setExported] = useState<ExportBundle | null>(null);
  const [templateFile, setTemplateFile] = useState<File | null>(null);
  const [thesisFile, setThesisFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const chatEnd = useRef<HTMLDivElement | null>(null);
  const previewScrollRef = useRef<HTMLDivElement | null>(null);
  const [highlightLocator, setHighlightLocator] = useState<string | null>(null);
  const [locatorMiss, setLocatorMiss] = useState<string | null>(null);
  const highlightTimer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (highlightTimer.current !== null) window.clearTimeout(highlightTimer.current);
    },
    [],
  );

  /** 把 locator 对应的预览块滚到视口中央并短暂高亮；带 figure/equation → 段落的回退链。 */
  const scrollToLocator = useCallback((locator: string) => {
    const root = previewScrollRef.current;
    if (!root) return;

    const candidates = [locator];
    const nested = /^docx:body\/p\[(\d+)\]\/(?:figure|equation)\[\d+\]$/.exec(locator);
    if (nested?.[1] !== undefined) candidates.push(`docx:body/p[${nested[1]}]`);

    let target: Element | null = null;
    for (const candidate of candidates) {
      // locator 字符集受控（[0-9a-z:/[]），CSS.escape 只是零成本防御
      target = root.querySelector(`[data-locator="${CSS.escape(candidate)}"]`);
      if (target) break;
    }

    if (highlightTimer.current !== null) window.clearTimeout(highlightTimer.current);
    if (target) {
      target.scrollIntoView({ block: "center", behavior: "smooth" });
      setHighlightLocator(locator);
      setLocatorMiss(null);
      highlightTimer.current = window.setTimeout(() => setHighlightLocator(null), 2000);
      return;
    }
    setHighlightLocator(null);
    setLocatorMiss(locator);
    highlightTimer.current = window.setTimeout(() => setLocatorMiss(null), 2000);
  }, []);

  const loadTask = useCallback(async (taskId: string) => {
    const detail = await workbench.task(taskId);
    setTask(detail);
    return detail;
  }, []);

  const loadPreview = useCallback(async (taskId: string, artifactId: string) => {
    try {
      setPreview(await workbench.preview(taskId, artifactId));
    } catch {
      setPreview(null);
    }
    // 换文件后不残留上一次的高亮与失败提示
    setHighlightLocator(null);
    setLocatorMiss(null);
  }, []);

  const loadChat = useCallback(async (taskId: string) => {
    try {
      const conversation = await workbench.messages(taskId);
      setMessages(conversation.messages);
    } catch {
      setMessages([]);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const report = await workbench.health();
        if (!cancelled) setHealth(report);
      } catch {
        if (!cancelled) setHealth(null);
      }
      const savedId = window.localStorage.getItem("tsw.lastTaskId");
      if (!savedId) return;
      try {
        const detail = await loadTask(savedId);
        if (cancelled) return;
        const thesis = previewThesisOf(detail);
        if (thesis) void loadPreview(savedId, thesis.id);
        await loadChat(savedId);
      } catch {
        window.localStorage.removeItem("tsw.lastTaskId");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadTask, loadPreview, loadChat]);

  useEffect(() => {
    if (messages.length === 0) return;
    chatEnd.current?.scrollIntoView({ block: "end" });
  }, [messages]);

  async function act(label: string, action: () => Promise<void>) {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  }

  async function handleUpload() {
    if (!templateFile && !thesisFile) {
      setError("请选择要上传的模板或论文文件");
      return;
    }
    await act("上传文件", async () => {
      let taskId = task?.task.id;
      if (!taskId) {
        // 上传即建任务：目标用默认值，之后想改主意直接在对话里说。
        const created = await workbench.createTask(DEFAULT_GOAL, true);
        window.localStorage.setItem("tsw.lastTaskId", created.task.id);
        setTask(created);
        setMessages([]);
        taskId = created.task.id;
      }
      if (templateFile) await workbench.upload(taskId, templateFile, "template");
      const uploaded = thesisFile ? await workbench.upload(taskId, thesisFile, "thesis") : null;
      setTemplateFile(null);
      setThesisFile(null);
      setFileKey((value) => value + 1);
      await loadTask(taskId);
      if (uploaded) {
        await loadPreview(taskId, uploaded.id);
        await loadChat(taskId);
        setNotice("论文已上传并解析完成，直接在右侧提问即可。");
      } else {
        setNotice("模板已上传。还需要上传论文原稿才能开始检查。");
      }
    });
  }

  async function handleSend() {
    if (!task || chatBusy) return;
    const text = input.trim();
    if (!text) return;
    const taskId = task.task.id;
    setChatBusy(true);
    setError(null);
    setInput("");
    try {
      const result = await workbench.sendMessage(taskId, text);
      setMessages((previous) => [...previous, result.user_message, result.reply]);
      await loadTask(taskId);
      if (result.stopped_reason === "needs_confirmation") {
        setNotice("这一步需要你授权后才会继续，请看下面对话里的确认卡。");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setInput(text);
    } finally {
      setChatBusy(false);
    }
  }

  async function handleDecide(
    message: ChatMessage,
    confirmation: Confirmation,
    decision: "approved" | "rejected",
  ) {
    if (!task) return;
    const taskId = task.task.id;
    setChatBusy(true);
    setError(null);
    try {
      await workbench.resolve(taskId, confirmation.id, decision);
      if (decision === "approved") {
        const result = await workbench.resumeMessage(taskId, message.id, confirmation.id);
        setMessages((previous) => [...previous, result.reply]);
      } else {
        setMessages((previous) => [
          ...previous,
          {
            id: `local-${confirmation.id}`,
            seq: -1,
            role: "system",
            content: "已拒绝授权，这一步没有执行，原稿未受影响。",
            tool_traces: null,
            stopped_reason: null,
            created_at: new Date().toISOString(),
          },
        ]);
      }
      await loadTask(taskId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setChatBusy(false);
    }
  }

  async function handleAudit() {
    if (!task) return;
    await act("读取审计报告", async () => {
      setAudit(await workbench.audit(task.task.id));
    });
  }

  async function handleRelations() {
    if (!task) return;
    await act("检查引用关系", async () => {
      setRelations(await workbench.relations(task.task.id));
    });
  }

  async function handleRequestExport() {
    if (!task) return;
    await act("请求导出", async () => {
      await workbench.requestExport(task.task.id, false);
      await loadTask(task.task.id);
      setNotice("已发起导出确认，请在右侧「待确认」里批准。");
    });
  }

  async function handleResolvePending(
    confirmation: Confirmation,
    decision: "approved" | "rejected",
  ) {
    if (!task) return;
    const taskId = task.task.id;
    await act("处理确认", async () => {
      if (confirmation.kind === "export_review") {
        // 导出的确认单会连带生成 ZIP，走专用端点而不是通用 resolve。
        const result = await workbench.resolveExportRequest(taskId, confirmation.id, decision);
        if (result.artifact) {
          setExported({
            artifact: result.artifact,
            manifest: result.manifest ?? {},
            warnings: result.warnings,
          });
        }
      } else {
        await workbench.resolve(taskId, confirmation.id, decision);
      }
      await loadTask(taskId);
    });
  }

  function confirmationFor(message: ChatMessage): Confirmation | null {
    if (!task) return null;
    const found = task.confirmations.find((item) => {
      if (item.kind !== "agent_external_call" || item.status !== "pending") return false;
      const payload = (item.payload ?? {}) as Record<string, unknown>;
      return String(payload.message_id ?? "") === message.id;
    });
    return found ?? null;
  }

  const thesisArtifact = task ? previewThesisOf(task) : undefined;

  return (
    <main className="mx-auto flex min-h-screen max-w-[1500px] flex-col gap-4 px-4 py-6 sm:px-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
            论文规范工作台
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-slate-900">
            上传论文，直接对话
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            后端 {apiBaseUrl()}；AI 自己调用工具查证，需要外发或写文件时会停下来等你授权。
          </p>
        </div>
        <div className="flex items-center gap-3 text-sm">
          <span
            className={`h-2.5 w-2.5 rounded-full ${
              health?.status === "ok"
                ? "bg-emerald-500"
                : health?.status === "degraded"
                  ? "bg-amber-500"
                  : "bg-rose-500"
            }`}
          />
          <span className="text-slate-600">
            {health ? `API ${health.status} · ${health.version}` : "API 未连接"}
          </span>
          {task ? (
            <button
              type="button"
              onClick={() => {
                window.localStorage.removeItem("tsw.lastTaskId");
                setTask(null);
                setMessages([]);
                setPreview(null);
                setAudit(null);
                setRelations(null);
                setExported(null);
              }}
              className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
            >
              新建任务
            </button>
          ) : null}
        </div>
      </header>

      {error ? (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      ) : null}
      {notice ? (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-700">
          {notice}
        </div>
      ) : null}

      <section className="rounded-xl border border-slate-200 bg-white px-4 py-3 shadow-sm">
        <div className="flex flex-wrap items-end gap-3">
          <FileField
            label="学校模板（.docx）"
            accept=".docx"
            file={templateFile}
            onPick={setTemplateFile}
          />
          <FileField
            label="论文原稿（.docx / .pdf）"
            accept=".docx,.pdf"
            file={thesisFile}
            onPick={setThesisFile}
          />
          <button
            type="button"
            disabled={busy !== null}
            onClick={handleUpload}
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {busy === "上传文件" ? "上传并解析中…" : "上传并解析"}
          </button>
          <p className="min-w-0 flex-1 truncate text-[11px] text-slate-500">
            {task ? `当前任务：${task.task.goal}` : "还没有任务：选好文件点上传，会自动创建一个。"}
          </p>
        </div>
      </section>

      {task ? (
        <div className="grid min-h-0 flex-1 gap-4 lg:h-[calc(100vh-9.5rem)] lg:grid-cols-[220px_minmax(0,1fr)_420px]">
          <aside className="flex flex-col gap-3">
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <p className="text-[11px] uppercase tracking-wide text-slate-500">任务</p>
              <p className="mt-1 text-sm font-medium text-slate-900">{task.task.goal}</p>
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <Pill tone={taskTone(task.task.status)}>
                  {TASK_STATUS[task.task.status] ?? task.task.status}
                </Pill>
                {task.task.content_review ? <Pill tone="blue">含润色</Pill> : null}
              </div>
            </div>

            {task.steps.length > 0 ? (
              <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
                <h2 className="text-sm font-semibold text-slate-900">流水线步骤</h2>
                <ol className="mt-2 space-y-1">
                  {task.steps.map((step) => (
                    <li key={step.id} className="flex items-center justify-between gap-2 text-xs">
                      <span className="text-slate-600">
                        {step.seq}. {step.name}
                      </span>
                      <Pill
                        tone={
                          step.status === "completed"
                            ? "green"
                            : step.status === "failed"
                              ? "red"
                              : step.status === "running"
                                ? "blue"
                                : "slate"
                        }
                      >
                        {STEP_STATUS[step.status] ?? step.status}
                      </Pill>
                    </li>
                  ))}
                </ol>
              </div>
            ) : null}

            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
              <h2 className="text-sm font-semibold text-slate-900">产物</h2>
              <ul className="mt-1 divide-y divide-slate-100">
                {task.artifacts.map((artifact) => (
                  <ArtifactRow
                    key={artifact.id}
                    artifact={artifact}
                    onPreview={(item) => void loadPreview(task.task.id, item.id)}
                  />
                ))}
              </ul>
            </div>
          </aside>

          <section className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
            <div className="border-b border-slate-200 px-4 py-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-baseline gap-2">
                  <h2 className="text-sm font-semibold text-slate-900">论文预览</h2>
                  <span className="text-[11px] text-slate-500">
                    {preview ? preview.filename : "尚未上传"}
                  </span>
                </div>
                <span className="text-[11px] text-slate-500">
                  {thesisArtifact
                    ? `已解析 ${preview?.stats.paragraphs ?? 0} 段 · ${preview?.stats.tables ?? 0} 表 · ${preview?.stats.figures ?? 0} 图`
                    : "尚未上传论文，AI 暂时无从查证"}
                </span>
              </div>
              <div className="mt-2 flex flex-wrap items-end gap-2">
                <label className="text-xs text-slate-600">
                  学校模板
                  <input
                    key={`template-${fileKey}`}
                    type="file"
                    accept=".docx"
                    onChange={(event) => setTemplateFile(event.target.files?.[0] ?? null)}
                    className="mt-1 block w-36 text-xs text-slate-600"
                  />
                </label>
                <label className="text-xs text-slate-600">
                  论文原稿
                  <input
                    key={`thesis-${fileKey}`}
                    type="file"
                    accept=".docx,.pdf"
                    onChange={(event) => setThesisFile(event.target.files?.[0] ?? null)}
                    className="mt-1 block w-36 text-xs text-slate-600"
                  />
                </label>
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={handleUpload}
                  className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  {busy === "上传文件" ? "上传中…" : "上传"}
                </button>
              </div>
            </div>

            <div ref={previewScrollRef} className="flex-1 overflow-y-auto px-6 py-4">
              {locatorMiss ? (
                <p className="mx-auto mb-2 w-fit rounded-full bg-slate-100 px-3 py-1 text-[11px] text-slate-500">
                  预览中找不到 {locatorMiss}（可能是节属性、页眉页脚或空段落）
                </p>
              ) : null}
              {preview ? (
                preview.blocks.map((block) => (
                  <div
                    key={block.seq}
                    data-locator={block.locator}
                    className={`rounded transition-colors duration-700 ${
                      block.locator !== undefined &&
                      block.locator !== null &&
                      block.locator === highlightLocator
                        ? "bg-amber-100 ring-1 ring-amber-300"
                        : "bg-transparent"
                    }`}
                  >
                    <PreviewBlockView
                      block={block}
                      taskId={task.task.id}
                      artifactId={preview.artifact_id}
                    />
                  </div>
                ))
              ) : (
                <p className="mt-24 text-center text-sm text-slate-500">
                  上传论文后这里显示全文；右侧可以随时向 AI 提问。
                </p>
              )}
            </div>
          </section>

          <aside className="flex min-h-0 flex-col gap-3">
            <section className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-slate-50/40 shadow-sm">
              <div className="flex items-center justify-between border-b border-slate-200 bg-white px-3 py-2.5">
                <h2 className="text-sm font-semibold text-slate-900">对话</h2>
                <span className="text-[11px] text-slate-500">{messages.length} 条</span>
              </div>
              <div className="flex-1 space-y-3 overflow-y-auto px-3 py-3">
                {messages.length === 0 ? (
                  <div className="rounded-lg border border-dashed border-slate-300 bg-white p-3 text-center">
                    <p className="text-xs text-slate-600">直接提问，AI 会自己调用工具查证。</p>
                    <div className="mt-2 flex flex-col gap-1.5">
                      {[
                        "这篇论文结构怎么样？",
                        "格式上有什么问题？只说要紧的",
                        "帮我把摘要润色一下",
                      ].map((example) => (
                        <button
                          key={example}
                          type="button"
                          onClick={() => setInput(example)}
                          className="rounded-full border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
                        >
                          {example}
                        </button>
                      ))}
                    </div>
                  </div>
                ) : (
                  messages.map((message) => (
                    <ChatBubble
                      key={message.id}
                      message={message}
                      confirmation={confirmationFor(message)}
                      busy={chatBusy}
                      onLocate={scrollToLocator}
                      onDecide={(decision) => {
                        const confirmation = confirmationFor(message);
                        if (confirmation) void handleDecide(message, confirmation, decision);
                      }}
                    />
                  ))
                )}
                {chatBusy ? (
                  <p className="mx-auto w-fit rounded-full bg-slate-200 px-2.5 py-1 text-[11px] text-slate-600">
                    AI 正在思考或调用工具…
                  </p>
                ) : null}
                <div ref={chatEnd} />
              </div>
              <div className="border-t border-slate-200 bg-white p-2.5">
                <textarea
                  value={input}
                  onChange={(event) => setInput(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" && !event.shiftKey) {
                      event.preventDefault();
                      void handleSend();
                    }
                  }}
                  rows={2}
                  placeholder="问点什么…（Enter 发送，Shift+Enter 换行）"
                  className="block w-full resize-none rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-slate-300"
                />
                <div className="mt-1.5 flex items-center justify-between">
                  <span className="text-[10px] text-slate-400">外发或写文件会先请你授权</span>
                  <button
                    type="button"
                    disabled={chatBusy || !input.trim()}
                    onClick={() => void handleSend()}
                    className="rounded-lg bg-slate-900 px-3 py-1 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-40"
                  >
                    发送
                  </button>
                </div>
              </div>
            </section>

            <div className="max-h-[30vh] shrink-0 overflow-y-auto rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-xs font-semibold text-slate-900">待确认与证据</h2>
                <div className="flex gap-1">
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={handleAudit}
                    className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    审计
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={handleRelations}
                    className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    关系
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={handleRequestExport}
                    className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    导出
                  </button>
                </div>
              </div>

              {task.confirmations.filter(
                (item) => item.status === "pending" && item.kind !== "agent_external_call",
              ).length > 0 ? (
                <div className="mt-2 space-y-2">
                  {task.confirmations
                    .filter(
                      (item) => item.status === "pending" && item.kind !== "agent_external_call",
                    )
                    .map((item) => (
                      <PendingCard
                        key={item.id}
                        confirmation={item}
                        busy={busy !== null}
                        onResolve={(decision) => void handleResolvePending(item, decision)}
                      />
                    ))}
                </div>
              ) : (
                <p className="mt-2 text-[11px] text-slate-400">没有待确认项。</p>
              )}

              {audit ? (
                <div className="mt-2 border-t border-slate-100 pt-2">
                  <p className="text-[11px] font-medium text-slate-700">
                    审计 {audit.findings.length} 条
                  </p>
                  <ul className="mt-1 space-y-0.5 text-[11px]">
                    {audit.findings.slice(0, 5).map((finding) => (
                      <li key={finding.id} className="flex items-center gap-1.5">
                        <Pill tone={severityTone(finding.severity)}>{finding.severity}</Pill>
                        <span className="truncate text-slate-600">{finding.message}</span>
                        <LocatorChip locator={finding.locator} onLocate={scrollToLocator} />
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {relations ? (
                <div className="mt-2 border-t border-slate-100 pt-2">
                  <p className="text-[11px] font-medium text-slate-700">
                    关系 {relations.issues.length} 条
                  </p>
                  <ul className="mt-1 space-y-0.5 text-[11px]">
                    {relations.issues.slice(0, 5).map((issue) => (
                      <li
                        key={`${issue.code}-${issue.locator}`}
                        className="flex items-center gap-1.5"
                      >
                        <Pill tone={severityTone(issue.severity)}>{issue.severity}</Pill>
                        <span className="truncate text-slate-600">{issue.message}</span>
                        <LocatorChip locator={issue.locator} onLocate={scrollToLocator} />
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {exported ? (
                <p className="mt-2 border-t border-slate-100 pt-2 text-[11px] text-emerald-700">
                  导出包：
                  <a
                    className="ml-1 underline"
                    href={fileUrl(exported.artifact.download_path ?? "")}
                  >
                    下载
                  </a>
                </p>
              ) : null}
            </div>
          </aside>
        </div>
      ) : (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm leading-6 text-slate-500">
          选好文件点「上传并解析」——解析完成后：中栏看全文，右侧跟 AI 对话；
          需要外发或写文件的授权卡也会出现在对话里。
        </div>
      )}
    </main>
  );
}
