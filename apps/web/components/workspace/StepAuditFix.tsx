"use client";

import type { CSSProperties } from "react";
import { useEffect, useMemo, useState } from "react";
import { AnimatedNumber } from "@/components/common/AnimatedNumber";
import { LOCATABLE_PATTERN, LocatorChip } from "@/components/common/LocatorChip";
import { Pill, severityTone } from "@/components/common/Pill";
import { SplitHandle, usePersistentSplitWidth } from "@/components/common/SplitHandle";
import { DocumentPreview, type PreviewSelectionAction } from "@/components/preview/DocumentPreview";
import type { AuditController } from "@/hooks/useAudit";
import type { LocatorHighlightController } from "@/hooks/useLocatorHighlight";
import type { ProposalsController } from "@/hooks/useProposals";
import {
  type StructureDiagnosisController,
  useStructureDiagnosis,
} from "@/hooks/useStructureDiagnosis";
import type { TaskLoaderController } from "@/hooks/useTaskLoader";
import type { ChangeSet, ChangeSetItem } from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { changesetKindLabel, displayArtifactName, operationLabel } from "@/lib/workspace/display";
import {
  auditCountsOf,
  changesetConfirmationOf,
  findingsBySeverity,
  fixableRulePathsOf,
  latestEditedOf,
  previewThesisOf,
  type SeverityFilter,
} from "@/lib/workspace/selectors";
import { useWorkspace } from "@/lib/workspace/workspaceStore";
import { StructureOutlineCard } from "./StructureOutlineCard";

const CHANGESET_STATUS_LABEL: Record<string, string> = {
  draft: "草稿",
  pending_review: "待审批",
  approved: "已批准",
  rejected: "已拒绝",
  applied: "已应用",
  stale: "基线已漂移",
  superseded: "已被替代",
};

const ITEM_STATUS_LABEL: Record<string, string> = {
  proposed: "待勾选",
  accepted: "已勾选",
  rejected: "已拒绝",
  skipped: "已跳过",
  applied: "已应用",
  conflict: "冲突",
};

function valueText(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean") return String(value);
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function changesetTone(status: string) {
  if (status === "applied") return "green" as const;
  if (status === "approved" || status === "pending_review") return "blue" as const;
  if (status === "stale" || status === "rejected") return "red" as const;
  return "slate" as const;
}

function itemLocator(item: ChangeSetItem): string {
  return item.locator || String(item.target?.locator ?? "");
}

export function StepAuditFix({
  audit: auditCtl,
  proposals,
  highlight,
  loader,
  structureController,
  onSelectionAction,
}: {
  audit: AuditController;
  proposals: ProposalsController;
  highlight: LocatorHighlightController;
  loader?: Pick<TaskLoaderController, "loadTaskAndPreview">;
  structureController?: StructureDiagnosisController;
  onSelectionAction?: (
    action: PreviewSelectionAction,
    payload: { text: string; locator: string | null },
  ) => void;
}) {
  const { state, dispatch } = useWorkspace();
  const task = state.task;
  const report = state.audit;
  const changeset = state.changeset;
  const busy = state.changesetBusy || state.busy !== null;
  const localStructure = useStructureDiagnosis({
    loadTaskAndPreview: loader
      ? loader.loadTaskAndPreview
      : async (taskId) => {
          const detail = await workbench.task(taskId);
          dispatch({ type: "patch", patch: { task: detail } });
        },
    loadAudit: auditCtl.loadAudit,
  });
  const structure = structureController ?? localStructure;
  const [auditWidth, setAuditWidth] = usePersistentSplitWidth("tsw.split.audit", 350, 300, 460);
  const scanning = structure.busy || state.busy === "重新审计";
  const scanLabel = structure.busy ? "AI 正在通读全文结构…" : "正在重新体检…";

  const currentTaskId = state.task?.task.id ?? "";
  const [severitySelection, setSeveritySelection] = useState<{
    taskId: string;
    severity: SeverityFilter;
  }>({ taskId: currentTaskId, severity: "all" });
  const severity = severitySelection.taskId === currentTaskId ? severitySelection.severity : "all";
  const setSeverity = (next: SeverityFilter) =>
    setSeveritySelection({ taskId: currentTaskId, severity: next });

  const [selectedPaths, setSelectedPaths] = useState<Set<string>>(new Set());

  const fixablePaths = useMemo(() => fixableRulePathsOf(report), [report]);
  const counts = useMemo(() => auditCountsOf(report), [report]);
  const visibleFindings = useMemo(() => findingsBySeverity(report, severity), [report, severity]);

  useEffect(() => {
    setSelectedPaths(new Set(fixableRulePathsOf(state.audit)));
  }, [state.audit]);

  if (!task) {
    return (
      <section className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm text-slate-500">
        请先在「选规范」上传论文并确认规则包。
      </section>
    );
  }

  const acceptedCount = changeset?.items.filter((item) => item.status === "accepted").length ?? 0;
  const openManual = state.manualItems.filter(
    (item) => item.status === "open" || item.status === "acknowledged",
  );
  const issueCount = state.relations?.issues.length ?? 0;
  const appliedArtifact = latestEditedOf(task);
  const appliedChanges = Array.isArray(changeset?.result?.changes)
    ? (changeset.result.changes as unknown[])
    : [];

  function togglePath(path: string) {
    setSelectedPaths((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }

  function toggleChangesetItem(item: ChangeSetItem) {
    if (changeset?.status !== "draft") return;
    const selected = new Set(
      changeset.items.filter((entry) => entry.status === "accepted").map((entry) => entry.id),
    );
    if (item.status === "accepted") selected.delete(item.id);
    else selected.add(item.id);
    void proposals.selectChangesetItems(Array.from(selected));
  }

  function renderChangesetPanel(cs: ChangeSet) {
    const pendingConfirmation = changesetConfirmationOf(task, cs.id);
    const applied = cs.status === "applied";
    const verify = state.changesetVerify?.changeset_id === cs.id ? state.changesetVerify : null;
    return (
      <section
        className="rounded-lg border border-slate-200/80 bg-white p-4"
        data-testid="changeset-panel"
      >
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-sm font-semibold text-slate-900">当前变更集</h3>
              <Pill tone={changesetTone(cs.status)}>
                {CHANGESET_STATUS_LABEL[cs.status] ?? cs.status}
              </Pill>
              <span className="text-[11px] text-slate-500">{changesetKindLabel(cs.kind)}</span>
            </div>
            <p className="mt-1 text-xs text-slate-600">
              {cs.title}
              {cs.summary ? ` · ${cs.summary}` : ""}
            </p>
            <p
              className="mt-0.5 text-[11px] text-slate-400"
              title={`变更集 ID：${cs.id} · 基线：${cs.base_sha256}`}
            >
              原稿保持不变，修改先进入草稿，批准后写入派生稿。
            </p>
          </div>
          <span className="text-[11px] text-slate-500">
            {cs.items.length} 项 · 已勾选 {acceptedCount} 项
          </span>
        </div>

        {cs.status === "stale" || state.conflictGuide?.kind === "base_stale" ? (
          <div className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs leading-5 text-rose-800">
            <p>论文基线已变更，当前草稿已过期，无法直接应用。</p>
            <button
              type="button"
              disabled={busy}
              onClick={() => void proposals.rebuildStaleChangeset()}
              className="mt-1.5 rounded bg-rose-700 px-2.5 py-1 text-xs font-medium text-white hover:bg-rose-600 disabled:opacity-50"
            >
              基于最新基线重建草稿
            </button>
          </div>
        ) : null}

        <ul className="mt-3 max-h-72 space-y-2 overflow-auto pr-1">
          {cs.items.map((item) => {
            const locator = itemLocator(item);
            const canEdit = cs.status === "draft";
            const checked = item.status === "accepted";
            return (
              <li
                key={item.id}
                data-testid={`changeset-item-${item.id}`}
                className={`rounded-lg border px-3 py-2 ${
                  item.status === "rejected"
                    ? "border-slate-200 bg-slate-50 opacity-70"
                    : "border-slate-200 bg-white"
                }`}
              >
                <div className="flex flex-wrap items-center gap-2">
                  <label className="flex items-center gap-1.5 text-xs font-medium text-slate-700">
                    <input
                      type="checkbox"
                      checked={checked}
                      disabled={!canEdit || busy}
                      onChange={() => toggleChangesetItem(item)}
                    />
                    <span>{ITEM_STATUS_LABEL[item.status] ?? item.status}</span>
                  </label>
                  {item.severity ? (
                    <Pill tone={severityTone(item.severity)}>{item.severity}</Pill>
                  ) : null}
                  {item.risk && item.risk !== "low" ? (
                    <Pill tone={item.risk === "high" ? "red" : "amber"}>风险 {item.risk}</Pill>
                  ) : null}
                  <span
                    className="text-[11px] text-slate-500"
                    title={`${item.operation} · ${item.source}`}
                  >
                    {operationLabel(item.operation)}
                  </span>
                  {canEdit && item.status !== "rejected" ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void proposals.decideChangesetItem(item.id, "rejected")}
                      className="ml-auto rounded border border-rose-200 px-2 py-0.5 text-[11px] text-rose-600 hover:bg-rose-50 disabled:opacity-50"
                    >
                      拒绝
                    </button>
                  ) : null}
                  {canEdit && item.status === "rejected" ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void proposals.decideChangesetItem(item.id, "proposed")}
                      className="ml-auto rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                    >
                      恢复待选
                    </button>
                  ) : null}
                </div>
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-500">
                  <LocatorChip locator={locator} onLocate={highlight.scrollToLocator} />
                  <span>{item.reason || "无说明"}</span>
                </div>
                {item.before !== null || item.after !== null ? (
                  <div className="mt-2 grid gap-1.5 text-[11px] leading-5 sm:grid-cols-2">
                    <div className="rounded bg-rose-50 px-2 py-1.5 text-rose-800">
                      <span className="font-medium">修改前</span>
                      <pre className="mt-0.5 whitespace-pre-wrap break-words font-sans">
                        {valueText(item.before)}
                      </pre>
                    </div>
                    <div className="rounded bg-emerald-50 px-2 py-1.5 text-emerald-800">
                      <span className="font-medium">修改后</span>
                      <pre className="mt-0.5 whitespace-pre-wrap break-words font-sans">
                        {valueText(item.after)}
                      </pre>
                    </div>
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>

        <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
          {cs.status === "draft" ? (
            <>
              <button
                type="button"
                disabled={busy || acceptedCount === 0}
                onClick={() => void proposals.confirmChangeset(cs.id)}
                className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                提交确认（发起 changeset_review）
              </button>
              {acceptedCount === 0 ? (
                <span className="text-[11px] text-amber-700">至少勾选 1 项后才能提交确认</span>
              ) : null}
            </>
          ) : null}

          {cs.status === "pending_review" ? (
            <>
              {pendingConfirmation?.status === "pending" ? (
                <>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() =>
                      void proposals.approveConfirmationAndApply(pendingConfirmation.id, cs.id)
                    }
                    className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    批准并继续应用
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void proposals.approveConfirmationOnly(pendingConfirmation)}
                    className="rounded border border-slate-300 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    仅批准
                  </button>
                </>
              ) : (
                <span className="text-[11px] text-slate-500">
                  等待批准确认单；批准后会自动刷新此 ChangeSet。
                </span>
              )}
              <button
                type="button"
                disabled={busy}
                onClick={() => void proposals.loadChangeset(cs.id)}
                className="rounded border border-slate-300 px-2.5 py-1.5 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-50"
              >
                刷新状态
              </button>
            </>
          ) : null}

          {cs.status === "approved" ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => void proposals.applyChangeset(cs.id)}
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
            >
              继续应用变更集
            </button>
          ) : null}

          {applied ? (
            <>
              <span className="text-xs font-medium text-emerald-700">
                已应用到派生稿
                {appliedChanges.length > 0 ? `（${appliedChanges.length} 处修改）` : ""}，原稿未动
              </span>
              <button
                type="button"
                disabled={busy}
                onClick={() => void proposals.verifyChangeset(cs.id)}
                className="rounded border border-slate-300 px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                复核修复结果
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void proposals.renderChangeset(cs.id)}
                className="rounded border border-slate-300 px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                渲染页面
              </button>
              <button
                type="button"
                onClick={() => dispatch({ type: "setStep", step: "export" })}
                className="rounded border border-emerald-300 px-2.5 py-1.5 text-xs text-emerald-700 hover:bg-emerald-50"
              >
                去第 4 步对比导出 →
              </button>
            </>
          ) : null}

          {cs.status === "rejected" || cs.status === "superseded" ? (
            <span className="text-[11px] text-slate-500">
              该草稿已{CHANGESET_STATUS_LABEL[cs.status]}，请重新生成草稿。
            </span>
          ) : null}
        </div>

        {verify ? (
          <div
            className="mt-3 rounded-lg bg-slate-50 px-3 py-2 text-[11px] leading-5 text-slate-600"
            title={`校验和：${verify.checksum}`}
          >
            复核结果：已解决 {verify.resolved.length} 条 · 残余 {verify.remaining.length} 条 ·
            需人工 {verify.needs_review.length} 条
          </div>
        ) : null}

        {state.conflictGuide?.kind === "render_unavailable" &&
        state.conflictGuide.changesetId === cs.id ? (
          <div className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-5 text-amber-800">
            当前环境未启用页面渲染，已降级为 DOCX 块级预览与下载；可在第 4 步下载派生稿。
          </div>
        ) : null}

        {appliedArtifact ? (
          <p className="mt-2 text-[11px] text-slate-400" title={appliedArtifact.name}>
            当前派生稿：{displayArtifactName(appliedArtifact.name)}
          </p>
        ) : null}
      </section>
    );
  }

  return (
    <div className="space-y-4">
      <StructureOutlineCard controller={structure} onLocate={highlight.scrollToLocator} />
      <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:gap-2">
        <div
          className="w-full shrink-0 space-y-3 lg:w-[var(--audit-width)]"
          style={{ "--audit-width": `${auditWidth}px` } as CSSProperties}
        >
          <section
            className={`rounded-lg border border-slate-200/80 bg-white p-4 ${
              report ? "flex max-h-[calc(100vh-14rem)] flex-col" : ""
            }`}
          >
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-2">
              <h2 className="text-sm font-semibold text-slate-900">3. 体检勾选修复</h2>
              <div className="flex gap-2">
                <button
                  type="button"
                  disabled={state.busy !== null}
                  onClick={() => void auditCtl.handleAudit()}
                  className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                >
                  {report ? "重新体检" : "运行体检"}
                </button>
              </div>
            </div>
            <div className="mt-3 grid shrink-0 grid-cols-5 gap-1.5 text-center tabular-nums">
              {(["P0", "P1", "P2", "P3"] as const).map((level) => (
                <button
                  key={level}
                  type="button"
                  onClick={() => setSeverity(level)}
                  className={`rounded-lg border px-1 py-1.5 text-xs ${
                    severity === level
                      ? "border-slate-900 bg-slate-900 text-white"
                      : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                  }`}
                >
                  <div className="text-[11px] opacity-80">{level}</div>
                  <div className="font-semibold">
                    <AnimatedNumber value={counts[level]} />
                  </div>
                </button>
              ))}
              <button
                type="button"
                onClick={() => setSeverity("all")}
                className={`rounded-lg border px-1 py-1.5 text-xs ${
                  severity === "all"
                    ? "border-slate-900 bg-slate-900 text-white"
                    : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                }`}
              >
                <div className="text-[11px] opacity-80">全部</div>
                <div className="font-semibold">
                  <AnimatedNumber value={counts.total} />
                </div>
              </button>
            </div>

            {state.auditWarnings.length > 0 ? (
              <p className="mt-2 rounded-lg bg-amber-50 px-2.5 py-2 text-[11px] leading-5 text-amber-800">
                {state.auditWarnings.join("；")}
              </p>
            ) : null}

            {!report ? (
              <p className="mt-3 text-xs leading-5 text-slate-500">
                尚未运行体检。确认规则包后点击「运行体检」，报告会按 P0–P3
                展示；可修复项可勾选后统一生成 ChangeSet 草稿。
              </p>
            ) : (
              <>
                <div className="mt-3 flex shrink-0 flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                  <span>
                    当前筛选 {visibleFindings.length} 条 · 可自动修复规则 {fixablePaths.length} 条
                  </span>
                  <div className="flex gap-1.5">
                    <button
                      type="button"
                      disabled={fixablePaths.length === 0}
                      onClick={() => setSelectedPaths(new Set(fixablePaths))}
                      className="rounded border border-slate-300 px-1.5 py-0.5 hover:bg-slate-50 disabled:opacity-40"
                    >
                      全选可修复
                    </button>
                    <button
                      type="button"
                      disabled={selectedPaths.size === 0}
                      onClick={() => setSelectedPaths(new Set())}
                      className="rounded border border-slate-300 px-1.5 py-0.5 hover:bg-slate-50 disabled:opacity-40"
                    >
                      清空
                    </button>
                  </div>
                </div>
                <ul className="mt-2 min-h-[160px] flex-1 space-y-2 overflow-auto pr-1">
                  {visibleFindings.map((finding, index) => {
                    const fixable = Boolean(finding.fixable && finding.rule_path);
                    const checked = fixable && selectedPaths.has(finding.rule_path);
                    const locatable = LOCATABLE_PATTERN.test(finding.locator);
                    const key = `${finding.id || finding.rule_path}-${index}`;
                    return (
                      // biome-ignore lint/a11y/useKeyWithClickEvents: 整卡点击为快捷定位，键盘可用卡片内定位按钮
                      <li
                        key={key}
                        title={
                          locatable
                            ? `点击在右侧预览中定位 · ${finding.rule_path}`
                            : finding.rule_path
                        }
                        onClick={(event) => {
                          if (!locatable) return;
                          const target = event.target as HTMLElement;
                          if (target.closest("button, input, label, a")) return;
                          highlight.scrollToLocator(finding.locator);
                        }}
                        className={`rounded-lg border border-slate-200 px-2.5 py-2 text-xs ${
                          locatable
                            ? "cursor-pointer transition hover:border-sky-200 hover:bg-sky-50/30"
                            : ""
                        }`}
                      >
                        <div className="flex items-start gap-2">
                          <input
                            type="checkbox"
                            className="mt-0.5"
                            checked={checked}
                            disabled={!fixable}
                            onChange={() => togglePath(finding.rule_path)}
                          />
                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Pill tone={severityTone(finding.severity)}>{finding.severity}</Pill>
                              <LocatorChip
                                locator={finding.locator}
                                onLocate={highlight.scrollToLocator}
                              />
                              {fixable ? (
                                <span className="rounded bg-emerald-50 px-1 text-[10px] text-emerald-700">
                                  可自动修复
                                </span>
                              ) : (
                                <span className="rounded bg-slate-100 px-1 text-[10px] text-slate-500">
                                  人工处理
                                </span>
                              )}
                            </div>
                            <p className="mt-1 leading-5 text-slate-700">{finding.message}</p>
                          </div>
                        </div>
                      </li>
                    );
                  })}
                </ul>
                <div className="sticky bottom-0 z-10 -mx-4 -mb-4 mt-3 shrink-0 border-t border-slate-200 bg-white/95 px-4 py-3 shadow-[0_-4px_12px_-8px_rgba(15,23,42,0.12)] backdrop-blur">
                  <button
                    type="button"
                    disabled={busy || selectedPaths.size === 0}
                    onClick={() => void proposals.createLayoutChangeset(Array.from(selectedPaths))}
                    className="w-full rounded-lg bg-slate-900 px-3 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
                  >
                    生成体检修复 ChangeSet 草稿（已勾选 {selectedPaths.size} 条规则）
                  </button>
                  <p className="mt-1 text-[11px] leading-5 text-slate-400">
                    生成草稿后可逐项核对、批准并应用到派生稿，原稿保持不变。
                  </p>
                </div>
              </>
            )}
          </section>

          {changeset ? renderChangesetPanel(changeset) : null}

          <details className="rounded-lg border border-slate-200/80 bg-white p-4">
            <summary className="cursor-pointer text-sm font-semibold text-slate-900">
              人工项（{openManual.length}）与关系问题（{issueCount}）
            </summary>
            <div className="mt-2 space-y-2 text-xs">
              <div>
                <button
                  type="button"
                  disabled={state.busy !== null}
                  onClick={() => void auditCtl.handleRelations()}
                  className="rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                >
                  检查引用关系
                </button>
                {state.relations ? (
                  <p className="mt-1 text-[11px] text-slate-500">
                    共 {state.relations.issues.length} 条关系问题
                  </p>
                ) : null}
                <ul className="mt-1 space-y-1.5">
                  {(state.relations?.issues ?? []).map((issue) => (
                    <li
                      key={`${issue.code}-${issue.locator}-${issue.message}`}
                      className="rounded border border-slate-200 px-2 py-1.5"
                      title={issue.code}
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Pill tone={severityTone(issue.severity)}>{issue.severity}</Pill>
                        <LocatorChip locator={issue.locator} onLocate={highlight.scrollToLocator} />
                      </div>
                      <p className="mt-1 leading-5 text-slate-700">{issue.message}</p>
                    </li>
                  ))}
                </ul>
              </div>
              <div>
                <p className="text-[11px] font-medium text-slate-600">人工核对项</p>
                <ul className="mt-1 space-y-1.5">
                  {openManual.map((item) => (
                    <li
                      key={item.id}
                      className="rounded border border-slate-200 px-2 py-1.5"
                      title={item.code}
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        {item.severity ? (
                          <Pill tone={severityTone(item.severity)}>{item.severity}</Pill>
                        ) : null}
                        {item.locator ? (
                          <LocatorChip
                            locator={item.locator}
                            onLocate={highlight.scrollToLocator}
                          />
                        ) : null}
                      </div>
                      <p className="mt-1 leading-5 text-slate-700">{item.message}</p>
                      {item.suggested_action ? (
                        <p className="text-[11px] text-slate-500">建议：{item.suggested_action}</p>
                      ) : null}
                      <div className="mt-1 flex flex-wrap gap-1.5">
                        <button
                          type="button"
                          disabled={state.busy !== null}
                          onClick={() => void auditCtl.handleDecideManualItem(item, "fixed")}
                          className="rounded border border-emerald-300 px-1.5 py-0.5 text-[11px] text-emerald-700 hover:bg-emerald-50 disabled:opacity-50"
                        >
                          标记已修复
                        </button>
                        <button
                          type="button"
                          disabled={state.busy !== null}
                          onClick={() => void auditCtl.handleDecideManualItem(item, "acknowledged")}
                          className="rounded border border-slate-300 px-1.5 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                        >
                          已阅
                        </button>
                        <button
                          type="button"
                          disabled={state.busy !== null}
                          onClick={() => void auditCtl.handleDecideManualItem(item, "ignored")}
                          className="rounded border border-slate-300 px-1.5 py-0.5 text-[11px] text-slate-500 hover:bg-slate-50 disabled:opacity-50"
                        >
                          忽略
                        </button>
                      </div>
                    </li>
                  ))}
                  {openManual.length === 0 ? (
                    <li className="text-[11px] text-slate-400">暂无需要人工核对的问题。</li>
                  ) : null}
                </ul>
              </div>
            </div>
          </details>
        </div>

        <SplitHandle
          storageKey="tsw.split.audit"
          width={auditWidth}
          min={300}
          max={460}
          defaultWidth={350}
          panelSide="left"
          onResize={setAuditWidth}
          className="hidden lg:flex"
        />

        <div className="h-[calc(100vh-13rem)] min-h-[360px] min-w-0 flex-1 overflow-hidden">
          <DocumentPreview
            preview={state.preview}
            taskId={task.task.id}
            thesisArtifact={previewThesisOf(task)}
            editedArtifact={appliedArtifact}
            previewScrollRef={highlight.previewScrollRef}
            highlightLocator={state.highlightLocator}
            locatorMiss={state.locatorMiss}
            edits={state.edits}
            busyEditId={state.busyEditId}
            applyingEdits={busy}
            autoApply={task.task.auto_apply_edits}
            unsupportedArtifact={state.unsupportedArtifact}
            auditWarnings={state.auditWarnings}
            scanning={scanning}
            scanLabel={scanLabel}
            onSelectionAction={onSelectionAction}
            onDecideEdit={(edit, decision) => void proposals.handleDecideEdit(edit, decision)}
            onApplyEdits={() => void proposals.handleApplyEdits()}
            onApplyPending={() => void proposals.handleApplyPending()}
            onToggleAutoApply={(enabled) => void proposals.handleToggleAutoApply(enabled)}
          />
        </div>
      </div>
    </div>
  );
}
