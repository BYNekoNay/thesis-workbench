"use client";

/**
 * 异步作业实时进度条（M4-B）。
 *
 * 展示当前活跃作业的阶段文案、百分比进度条与取消按钮；
 * awaiting_review 时一键跳转审批（第 1 步待确认列表）。
 */

import { useTaskProgress } from "@/hooks/useTaskProgress";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

const KIND_LABEL: Record<string, string> = {
  audit: "格式体检",
  changeset_apply: "应用变更集",
  changeset_render: "渲染 PDF",
  suggestions_generate: "生成润色建议",
  export_build: "构建导出包",
};

export function JobProgressBar() {
  const { activeJob, busy, cancel } = useTaskProgress();
  const { dispatch } = useWorkspace();
  if (!activeJob) return null;

  const pct = Math.max(0, Math.min(100, Math.round(activeJob.progress)));
  const awaiting = activeJob.status === "awaiting_review";
  const label = KIND_LABEL[activeJob.kind] ?? activeJob.kind;

  return (
    <div
      role="status"
      data-testid="job-progress-bar"
      className={`rounded-xl border px-3 py-2.5 text-xs leading-5 ${
        awaiting
          ? "border-blue-200 bg-blue-50 text-blue-900"
          : "border-slate-200 bg-slate-50 text-slate-700"
      }`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <p className="font-medium">
            {label}
            <span className="ml-2 opacity-80">{activeJob.stage}</span>
          </p>
          {activeJob.message ? (
            <p className="truncate text-[11px] opacity-90">{activeJob.message}</p>
          ) : null}
        </div>
        <div className="flex items-center gap-2">
          <span className="tabular-nums font-semibold">{pct}%</span>
          {awaiting ? (
            <button
              type="button"
              onClick={() => dispatch({ type: "setStep", step: "rules" })}
              className="rounded bg-blue-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-blue-700"
            >
              前往审批
            </button>
          ) : (
            <button
              type="button"
              disabled={busy || activeJob.cancel_requested}
              onClick={() => void cancel(activeJob.id)}
              className="rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-100 disabled:opacity-50"
            >
              {activeJob.cancel_requested ? "取消中…" : "取消"}
            </button>
          )}
        </div>
      </div>
      <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-slate-200">
        <div
          className={`h-full rounded-full transition-all ${
            awaiting ? "bg-blue-500" : "bg-slate-700"
          }`}
          style={{ width: `${pct}%` }}
        />
      </div>
    </div>
  );
}
