"use client";

import { useEffect, useRef, useState } from "react";
import { LocatorChip } from "@/components/common/LocatorChip";
import { Pill } from "@/components/common/Pill";
import { PreflightChecklist } from "@/components/common/PreflightChecklist";
import { RedlineSummary } from "@/components/common/RedlineSummary";
import { DocumentPreview, type PreviewSelectionAction } from "@/components/preview/DocumentPreview";
import { TextDiffViewer } from "@/components/workspace/TextDiffViewer";
import { VisualDiffPanel } from "@/components/workspace/VisualDiffPanel";
import type { ExportController } from "@/hooks/useExport";
import type { LocatorHighlightController } from "@/hooks/useLocatorHighlight";
import type { ProposalsController } from "@/hooks/useProposals";
import { openArtifactDownload, openExportReport } from "@/lib/access";
import {
  artifactKindLabel,
  changesetKindLabel,
  displayArtifactName,
  operationLabel,
} from "@/lib/workspace/display";
import { redlineDiffFromManifest } from "@/lib/workspace/exportHelpers";
import {
  auditCountsOf,
  latestEditedOf,
  previewThesisOf,
  versionArtifactsOf,
} from "@/lib/workspace/selectors";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

const CS_STATUS_LABEL: Record<string, string> = {
  draft: "草稿",
  pending_review: "待审批",
  approved: "已批准",
  rejected: "已拒绝",
  applied: "已应用",
  stale: "已过期",
  superseded: "已被替代",
};

function csTone(status: string) {
  if (status === "applied") return "green" as const;
  if (status === "approved" || status === "pending_review") return "blue" as const;
  if (status === "stale" || status === "rejected") return "red" as const;
  return "slate" as const;
}

export function StepCompareExport({
  proposals,
  exportCtl,
  highlight,
  onSelectionAction,
}: {
  proposals: ProposalsController;
  exportCtl: ExportController;
  highlight: LocatorHighlightController;
  onSelectionAction?: (
    action: PreviewSelectionAction,
    payload: { text: string; locator: string | null },
  ) => void;
}) {
  const { state } = useWorkspace();
  const [compareTab, setCompareTab] = useState<"text" | "visual">("text");
  const [reportLoading, setReportLoading] = useState(false);
  const [reportError, setReportError] = useState<string | null>(null);
  const previewRequestedRef = useRef(false);
  const task = state.task;

  useEffect(() => {
    if (!state.task || state.exportPreviewData || state.busy || state.changesetBusy) return;
    if (previewRequestedRef.current) return;
    previewRequestedRef.current = true;
    void exportCtl.handleOpenExportPreview(false);
  }, [exportCtl, state.busy, state.changesetBusy, state.exportPreviewData, state.task]);

  async function handleOpenReport() {
    if (!task) return;
    setReportLoading(true);
    setReportError(null);
    try {
      await openExportReport(task.task.id);
    } catch (error) {
      setReportError(error instanceof Error ? error.message : "审计报告生成失败");
    } finally {
      setReportLoading(false);
    }
  }

  if (!task) {
    return (
      <section className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm text-slate-500">
        完成体检与修复后，这里会展示版本对照、本次变更摘要与导出包。
      </section>
    );
  }

  const changeset = state.changeset;
  const latestDerived = latestEditedOf(task);
  const active = task.artifacts.find((item) => item.id === task.task.active_artifact_id);
  const counts = auditCountsOf(state.audit);
  const pendingExport = [...task.confirmations]
    .reverse()
    .find((item) => item.kind === "export_review" && item.status === "pending");
  const exportBundle = state.exported;
  const exportArtifact = exportBundle?.artifact;
  const exportedRedline = redlineDiffFromManifest(exportBundle?.manifest);
  const previewRedline = state.exportPreviewData?.redline_diff;
  const busy = state.busy !== null || state.changesetBusy;
  const renderPdfAvailable = state.health?.capabilities?.render_pdf;
  const appliedResult = changeset?.status === "applied" ? changeset.result : null;
  const appliedChanges = Array.isArray(appliedResult?.changes)
    ? (appliedResult.changes as Array<Record<string, unknown>>)
    : [];

  return (
    <div className="space-y-3">
      <section className="rounded-lg border border-slate-200/80 bg-white p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-900">4. 对比导出</h2>
          <span
            className="text-[11px] text-slate-500"
            title={active ? `${active.name} · ${active.kind} · sha256 ${active.sha256}` : undefined}
          >
            版本 {versionArtifactsOf(task).length} 个 · 当前版本{" "}
            {active
              ? `${artifactKindLabel(active.kind)} · ${displayArtifactName(active.name)}`
              : "未切换"}
          </span>
        </div>
        <p className="mt-1 text-xs leading-5 text-slate-600">
          左侧工作台边栏可预览/切换当前版本；下方预览展示当前派生稿的块级对照。导出前请先查看导出预览并勾选风险确认，再批准确认单并下载导出包。
        </p>
        {renderPdfAvailable === false ? (
          <p
            data-testid="render-capability-notice"
            className="mt-1.5 inline-flex max-w-full items-center gap-1.5 rounded-md border border-amber-200 bg-amber-50/60 px-2 py-0.5 text-[10px] leading-4 text-amber-800"
          >
            <span
              className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber-400/80"
              aria-hidden="true"
            />
            <span className="min-w-0 truncate">
              当前环境未安装 LibreOffice，已自动启用 DOCX 预览与 Word 修订对比稿交付。
            </span>
          </p>
        ) : null}

        <div className="mt-3">
          <PreflightChecklist
            checks={state.exportPreviewData?.preflight_checks ?? []}
            onLocate={highlight.scrollToLocator}
          />
        </div>

        <div className="mt-3 grid gap-3 md:grid-cols-2">
          <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-3">
            <h3 className="text-xs font-semibold text-slate-800">本次变更摘要</h3>
            {changeset ? (
              <div className="mt-2 space-y-2 text-xs">
                <div className="flex flex-wrap items-center gap-1.5">
                  <Pill tone={csTone(changeset.status)}>
                    {CS_STATUS_LABEL[changeset.status] ?? changeset.status}
                  </Pill>
                  <span className="text-[11px] text-slate-500">
                    {changesetKindLabel(changeset.kind)}
                  </span>
                  <span className="text-[11px] text-slate-500">{changeset.title}</span>
                </div>
                <p
                  className="text-[11px] leading-5 text-slate-600"
                  title={`变更集 ID：${changeset.id} · 基线：${changeset.base_sha256}`}
                >
                  共 {changeset.items.length} 项 · 已应用{" "}
                  {changeset.items.filter((item) => item.status === "applied").length} 项
                </p>
                {appliedChanges.length > 0 ? (
                  <ul className="max-h-36 space-y-1 overflow-auto">
                    {appliedChanges.slice(0, 20).map((change) => (
                      <li
                        key={`${String(change.locator ?? "")}-${String(change.op ?? "")}-${String(change.new ?? "")}`}
                        title={`${String(change.locator ?? "")} · ${String(change.op ?? "")}`}
                        className="flex flex-wrap items-center gap-1.5 rounded bg-white px-2 py-1 text-[11px] text-slate-600"
                      >
                        <LocatorChip
                          locator={String(change.locator ?? "")}
                          onLocate={highlight.scrollToLocator}
                        />
                        <span>{operationLabel(change.op)}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="text-[11px] text-slate-500">
                    {changeset.status === "draft"
                      ? "草稿尚未提交确认：请到第 3 步核对勾选并提交确认单。"
                      : changeset.status === "pending_review"
                        ? "等待批准确认单：批准后状态会自动刷新，可在第 3 步一键继续应用。"
                        : changeset.status === "approved"
                          ? "已批准待应用：点击下方按钮继续应用到派生稿。"
                          : changeset.status === "stale"
                            ? "基线已变更，草稿过期：请点击下方按钮基于最新基线重建。"
                            : "应用后这里会列出本次写入的逐项变更。"}
                  </p>
                )}
                <div className="flex flex-wrap gap-2">
                  {changeset.status === "stale" ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void proposals.rebuildStaleChangeset()}
                      className="rounded border border-rose-300 px-2.5 py-1 text-[11px] text-rose-700 hover:bg-rose-50 disabled:opacity-50"
                    >
                      基于最新基线重建草稿
                    </button>
                  ) : null}
                  {changeset.status === "approved" ? (
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void proposals.applyChangeset(changeset.id)}
                      className="rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      继续应用变更集
                    </button>
                  ) : null}
                  {changeset.status === "applied" ? (
                    <>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void proposals.verifyChangeset(changeset.id)}
                        className="rounded border border-slate-300 px-2.5 py-1 text-[11px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        复核修复结果
                      </button>
                      <button
                        type="button"
                        disabled={busy || renderPdfAvailable === false}
                        title={
                          renderPdfAvailable === false
                            ? "当前环境未安装 LibreOffice，已自动启用 DOCX 预览与 Word 修订对比稿交付"
                            : undefined
                        }
                        onClick={() => void proposals.renderChangeset(changeset.id)}
                        className="rounded border border-slate-300 px-2.5 py-1 text-[11px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                      >
                        渲染页面
                      </button>
                    </>
                  ) : null}
                </div>
              </div>
            ) : (
              <p className="mt-2 text-[11px] leading-5 text-slate-500">
                本次还没有 ChangeSet 记录。可回到第 3 步勾选体检项生成草稿并应用。
              </p>
            )}
          </div>

          <div className="rounded-lg border border-slate-200 bg-slate-50/60 p-3">
            <h3 className="text-xs font-semibold text-slate-800">导出与下载</h3>
            <div className="mt-2 flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => void exportCtl.handleOpenExportPreview()}
                className="rounded bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                导出预览与风险确认
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void exportCtl.handleRequestExport()}
                className="rounded border border-slate-300 px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                直接提交导出确认
              </button>
              <button
                type="button"
                data-testid="open-audit-report"
                disabled={reportLoading}
                onClick={() => void handleOpenReport()}
                className="rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                {reportLoading ? "正在生成审计报告…" : "查看/下载审计报告"}
              </button>
            </div>
            {reportError ? (
              <p className="mt-1.5 text-[11px] text-rose-700" role="alert">
                {reportError}
              </p>
            ) : null}
            <p className="mt-2 text-[11px] leading-5 text-slate-500">
              审计计数：P0 {counts.P0} / P1 {counts.P1} / P2 {counts.P2} / P3 {counts.P3}；
              导出前建议先在第 3 步复核残余问题。
            </p>
            <RedlineSummary redline={previewRedline} testId="export-preview-redline" />
            {pendingExport ? (
              <div
                className="mt-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] leading-5 text-amber-800"
                title={`确认单 ID：${pendingExport.id}`}
              >
                <p>待批准确认单，批准后生成导出包。</p>
                <div className="mt-1 flex gap-2">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void proposals.resolvePending(pendingExport, "approved")}
                    className="rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    批准导出确认
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => void proposals.resolvePending(pendingExport, "rejected")}
                    className="rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                  >
                    拒绝
                  </button>
                </div>
              </div>
            ) : null}
            {exportArtifact ? (
              <div
                className="mt-2 rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-[11px] text-emerald-800"
                title={`${exportArtifact.name} · ${exportArtifact.size_bytes} B${
                  exportArtifact.sha256 ? ` · sha256 ${exportArtifact.sha256}` : ""
                }`}
              >
                <p>导出包已就绪：{displayArtifactName(exportArtifact.name)}</p>
                <RedlineSummary redline={exportedRedline} testId="export-result-redline" />
                {exportArtifact.download_path ? (
                  <button
                    type="button"
                    onClick={() =>
                      void openArtifactDownload(
                        exportArtifact.id,
                        exportArtifact.download_path ?? null,
                      )
                    }
                    className="mt-1 rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700"
                  >
                    下载导出包
                  </button>
                ) : null}
                {exportBundle && exportBundle.warnings.length > 0 ? (
                  <p className="mt-1 text-amber-700">
                    风险提示：{exportBundle.warnings.join("；")}
                  </p>
                ) : null}
              </div>
            ) : null}
            {latestDerived?.download_path ? (
              <button
                type="button"
                title={latestDerived.name}
                onClick={() =>
                  void openArtifactDownload(latestDerived.id, latestDerived.download_path ?? null)
                }
                className="mt-2 rounded border border-emerald-300 bg-white px-2.5 py-1 text-[11px] text-emerald-700 hover:bg-emerald-50"
              >
                下载当前派生稿（DOCX）：{displayArtifactName(latestDerived.name)}
              </button>
            ) : null}
            {state.conflictGuide?.kind === "render_unavailable" ? (
              <p className="mt-2 rounded border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] leading-5 text-amber-800">
                当前环境未启用页面渲染，已降级为 DOCX 块级预览与下载，请直接下载 DOCX。
              </p>
            ) : null}
          </div>
        </div>

        <div className="mt-4">
          <div
            role="tablist"
            aria-label="对比视图切换"
            className="flex flex-wrap gap-1 border-b border-slate-200"
          >
            <button
              type="button"
              role="tab"
              aria-selected={compareTab === "text"}
              data-testid="compare-tab-text"
              onClick={() => setCompareTab("text")}
              className={`rounded-t-lg px-3 py-2 text-xs font-medium ${
                compareTab === "text"
                  ? "border-b-2 border-slate-900 text-slate-900"
                  : "text-slate-500 hover:bg-slate-50 hover:text-slate-700"
              }`}
            >
              文字与格式色差 Diff
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={compareTab === "visual"}
              data-testid="compare-tab-visual"
              onClick={() => setCompareTab("visual")}
              className={`rounded-t-lg px-3 py-2 text-xs font-medium ${
                compareTab === "visual"
                  ? "border-b-2 border-slate-900 text-slate-900"
                  : "text-slate-500 hover:bg-slate-50 hover:text-slate-700"
              }`}
            >
              PDF 版面视觉 Diff
            </button>
          </div>

          <div className="mt-3" role="tabpanel">
            {compareTab === "text" ? (
              <div
                className="max-h-[640px] space-y-2 overflow-auto rounded-xl border border-slate-200 bg-slate-50/40 p-3"
                data-testid="compare-tab-text-panel"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h3 className="text-xs font-semibold text-slate-800">
                      全稿结构化文字与格式色差 Diff
                    </h3>
                    <p className="mt-0.5 text-[11px] leading-5 text-slate-500">
                      无需 LibreOffice 即可查看：支持行内红绿 /
                      并排对照、仅看改动、高危删改警示与图片公式完整性盾牌。
                    </p>
                  </div>
                </div>
                <TextDiffViewer
                  key={task.task.id}
                  taskId={task.task.id}
                  artifacts={versionArtifactsOf(task)}
                />
              </div>
            ) : (
              <VisualDiffPanel
                key={changeset?.status === "applied" ? `vd-${changeset.id}` : "vd-none"}
                changesetId={changeset?.status === "applied" ? changeset.id : null}
                renderAvailable={renderPdfAvailable}
                busy={busy}
              />
            )}
          </div>
        </div>
      </section>

      <div className="h-[calc(100vh-17rem)] min-h-[360px] overflow-hidden">
        <DocumentPreview
          preview={state.preview}
          taskId={task.task.id}
          thesisArtifact={previewThesisOf(task)}
          editedArtifact={latestDerived}
          previewScrollRef={highlight.previewScrollRef}
          highlightLocator={state.highlightLocator}
          locatorMiss={state.locatorMiss}
          edits={state.edits}
          busyEditId={state.busyEditId}
          applyingEdits={busy}
          autoApply={task.task.auto_apply_edits}
          unsupportedArtifact={state.unsupportedArtifact}
          auditWarnings={state.auditWarnings}
          onSelectionAction={onSelectionAction}
          onDecideEdit={(edit, decision) => void proposals.handleDecideEdit(edit, decision)}
          onApplyEdits={() => void proposals.handleApplyEdits()}
          onApplyPending={() => void proposals.handleApplyPending()}
          onToggleAutoApply={(enabled) => void proposals.handleToggleAutoApply(enabled)}
        />
      </div>
    </div>
  );
}
