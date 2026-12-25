import type {
  AuditReport,
  Confirmation,
  ExportBundle,
  ManualItem,
  RelationsReport,
  TaskDetail,
} from "@/lib/types";
import { fileUrl } from "@/lib/workbench";
import { LocatorChip } from "../common/LocatorChip";
import { Pill, severityTone } from "../common/Pill";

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

export function PendingConfirmations({
  task,
  audit,
  relations,
  exported,
  manualItems,
  busy,
  onAudit,
  onRelations,
  onRequestExport,
  onOpenExportPreview,
  onResolvePending,
  onDecideManualItem,
  onLocate,
}: {
  task: TaskDetail;
  audit: AuditReport | null;
  relations: RelationsReport | null;
  exported: ExportBundle | null;
  manualItems: ManualItem[];
  busy: string | null;
  onAudit: () => void;
  onRelations: () => void;
  onRequestExport: () => void;
  onOpenExportPreview: () => void;
  onResolvePending: (confirmation: Confirmation, decision: "approved" | "rejected") => void;
  onDecideManualItem: (item: ManualItem, status: "acknowledged" | "ignored") => void;
  onLocate: (locator: string) => void;
}) {
  const pendingItems = task.confirmations.filter(
    (item) => item.status === "pending" && item.kind !== "agent_external_call",
  );
  const openManual = manualItems.filter((item) => item.status === "open");

  return (
    <div className="max-h-[30vh] shrink-0 overflow-y-auto rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-xs font-semibold text-slate-900">待确认与证据</h2>
        <div className="flex gap-1">
          <button
            type="button"
            disabled={busy !== null}
            onClick={onAudit}
            className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            审计
          </button>
          <button
            type="button"
            disabled={busy !== null}
            onClick={onRelations}
            className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            关系
          </button>
          <button
            type="button"
            disabled={busy !== null}
            onClick={onOpenExportPreview}
            className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            title="查看导出打包预览与风险确认"
          >
            导出
          </button>
          <button
            type="button"
            disabled={busy !== null}
            onClick={onRequestExport}
            className="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] text-slate-500 hover:bg-slate-100 disabled:opacity-50"
            title="生成正式导出确认审批单"
          >
            申请
          </button>
        </div>
      </div>

      {pendingItems.length > 0 ? (
        <div className="mt-2 space-y-2">
          {pendingItems.map((item) => (
            <PendingCard
              key={item.id}
              confirmation={item}
              busy={busy !== null}
              onResolve={(decision) => onResolvePending(item, decision)}
            />
          ))}
        </div>
      ) : (
        <p className="mt-2 text-[11px] text-slate-400">没有待确认项。</p>
      )}

      {openManual.length > 0 ? (
        <div className="mt-2 border-t border-slate-100 pt-2">
          <p className="text-[11px] font-medium text-slate-700">
            人工项 {openManual.length} 条
            <span className="ml-1 font-normal text-slate-400">（P0/P1 未处理会阻止批量验收）</span>
          </p>
          <ul className="mt-1 space-y-1.5">
            {openManual.slice(0, 8).map((item) => (
              <li key={item.id} className="rounded border border-slate-200 px-2 py-1.5">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Pill tone={severityTone(item.severity ?? "P3")}>{item.severity ?? "P3"}</Pill>
                  <span className="min-w-0 flex-1 text-[11px] leading-5 text-slate-600">
                    {item.message}
                  </span>
                  {item.locator ? <LocatorChip locator={item.locator} onLocate={onLocate} /> : null}
                </div>
                {item.suggested_action ? (
                  <p className="mt-1 text-[10px] text-slate-400">{item.suggested_action}</p>
                ) : null}
                <div className="mt-1 flex gap-1.5">
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => onDecideManualItem(item, "acknowledged")}
                    className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-white hover:bg-slate-900 disabled:opacity-50"
                  >
                    已处理
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => onDecideManualItem(item, "ignored")}
                    className="rounded border border-slate-300 px-2 py-0.5 text-[10px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                  >
                    忽略
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {openManual.length > 8 ? (
            <p className="mt-1 text-[10px] text-slate-400">
              还有 {openManual.length - 8} 条，见批次报告 summary.md
            </p>
          ) : null}
        </div>
      ) : null}

      {audit ? (
        <div className="mt-2 border-t border-slate-100 pt-2">
          <p className="text-[11px] font-medium text-slate-700">审计 {audit.findings.length} 条</p>
          <ul className="mt-1 space-y-0.5 text-[11px]">
            {audit.findings.slice(0, 5).map((finding) => (
              <li key={finding.id} className="flex items-center gap-1.5">
                <Pill tone={severityTone(finding.severity)}>{finding.severity}</Pill>
                <span className="truncate text-slate-600">{finding.message}</span>
                <LocatorChip locator={finding.locator} onLocate={onLocate} />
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
              <li key={`${issue.code}-${issue.locator}`} className="flex items-center gap-1.5">
                <Pill tone={severityTone(issue.severity)}>{issue.severity}</Pill>
                <span className="truncate text-slate-600">{issue.message}</span>
                <LocatorChip locator={issue.locator} onLocate={onLocate} />
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {exported ? (
        <p className="mt-2 border-t border-slate-100 pt-2 text-[11px] text-emerald-700">
          导出包：
          <a className="ml-1 underline" href={fileUrl(exported.artifact.download_path ?? "")}>
            下载
          </a>
        </p>
      ) : null}
    </div>
  );
}
