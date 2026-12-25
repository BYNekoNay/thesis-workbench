"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ChatPanel } from "@/components/chat/ChatPanel";
import { DocumentPreview } from "@/components/preview/DocumentPreview";
import { ExportModal } from "@/components/task/ExportModal";
import { PendingConfirmations } from "@/components/task/PendingConfirmations";
import { RulePackPanel } from "@/components/task/RulePackPanel";
import { TaskHeader } from "@/components/task/TaskHeader";
import { TaskSidebar } from "@/components/task/TaskSidebar";
import { watchTaskEvents } from "@/lib/taskEvents";
import type {
  Artifact,
  AuditReport,
  ChatMessage,
  Confirmation,
  EditProposal,
  ExportBundle,
  ExportPreview,
  HealthReport,
  ManualItem,
  PreviewDocument,
  RelationsReport,
  TaskDetail,
} from "@/lib/types";
import { workbench } from "@/lib/workbench";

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
  const [rulePackOpen, setRulePackOpen] = useState(false);
  const [templateFile, setTemplateFile] = useState<File | null>(null);
  const [thesisFile, setThesisFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const chatEnd = useRef<HTMLDivElement | null>(null);
  const previewScrollRef = useRef<HTMLDivElement | null>(null);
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
    const detail = await workbench.task(taskId);
    setTask(detail);
    try {
      const list = await workbench.edits(taskId);
      setEdits(list.edits);
    } catch {
      setEdits([]);
    }
    try {
      const list = await workbench.manualItems(taskId);
      setManualItems(list.issues);
    } catch {
      setManualItems([]);
    }
    return detail;
  }, []);

  const loadPreview = useCallback(async (taskId: string, artifactId: string) => {
    try {
      setPreview(await workbench.preview(taskId, artifactId));
    } catch {
      setPreview(null);
    }
    setHighlightLocator(null);
    setLocatorMiss(null);
  }, []);

  const loadTaskAndPreview = useCallback(
    async (taskId: string) => {
      const detail = await loadTask(taskId);
      const target = previewTargetOf(detail);
      if (target) await loadPreview(taskId, target.id);
      return detail;
    },
    [loadTask, loadPreview],
  );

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
      const savedId = window.localStorage.getItem("tsw.lastTaskId");
      if (!savedId) return;
      try {
        const detail = await loadTask(savedId);
        if (cancelled) return;
        const target = previewTargetOf(detail);
        if (target) void loadPreview(savedId, target.id);
        await loadChat(savedId);
      } catch {
        window.localStorage.removeItem("tsw.lastTaskId");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadTask, loadPreview, loadChat]);

  const currentTaskId = task?.task.id;
  const currentTaskStatus = task?.task.status;

  // 实时 SSE 监听：当任务处于活跃状态时自动同步事件与步骤更新 (P2)
  useEffect(() => {
    if (!currentTaskId || !currentTaskStatus) return;
    const isTerminal = ["completed", "failed"].includes(currentTaskStatus);
    if (isTerminal) return;

    let closeStream: (() => void) | null = null;
    try {
      // 后端发送的是具名事件，必须按事件名订阅，不能只挂 onmessage。
      closeStream = watchTaskEvents(currentTaskId, loadTask);
    } catch {
      // 浏览器环境不支持或网络异常时不阻塞主流程
    }

    return () => {
      closeStream?.();
    };
  }, [currentTaskId, currentTaskStatus, loadTask]);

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
        taskId = created.task.id;
      }
      if (templateFile) await workbench.upload(taskId, templateFile, "template");
      const uploaded = thesisFile ? await workbench.upload(taskId, thesisFile, "thesis") : null;
      setTemplateFile(null);
      setThesisFile(null);
      setFileKey((value) => value + 1);
      await loadTask(taskId);
      if (uploaded) {
        await loadPreview(taskId, uploaded.id);
        await loadChat(taskId);
        setNotice("论文已上传并解析完成，直接在右侧提问即可。");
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
      await loadPreview(task.task.id, result.artifact.id);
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
    setApplyingEdits(true);
    setError(null);
    try {
      const result = await workbench.applyPendingEdits(task.task.id);
      await loadTaskAndPreview(task.task.id);
      setNotice(`已一次性应用 ${result.applied_edit_ids.length} 条修改（绿色为已改段落）。`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setApplyingEdits(false);
    }
  }

  async function handleDecideManualItem(item: ManualItem, status: "acknowledged" | "ignored") {
    if (!task) return;
    await act("处理人工项", async () => {
      await workbench.decideManualItem(task.task.id, item.id, status);
      await loadTask(task.task.id);
      setNotice(
        status === "ignored"
          ? "已忽略该人工项；它不会再阻止批量验收。"
          : "已标记为已处理；报告会保留这条记录。",
      );
    });
  }

  async function handleToggleAutoApply(enabled: boolean) {
    if (!task) return;
    await act(enabled ? "开启自动应用" : "关闭自动应用", async () => {
      const result = await workbench.setAutoApply(task.task.id, enabled);
      await loadTaskAndPreview(task.task.id);
      setNotice(
        enabled
          ? (result.actions[0] ?? "已开启自动应用：授权后 AI 的修改会直接写入副本，不再逐条确认。")
          : "已关闭自动应用：AI 的修改会先标红，等你逐条确认后再应用。",
      );
    });
  }

  async function handleAudit() {
    if (!task) return;
    await act("读取审计报告", async () => {
      setAudit(await workbench.audit(task.task.id));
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
      const bundle = await workbench.exportBundle(taskId, acknowledgedRisks);
      setExported(bundle);
      setExportPreviewData(null);
      await loadTask(taskId);
      setNotice("已完成导出打包，请点击下方下载链接保存。");
    });
  }

  async function handleRequestExport() {
    if (!task) return;
    await act("请求导出", async () => {
      await workbench.requestExport(task.task.id, false);
      await loadTask(task.task.id);
      setNotice("已发起导出确认，请在右侧「待确认」里批准。");
    });
  }

  async function handleResolvePending(
    confirmation: Confirmation,
    decision: "approved" | "rejected",
  ) {
    if (!task) return;
    const taskId = task.task.id;
    await act("处理确认", async () => {
      if (confirmation.kind === "export_review") {
        const result = await workbench.resolveExportRequest(taskId, confirmation.id, decision);
        if (result.artifact) {
          setExported({
            artifact: result.artifact,
            manifest: result.manifest ?? {},
            warnings: result.warnings,
          });
        }
      } else {
        await workbench.resolve(taskId, confirmation.id, decision);
      }
      await loadTask(taskId);
    });
  }

  async function handleActivateArtifact(artifact: Artifact) {
    if (!task) return;
    const taskId = task.task.id;
    await act("切换版本", async () => {
      await workbench.activateArtifact(taskId, artifact.id);
      await loadTaskAndPreview(taskId);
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
          templateFile={templateFile}
          thesisFile={thesisFile}
          busy={busy}
          error={error}
          notice={notice}
          onPickTemplate={setTemplateFile}
          onPickThesis={setThesisFile}
          onUpload={handleUpload}
          onNewTask={() => {
            window.localStorage.removeItem("tsw.lastTaskId");
            setTask(null);
            setMessages([]);
            setPreview(null);
            setAudit(null);
            setRelations(null);
            setExported(null);
            setExportPreviewData(null);
            setEdits([]);
            setManualItems([]);
          }}
        />
      </div>

      {task ? (
        <div className="grid min-h-0 flex-1 gap-4 lg:grid-cols-[220px_minmax(0,1fr)_420px]">
          <TaskSidebar
            task={task}
            onPreviewArtifact={(item) => void loadPreview(task.task.id, item.id)}
            onActivateArtifact={(item) => void handleActivateArtifact(item)}
            onOpenRules={() => setRulePackOpen(true)}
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
            templateFile={templateFile}
            thesisFile={thesisFile}
            fileKey={fileKey}
            busy={busy !== null}
            onPickTemplate={setTemplateFile}
            onPickThesis={setThesisFile}
            onUpload={handleUpload}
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

            <PendingConfirmations
              task={task}
              audit={audit}
              relations={relations}
              exported={exported}
              manualItems={manualItems}
              busy={busy}
              onAudit={handleAudit}
              onRelations={handleRelations}
              onRequestExport={handleRequestExport}
              onOpenExportPreview={handleOpenExportPreview}
              onResolvePending={(conf, dec) => void handleResolvePending(conf, dec)}
              onDecideManualItem={(item, status) => void handleDecideManualItem(item, status)}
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
