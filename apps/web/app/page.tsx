"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ChatPanel } from "@/components/chat/ChatPanel";
import { DocumentPreview } from "@/components/preview/DocumentPreview";
import { ExportModal } from "@/components/task/ExportModal";
import { PendingConfirmations } from "@/components/task/PendingConfirmations";
import { RulePackPanel } from "@/components/task/RulePackPanel";
import { SuggestionPanel } from "@/components/task/SuggestionPanel";
import { TaskHeader } from "@/components/task/TaskHeader";
import { TaskSidebar } from "@/components/task/TaskSidebar";
import { watchTaskEvents } from "@/lib/taskEvents";
import type {
  Artifact,
  AuditReport,
  ChatMessage,
  Confirmation,
  ConfirmationItem,
  EditProposal,
  ExportBundle,
  ExportPreview,
  HealthReport,
  ManualItem,
  PreviewDocument,
  RelationsReport,
  Suggestion,
  Task,
  TaskDetail,
} from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";

const DEFAULT_GOAL = "按学校模板检查并润色我的论文";

/** 优先展示论文原稿；刷新恢复与上传完成都走这里。 */
function previewThesisOf(detail: TaskDetail): Artifact | undefined {
  return detail.artifacts.find((item) => item.kind === "source_file" && item.role === "thesis");
}

const VERSIONABLE_KINDS = new Set(["source_file", "edited_docx", "patched_docx", "rewritten_docx"]);
const DERIVED_KINDS = new Set(["edited_docx", "patched_docx", "rewritten_docx"]);

/** 用户选中的当前版本；没有选过时返回 undefined。 */
function activeArtifactOf(detail: TaskDetail): Artifact | undefined {
  const id = detail.task.active_artifact_id;
  return id ? detail.artifacts.find((item) => item.id === id) : undefined;
}

/** 当前派生稿：优先 active 版本，界面用它作为"最新修复结果"的下载入口。 */
function latestEditedOf(detail: TaskDetail): Artifact | undefined {
  const active = activeArtifactOf(detail);
  // 用户显式选中了原稿：当前版本就是原稿，不再把派生稿当"最新副本"。
  if (active && VERSIONABLE_KINDS.has(active.kind)) {
    return DERIVED_KINDS.has(active.kind) ? active : undefined;
  }
  return [...detail.artifacts]
    .filter((item) => DERIVED_KINDS.has(item.kind))
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
}

/** 预览目标：active 版本优先；都没有时退回原稿。 */
function previewTargetOf(detail: TaskDetail): Artifact | undefined {
  const active = activeArtifactOf(detail);
  if (active && VERSIONABLE_KINDS.has(active.kind)) return active;
  return latestEditedOf(detail) ?? previewThesisOf(detail);
}

export default function Page() {
  const [health, setHealth] = useState<HealthReport | null>(null);
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [chatBusy, setChatBusy] = useState(false);
  const [preview, setPreview] = useState<PreviewDocument | null>(null);
  const [edits, setEdits] = useState<EditProposal[]>([]);
  const [manualItems, setManualItems] = useState<ManualItem[]>([]);
  const [busyEditId, setBusyEditId] = useState<string | null>(null);
  const [applyingEdits, setApplyingEdits] = useState(false);
  const [audit, setAudit] = useState<AuditReport | null>(null);
  const [relations, setRelations] = useState<RelationsReport | null>(null);
  const [exported, setExported] = useState<ExportBundle | null>(null);
  const [exportPreviewData, setExportPreviewData] = useState<ExportPreview | null>(null);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [suggestions, setSuggestions] = useState<Suggestion[]>([]);
  const [suggestionHint, setSuggestionHint] = useState<string | null>(null);
  const [unsupportedArtifact, setUnsupportedArtifact] = useState<Artifact | null>(null);
  const [auditWarnings, setAuditWarnings] = useState<string[]>([]);
  const [rulePackOpen, setRulePackOpen] = useState(false);
  const [templateFile, setTemplateFile] = useState<File | null>(null);
  const [thesisFile, setThesisFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const chatEnd = useRef<HTMLDivElement | null>(null);
  const previewScrollRef = useRef<HTMLDivElement | null>(null);
  const loadTaskSeq = useRef(0);
  const loadPreviewSeq = useRef(0);
  const [highlightLocator, setHighlightLocator] = useState<string | null>(null);
  const [locatorMiss, setLocatorMiss] = useState<string | null>(null);
  const highlightTimer = useRef<number | null>(null);

  useEffect(
    () => () => {
      if (highlightTimer.current !== null) window.clearTimeout(highlightTimer.current);
    },
    [],
  );

  /** 把 locator 对应的预览块滚到视口中央并短暂高亮；带 figure/equation → 段落的回退链。 */
  const scrollToLocator = useCallback((locator: string) => {
    const root = previewScrollRef.current;
    if (!root) return;

    const candidates = [locator];
    const nested = /^docx:body\/p\[(\d+)\]\/(?:figure|equation)\[\d+\]$/.exec(locator);
    if (nested?.[1] !== undefined) candidates.push(`docx:body/p[${nested[1]}]`);

    let target: Element | null = null;
    for (const candidate of candidates) {
      target = root.querySelector(`[data-locator="${CSS.escape(candidate)}"]`);
      if (target) break;
    }

    if (highlightTimer.current !== null) window.clearTimeout(highlightTimer.current);
    if (target) {
      // 只滚动预览容器；scrollIntoView 会连带滚动外层页面，把整个工作台拖走
      const rootRect = root.getBoundingClientRect();
      const targetRect = target.getBoundingClientRect();
      const nextTop =
        root.scrollTop +
        (targetRect.top - rootRect.top) -
        root.clientHeight / 2 +
        targetRect.height / 2;
      root.scrollTo({ top: Math.max(0, nextTop), behavior: "smooth" });
      setHighlightLocator(locator);
      setLocatorMiss(null);
      highlightTimer.current = window.setTimeout(() => setHighlightLocator(null), 2000);
      return;
    }
    setHighlightLocator(null);
    setLocatorMiss(locator);
    highlightTimer.current = window.setTimeout(() => setLocatorMiss(null), 2000);
  }, []);

  const loadTask = useCallback(async (taskId: string) => {
    const seq = ++loadTaskSeq.current;
    const detail = await workbench.task(taskId);
    if (seq !== loadTaskSeq.current) return detail;
    setTask(detail);
    const [editsList, manualList, suggestionList] = await Promise.all([
      workbench.edits(taskId).catch(() => null),
      workbench.manualItems(taskId).catch(() => null),
      workbench.suggestions(taskId).catch(() => null),
    ]);
    if (seq !== loadTaskSeq.current) return detail;
    setEdits(editsList?.edits ?? []);
    setManualItems(manualList?.issues ?? []);
    setSuggestions(suggestionList?.suggestions ?? []);
    return detail;
  }, []);

  const loadPreview = useCallback(async (taskId: string, artifact: Artifact) => {
    const seq = ++loadPreviewSeq.current;
    setUnsupportedArtifact(null);
    try {
      const result = await workbench.preview(taskId, artifact.id);
      if (seq !== loadPreviewSeq.current) return;
      setPreview(result);
    } catch (err) {
      if (seq !== loadPreviewSeq.current) return;
      setPreview(null);
      if (err instanceof ApiError && (err.status === 415 || err.code === "preview_unsupported")) {
        setUnsupportedArtifact(artifact);
      }
    }
    if (seq !== loadPreviewSeq.current) return;
    setHighlightLocator(null);
    setLocatorMiss(null);
  }, []);

  const loadTaskAndPreview = useCallback(
    async (taskId: string) => {
      const detail = await loadTask(taskId);
      const target = previewTargetOf(detail);
      if (target) await loadPreview(taskId, target);
      return detail;
    },
    [loadTask, loadPreview],
  );

  const refreshTasks = useCallback(async () => {
    try {
      const list = await workbench.listTasks();
      setTasks(list.tasks);
    } catch {
      // 历史任务列表失败不影响当前工作台
    }
  }, []);

  const resetTaskScopedState = useCallback(() => {
    // 让仍在途中的旧任务/旧版本响应失效，避免慢响应回写覆盖新状态。
    loadTaskSeq.current += 1;
    loadPreviewSeq.current += 1;
    setMessages([]);
    setInput("");
    setChatBusy(false);
    setPreview(null);
    setUnsupportedArtifact(null);
    setAudit(null);
    setAuditWarnings([]);
    setRelations(null);
    setExported(null);
    setExportPreviewData(null);
    setEdits([]);
    setManualItems([]);
    setSuggestions([]);
    setSuggestionHint(null);
    setRulePackOpen(false);
    setTemplateFile(null);
    setThesisFile(null);
    setFileKey((value) => value + 1);
    setHighlightLocator(null);
    setLocatorMiss(null);
    setError(null);
    setNotice(null);
    setBusyEditId(null);
    setApplyingEdits(false);
  }, []);

  const loadChat = useCallback(async (taskId: string) => {
    try {
      const conversation = await workbench.messages(taskId);
      setMessages(conversation.messages);
    } catch {
      setMessages([]);
    }
  }, []);

  // 初始加载与恢复
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const report = await workbench.health();
        if (!cancelled) setHealth(report);
      } catch {
        if (!cancelled) setHealth(null);
      }
      void refreshTasks();
      const savedId = window.localStorage.getItem("tsw.lastTaskId");
      if (!savedId) return;
      try {
        const detail = await loadTask(savedId);
        if (cancelled) return;
        const target = previewTargetOf(detail);
        if (target) void loadPreview(savedId, target);
        await loadChat(savedId);
      } catch {
        window.localStorage.removeItem("tsw.lastTaskId");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadTask, loadPreview, loadChat, refreshTasks]);

  const currentTaskId = task?.task.id;
  const currentTaskTerminal = task ? ["completed", "failed"].includes(task.task.status) : false;

  // 实时 SSE 监听：仅在 taskId 或终态变化时重建连接，并对高频事件轻量防抖。
  useEffect(() => {
    if (!currentTaskId || currentTaskTerminal) return;

    let closeStream: (() => void) | null = null;
    let timer: number | null = null;
    const scheduleReload = (taskId: string) => {
      if (timer !== null) return;
      timer = window.setTimeout(() => {
        timer = null;
        void loadTask(taskId).catch(() => {});
      }, 350);
    };
    try {
      // 后端发送的是具名事件，必须按事件名订阅，不能只挂 onmessage。
      // 非 local/test 环境会先取短期票据；遇 401/403 立即停流并提示鉴权错误。
      closeStream = watchTaskEvents(currentTaskId, scheduleReload, {
        onAuthError: (message) => setError(message),
      });
    } catch {
      // 浏览器环境不支持或网络异常时不阻塞主流程
    }

    return () => {
      if (timer !== null) window.clearTimeout(timer);
      closeStream?.();
    };
  }, [currentTaskId, currentTaskTerminal, loadTask]);

  useEffect(() => {
    if (messages.length === 0) return;
    // 只滚动对话列表自身，避免 scrollIntoView 触发整页滚动、把预览栏一起拖动
    const list = chatEnd.current?.parentElement;
    if (list) list.scrollTop = list.scrollHeight;
  }, [messages]);

  async function act(label: string, action: () => Promise<void>) {
    setBusy(label);
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  }

  async function handleUpload() {
    if (!templateFile && !thesisFile) {
      setError("请选择要上传的模板或论文文件");
      return;
    }
    await act("上传文件", async () => {
      let taskId = task?.task.id;
      if (!taskId) {
        const created = await workbench.createTask(DEFAULT_GOAL, true);
        window.localStorage.setItem("tsw.lastTaskId", created.task.id);
        setTask(created);
        setMessages([]);
        setAudit(null);
        setRelations(null);
        setExported(null);
        setSuggestions([]);
        taskId = created.task.id;
      }
      if (templateFile) await workbench.upload(taskId, templateFile, "template");
      const uploaded = thesisFile ? await workbench.upload(taskId, thesisFile, "thesis") : null;
      setTemplateFile(null);
      setThesisFile(null);
      setFileKey((value) => value + 1);
      await loadTask(taskId);
      void refreshTasks();
      if (uploaded) {
        // 新论文属于新的内容版本，旧版本的审计/关系/导出结果立即失效。
        setAudit(null);
        setAuditWarnings([]);
        setRelations(null);
        setExported(null);
        setExportPreviewData(null);
        await loadPreview(taskId, uploaded);
        setSuggestions([]);
        await loadChat(taskId);
        const isPdf = (uploaded.filename ?? uploaded.name).toLowerCase().endsWith(".pdf");
        setNotice(
          isPdf
            ? "PDF 已上传：仅支持文本与结构核查，不支持样式/版式审计，请下载原文件人工核对。"
            : "论文已上传并解析完成，直接在右侧提问即可。",
        );
      } else {
        setNotice("模板已上传。还需要上传论文原稿才能开始检查。");
      }
    });
  }

  async function handleSend() {
    if (!task || chatBusy) return;
    const text = input.trim();
    if (!text) return;
    const taskId = task.task.id;
    setChatBusy(true);
    setError(null);
    setInput("");
    try {
      const result = await workbench.sendMessage(taskId, text);
      setMessages((previous) => [...previous, result.user_message, result.reply]);
      await loadTaskAndPreview(taskId);
      if (result.stopped_reason === "needs_confirmation") {
        setNotice("这一步需要你授权后才会继续，请看下面对话里的确认卡。");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setInput(text);
    } finally {
      setChatBusy(false);
    }
  }

  async function handleDecide(
    message: ChatMessage,
    confirmation: Confirmation,
    decision: "approved" | "rejected",
  ) {
    if (!task) return;
    const taskId = task.task.id;
    setChatBusy(true);
    setError(null);
    try {
      await workbench.resolve(taskId, confirmation.id, decision);
      if (decision === "approved") {
        const result = await workbench.resumeMessage(taskId, message.id, confirmation.id);
        setMessages((previous) => [...previous, result.reply]);
      } else {
        setMessages((previous) => [
          ...previous,
          {
            id: `local-${confirmation.id}`,
            seq: -1,
            role: "system",
            content: "已拒绝授权，这一步没有执行，原稿未受影响。",
            tool_traces: null,
            stopped_reason: null,
            created_at: new Date().toISOString(),
          },
        ]);
      }
      await loadTaskAndPreview(taskId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setChatBusy(false);
    }
  }

  async function handleDecideEdit(edit: EditProposal, decision: "accepted" | "rejected") {
    if (!task) return;
    setBusyEditId(edit.id);
    setError(null);
    try {
      await workbench.decideEdit(edit.id, decision);
      await loadTask(task.task.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusyEditId(null);
    }
  }

  async function handleApplyEdits() {
    if (!task) return;
    setApplyingEdits(true);
    setError(null);
    try {
      const result = await workbench.applyEdits(task.task.id);
      await loadTask(task.task.id);
      await loadPreview(task.task.id, result.artifact);
      setNotice(
        `已把 ${result.applied_edit_ids.length} 条修改写入副本（绿色为已改动段落），原稿未动。`,
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplyingEdits(false);
    }
  }

  async function handleApplyPending() {
    if (!task) return;
    const taskId = task.task.id;
    setApplyingEdits(true);
    setError(null);
    try {
      const result = await workbench.applyPendingEdits(taskId);
      await loadTaskAndPreview(taskId);
      setNotice(`已一次性应用 ${result.applied_edit_ids.length} 条修改（绿色为已改段落）。`);
    } catch (err) {
      if (
        err instanceof ApiError &&
        err.status === 409 &&
        err.code === "edit_batch_approval_required"
      ) {
        await workbench.requestEditBatchApproval(taskId);
        await loadTask(taskId);
        setNotice("已发起「批量应用修改」确认单，请在右侧「待确认」中批准后再点「全部接受并应用」。");
        return;
      }
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplyingEdits(false);
    }
  }

  async function handleDecideManualItem(
    item: ManualItem,
    status: "acknowledged" | "ignored" | "fixed",
    note?: string,
  ) {
    if (!task) return;
    await act("处理人工项", async () => {
      await workbench.decideManualItem(task.task.id, item.id, status, note);
      await loadTask(task.task.id);
      setNotice(
        status === "ignored"
          ? "已忽略该人工项；它不会再阻止批量验收。"
          : status === "fixed"
            ? "已标记为已修复；报告会保留处理记录与备注。"
            : "已标记为已处理；报告会保留这条记录。",
      );
    });
  }

  async function handleGenerateSuggestions() {
    if (!task) return;
    const taskId = task.task.id;
    setSuggestionHint(null);
    await act("生成润色建议", async () => {
      try {
        const result = await workbench.generateSuggestions(taskId);
        const list = await workbench.suggestions(taskId);
        setSuggestions(list.suggestions);
        await loadTask(taskId);
        setNotice(
          result.warnings.length > 0
            ? `已生成润色建议：${result.suggestions.length} 条；${result.warnings.join("；")}`
            : `已生成润色建议：新生成 ${result.suggestions.length} 条，待决定 ${result.pending} 条。`,
        );
      } catch (err) {
        if (err instanceof ApiError && err.status === 409 && err.code === "rewrite_scope_required") {
          await workbench.requestRewriteScope(taskId);
          await loadTask(taskId);
          setSuggestionHint(
            "已发起「确认润色发送范围」确认单：请先在右侧「待确认」中核对要发送的段落并批准，再点击「生成润色建议」。",
          );
          return;
        }
        throw err;
      }
    });
  }

  async function handleDecideSuggestion(suggestion: Suggestion, decision: "accepted" | "rejected") {
    if (!task) return;
    await act("处理润色建议", async () => {
      await workbench.decide(suggestion.id, decision);
      const list = await workbench.suggestions(task.task.id);
      setSuggestions(list.suggestions);
    });
  }

  async function handleApplySuggestions() {
    if (!task) return;
    const taskId = task.task.id;
    setSuggestionHint(null);
    await act("应用润色建议", async () => {
      try {
        const result = await workbench.apply(taskId);
        await loadTaskAndPreview(taskId);
        const list = await workbench.suggestions(taskId);
        setSuggestions(list.suggestions);
        setNotice(`已写入 ${result.changes.length} 处润色修改，原稿未动。`);
      } catch (err) {
        if (
          err instanceof ApiError &&
          err.status === 409 &&
          err.code === "suggestion_review_required"
        ) {
          await workbench.requestApplyApproval(taskId);
          await loadTask(taskId);
          setSuggestionHint(
            "已发起「确认应用润色建议」确认单：请在右侧「待确认」中批准后，再点击「应用已接受」。",
          );
          return;
        }
        throw err;
      }
    });
  }

  async function handleSwitchTask(taskId: string) {
    if (task?.task.id === taskId) return;
    await act("切换任务", async () => {
      resetTaskScopedState();
      window.localStorage.setItem("tsw.lastTaskId", taskId);
      await loadTaskAndPreview(taskId);
      await loadChat(taskId);
      void refreshTasks();
    });
  }

  async function handlePauseTask() {
    if (!task) return;
    await act("暂停任务", async () => {
      await workbench.pause(task.task.id);
      await loadTask(task.task.id);
      setNotice("任务已暂停，可随时点击「继续任务」。");
    });
  }

  async function handleResumeTask() {
    if (!task) return;
    await act("继续任务", async () => {
      await workbench.run(task.task.id);
      await loadTaskAndPreview(task.task.id);
      setNotice("任务已继续推进。");
    });
  }

  async function handleToggleAutoApply(enabled: boolean) {
    if (!task) return;
    const taskId = task.task.id;
    await act(enabled ? "开启自动应用" : "关闭自动应用", async () => {
      try {
        const result = await workbench.setAutoApply(taskId, enabled);
        await loadTaskAndPreview(taskId);
        setNotice(
          enabled
            ? (result.actions[0] ?? "已开启自动应用：授权后 AI 的修改会直接写入副本，不再逐条确认。")
            : "已关闭自动应用：AI 的修改会先标红，等你逐条确认后再应用。",
        );
      } catch (err) {
        if (
          enabled &&
          err instanceof ApiError &&
          err.status === 409 &&
          err.code === "edit_batch_approval_required"
        ) {
          await workbench.requestEditBatchApproval(taskId);
          await loadTask(taskId);
          setNotice("已发起「批量应用修改」确认单，请在右侧「待确认」中批准后再开启自动应用。");
          return;
        }
        throw err;
      }
    });
  }

  async function handleAudit() {
    if (!task) return;
    await act("重新审计", async () => {
      const result = await workbench.runAudit(task.task.id);
      setAudit(result.report);
      setAuditWarnings(result.warnings ?? []);
      await loadTask(task.task.id);
      if (result.warnings.length > 0) setNotice(result.warnings.join("；"));
    });
  }

  async function handleRelations() {
    if (!task) return;
    await act("检查引用关系", async () => {
      setRelations(await workbench.relations(task.task.id));
    });
  }

  async function handleOpenExportPreview() {
    if (!task) return;
    await act("读取导出预览", async () => {
      const previewData = await workbench.exportPreview(task.task.id);
      setExportPreviewData(previewData);
    });
  }

  async function handleConfirmExport(acknowledgedRisks: boolean) {
    if (!task) return;
    const taskId = task.task.id;
    await act("导出打包", async () => {
      // 不再由客户端静默自批：只提交导出确认单（透传风险勾选），由用户在「待确认」里批准。
      await workbench.requestExport(taskId, false, acknowledgedRisks);
      setExportPreviewData(null);
      await loadTask(taskId);
      setNotice("已提交导出确认，请在右侧「待确认」中核对并批准后生成导出包。");
    });
  }

  async function handleRequestExport() {
    if (!task) return;
    await act("请求导出", async () => {
      await workbench.requestExport(task.task.id, false, false);
      await loadTask(task.task.id);
      setNotice("已发起导出确认，请在右侧「待确认」里批准。");
    });
  }

  async function handleResolvePending(
    confirmation: Confirmation,
    decision: "approved" | "rejected" | "edited",
    items?: ConfirmationItem[],
  ) {
    if (!task) return;
    const taskId = task.task.id;
    await act("处理确认", async () => {
      if (confirmation.kind === "export_review" && decision !== "edited") {
        const result = await workbench.resolveExportRequest(taskId, confirmation.id, decision);
        if (result.artifact) {
          setExported({
            artifact: result.artifact,
            manifest: result.manifest ?? {},
            warnings: result.warnings,
          });
        }
      } else {
        await workbench.resolve(
          taskId,
          confirmation.id,
          decision,
          undefined,
          items as Array<Record<string, unknown>> | undefined,
        );
      }
      await loadTask(taskId);
    });
  }

  async function handleActivateArtifact(artifact: Artifact) {
    if (!task) return;
    const taskId = task.task.id;
    await act("切换版本", async () => {
      await workbench.activateArtifact(taskId, artifact.id);
      setAudit(null);
      setAuditWarnings([]);
      setRelations(null);
      setExported(null);
      setExportPreviewData(null);
      await loadTaskAndPreview(taskId);
      setNotice("已切换当前版本，请重新运行审计与导出。");
    });
  }

  function confirmationFor(message: ChatMessage): Confirmation | null {
    if (!task) return null;
    const found = task.confirmations.find((item) => {
      if (item.kind !== "agent_external_call" || item.status !== "pending") return false;
      const payload = (item.payload ?? {}) as Record<string, unknown>;
      return String(payload.message_id ?? "") === message.id;
    });
    return found ?? null;
  }

  const thesisArtifact = task ? previewThesisOf(task) : undefined;
  const editedArtifact = task ? latestEditedOf(task) : undefined;
  const autoApply = task?.task.auto_apply_edits ?? false;

  return (
    <main className="mx-auto flex min-h-screen max-w-[1500px] flex-col gap-4 overflow-x-hidden px-4 py-6 sm:px-6 lg:h-screen lg:overflow-hidden">
      <div className="lg:shrink-0">
        <TaskHeader
          health={health}
          task={task}
          tasks={tasks}
          templateFile={templateFile}
          thesisFile={thesisFile}
          fileKey={fileKey}
          busy={busy}
          error={error}
          notice={notice}
          onPickTemplate={setTemplateFile}
          onPickThesis={setThesisFile}
          onUpload={handleUpload}
          onSwitchTask={(taskId) => void handleSwitchTask(taskId)}
          onNewTask={() => {
            window.localStorage.removeItem("tsw.lastTaskId");
            setTask(null);
            resetTaskScopedState();
            void refreshTasks();
          }}
        />
      </div>

      {task ? (
        <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[220px_minmax(0,1fr)_420px]">
          <TaskSidebar
            task={task}
            onPreviewArtifact={(item) => void loadPreview(task.task.id, item)}
            onActivateArtifact={(item) => void handleActivateArtifact(item)}
            onOpenRules={() => setRulePackOpen(true)}
            onPauseTask={() => void handlePauseTask()}
            onResumeTask={() => void handleResumeTask()}
          />

          <DocumentPreview
            preview={preview}
            taskId={task.task.id}
            thesisArtifact={thesisArtifact}
            editedArtifact={editedArtifact}
            previewScrollRef={previewScrollRef}
            highlightLocator={highlightLocator}
            locatorMiss={locatorMiss}
            edits={edits}
            busyEditId={busyEditId}
            applyingEdits={applyingEdits}
            autoApply={autoApply}
            unsupportedArtifact={unsupportedArtifact}
            auditWarnings={auditWarnings}
            onDecideEdit={(edit, decision) => void handleDecideEdit(edit, decision)}
            onApplyEdits={() => void handleApplyEdits()}
            onApplyPending={() => void handleApplyPending()}
            onToggleAutoApply={(enabled) => void handleToggleAutoApply(enabled)}
          />

          <aside className="flex min-h-0 flex-col gap-3">
            <ChatPanel
              messages={messages}
              chatBusy={chatBusy}
              input={input}
              chatEndRef={chatEnd}
              onInputChange={setInput}
              onSend={() => void handleSend()}
              onLocate={scrollToLocator}
              confirmationFor={confirmationFor}
              onDecide={(msg, conf, dec) => void handleDecide(msg, conf, dec)}
            />

            {task.task.content_review || suggestions.length > 0 ? (
              <SuggestionPanel
                suggestions={suggestions}
                busy={busy}
                hint={suggestionHint}
                onGenerate={() => void handleGenerateSuggestions()}
                onDecide={(item, decision) => void handleDecideSuggestion(item, decision)}
                onApply={() => void handleApplySuggestions()}
                onLocate={scrollToLocator}
              />
            ) : null}

            <PendingConfirmations
              task={task}
              messages={messages}
              audit={audit}
              relations={relations}
              exported={exported}
              manualItems={manualItems}
              busy={busy}
              onAudit={() => void handleAudit()}
              onRelations={() => void handleRelations()}
              onRequestExport={() => void handleRequestExport()}
              onOpenExportPreview={() => void handleOpenExportPreview()}
              onResolvePending={(conf, dec) => void handleResolvePending(conf, dec)}
              onDecideManualItem={(item, status, note) =>
                void handleDecideManualItem(item, status, note)
              }
              onLocate={scrollToLocator}
            />
          </aside>
        </div>
      ) : (
        <div className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm leading-6 text-slate-500">
          选好文件点「上传并解析」——解析完成后：中栏看全文，右侧跟 AI 对话；
          需要外发或写文件的授权卡也会出现在对话里。
        </div>
      )}

      {task ? (
        <RulePackPanel
          taskId={task.task.id}
          open={rulePackOpen}
          onClose={() => setRulePackOpen(false)}
          onChanged={() => void loadTask(task.task.id)}
        />
      ) : null}

      {exportPreviewData ? (
        <ExportModal
          preview={exportPreviewData}
          busy={busy === "导出打包"}
          onClose={() => setExportPreviewData(null)}
          onConfirmExport={(ack) => void handleConfirmExport(ack)}
        />
      ) : null}
    </main>
  );
}
