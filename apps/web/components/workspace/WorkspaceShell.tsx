"use client";

import type { CSSProperties } from "react";
import { useCallback, useEffect, useRef, useState } from "react";
import { AuthDialog } from "@/components/common/AuthDialog";
import { SplitHandle, usePersistentSplitWidth } from "@/components/common/SplitHandle";
import { UsageSummaryDialog } from "@/components/common/UsageSummaryDialog";
import type { PreviewSelectionAction } from "@/components/preview/DocumentPreview";
import { ExportModal } from "@/components/task/ExportModal";
import { RulePackPanel } from "@/components/task/RulePackPanel";
import { TaskHeader, WORKBENCH_STEPS } from "@/components/task/TaskHeader";
import { TaskSidebar } from "@/components/task/TaskSidebar";
import { useAudit } from "@/hooks/useAudit";
import { useChat } from "@/hooks/useChat";
import { useExport } from "@/hooks/useExport";
import { useLocatorHighlight } from "@/hooks/useLocatorHighlight";
import { useProposals } from "@/hooks/useProposals";
import { useRules } from "@/hooks/useRules";
import { useStructureDiagnosis } from "@/hooks/useStructureDiagnosis";
import { useTaskEvents } from "@/hooks/useTaskEvents";
import { useTaskLoader } from "@/hooks/useTaskLoader";
import { locatorLabel } from "@/lib/workspace/display";
import {
  activeArtifactOf,
  pendingConfirmationsOf,
  previewTargetOf,
} from "@/lib/workspace/selectors";
import { useTheme } from "@/lib/workspace/theme";
import { openWalletDialog } from "@/lib/workspace/walletDialogStore";
import { useWorkspace, type WorkspaceStep } from "@/lib/workspace/workspaceStore";
import { CommandPalette, type PaletteCommand, shortcutActionFromKey } from "./CommandPalette";
import { JobProgressBar } from "./JobProgressBar";
import { Launchpad } from "./Launchpad";
import { ProposalInbox } from "./ProposalInbox";
import { StepAuditFix } from "./StepAuditFix";
import { StepCompareExport } from "./StepCompareExport";
import { StepSelectRules } from "./StepSelectRules";
import { StepWriteThesis } from "./StepWriteThesis";
import { WorkbenchStatusBar } from "./WorkbenchStatusBar";

const AUTH_ERROR_PATTERN = /401|403|鉴权|访问令牌|票据|ticket|unauthorized|forbidden/i;

export function shouldShowApprovedBanner(params: {
  step: WorkspaceStep;
  changesetStatus: string | null | undefined;
  appliedArtifactId: string | null | undefined;
  guideKind: string | null | undefined;
}): boolean {
  return (
    params.changesetStatus === "approved" &&
    !params.appliedArtifactId &&
    params.guideKind !== "review_required" &&
    params.step !== "export"
  );
}

export function shouldShowExportPreviewModal(params: {
  exportPreviewData: unknown | null;
  exportPreviewOpen?: boolean;
}): boolean {
  // 第 4 步进入时会静默预取导出预览以供终审 Checklist 使用，但不得自动弹层。
  return Boolean(params.exportPreviewData && params.exportPreviewOpen);
}

export function WorkspaceShell() {
  const loader = useTaskLoader();
  const highlight = useLocatorHighlight();
  useTaskEvents(loader.loadTask);
  const chat = useChat(loader);
  const rules = useRules(loader, chat);
  const audit = useAudit(loader);
  const proposals = useProposals(loader);
  const exportCtl = useExport(loader);
  const structure = useStructureDiagnosis({
    loadTaskAndPreview: loader.loadTaskAndPreview,
    loadAudit: audit.loadAudit,
  });
  const { state, dispatch } = useWorkspace();
  const [theme, toggleTheme] = useTheme();
  const task = state.task;
  const guideRef = useRef<HTMLDivElement | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(true);
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [sidebarWidth, setSidebarWidth] = usePersistentSplitWidth(
    "tsw.split.sidebar",
    240,
    200,
    340,
  );
  const [drawerWidth, setDrawerWidth] = usePersistentSplitWidth("tsw.split.drawer", 380, 320, 520);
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

  // 全局快捷键：Ctrl/Cmd+K 命令面板、[ 折叠左栏、] 展开/收起右侧 AI 抽屉。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const action = shortcutActionFromKey(
        event,
        target ? { tagName: target.tagName, isContentEditable: target.isContentEditable } : null,
      );
      if (!action) return;
      if (action === "toggle-palette") {
        event.preventDefault();
        setPaletteOpen((open) => !open);
        return;
      }
      if (action === "toggle-sidebar") {
        event.preventDefault();
        setSidebarCollapsed((value) => !value);
        return;
      }
      if (action === "toggle-drawer" && state.task) {
        event.preventDefault();
        if (state.drawerOpen) {
          dispatch({ type: "setDrawerOpen", open: false });
        } else {
          dispatch({ type: "patch", patch: { drawerOpen: true, drawerTab: "chat" } });
        }
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [dispatch, state.drawerOpen, state.task]);

  const handleSelectionAction = useCallback(
    (action: PreviewSelectionAction, payload: { text: string; locator: string | null }) => {
      const where = payload.locator ? locatorLabel(payload.locator) : null;
      const quote = payload.text.length > 160 ? `${payload.text.slice(0, 160)}…` : payload.text;
      const targetLabel = where ? `${where}中选中的内容` : "选中的内容";
      const prompt =
        action === "polish"
          ? `请对${targetLabel}进行学术润色：「${quote}」`
          : action === "shorten"
            ? `请对${targetLabel}进行精简降重：「${quote}」`
            : `关于${where ? `${where}中` : ""}这段内容「${quote}」，请帮我分析问题并给出修改建议。`;
      chat.setInput(prompt);
      dispatch({ type: "patch", patch: { drawerOpen: true, drawerTab: "chat" } });
    },
    [chat, dispatch],
  );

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
  const showApprovedBanner = shouldShowApprovedBanner({
    step: state.step,
    changesetStatus: state.changeset?.status,
    appliedArtifactId: state.changeset?.applied_artifact_id,
    guideKind: guide?.kind,
  });

  const paletteCommands: PaletteCommand[] = (() => {
    const commands: PaletteCommand[] = [];
    const hasTask = Boolean(task);
    if (hasTask) {
      commands.push(
        {
          id: "quick-diagnose",
          group: "快捷操作",
          label: "运行 AI 全文结构诊断",
          icon: "✦",
          hint: structure.busy ? "诊断中…" : "结构诊断",
          disabled: structure.busy,
          onRun: () => {
            dispatch({ type: "setStep", step: "audit" });
            void structure.runDiagnose();
          },
        },
        {
          id: "quick-audit",
          group: "快捷操作",
          label: "重新体检",
          icon: "✓",
          hint: state.busy === "重新审计" ? "体检中…" : "按规则包体检",
          disabled: state.busy !== null,
          onRun: () => {
            dispatch({ type: "setStep", step: "audit" });
            void audit.handleAudit();
          },
        },
      );
    }
    commands.push(
      {
        id: "quick-theme",
        group: "快捷操作",
        label: theme === "dark" ? "切换为浅色主题（学术白）" : "切换为深色主题（深夜专注黑）",
        icon: theme === "dark" ? "☀" : "☾",
        hint: "外观",
        onRun: () => {
          toggleTheme();
        },
      },
      {
        id: "quick-sidebar",
        group: "快捷操作",
        label: sidebarCollapsed ? "展开左侧栏" : "折叠左侧栏",
        icon: "◧",
        hint: "[",
        onRun: () => setSidebarCollapsed((value) => !value),
      },
    );
    if (hasTask) {
      commands.push(
        {
          id: "quick-drawer",
          group: "快捷操作",
          label: state.drawerOpen ? "收起右侧 AI 助手" : "展开右侧 AI 助手",
          icon: "◨",
          hint: "]",
          onRun: () => {
            if (state.drawerOpen) {
              dispatch({ type: "setDrawerOpen", open: false });
            } else {
              dispatch({ type: "patch", patch: { drawerOpen: true, drawerTab: "chat" } });
            }
          },
        },
        {
          id: "quick-skills",
          group: "快捷操作",
          label: "打开扩展技能箱",
          icon: "✚",
          hint: "导师批注 / 参考文献 / 学术体检",
          keywords: "skills 扩展技能 批注 参考文献 摘要",
          onRun: () => {
            dispatch({ type: "patch", patch: { drawerOpen: true, drawerTab: "skills" } });
          },
        },
      );
    }

    if (hasTask) {
      for (const step of WORKBENCH_STEPS) {
        commands.push({
          id: `workflow-${step.key}`,
          group: "工作流切换",
          label: `${step.index} ${step.title}`,
          icon: step.index,
          hint: state.step === step.key ? "当前步骤" : "切换步骤",
          active: state.step === step.key,
          onRun: () => dispatch({ type: "setStep", step: step.key }),
        });
      }
    }

    const headings = (state.preview?.blocks ?? []).filter(
      (block) => block.kind === "heading" && Boolean(block.locator) && Boolean(block.text?.trim()),
    );
    headings.forEach((block, index) => {
      const locator = block.locator ?? "";
      const title = (block.text ?? "").trim();
      commands.push({
        id: `outline-${index}-${locator}`,
        group: "目录大纲直达",
        label: title,
        icon: "§",
        hint: `${block.level ? `H${block.level}` : "标题"} · ${locatorLabel(locator)}`,
        keywords: `${locator} ${title}`,
        onRun: () => {
          const needsPreviewStep = state.step === "rules" || state.step === "write";
          if (needsPreviewStep) dispatch({ type: "setStep", step: "audit" });
          window.setTimeout(() => highlight.scrollToLocator(locator), needsPreviewStep ? 80 : 0);
        },
      });
    });

    for (const item of state.tasks.slice(0, 8)) {
      commands.push({
        id: `task-${item.id}`,
        group: "最近任务切换",
        label: item.goal,
        icon: "↺",
        hint: item.id === task?.task.id ? "当前任务" : item.status,
        active: item.id === task?.task.id,
        onRun: () => {
          void rules.handleSwitchTask(item.id);
        },
      });
    }
    return commands;
  })();

  return (
    <main
      className="flex h-screen flex-col overflow-hidden bg-canvas text-ink"
      style={
        {
          "--workbench-right-inset":
            state.task && state.drawerOpen ? `${drawerWidth + 16}px` : "1rem",
        } as CSSProperties
      }
    >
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
        onOpenCommandPalette={() => setPaletteOpen(true)}
        onToggleDrawer={() => {
          if (state.drawerOpen) {
            dispatch({ type: "setDrawerOpen", open: false });
          } else {
            dispatch({ type: "patch", patch: { drawerOpen: true, drawerTab: "chat" } });
          }
        }}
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
          width={sidebarWidth}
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

        {!sidebarCollapsed ? (
          <SplitHandle
            storageKey="tsw.split.sidebar"
            width={sidebarWidth}
            min={200}
            max={340}
            defaultWidth={240}
            panelSide="left"
            onResize={setSidebarWidth}
            className="hidden md:flex"
          />
        ) : null}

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
                  <span title={state.changeset?.id}>
                    当前变更集已批准，可以一键继续应用到派生稿。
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
                    structureController={structure}
                    onSelectionAction={handleSelectionAction}
                  />
                ) : null}
                {state.step === "export" ? (
                  <StepCompareExport
                    proposals={proposals}
                    exportCtl={exportCtl}
                    highlight={highlight}
                    onSelectionAction={handleSelectionAction}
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
          <>
            <SplitHandle
              storageKey="tsw.split.drawer"
              width={drawerWidth}
              min={320}
              max={520}
              defaultWidth={380}
              panelSide="right"
              onResize={setDrawerWidth}
              className="hidden lg:flex"
            />
            <div
              data-testid="ai-drawer"
              className="flex h-full min-w-[320px] shrink-0 flex-col overflow-hidden border-l border-line bg-surface"
              style={{ width: drawerWidth } as CSSProperties}
            >
              <ProposalInbox chat={chat} proposals={proposals} highlight={highlight} />
            </div>
          </>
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

      {state.exportPreviewData && shouldShowExportPreviewModal(state) ? (
        <ExportModal
          preview={state.exportPreviewData}
          busy={state.busy !== null}
          onClose={exportCtl.closeExportPreview}
          onConfirmExport={(acknowledged) => void exportCtl.handleConfirmExport(acknowledged)}
        />
      ) : null}

      <CommandPalette
        open={paletteOpen}
        commands={paletteCommands}
        onClose={() => setPaletteOpen(false)}
      />
    </main>
  );
}
