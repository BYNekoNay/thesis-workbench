"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, quotaErrorText } from "@/lib/api/client";
import { aiAssistDraft } from "@/lib/api/drafts";
import type { DiffSpan, DraftAiAssistMode, DraftAiAssistOut } from "@/lib/types";
import { openWalletDialog } from "@/lib/workspace/walletDialogStore";

const MODE_LABEL: Record<DraftAiAssistMode, string> = {
  polish: "学术润色",
  expand: "内容扩写",
  condense: "精简压缩",
  academic: "学术化改写",
};

// 与 TextDiffViewer 完全一致的“重度红绿色差”样式：红底删除线 vs 绿底加粗下划线。
const DELETE_CLASS = "bg-red-100 text-red-900 line-through decoration-red-600 decoration-2";
const INSERT_CLASS =
  "bg-emerald-100 text-emerald-900 underline decoration-emerald-600 decoration-2";

function AiAssistSpans({ spans }: { spans: DiffSpan[] }) {
  return (
    <>
      {spans.map((span, index) => {
        const key = `${span.op}-${index}`;
        if (span.op === "delete") {
          return (
            <span
              key={key}
              data-testid="ai-assist-delete"
              className={`${DELETE_CLASS} rounded-sm px-0.5`}
            >
              {span.text}
            </span>
          );
        }
        if (span.op === "insert") {
          return (
            <span
              key={key}
              data-testid="ai-assist-insert"
              className={`${INSERT_CLASS} rounded-sm px-0.5`}
            >
              {span.text}
            </span>
          );
        }
        return (
          <span key={key} data-testid="ai-assist-equal">
            {span.text}
          </span>
        );
      })}
    </>
  );
}

export type DraftAiAssistModalProps = {
  open: boolean;
  taskId: string | null;
  originalText: string;
  sectionTitle?: string | null;
  initialMode?: DraftAiAssistMode;
  initialInstruction?: string;
  /** 供 SSR/单测注入结果；正常情况下由组件调用 /draft/ai-assist 获取。 */
  initialResult?: DraftAiAssistOut | null;
  onAdopt: (revisedText: string) => void;
  onDiscard: () => void;
};

export function DraftAiAssistModal({
  open,
  taskId,
  originalText,
  sectionTitle,
  initialMode = "polish",
  initialInstruction = "",
  initialResult = null,
  onAdopt,
  onDiscard,
}: DraftAiAssistModalProps) {
  const [mode, setMode] = useState<DraftAiAssistMode>(initialMode);
  const [instruction, setInstruction] = useState(initialInstruction);
  const [result, setResult] = useState<DraftAiAssistOut | null>(initialResult);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [quotaBlocked, setQuotaBlocked] = useState(false);

  const runAssist = useCallback(
    async (nextMode: DraftAiAssistMode, nextInstruction: string): Promise<void> => {
      if (!taskId || !originalText.trim()) return;
      setMode(nextMode);
      setLoading(true);
      setError(null);
      setQuotaBlocked(false);
      try {
        const data = await aiAssistDraft(taskId, {
          text: originalText,
          mode: nextMode,
          instruction: nextInstruction.trim() || null,
          section_title: sectionTitle ?? null,
        });
        setResult(data);
      } catch (err) {
        setResult(null);
        const detail = quotaErrorText(err);
        if (err instanceof ApiError && (err.status === 402 || err.code === "quota_exceeded")) {
          setQuotaBlocked(true);
          setError(`余额不足，请先到钱包兑换充值 Token 后再试。${detail}`);
        } else {
          setError(detail);
        }
      } finally {
        setLoading(false);
      }
    },
    [originalText, sectionTitle, taskId],
  );

  useEffect(() => {
    if (!open || initialResult || result || error || loading || !taskId || !originalText.trim())
      return;
    void runAssist(initialMode, initialInstruction);
  }, [
    error,
    initialInstruction,
    initialMode,
    initialResult,
    loading,
    open,
    originalText,
    result,
    runAssist,
    taskId,
  ]);

  if (!open) return null;

  const deleteCount = (result?.spans ?? [])
    .filter((span) => span.op === "delete")
    .reduce((total, span) => total + span.text.length, 0);
  const insertCount = (result?.spans ?? [])
    .filter((span) => span.op === "insert")
    .reduce((total, span) => total + span.text.length, 0);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4"
      role="presentation"
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="段落 AI 辅助"
        data-testid="draft-ai-assist-modal"
        className="flex max-h-[90vh] w-full max-w-2xl flex-col rounded-xl border border-slate-200 bg-white shadow-xl"
      >
        <div className="flex items-start justify-between gap-3 border-b border-slate-100 px-4 py-3">
          <div>
            <h3 className="text-sm font-semibold text-slate-900">
              段落 AI 辅助 · {MODE_LABEL[mode]}
            </h3>
            <p className="mt-0.5 text-[11px] text-slate-500">
              {sectionTitle ? `章节：${sectionTitle} · ` : ""}
              只返回改写建议与红绿色差，点击「采纳改写」后才写入草稿。
            </p>
          </div>
          <button
            type="button"
            aria-label="关闭 AI 辅助弹窗"
            onClick={onDiscard}
            className="rounded px-2 py-1 text-xs text-slate-500 hover:bg-slate-100"
          >
            ×
          </button>
        </div>

        <div className="space-y-3 overflow-auto px-4 py-3">
          <div className="flex flex-wrap gap-1.5">
            {(Object.keys(MODE_LABEL) as DraftAiAssistMode[]).map((item) => (
              <button
                key={item}
                type="button"
                data-testid={`ai-assist-mode-${item}`}
                aria-pressed={mode === item}
                disabled={loading}
                onClick={() => void runAssist(item, instruction)}
                className={`rounded-full border px-2.5 py-1 text-[11px] font-medium disabled:opacity-50 ${
                  mode === item
                    ? "border-slate-900 bg-slate-900 text-white"
                    : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
                }`}
              >
                {MODE_LABEL[item]}
              </button>
            ))}
          </div>

          <div className="flex flex-wrap items-end gap-2">
            <label className="min-w-[220px] flex-1 text-xs text-slate-600">
              <span className="mb-1 block font-medium text-slate-700">额外指令（可选）</span>
              <input
                type="text"
                data-testid="ai-assist-instruction"
                maxLength={500}
                value={instruction}
                onChange={(event) => setInstruction(event.target.value)}
                placeholder="例如：更克制，不改变原意"
                className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
              />
            </label>
            <button
              type="button"
              data-testid="ai-assist-retry"
              disabled={loading || !taskId}
              onClick={() => void runAssist(mode, instruction)}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {loading ? "AI 改写中…" : "重新生成"}
            </button>
          </div>

          {error ? (
            <div
              role="alert"
              data-testid="ai-assist-error"
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-300 bg-rose-50 px-3 py-2 text-xs leading-5 text-rose-800"
            >
              <span>{error}</span>
              {quotaBlocked ? (
                <button
                  type="button"
                  data-testid="ai-assist-open-wallet"
                  onClick={() => openWalletDialog({ focusRedeem: true, reason: "quota_exceeded" })}
                  className="rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700"
                >
                  去兑换额度
                </button>
              ) : null}
            </div>
          ) : null}

          <div className="rounded-lg border border-slate-200 bg-slate-50/70 p-3">
            <div className="mb-1.5 flex items-center justify-between text-[11px] text-slate-500">
              <span>原段落（参考）</span>
              <span className="font-mono">{originalText.length} 字</span>
            </div>
            <p className="whitespace-pre-wrap break-words text-xs leading-6 text-slate-700">
              {originalText}
            </p>
          </div>

          {result ? (
            <div className="space-y-2" data-testid="ai-assist-result">
              <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-500">
                <span className="font-medium text-slate-700">红绿色差预览</span>
                <span className="rounded bg-red-100 px-1.5 py-0.5 text-red-800">
                  删除 -{deleteCount} 字
                </span>
                <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-emerald-800">
                  新增 +{insertCount} 字
                </span>
                {result.degraded ? (
                  <span
                    data-testid="ai-assist-degraded"
                    className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-800"
                  >
                    mock / 降级结果
                  </span>
                ) : null}
              </div>
              <p
                data-testid="ai-assist-diff"
                className="whitespace-pre-wrap break-words rounded-lg border border-slate-200 bg-white px-3 py-2.5 text-xs leading-7 text-slate-800"
              >
                <AiAssistSpans spans={result.spans ?? []} />
              </p>
              {result.note ? (
                <p className="text-[11px] leading-5 text-slate-500">{result.note}</p>
              ) : null}
            </div>
          ) : loading ? (
            <p
              data-testid="ai-assist-loading"
              className="rounded-lg border border-dashed border-slate-300 px-3 py-4 text-center text-xs text-slate-500"
            >
              正在请求段落级 AI 辅助并计算红绿色差…
            </p>
          ) : null}
        </div>

        <div className="flex items-center justify-end gap-2 border-t border-slate-100 px-4 py-3">
          <button
            type="button"
            data-testid="ai-assist-discard"
            onClick={onDiscard}
            className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            放弃
          </button>
          <button
            type="button"
            data-testid="ai-assist-adopt"
            disabled={!result || loading}
            onClick={() => result && onAdopt(result.revised_text)}
            className="rounded bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            采纳改写
          </button>
        </div>
      </div>
    </div>
  );
}
