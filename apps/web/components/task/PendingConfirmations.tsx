import { useState } from "react";
import { openArtifactDownload } from "@/lib/access";
import type {
  AuditReport,
  ChatMessage,
  Confirmation,
  ConfirmationItem,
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
  changeset_review: "变更集确认",
  rule_batch: "规则包确认",
  rewrite_scope: "润色范围确认",
  suggestion_review: "润色建议确认",
  edit_batch: "批量修改确认",
  agent_external_call: "外部调用授权",
  task_plan: "任务计划确认",
  inspection_review: "解析确认",
  audit_review: "审计确认",
  relations_review: "关系检查确认",
};

function confirmationItemKey(item: ConfirmationItem, index: number): string {
  return `${String(item.id ?? item.label ?? "item")}-${index}`;
}

const MANUAL_STATUS_LABEL: Record<string, string> = {
  open: "待处理",
  acknowledged: "已处理",
  fixed: "已修复",
  ignored: "已忽略",
};

function PendingCard({
  confirmation,
  busy,
  onResolve,
  onOpenChangeset,
}: {
  confirmation: Confirmation;
  busy: boolean;
  onResolve: (decision: "approved" | "rejected" | "edited", items?: ConfirmationItem[]) => void;
  onOpenChangeset?: (changesetId: string) => void;
}) {
  const editable = confirmation.kind === "rule_batch";
  const [editedDetails, setEditedDetails] = useState<Record<string, string>>({});
  const changesetId =
    confirmation.kind === "changeset_review"
      ? String(confirmation.payload?.changeset_id ?? "")
      : "";
  const itemCount = Number(confirmation.payload?.item_count ?? 0);
  const acceptedCount = Number(confirmation.payload?.accepted_count ?? 0);

  function submitEdited() {
    const items = confirmation.items.map((item, index) => {
      const key = confirmationItemKey(item, index);
      const raw = editedDetails[key] ?? String(item.detail ?? "");
      let value: unknown = raw;
      try {
        value = JSON.parse(raw);
      } catch {
        value = raw;
      }
      return { ...item, value };
    });
    onResolve("edited", items);
  }

  return (
    <div
      data-testid={`confirmation-card-${confirmation.kind}`}
      className="rounded-lg border border-amber-300 bg-amber-50 p-3"
    >
      <div className="flex items-center justify-between gap-2">
        <p className="text-xs font-medium text-amber-900">{confirmation.title}</p>
        <span className="text-[11px] text-amber-700">
          {CONFIRMATION_KIND_LABEL[confirmation.kind] ?? confirmation.kind}
        </span>
      </div>
      {confirmation.summary ? (
        <p className="mt-1 text-xs leading-5 text-amber-800">{confirmation.summary}</p>
      ) : null}
      {changesetId ? (
        <div className="mt-1.5 rounded border border-amber-200 bg-white/70 px-2 py-1 text-[11px] leading-5 text-amber-900">
          <p title={`变更集 ID：${changesetId}`}>
            关联变更集
            {itemCount > 0 ? ` · 共 ${itemCount} 项 · 已勾选 ${acceptedCount} 项` : ""}
          </p>
          <p className="text-[10px] text-amber-700">
            批准后会自动刷新变更集状态，可在「体检勾选修复」一键继续应用。
          </p>
          {onOpenChangeset ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onOpenChangeset(changesetId)}
              className="mt-1 rounded border border-amber-300 bg-white px-2 py-0.5 text-[10px] text-amber-800 hover:bg-amber-100 disabled:opacity-50"
            >
              查看变更集
            </button>
          ) : null}
        </div>
      ) : null}
      {confirmation.items.length > 0 ? (
        <ul className="mt-2 space-y-1 text-[11px] text-amber-800">
          {confirmation.items.map((item, index) => {
            const key = confirmationItemKey(item, index);
            return (
              <li key={key} className="space-y-1">
                {editable ? (
                  <>
                    <span
                      className="block text-[10px] text-amber-900"
                      title={String(item.label ?? item.id ?? "")}
                    >
                      {String(item.label ?? "确认项")}
                    </span>
                    <input
                      value={editedDetails[key] ?? String(item.detail ?? "")}
                      onChange={(event) =>
                        setEditedDetails((current) => ({
                          ...current,
                          [key]: event.target.value,
                        }))
                      }
                      aria-label={`修改规则 ${String(item.label ?? item.id ?? "")}`}
                      className="w-full rounded border border-amber-300 bg-white px-1.5 py-1 text-[11px] text-amber-900"
                    />
                  </>
                ) : (
                  <>
                    {String(item.label ?? "")}：{String(item.detail ?? "")}
                  </>
                )}
              </li>
            );
          })}
        </ul>
      ) : null}
      <div className="mt-2 flex flex-wrap gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onResolve("approved")}
          className="rounded bg-amber-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-800 disabled:opacity-50"
        >
          批准
        </button>
        {editable ? (
          <button
            type="button"
            disabled={busy}
            onClick={submitEdited}
            className="rounded bg-sky-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-sky-800 disabled:opacity-50"
          >
            修改并确认
          </button>
        ) : null}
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

export type PendingConfirmationsProps = {
  task: TaskDetail;
  messages?: ChatMessage[];
  audit: AuditReport | null;
  relations: RelationsReport | null;
  exported: ExportBundle | null;
  manualItems: ManualItem[];
  busy: string | null;
  onAudit: () => void;
  onRelations: () => void;
  onRequestExport: () => void;
  onOpenExportPreview: () => void;
  onResolvePending: (
    confirmation: Confirmation,
    decision: "approved" | "rejected" | "edited",
    items?: ConfirmationItem[],
  ) => void;
  onDecideManualItem: (
    item: ManualItem,
    status: "acknowledged" | "ignored" | "fixed",
    note?: string,
  ) => void;
  onLocate: (locator: string) => void;
  onOpenChangeset?: (changesetId: string) => void;
};

export function PendingConfirmations({
  task,
  messages = [],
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
  onOpenChangeset,
}: PendingConfirmationsProps) {
  const [manualExpanded, setManualExpanded] = useState(false);
  const [auditExpanded, setAuditExpanded] = useState(false);
  const [relationsExpanded, setRelationsExpanded] = useState(false);
  const [notes, setNotes] = useState<Record<string, string>>({});

  const knownMessageIds = new Set(messages.map((message) => message.id));
  const pendingItems = task.confirmations.filter((item) => {
    if (item.status !== "pending") return false;
    if (item.kind !== "agent_external_call") return true;
    // 已挂在具体消息下的外部调用授权由对话卡处理；匹配不到的在此兜底展示。
    const messageId = String(item.payload?.message_id ?? "");
    return !messageId || !knownMessageIds.has(messageId);
  });
  const openManual = manualItems.filter((item) => item.status === "open");
  const closedManual = manualItems.filter((item) => item.status !== "open");
  const visibleManual = manualExpanded ? openManual : openManual.slice(0, 5);
  const visibleFindings = auditExpanded
    ? (audit?.findings ?? [])
    : (audit?.findings ?? []).slice(0, 5);
  const visibleRelations = relationsExpanded
    ? (relations?.issues ?? [])
    : (relations?.issues ?? []).slice(0, 5);

  return (
    <div className="max-h-[40vh] shrink-0 overflow-y-auto rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <h2 className="text-xs font-semibold text-slate-900">待确认与证据</h2>
        <div className="flex gap-1">
          <button
            type="button"
            disabled={busy !== null}
            onClick={onAudit}
            className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            重新审计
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
              onResolve={(decision, items) => onResolvePending(item, decision, items)}
              onOpenChangeset={onOpenChangeset}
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
            {visibleManual.map((item, index) => (
              <li
                // biome-ignore lint/suspicious/noArrayIndexKey: 人工项列表可能缺少稳定 id，位置作兜底
                key={`${item.id}-${index}`}
                className="rounded border border-slate-200 px-2 py-1.5"
              >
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
                <input
                  value={notes[item.id] ?? item.note ?? ""}
                  onChange={(event) =>
                    setNotes((current) => ({ ...current, [item.id]: event.target.value }))
                  }
                  placeholder="处理备注（可选，例如：已人工调整页边距）"
                  className="mt-1 w-full rounded border border-slate-200 px-1.5 py-1 text-[10px] text-slate-600"
                />
                <div className="mt-1 flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() =>
                      onDecideManualItem(item, "fixed", notes[item.id] ?? item.note ?? "")
                    }
                    className="rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    已修复
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() =>
                      onDecideManualItem(item, "acknowledged", notes[item.id] ?? item.note ?? "")
                    }
                    className="rounded bg-slate-800 px-2 py-0.5 text-[10px] text-white hover:bg-slate-900 disabled:opacity-50"
                  >
                    已处理
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() =>
                      onDecideManualItem(item, "ignored", notes[item.id] ?? item.note ?? "")
                    }
                    className="rounded border border-slate-300 px-2 py-0.5 text-[10px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                  >
                    忽略
                  </button>
                </div>
              </li>
            ))}
          </ul>
          {openManual.length > 5 ? (
            <button
              type="button"
              onClick={() => setManualExpanded((value) => !value)}
              className="mt-1 text-[10px] text-sky-700 hover:underline"
            >
              {manualExpanded ? "收起" : `展开全部 ${openManual.length} 条`}
            </button>
          ) : null}
        </div>
      ) : null}

      {closedManual.length > 0 ? (
        <details className="mt-2 border-t border-slate-100 pt-2 text-[11px] text-slate-500">
          <summary className="cursor-pointer font-medium text-slate-700">
            已处理项 {closedManual.length} 条（回看）
          </summary>
          <ul className="mt-1 space-y-1">
            {closedManual.map((item, index) => (
              <li
                // biome-ignore lint/suspicious/noArrayIndexKey: 已处理项回看列表，位置作兜底
                key={`${item.id}-closed-${index}`}
                className="rounded border border-slate-100 px-2 py-1"
              >
                <span className="mr-1 text-slate-400">
                  {MANUAL_STATUS_LABEL[item.status] ?? item.status}
                </span>
                <span>{item.message}</span>
                {item.note ? <span className="ml-1 text-slate-400">备注：{item.note}</span> : null}
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {audit ? (
        <div className="mt-2 border-t border-slate-100 pt-2">
          <p className="text-[11px] font-medium text-slate-700">审计 {audit.findings.length} 条</p>
          {audit.warnings && audit.warnings.length > 0 ? (
            <ul className="mt-1 space-y-0.5 text-[10px] text-amber-700">
              {audit.warnings.map((warning) => (
                <li key={warning}>{warning}</li>
              ))}
            </ul>
          ) : null}
          <ul className="mt-1 space-y-0.5 text-[11px]">
            {visibleFindings.map((finding, index) => (
              // biome-ignore lint/suspicious/noArrayIndexKey: 审计发现项可能缺少稳定 id，位置作兜底
              <li key={`${finding.id}-${index}`} className="flex items-center gap-1.5">
                <Pill tone={severityTone(finding.severity)}>{finding.severity}</Pill>
                <span className="truncate text-slate-600">{finding.message}</span>
                <LocatorChip locator={finding.locator} onLocate={onLocate} />
              </li>
            ))}
          </ul>
          {audit.findings.length > 5 ? (
            <button
              type="button"
              onClick={() => setAuditExpanded((value) => !value)}
              className="mt-1 text-[10px] text-sky-700 hover:underline"
            >
              {auditExpanded ? "收起" : `展开全部 ${audit.findings.length} 条`}
            </button>
          ) : null}
        </div>
      ) : null}

      {relations ? (
        <div className="mt-2 border-t border-slate-100 pt-2">
          <p className="text-[11px] font-medium text-slate-700">
            关系 {relations.issues.length} 条
          </p>
          <ul className="mt-1 space-y-0.5 text-[11px]">
            {visibleRelations.map((issue, index) => (
              <li
                // biome-ignore lint/suspicious/noArrayIndexKey: 关系问题可能缺少稳定 id，位置作兜底
                key={`${issue.code}-${issue.locator}-${index}`}
                className="flex items-center gap-1.5"
              >
                <Pill tone={severityTone(issue.severity)}>{issue.severity}</Pill>
                <span className="truncate text-slate-600">{issue.message}</span>
                <LocatorChip locator={issue.locator} onLocate={onLocate} />
              </li>
            ))}
          </ul>
          {relations.issues.length > 5 ? (
            <button
              type="button"
              onClick={() => setRelationsExpanded((value) => !value)}
              className="mt-1 text-[10px] text-sky-700 hover:underline"
            >
              {relationsExpanded ? "收起" : `展开全部 ${relations.issues.length} 条`}
            </button>
          ) : null}
        </div>
      ) : null}

      {exported ? (
        <p className="mt-2 border-t border-slate-100 pt-2 text-[11px] text-emerald-700">
          导出包：
          <a
            className="ml-1 underline"
            href={fileUrl(exported.artifact.download_path ?? "")}
            onClick={(event) => {
              event.preventDefault();
              void openArtifactDownload(exported.artifact.id, exported.artifact.download_path);
            }}
          >
            下载
          </a>
        </p>
      ) : null}
    </div>
  );
}
