"use client";

import { useEffect, useReducer, useRef, useState } from "react";
import { useUsage } from "@/hooks/useUsage";
import { useWallet } from "@/hooks/useWallet";
import type {
  UsageLedgerPageOut,
  UsageSummaryOut,
  WalletOut,
  WalletTransactionsOut,
} from "@/lib/types";
import {
  initialWalletDialogState,
  subscribeWalletDialog,
  walletDialogReducer,
} from "@/lib/workspace/walletDialogStore";

const FEATURE_ORDER = ["chat", "rewrite", "spec_extract", "audit", "export"] as const;

const FEATURE_LABELS: Record<string, string> = {
  chat: "对话",
  rewrite: "改写/润色",
  spec_extract: "规范抽取",
  audit: "审计体检",
  export: "导出",
};

const TX_KIND_LABELS: Record<string, string> = {
  signup_bonus: "注册赠送",
  redeem: "兑换码充值",
  consume: "AI 消费",
  refund: "退款",
  admin_grant: "人工赠送",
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

function formatTime(value: string | null | undefined): string {
  if (!value) return "—";
  return value.replace("T", " ").replace("Z", "").slice(0, 19);
}

function sourceLabel(source: string | undefined): { text: string; tone: string } {
  if (source === "reported") return { text: "实测", tone: "bg-emerald-100 text-emerald-800" };
  if (source === "estimated") return { text: "估算", tone: "bg-amber-100 text-amber-800" };
  return { text: source ?? "未知", tone: "bg-slate-100 text-slate-600" };
}

export function UsageSummaryDialog({
  taskId,
  compact = false,
  initialOpen = false,
  initialFocusRedeem = false,
  initialSummary = null,
  initialTaskSummary = null,
  initialLedger = null,
  initialWallet = null,
  initialTransactions = null,
  initialRedeemMessage = null,
  initialRedeemError = null,
}: {
  taskId: string | null;
  compact?: boolean;
  initialOpen?: boolean;
  initialFocusRedeem?: boolean;
  initialSummary?: UsageSummaryOut | null;
  initialTaskSummary?: UsageSummaryOut | null;
  initialLedger?: UsageLedgerPageOut | null;
  initialWallet?: WalletOut | null;
  initialTransactions?: WalletTransactionsOut | null;
  initialRedeemMessage?: string | null;
  initialRedeemError?: string | null;
}) {
  const [dialog, dispatch] = useReducer(walletDialogReducer, {
    ...initialWalletDialogState,
    open: initialOpen,
    focusRedeem: initialFocusRedeem,
    reason: initialOpen ? "manual" : null,
  });
  const [scope, setScope] = useState<"task" | "personal">(initialTaskSummary ? "task" : "personal");
  const [redeemCodeValue, setRedeemCodeValue] = useState("");
  const redeemInputRef = useRef<HTMLInputElement | null>(null);
  const usage = useUsage(taskId, {
    initialSummary,
    initialTaskSummary,
    initialLedger,
    autoLoad: !(initialSummary || initialTaskSummary || initialLedger),
  });
  const wallet = useWallet({
    initialWallet,
    initialTransactions,
    initialRedeemMessage,
    initialRedeemError,
    autoLoad: false,
    onRedeemed: () => void usage.refresh(),
  });
  const refreshUsage = usage.refresh;
  const refreshWallet = wallet.refresh;

  useEffect(
    () =>
      subscribeWalletDialog((intent) => {
        dispatch({ type: "open", focusRedeem: intent.focusRedeem, reason: intent.reason });
        void refreshUsage();
        void refreshWallet();
      }),
    [refreshUsage, refreshWallet],
  );

  useEffect(() => {
    if (dialog.open && dialog.focusRedeem) redeemInputRef.current?.focus();
  }, [dialog.focusRedeem, dialog.open]);

  useEffect(() => {
    if (dialog.open && !wallet.wallet && !wallet.loading) void refreshWallet();
  }, [dialog.open, refreshWallet, wallet.loading, wallet.wallet]);

  const active = scope === "task" && usage.taskSummary ? usage.taskSummary : usage.summary;
  const personalTotal = usage.summary?.total_tokens ?? 0;
  const taskTotal = usage.taskSummary?.total_tokens ?? null;
  const balance = wallet.wallet?.token_balance ?? null;

  function openFromBadge() {
    if (!dialog.open) {
      dispatch({ type: "toggle" });
      void refreshUsage();
      void refreshWallet();
    } else {
      dispatch({ type: "toggle" });
    }
  }

  return (
    <>
      <button
        type="button"
        data-testid="usage-badge"
        onClick={openFromBadge}
        className={`inline-flex items-center gap-1.5 rounded-full border border-slate-300 bg-white text-xs text-slate-700 hover:bg-slate-50 ${
          compact ? "h-7 px-2 text-[11px]" : "px-2.5 py-1"
        }`}
        title="查看个人额度钱包与 AI Token 用量明细"
      >
        <span className="font-medium">Token</span>
        {compact ? (
          balance !== null ? (
            <span className="font-mono text-[10px]">{formatInt(balance)}</span>
          ) : null
        ) : (
          <span className="font-mono text-[11px]">
            {balance !== null ? `余额 ${formatInt(balance)} · ` : ""}
            {taskId && taskTotal !== null
              ? `本任务 ${formatInt(taskTotal)} · 个人累计 ${formatInt(personalTotal)}`
              : `个人累计 ${formatInt(personalTotal)}`}
          </span>
        )}
        <span aria-hidden="true" className="text-slate-400">
          ▾
        </span>
      </button>

      {dialog.open ? (
        <div className="fixed inset-0 z-[60] flex items-center justify-center bg-slate-900/40 p-4">
          <button
            type="button"
            aria-label="关闭用量看板"
            data-testid="usage-dialog-backdrop"
            className="absolute inset-0 cursor-default"
            onClick={() => dispatch({ type: "close" })}
          />
          <div
            role="dialog"
            aria-modal="true"
            aria-label="我的额度与账单"
            data-testid="usage-dialog"
            className="relative max-h-[86vh] w-full max-w-3xl overflow-auto rounded-2xl border border-slate-200 bg-white p-5 shadow-2xl"
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
                  额度钱包 · AI Token 计量与计费账本
                </p>
                <h2 className="mt-0.5 text-lg font-semibold text-slate-900">我的额度与账单</h2>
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
                  onClick={() => dispatch({ type: "close" })}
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

            <section
              data-testid="wallet-balance-card"
              className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50/50 p-3"
            >
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-semibold text-slate-800">个人额度钱包</h3>
                <div className="flex items-center gap-2 text-[11px] text-slate-500">
                  {wallet.loading ? <span>刷新中…</span> : null}
                  <button
                    type="button"
                    onClick={() => void wallet.refresh()}
                    className="rounded border border-slate-300 bg-white px-2 py-0.5 text-slate-600 hover:bg-slate-50"
                  >
                    刷新钱包
                  </button>
                </div>
              </div>
              <div className="mt-2 grid gap-2 sm:grid-cols-3">
                <div className="rounded-lg border border-emerald-200 bg-white px-3 py-2">
                  <div className="text-[10px] text-slate-500">当前剩余额度</div>
                  <div
                    data-testid="wallet-balance-value"
                    className="mt-0.5 font-mono text-lg font-semibold text-emerald-700"
                  >
                    {balance !== null ? formatInt(balance) : "—"}{" "}
                    <span className="text-[10px] font-normal text-slate-500">Token</span>
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 bg-white px-3 py-2">
                  <div className="text-[10px] text-slate-500">累计获赠</div>
                  <div
                    data-testid="wallet-total-granted"
                    className="mt-0.5 font-mono text-sm font-semibold text-slate-800"
                  >
                    {wallet.wallet ? formatInt(wallet.wallet.total_granted_tokens) : "—"}
                  </div>
                </div>
                <div className="rounded-lg border border-slate-200 bg-white px-3 py-2">
                  <div className="text-[10px] text-slate-500">累计消耗</div>
                  <div
                    data-testid="wallet-total-consumed"
                    className="mt-0.5 font-mono text-sm font-semibold text-slate-800"
                  >
                    {wallet.wallet ? formatInt(wallet.wallet.total_consumed_tokens) : "—"}
                  </div>
                </div>
              </div>
              {wallet.wallet?.wallet_enforce_balance === false ? (
                <p
                  data-testid="wallet-local-unlimited"
                  className="mt-2 rounded bg-sky-50 px-2 py-1.5 text-[11px] text-sky-800"
                >
                  本地免限额提示：当前未开启余额拦截，仅记账展示，不会因余额不足阻止 AI 调用。
                </p>
              ) : wallet.wallet?.wallet_enforce_balance === true ? (
                <p className="mt-2 rounded bg-amber-50 px-2 py-1.5 text-[11px] text-amber-800">
                  已开启余额拦截：余额不足时 AI 调用会返回 402 quota_exceeded，请先兑换充值。
                </p>
              ) : null}
              {wallet.error ? (
                <p className="mt-2 rounded border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] text-rose-700">
                  {wallet.error}
                </p>
              ) : null}
            </section>

            <section
              data-testid="wallet-redeem-section"
              className="mt-3 rounded-xl border border-slate-200 p-3"
            >
              <h3 className="text-xs font-semibold text-slate-800">兑换码一键充值</h3>
              <form
                className="mt-2 flex flex-wrap items-center gap-2"
                onSubmit={(event) => {
                  event.preventDefault();
                  void wallet.redeemCode(redeemCodeValue);
                }}
              >
                <input
                  ref={redeemInputRef}
                  type="text"
                  data-testid="wallet-redeem-input"
                  value={redeemCodeValue}
                  onChange={(event) => setRedeemCodeValue(event.target.value)}
                  placeholder="输入兑换码，例如 TSW-XXXX-XXXX"
                  aria-label="兑换码"
                  maxLength={64}
                  className="min-w-[220px] flex-1 rounded-lg border border-slate-300 px-2.5 py-2 text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
                />
                <button
                  type="submit"
                  data-testid="wallet-redeem-submit"
                  disabled={wallet.redeeming}
                  className="rounded-lg bg-emerald-600 px-3.5 py-2 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                >
                  {wallet.redeeming ? "兑换中…" : "立即兑换"}
                </button>
              </form>
              {wallet.redeemMessage ? (
                <p
                  data-testid="wallet-redeem-success"
                  className="mt-2 rounded border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-xs font-medium text-emerald-800"
                >
                  {wallet.redeemMessage}
                </p>
              ) : null}
              {wallet.redeemError ? (
                <p
                  role="alert"
                  data-testid="wallet-redeem-error"
                  className="mt-2 rounded border border-rose-200 bg-rose-50 px-2.5 py-2 text-xs text-rose-700"
                >
                  {wallet.redeemError}
                </p>
              ) : null}
            </section>

            <section data-testid="wallet-transactions-section" className="mt-3">
              <h3 className="text-xs font-semibold text-slate-800">最近额度流水</h3>
              {wallet.transactions?.items?.length ? (
                <ul
                  data-testid="wallet-transactions"
                  className="mt-1.5 divide-y divide-slate-100 rounded-lg border border-slate-200"
                >
                  {wallet.transactions.items.map((item) => {
                    const positive = item.delta_tokens >= 0;
                    return (
                      <li
                        key={item.id}
                        className="flex flex-wrap items-center gap-2 px-2.5 py-1.5 text-[11px] text-slate-600"
                      >
                        <span className="font-medium text-slate-800">
                          {TX_KIND_LABELS[item.kind] ?? item.kind}
                        </span>
                        {item.note ? <span className="text-slate-500">{item.note}</span> : null}
                        <span
                          data-testid="wallet-transaction-delta"
                          className={`ml-auto font-mono font-semibold ${
                            positive ? "text-emerald-700" : "text-rose-700"
                          }`}
                        >
                          {positive ? "+" : ""}
                          {formatInt(item.delta_tokens)}
                        </span>
                        <span className="font-mono text-[10px] text-slate-400">
                          余额 {formatInt(item.balance_after)}
                        </span>
                        <span className="w-full text-[10px] text-slate-400 sm:w-auto">
                          {formatTime(item.created_at)}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              ) : (
                <p
                  data-testid="wallet-transactions-empty"
                  className="mt-1.5 rounded-lg border border-dashed border-slate-200 px-3 py-2 text-[11px] text-slate-400"
                >
                  暂无额度流水
                </p>
              )}
            </section>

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
