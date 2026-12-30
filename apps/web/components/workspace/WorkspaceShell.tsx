"use client";

import { useEffect, useRef, useState } from "react";
import { AuthDialog } from "@/components/common/AuthDialog";
import { UsageSummaryDialog } from "@/components/common/UsageSummaryDialog";
import { ExportModal } from "@/components/task/ExportModal";
import { RulePackPanel } from "@/components/task/RulePackPanel";
import { TaskHeader } from "@/components/task/TaskHeader";
import { TaskSidebar } from "@/components/task/TaskSidebar";
import { useAudit } from "@/hooks/useAudit";
import { useChat } from "@/hooks/useChat";
import { useExport } from "@/hooks/useExport";
import { useLocatorHighlight } from "@/hooks/useLocatorHighlight";
import { useProposals } from "@/hooks/useProposals";
import { useRules } from "@/hooks/useRules";
import { useTaskEvents } from "@/hooks/useTaskEvents";
import { useTaskLoader } from "@/hooks/useTaskLoader";
import {
  activeArtifactOf,
  pendingConfirmationsOf,
  previewTargetOf,
} from "@/lib/workspace/selectors";
import { openWalletDialog } from "@/lib/workspace/walletDialogStore";
import { useWorkspace } from "@/lib/workspace/workspaceStore";
import { JobProgressBar } from "./JobProgressBar";
import { Launchpad } from "./Launchpad";
import { ProposalInbox } from "./ProposalInbox";
import { StepAuditFix } from "./StepAuditFix";
import { StepCompareExport } from "./StepCompareExport";
import { StepSelectRules } from "./StepSelectRules";
import { StepWriteThesis } from "./StepWriteThesis";
import { WorkbenchStatusBar } from "./WorkbenchStatusBar";

const AUTH_ERROR_PATTERN = /401|403|鉴权|访问令牌|票据|ticket|unauthorized|forbidden/i;

export function WorkspaceShell() {
  const loader = useTaskLoader();
  const highlight = useLocatorHighlight();
  useTaskEvents(loader.loadTask);
  const chat = useChat(loader);
  const rules = useRules(loader, chat);
  const audit = useAudit(loader);
  const proposals = useProposals(loader);
  const exportCtl = useExport(loader);
  const { state, dispatch } = useWorkspace();
  const task = state.task;
  const guideRef = useRef<HTMLDivElement | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(true);
  const lastTaskIdRef = useRef<string | null>(null);
  const taskId = task?.task.id ?? null;

  useEffect(() => {
    const previous = lastTaskIdRef.current;
    if (!taskId) {
      setSidebarCollapsed(true);
    } else if (previous !== taskId) {
      setSidebarCollapsed(false);
    }
    lastTaskIdRef.current = taskId;
  }, [taskId]);

  const pendingCount = pendingConfirmationsOf(task, state.messages).length;
  const guide = state.conflictGuide;
  const activeArtifact = activeArtifactOf(task) ?? previewTargetOf(task);
  const quotaExceeded = Boolean(
    state.error && /(402|quota_exceeded|余额不足|额度不足|余额不够)/i.test(state.error),
  );
  useEffect(() => {
    if (!guide || !guideRef.current) return;
    // 409 业务冲突需要显式引导：滚动到告警条并把焦点放到可操作按钮上。
    guideRef.current.scrollIntoView({ block: "nearest", behavior: "smooth" });
    guideRef.current.focus({ preventScroll: true });
  }, [guide]);
  const reviewConfirmation = guide?.confirmationId
    ? task?.confirmations.find((item) => item.id === guide.confirmationId)
    : undefined;
  const showApprovedBanner =
    state.changeset?.status === "approved" &&
    !state.changeset.applied_artifact_id &&
    guide?.kind !== "review_required";

  return (
    <main className="flex h-screen flex-col overflow-hidden bg-slate-100/80 text-slate-900">
      <TaskHeader
        task={task}
        tasks={state.tasks}
        templateFile={state.templateFile}
        thesisFile={state.thesisFile}
        fileKey={state.fileKey}
        busy={state.busy}
        step={state.step}
        pendingCount={pendingCount}
        changesetStatus={state.changeset?.status ?? null}
        exportReady={state.exported !== null}
        drawerOpen={state.drawerOpen}
        onPickTemplate={rules.pickTemplate}
        onPickThesis={rules.pickThesis}
        onUpload={() => void rules.handleUpload()}
        onNewTask={() => void rules.handleNewTask()}
        onCreateTask={() => void rules.handleCreateTask()}
        onSwitchTask={(taskId) => void rules.handleSwitchTask(taskId)}
        onStepChange={(step) => dispatch({ type: "setStep", step })}
        onOpenRules={rules.openRulePack}
        onToggleDrawer={() => dispatch({ type: "setDrawerOpen", open: !state.drawerOpen })}
        headerExtra={
          <>
            <AuthDialog
              onAuthChange={async () => {
                await loader.refreshTasks();
                const currentTaskId = state.task?.task.id;
                if (currentTaskId) {
                  try {
                    await loader.loadTask(currentTaskId);
                  } catch {
                    // 切换账号后原任务不可见时静默处理，由用户重新选择历史任务。
                  }
                }
              }}
            />
            <UsageSummaryDialog taskId={task?.task.id ?? null} compact />
          </>
        }
      />

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <TaskSidebar
          task={task}
          tasks={state.tasks}
          preview={state.preview}
          collapsed={sidebarCollapsed}
          onToggleCollapsed={() => setSidebarCollapsed((value) => !value)}
          onSwitchTask={(taskId) => void rules.handleSwitchTask(taskId)}
          onPreviewArtifact={(artifact) => {
            if (task) void loader.loadPreview(task.task.id, artifact);
          }}
          onActivateArtifact={(artifact) => void audit.handleActivateArtifact(artifact)}
          onFocusLocator={highlight.scrollToLocator}
          onOpenRules={rules.openRulePack}
          onPauseTask={() => void rules.handlePauseTask()}
          onResumeTask={() => void rules.handleResumeTask()}
        />

        <section className="flex min-w-0 flex-1 flex-col overflow-hidden">
          <div className="min-h-0 flex-1 overflow-y-auto">
            <div className="sticky top-0 z-30 space-y-2 px-4 pt-2 empty:hidden">
              {state.error ? (
                <div className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs leading-5 text-rose-700">
                  {state.error}
                </div>
              ) : null}
              {state.notice ? (
                <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs leading-5 text-emerald-700">
                  {state.notice}
                </div>
              ) : null}

              {quotaExceeded ? (
                <div
                  role="alert"
                  data-testid="workspace-quota-alert"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-300 bg-emerald-50 px-3 py-2 text-xs text-emerald-900"
                >
                  <span>{state.error}</span>
                  <button
                    type="button"
                    data-testid="workspace-open-wallet"
                    onClick={() =>
                      openWalletDialog({ focusRedeem: true, reason: "quota_exceeded" })
                    }
                    className="rounded bg-emerald-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-emerald-700"
                  >
                    去兑换额度
                  </button>
                </div>
              ) : null}

              {state.error && AUTH_ERROR_PATTERN.test(state.error) ? (
                <div
                  role="alert"
                  className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs text-rose-800"
                >
                  鉴权/访问受限：{state.error}。请刷新页面获取新的短期票据；若仍失败请检查登录状态。
                </div>
              ) : null}

              {guide ? (
                <div
                  ref={guideRef}
                  role="alert"
                  tabIndex={-1}
                  data-testid="workspace-conflict-guide"
                  className={`rounded-lg border px-3 py-2.5 text-xs leading-5 focus:outline-none ${
                    guide.kind === "base_stale"
                      ? "border-rose-200 bg-rose-50 text-rose-800"
                      : "border-amber-200 bg-amber-50 text-amber-900"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <p className="font-medium">
                        {guide.kind === "review_required"
                          ? "需要批准确认单才能继续"
                          : guide.kind === "base_stale"
                            ? "论文基线已变更，当前草稿已过期"
                            : guide.kind === "render_unavailable"
                              ? "当前环境未启用页面渲染"
                              : guide.kind === "rule_pack_not_confirmed"
                                ? "规则包尚未确认"
                                : guide.kind === "no_accepted_items"
                                  ? "没有已采纳的可修项"
                                  : guide.kind === "nothing_to_fix"
                                    ? "没有可自动修复的违规项"
                                    : guide.kind === "not_applicable"
                                      ? "当前变更集无可应用的变更项"
                                      : "本任务模型用量已达上限"}
                      </p>
                      <p className="text-[11px] opacity-90">{state.notice ?? guide.message}</p>
                      {guide.kind === "budget_exceeded" ? (
                        <p className="mt-1 text-[11px] font-medium opacity-95">
                          调用次数 {String(guide.details.used_calls ?? "—")}/
                          {String(guide.details.max_calls ?? "—")} 次 · Token{" "}
                          {String(guide.details.used_tokens ?? "—")}/
                          {String(guide.details.max_tokens ?? "—")}
                        </p>
                      ) : null}
                    </div>
                    <div className="flex flex-wrap gap-2">
                      {guide.kind === "review_required" ? (
                        <>
                          {guide.confirmationId && reviewConfirmation?.status === "pending" ? (
                            <button
                              type="button"
                              disabled={state.changesetBusy || state.busy !== null}
                              onClick={() =>
                                void proposals.approveConfirmationAndApply(
                                  guide.confirmationId ?? "",
                                  guide.changesetId,
                                )
                              }
                              className="rounded bg-emerald-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                            >
                              批准并继续应用
                            </button>
                          ) : null}
                          {guide.confirmationId && reviewConfirmation?.status === "approved" ? (
                            <button
                              type="button"
                              disabled={state.changesetBusy || state.busy !== null}
                              onClick={() =>
                                void proposals.applyChangeset(guide.changesetId ?? undefined)
                              }
                              className="rounded bg-emerald-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                            >
                              继续应用变更集
                            </button>
                          ) : null}
                          <button
                            type="button"
                            onClick={() => dispatch({ type: "setStep", step: "rules" })}
                            className="rounded border border-amber-300 bg-white px-2.5 py-1.5 text-xs text-amber-900 hover:bg-amber-100"
                          >
                            查看确认单
                          </button>
                          {guide.changesetId ? (
                            <button
                              type="button"
                              onClick={() => {
                                void proposals
                                  .loadChangeset(guide.changesetId ?? "")
                                  .then((row) => {
                                    if (row) dispatch({ type: "setStep", step: "audit" });
                                  });
                              }}
                              className="rounded border border-amber-300 bg-white px-2.5 py-1.5 text-xs text-amber-900 hover:bg-amber-100"
                            >
                              查看变更集
                            </button>
                          ) : null}
                        </>
                      ) : null}
                      {guide.kind === "base_stale" ? (
                        <>
                          <button
                            type="button"
                            disabled={state.changesetBusy}
                            onClick={() => void proposals.rebuildStaleChangeset()}
                            className="rounded bg-rose-700 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-rose-600 disabled:opacity-50"
                          >
                            基于最新基线重建草稿
                          </button>
                          <button
                            type="button"
                            onClick={() => dispatch({ type: "setStep", step: "audit" })}
                            className="rounded border border-rose-300 bg-white px-2.5 py-1.5 text-xs text-rose-800 hover:bg-rose-100"
                          >
                            查看当前草稿
                          </button>
                        </>
                      ) : null}
                      {guide.kind === "render_unavailable" ? (
                        <button
                          type="button"
                          onClick={() => dispatch({ type: "setStep", step: "export" })}
                          className="rounded border border-amber-300 bg-white px-2.5 py-1.5 text-xs text-amber-900 hover:bg-amber-100"
                        >
                          去第 4 步下载 DOCX
                        </button>
                      ) : null}
                      {guide.kind === "rule_pack_not_confirmed" ? (
                        <button
                          type="button"
                          onClick={() => dispatch({ type: "setStep", step: "rules" })}
                          className="rounded bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
                        >
                          前往第 1 步确认规则包
                        </button>
                      ) : null}
                      {guide.kind === "no_accepted_items" ? (
                        <button
                          type="button"
                          onClick={() => dispatch({ type: "setStep", step: "audit" })}
                          className="rounded bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
                        >
                          去勾选可修项
                        </button>
                      ) : null}
                      {guide.kind === "nothing_to_fix" ? (
                        <button
                          type="button"
                          onClick={() => dispatch({ type: "setStep", step: "audit" })}
                          className="rounded border border-amber-300 bg-white px-2.5 py-1.5 text-xs text-amber-900 hover:bg-amber-100"
                        >
                          查看体检报告
                        </button>
                      ) : null}
                      {guide.kind === "not_applicable" ? (
                        <>
                          <button
                            type="button"
                            disabled={state.changesetBusy}
                            onClick={() => void proposals.rebuildStaleChangeset()}
                            className="rounded bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-700 disabled:opacity-50"
                          >
                            重建草稿
                          </button>
                          <button
                            type="button"
                            onClick={() => dispatch({ type: "setStep", step: "audit" })}
                            className="rounded border border-amber-300 bg-white px-2.5 py-1.5 text-xs text-amber-900 hover:bg-amber-100"
                          >
                            返回体检重新勾选
                          </button>
                        </>
                      ) : null}
                      {guide.kind === "budget_exceeded" ? (
                        <button
                          type="button"
                          onClick={() => dispatch({ type: "setStep", step: "rules" })}
                          className="rounded bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
                        >
                          新建任务或调高预算
                        </button>
                      ) : null}
                    </div>
                  </div>
                </div>
              ) : null}

              <JobProgressBar />

              {showApprovedBanner ? (
                <div
                  role="status"
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs text-emerald-800"
                >
                  <span>
                    当前 ChangeSet 已批准（{state.changeset?.id}），可以一键继续应用到派生稿。
                  </span>
                  <button
                    type="button"
                    disabled={state.changesetBusy || state.busy !== null}
                    onClick={() => void proposals.applyChangeset(state.changeset?.id)}
                    className="rounded bg-emerald-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    继续应用变更集
                  </button>
                </div>
              ) : null}
            </div>

            {task ? (
              <div className="mx-auto w-full max-w-[1480px] p-4 lg:p-5">
                {state.step === "rules" ? (
                  <StepSelectRules
                    rules={rules}
                    audit={audit}
                    proposals={proposals}
                    exportCtl={exportCtl}
                    highlight={highlight}
                  />
                ) : null}
                {state.step === "write" ? <StepWriteThesis loader={loader} /> : null}
                {state.step === "audit" ? (
                  <StepAuditFix
                    audit={audit}
                    proposals={proposals}
                    highlight={highlight}
                    loader={loader}
                  />
                ) : null}
                {state.step === "export" ? (
                  <StepCompareExport
                    proposals={proposals}
                    exportCtl={exportCtl}
                    highlight={highlight}
                  />
                ) : null}
              </div>
            ) : (
              <Launchpad
                templateFile={state.templateFile}
                thesisFile={state.thesisFile}
                fileKey={state.fileKey}
                busy={state.busy}
                onPickTemplate={rules.pickTemplate}
                onPickThesis={rules.pickThesis}
                onUpload={() => void rules.handleUpload()}
                onCreateTask={() => void rules.handleCreateTask()}
              />
            )}
          </div>
        </section>

        {task && state.drawerOpen ? (
          <div className="flex h-full w-[380px] min-w-[320px] shrink-0 flex-col overflow-hidden border-l border-slate-200 bg-white xl:w-[400px]">
            <ProposalInbox chat={chat} proposals={proposals} highlight={highlight} />
          </div>
        ) : null}
      </div>

      <WorkbenchStatusBar
        health={state.health}
        task={task}
        rulePack={state.rulePack}
        audit={state.audit}
        activeArtifact={activeArtifact}
      />

      {task ? (
        <RulePackPanel
          taskId={task.task.id}
          open={state.rulePackOpen}
          onClose={rules.closeRulePack}
          onChanged={() => void rules.handleRulePackChanged()}
        />
      ) : null}

      {state.exportPreviewData ? (
        <ExportModal
          preview={state.exportPreviewData}
          busy={state.busy !== null}
          onClose={exportCtl.closeExportPreview}
          onConfirmExport={(acknowledged) => void exportCtl.handleConfirmExport(acknowledged)}
        />
      ) : null}
    </main>
  );
}
