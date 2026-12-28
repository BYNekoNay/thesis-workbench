"use client";

import { useState } from "react";
import { useUsage } from "@/hooks/useUsage";
import type { UsageLedgerPageOut, UsageSummaryOut } from "@/lib/types";

const FEATURE_ORDER = ["chat", "rewrite", "spec_extract", "audit", "export"] as const;

const FEATURE_LABELS: Record<string, string> = {
  chat: "对话",
  rewrite: "改写/润色",
  spec_extract: "规范抽取",
  audit: "审计体检",
  export: "导出",
};

function formatInt(value: number | null | undefined): string {
  const numeric = typeof value === "number" && Number.isFinite(value) ? Math.round(value) : 0;
  return String(numeric).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
}

function formatCost(value: number | null | undefined, currency = "CNY"): string {
  const numeric = typeof value === "number" && Number.isFinite(value) ? value : 0;
  const symbol = currency === "CNY" ? "¥" : `${currency} `;
  return `${symbol}${numeric.toFixed(4)}`;
}

function sourceLabel(source: string | undefined): { text: string; tone: string } {
  if (source === "reported") return { text: "实测", tone: "bg-emerald-100 text-emerald-800" };
  if (source === "estimated") return { text: "估算", tone: "bg-amber-100 text-amber-800" };
  return { text: source ?? "未知", tone: "bg-slate-100 text-slate-600" };
}

export function UsageSummaryDialog({
  taskId,
  initialOpen = false,
  initialSummary = null,
  initialTaskSummary = null,
  initialLedger = null,
}: {
  taskId: string | null;
  initialOpen?: boolean;
  initialSummary?: UsageSummaryOut | null;
  initialTaskSummary?: UsageSummaryOut | null;
  initialLedger?: UsageLedgerPageOut | null;
}) {
  const [open, setOpen] = useState(initialOpen);
  const [scope, setScope] = useState<"task" | "personal">(initialTaskSummary ? "task" : "personal");
  const usage = useUsage(taskId, {
    initialSummary,
    initialTaskSummary,
    initialLedger,
    autoLoad: !(initialSummary || initialTaskSummary || initialLedger),
  });
  const active = scope === "task" && usage.taskSummary ? usage.taskSummary : usage.summary;
  const personalTotal = usage.summary?.total_tokens ?? 0;
  const taskTotal = usage.taskSummary?.total_tokens ?? null;

  return (
    <>
      <button
        type="button"
        data-testid="usage-badge"
        onClick={() => {
          setOpen((value) => !value);
          if (!open) void usage.refresh();
        }}
        className="inline-flex items-center gap-1.5 rounded-full border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
        title="查看个人 AI Token 用量明细"
      >
        <span className="font-medium">Token</span>
        <span className="font-mono text-[11px]">
          {taskId && taskTotal !== null
            ? `本任务 ${formatInt(taskTotal)} · 个人累计 ${formatInt(personalTotal)}`
            : `个人累计 ${formatInt(personalTotal)}`}
        </span>
        <span aria-hidden="true" className="text-slate-400">
          ▾
        </span>
      </button>

      {open ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4">
          <button
            type="button"
            aria-label="关闭用量看板"
            data-testid="usage-dialog-backdrop"
            className="absolute inset-0 cursor-default"
            onClick={() => setOpen(false)}
          />
          <div
            role="dialog"
            aria-modal="true"
            aria-label="AI Token 用量看板"
            data-testid="usage-dialog"
            className="relative max-h-[86vh] w-full max-w-3xl overflow-auto rounded-2xl border border-slate-200 bg-white p-5 shadow-2xl"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
                  AI Token 计量与计费账本
                </p>
                <h2 className="mt-0.5 text-lg font-semibold text-slate-900">个人 Token 用量看板</h2>
              </div>
              <div className="flex items-center gap-2">
                {usage.taskSummary ? (
                  <div className="flex rounded-lg border border-slate-200 p-0.5 text-[11px]">
                    <button
                      type="button"
                      onClick={() => setScope("task")}
                      className={`rounded px-2 py-1 ${scope === "task" ? "bg-slate-900 text-white" : "text-slate-600"}`}
                    >
                      当前任务
                    </button>
                    <button
                      type="button"
                      onClick={() => setScope("personal")}
                      className={`rounded px-2 py-1 ${scope === "personal" ? "bg-slate-900 text-white" : "text-slate-600"}`}
                    >
                      个人累计
                    </button>
                  </div>
                ) : null}
                <button
                  type="button"
                  data-testid="usage-dialog-close"
                  onClick={() => setOpen(false)}
                  className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-600 hover:bg-slate-50"
                >
                  关闭
                </button>
              </div>
            </div>

            {usage.error ? (
              <p className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-700">
                {usage.error}
              </p>
            ) : null}

            <div className="mt-4 grid gap-2 sm:grid-cols-5">
              {[
                ["总 Token", formatInt(active?.total_tokens)],
                ["输入 Token", formatInt(active?.prompt_tokens)],
                ["输出 Token", formatInt(active?.completion_tokens)],
                ["总调用次数", formatInt(active?.total_calls)],
                ["预估费用", formatCost(active?.cost_amount, active?.currency)],
              ].map(([label, value]) => (
                <div
                  key={label}
                  className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2"
                >
                  <div className="text-[10px] text-slate-500">{label}</div>
                  <div className="mt-0.5 font-mono text-sm font-semibold text-slate-900">
                    {value}
                  </div>
                </div>
              ))}
            </div>

            <section className="mt-4">
              <h3 className="text-xs font-semibold text-slate-800">按 5 类功能拆分</h3>
              <div className="mt-1.5 overflow-hidden rounded-lg border border-slate-200">
                <table className="w-full text-left text-[11px]">
                  <thead className="bg-slate-50 text-slate-500">
                    <tr>
                      <th className="px-2.5 py-1.5 font-medium">功能</th>
                      <th className="px-2.5 py-1.5 font-medium">调用次数</th>
                      <th className="px-2.5 py-1.5 font-medium">输入 Token</th>
                      <th className="px-2.5 py-1.5 font-medium">输出 Token</th>
                      <th className="px-2.5 py-1.5 font-medium">总 Token</th>
                      <th className="px-2.5 py-1.5 font-medium">费用</th>
                    </tr>
                  </thead>
                  <tbody>
                    {FEATURE_ORDER.map((feature) => {
                      const row = active?.by_feature?.find((item) => item.feature === feature);
                      return (
                        <tr key={feature} className="border-t border-slate-100 text-slate-700">
                          <td className="px-2.5 py-1.5 font-medium">
                            {FEATURE_LABELS[feature] ?? feature}
                          </td>
                          <td className="px-2.5 py-1.5 font-mono">{formatInt(row?.calls)}</td>
                          <td className="px-2.5 py-1.5 font-mono">
                            {formatInt(row?.prompt_tokens)}
                          </td>
                          <td className="px-2.5 py-1.5 font-mono">
                            {formatInt(row?.completion_tokens)}
                          </td>
                          <td className="px-2.5 py-1.5 font-mono">
                            {formatInt(row?.total_tokens)}
                          </td>
                          <td className="px-2.5 py-1.5 font-mono">
                            {formatCost(row?.cost_amount, active?.currency)}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </section>

            <section className="mt-4 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] leading-5 text-slate-600">
              <span className="mr-1 rounded bg-emerald-100 px-1.5 py-0.5 font-medium text-emerald-800">
                实测
              </span>
              表示模型响应返回了真实 usage；
              <span className="mx-1 rounded bg-amber-100 px-1.5 py-0.5 font-medium text-amber-800">
                估算
              </span>
              表示响应未返回 prompt/completion tokens，系统按字符数兜底估算补记。
              <span className="ml-2 text-slate-500">
                单价在调用时快照固化，后续调价不影响历史账单。
              </span>
            </section>

            {usage.ledger?.items?.length ? (
              <section className="mt-4">
                <h3 className="text-xs font-semibold text-slate-800">最近调用明细</h3>
                <ul className="mt-1.5 divide-y divide-slate-100 rounded-lg border border-slate-200">
                  {usage.ledger.items.map((item) => {
                    const badge = sourceLabel(item.token_source);
                    return (
                      <li
                        key={item.id}
                        className="flex flex-wrap items-center gap-2 px-2.5 py-1.5 text-[11px] text-slate-600"
                      >
                        <span className="font-medium text-slate-800">
                          {FEATURE_LABELS[item.feature] ?? item.feature}
                        </span>
                        <span className="font-mono text-[10px] text-slate-500">
                          {item.model_name}
                        </span>
                        <span className={`rounded px-1.5 py-0.5 text-[10px] ${badge.tone}`}>
                          {badge.text}
                        </span>
                        <span className="ml-auto font-mono">
                          {formatInt(item.total_tokens)} tok ·{" "}
                          {formatCost(item.cost_amount, item.currency)}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </section>
            ) : null}

            <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
              <p className="text-[11px] text-slate-500">
                账单字段来自 `/api/v1/usage/summary` 与
                `/api/v1/usage/ledger`，可按任务/时间范围筛选。
              </p>
              <a
                href={usage.csvUrl(scope === "task" && taskId ? "task" : "personal")}
                download="usage_ledger.csv"
                data-testid="usage-csv-link"
                className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
              >
                一键下载 CSV 明细
              </a>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
