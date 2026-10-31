"use client";

import { type ReactNode, useCallback, useEffect, useState } from "react";

import {
  type ApplyResult,
  type Artifact,
  type AuditReport,
  apiBaseUrl,
  type Confirmation,
  type DiffSegment,
  type ExportBundle,
  fileUrl,
  type HealthReport,
  type RelationsReport,
  type Suggestion,
  type SuggestionList,
  type TaskDetail,
  type TimelineEvent,
  workbench,
} from "@/lib/workbench";

const TASK_STATUS: Record<string, string> = {
  created: "已创建",
  collecting: "收集材料",
  planned: "已计划",
  running: "执行中",
  awaiting_confirmation: "等待确认",
  paused: "已暂停",
  completed: "已完成",
  failed: "失败",
};

const STEP_STATUS: Record<string, string> = {
  pending: "待执行",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
};

const SUGGESTION_STATUS: Record<string, string> = {
  pending: "待决定",
  needs_review: "需人工复核",
  accepted: "已接受",
  rejected: "已拒绝",
};

type Tone = "slate" | "blue" | "green" | "amber" | "red";

const TONE_CLASS: Record<Tone, string> = {
  slate: "bg-slate-100 text-slate-700",
  blue: "bg-sky-100 text-sky-700",
  green: "bg-emerald-100 text-emerald-700",
  amber: "bg-amber-100 text-amber-800",
  red: "bg-rose-100 text-rose-700",
};

function Pill({ tone = "slate", children }: { tone?: Tone; children: ReactNode }) {
  return (
    <span
      className={`inline-flex rounded-full px-2 py-0.5 text-xs font-medium ${TONE_CLASS[tone]}`}
    >
      {children}
    </span>
  );
}

function taskTone(status: string): Tone {
  if (status === "completed") return "green";
  if (status === "failed") return "red";
  if (status === "paused") return "amber";
  if (status === "awaiting_confirmation") return "blue";
  return "slate";
}

function suggestionTone(status: string): Tone {
  if (status === "accepted") return "green";
  if (status === "rejected") return "red";
  if (status === "needs_review") return "amber";
  return "blue";
}

function severityTone(severity: string): Tone {
  if (severity === "P0" || severity === "P1") return "red";
  if (severity === "P2") return "amber";
  return "slate";
}

function DiffText({ segments }: { segments: DiffSegment[] }) {
  return (
    <p className="text-sm leading-7 text-slate-700">
      {segments.map((segment, index) => {
        const key = `${segment.op}-${index}`;
        if (segment.op === "insert") {
          return (
            <ins key={key} className="rounded bg-emerald-50 px-0.5 text-emerald-800 no-underline">
              {segment.text}
            </ins>
          );
        }
        if (segment.op === "delete") {
          return (
            <del key={key} className="rounded bg-rose-50 px-0.5 text-rose-700">
              {segment.text}
            </del>
          );
        }
        return <span key={key}>{segment.text}</span>;
      })}
    </p>
  );
}

function ArtifactRow({ artifact }: { artifact: Artifact }) {
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 py-2">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium text-slate-800">{artifact.name}</p>
        <p className="text-xs text-slate-500">
          {artifact.kind} · {artifact.origin} · {artifact.sha256.slice(0, 12)} ·{" "}
          {artifact.size_bytes} B{artifact.role ? ` · 角色 ${artifact.role}` : ""}
        </p>
      </div>
      {artifact.download_path ? (
        <a
          className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
          href={fileUrl(artifact.download_path)}
        >
          下载
        </a>
      ) : null}
    </li>
  );
}

function ConfirmationCard({
  confirmation,
  busy,
  onResolve,
}: {
  confirmation: Confirmation;
  busy: boolean;
  onResolve: (decision: "approved" | "rejected") => void;
}) {
  return (
    <section className="rounded-xl border border-sky-200 bg-sky-50/60 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="text-base font-semibold text-slate-900">{confirmation.title}</h2>
          <p className="mt-1 text-sm text-slate-600">{confirmation.summary}</p>
        </div>
        <Pill tone="blue">{confirmation.kind}</Pill>
      </div>
      {confirmation.items.length > 0 ? (
        <ul className="mt-3 max-h-64 space-y-2 overflow-auto rounded-lg border border-sky-100 bg-white p-3">
          {confirmation.items.map((item, index) => (
            <li key={item.id ?? `item-${index}`} className="text-sm">
              <span className="font-medium text-slate-800">{item.label ?? item.id ?? "条目"}</span>
              {item.risk ? (
                <span className="ml-2 text-xs text-slate-500">风险 {item.risk}</span>
              ) : null}
              <p className="text-slate-600">{item.detail}</p>
            </li>
          ))}
        </ul>
      ) : null}
      <div className="mt-4 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onResolve("approved")}
          className="rounded-lg bg-sky-600 px-4 py-2 text-sm font-medium text-white hover:bg-sky-700 disabled:opacity-50"
        >
          批准
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onResolve("rejected")}
          className="rounded-lg border border-rose-300 bg-white px-4 py-2 text-sm font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-50"
        >
          拒绝
        </button>
      </div>
    </section>
  );
}

function SuggestionCard({
  suggestion,
  busy,
  onDecide,
}: {
  suggestion: Suggestion;
  busy: boolean;
  onDecide: (suggestionId: string, decision: "accepted" | "rejected") => void;
}) {
  const canAccept = suggestion.status === "pending";
  const canReject = suggestion.status === "pending" || suggestion.status === "needs_review";
  return (
    <li className="rounded-lg border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center gap-2">
        <Pill tone={suggestionTone(suggestion.status)}>
          {SUGGESTION_STATUS[suggestion.status] ?? suggestion.status}
        </Pill>
        <span className="text-xs text-slate-500">{suggestion.locator}</span>
        <span className="text-xs text-slate-500">风险 {suggestion.risk}</span>
        {suggestion.model_provider ? (
          <span className="text-xs text-slate-400">
            {suggestion.model_provider}/{suggestion.model_name}
          </span>
        ) : null}
      </div>
      <p className="mt-2 text-xs text-slate-500">原文</p>
      <p className="text-sm text-slate-600">{suggestion.original}</p>
      <p className="mt-2 text-xs text-slate-500">建议（绿色新增 / 红色删除）</p>
      <DiffText segments={suggestion.diff} />
      <p className="mt-2 text-sm text-slate-600">理由：{suggestion.reason}</p>
      {suggestion.violations.length > 0 ? (
        <p className="mt-2 rounded bg-amber-50 px-2 py-1 text-xs text-amber-800">
          保护项违规：{suggestion.violations.join("、")}
        </p>
      ) : null}
      <div className="mt-3 flex gap-2">
        <button
          type="button"
          disabled={busy || !canAccept}
          onClick={() => onDecide(suggestion.id, "accepted")}
          className="rounded border border-emerald-300 px-3 py-1 text-xs font-medium text-emerald-700 hover:bg-emerald-50 disabled:opacity-40"
        >
          接受
        </button>
        <button
          type="button"
          disabled={busy || !canReject}
          onClick={() => onDecide(suggestion.id, "rejected")}
          className="rounded border border-rose-300 px-3 py-1 text-xs font-medium text-rose-700 hover:bg-rose-50 disabled:opacity-40"
        >
          拒绝
        </button>
      </div>
    </li>
  );
}

export default function Page() {
  const [health, setHealth] = useState<HealthReport | null>(null);
  const [goal, setGoal] = useState("按学校模板检查并润色我的论文");
  const [contentReview, setContentReview] = useState(true);
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [suggestions, setSuggestions] = useState<SuggestionList | null>(null);
  const [events, setEvents] = useState<TimelineEvent[]>([]);
  const [audit, setAudit] = useState<AuditReport | null>(null);
  const [relations, setRelations] = useState<RelationsReport | null>(null);
  const [applied, setApplied] = useState<ApplyResult | null>(null);
  const [exported, setExported] = useState<ExportBundle | null>(null);
  const [templateFile, setTemplateFile] = useState<File | null>(null);
  const [thesisFile, setThesisFile] = useState<File | null>(null);
  const [fileKey, setFileKey] = useState(0);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadTask = useCallback(async (taskId: string) => {
    const [detail, suggestionList, timeline] = await Promise.all([
      workbench.task(taskId),
      workbench.suggestions(taskId),
      workbench.timeline(taskId),
    ]);
    setTask(detail);
    setSuggestions(suggestionList);
    setEvents(timeline.events);
  }, []);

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
        await loadTask(savedId);
      } catch {
        window.localStorage.removeItem("tsw.lastTaskId");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadTask]);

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

  async function handleCreate() {
    const trimmed = goal.trim();
    if (!trimmed) {
      setError("请先填写任务目标");
      return;
    }
    await act("创建任务", async () => {
      const created = await workbench.createTask(trimmed, contentReview);
      window.localStorage.setItem("tsw.lastTaskId", created.task.id);
      setTask(created);
      setSuggestions({ task_id: created.task.id, suggestions: [], counts: {} });
      setEvents([]);
      setAudit(null);
      setRelations(null);
      setApplied(null);
      setExported(null);
      setNotice("任务已创建。请上传模板/论文后再批准计划。");
    });
  }

  async function handleUpload() {
    if (!task) return;
    if (!templateFile && !thesisFile) {
      setError("请选择要上传的模板或论文文件");
      return;
    }
    const taskId = task.task.id;
    await act("上传文件", async () => {
      if (templateFile) await workbench.upload(taskId, templateFile, "template");
      if (thesisFile) await workbench.upload(taskId, thesisFile, "thesis");
      setTemplateFile(null);
      setThesisFile(null);
      setFileKey((value) => value + 1);
      await loadTask(taskId);
      setNotice("文件已上传；如果角色不对，可以在任务产物里核对。");
    });
  }

  async function handleResolve(decision: "approved" | "rejected") {
    if (!task?.pending_confirmation) return;
    const confirmationId = task.pending_confirmation.id;
    const note =
      decision === "rejected" ? (window.prompt("拒绝原因（可选）") ?? undefined) : undefined;
    await act(decision === "approved" ? "批准确认" : "拒绝确认", async () => {
      await workbench.resolve(task.task.id, confirmationId, decision, note);
      await loadTask(task.task.id);
    });
  }

  async function handleRun() {
    if (!task) return;
    await act("推进任务", async () => {
      await workbench.run(task.task.id);
      await loadTask(task.task.id);
    });
  }

  async function handlePause() {
    if (!task) return;
    await act("暂停任务", async () => {
      await workbench.pause(task.task.id);
      await loadTask(task.task.id);
    });
  }

  async function handleAudit() {
    if (!task) return;
    await act("读取审计", async () => setAudit(await workbench.audit(task.task.id)));
  }

  async function handleRelations() {
    if (!task) return;
    await act("关系检查", async () => setRelations(await workbench.relations(task.task.id)));
  }

  async function handleGenerate() {
    if (!task) return;
    await act("生成润色建议", async () => {
      const result = await workbench.generateSuggestions(task.task.id);
      setNotice(
        result.degraded
          ? "模型降级返回，建议需人工复核。"
          : `已生成 ${result.suggestions.length} 条建议（${result.needs_review} 条需复核）。`,
      );
      await loadTask(task.task.id);
    });
  }

  async function handleDecide(suggestionId: string, decision: "accepted" | "rejected") {
    if (!task) return;
    await act("更新建议", async () => {
      await workbench.decide(suggestionId, decision);
      await loadTask(task.task.id);
    });
  }

  async function handleApply() {
    if (!task) return;
    await act("应用建议", async () => {
      const result = await workbench.apply(task.task.id);
      setApplied(result);
      setNotice(result.reused ? "复用了同一份派生稿。" : `已生成派生稿：${result.artifact.name}`);
      await loadTask(task.task.id);
    });
  }

  async function handleExport() {
    if (!task) return;
    await act("导出打包", async () => {
      const result = await workbench.exportBundle(task.task.id);
      setExported(result);
      setNotice(`已生成导出包：${result.artifact.name}`);
      await loadTask(task.task.id);
    });
  }

  const pending = task?.pending_confirmation ?? null;
  const canRun = task
    ? ["paused", "planned", "collecting", "created"].includes(task.task.status)
    : false;
  const recentEvents = [...events].reverse().slice(0, 12);
  const accepted = suggestions?.counts.accepted ?? 0;

  return (
    <main className="mx-auto flex min-h-screen max-w-6xl flex-col gap-6 px-4 py-8 sm:px-6">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
            论文规范工作台
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-slate-900">
            最小闭环：上传 → 确认 → 审计 → 润色 → 导出
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            后端 {apiBaseUrl()}；所有写操作都经过确认节点，原稿只读。
          </p>
        </div>
        <div className="flex items-center gap-2 text-sm">
          <span
            className={`h-2.5 w-2.5 rounded-full ${
              health?.status === "ok"
                ? "bg-emerald-500"
                : health?.status === "degraded"
                  ? "bg-amber-500"
                  : "bg-rose-500"
            }`}
          />
          <span className="text-slate-600">
            {health ? `API ${health.status} · ${health.version}` : "API 未连接"}
          </span>
        </div>
      </header>

      {error ? (
        <div className="rounded-lg border border-rose-200 bg-rose-50 px-4 py-3 text-sm text-rose-700">
          {error}
        </div>
      ) : null}
      {notice ? (
        <div className="rounded-lg border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-700">
          {notice}
        </div>
      ) : null}

      {!task ? (
        <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
          <h2 className="text-lg font-semibold text-slate-900">创建任务</h2>
          <p className="mt-1 text-sm text-slate-600">
            创建后先上传模板与论文，再按确认卡片一步步推进。没有模板也可以只做结构检查与润色。
          </p>
          <label className="mt-4 block text-sm font-medium text-slate-700" htmlFor="goal">
            任务目标
          </label>
          <input
            id="goal"
            value={goal}
            onChange={(event) => setGoal(event.target.value)}
            className="mt-1 w-full rounded-lg border border-slate-300 px-3 py-2 text-sm outline-none focus:border-sky-500"
          />
          <label className="mt-3 flex items-center gap-2 text-sm text-slate-700">
            <input
              type="checkbox"
              checked={contentReview}
              onChange={(event) => setContentReview(event.target.checked)}
            />
            把段落润色纳入步骤流（会先确认发送范围，再调用模型）
          </label>
          <button
            type="button"
            disabled={busy !== null}
            onClick={handleCreate}
            className="mt-4 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {busy === "创建任务" ? "创建中…" : "创建任务"}
          </button>
        </section>
      ) : (
        <>
          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <Pill tone={taskTone(task.task.status)}>
                    {TASK_STATUS[task.task.status] ?? task.task.status}
                  </Pill>
                  {task.task.content_review ? <Pill tone="blue">含润色</Pill> : null}
                  <span className="text-xs text-slate-400">{task.task.id}</span>
                </div>
                <p className="mt-2 text-sm text-slate-700">{task.task.goal}</p>
                {task.task.pause_reason ? (
                  <p className="text-xs text-amber-700">暂停原因：{task.task.pause_reason}</p>
                ) : null}
                {task.task.failure_reason ? (
                  <p className="text-xs text-rose-700">失败原因：{task.task.failure_reason}</p>
                ) : null}
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={busy !== null}
                  onClick={() => void act("刷新", () => loadTask(task.task.id))}
                  className="rounded border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  刷新
                </button>
                <button
                  type="button"
                  disabled={busy !== null || !canRun}
                  onClick={handleRun}
                  className="rounded border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                >
                  推进
                </button>
                <button
                  type="button"
                  disabled={busy !== null || task.task.status === "completed"}
                  onClick={handlePause}
                  className="rounded border border-amber-300 px-3 py-1.5 text-sm text-amber-800 hover:bg-amber-50 disabled:opacity-40"
                >
                  暂停
                </button>
              </div>
            </div>
          </section>

          <section className="grid gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <h2 className="text-base font-semibold text-slate-900">上传文档</h2>
              <p className="mt-1 text-xs text-slate-500">
                先上传再批准计划；角色会决定规则提取与审计来源。
              </p>
              <div className="mt-3 grid gap-3 sm:grid-cols-2">
                <label className="text-sm text-slate-700">
                  学校模板（可选）
                  <input
                    key={`template-${fileKey}`}
                    type="file"
                    accept=".docx"
                    onChange={(event) => setTemplateFile(event.target.files?.[0] ?? null)}
                    className="mt-1 block w-full text-xs text-slate-600"
                  />
                </label>
                <label className="text-sm text-slate-700">
                  论文原稿（可选）
                  <input
                    key={`thesis-${fileKey}`}
                    type="file"
                    accept=".docx,.pdf"
                    onChange={(event) => setThesisFile(event.target.files?.[0] ?? null)}
                    className="mt-1 block w-full text-xs text-slate-600"
                  />
                </label>
              </div>
              <button
                type="button"
                disabled={busy !== null}
                onClick={handleUpload}
                className="mt-3 rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {busy === "上传文件" ? "上传中…" : "上传"}
              </button>
            </div>

            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <h2 className="text-base font-semibold text-slate-900">步骤</h2>
              <ol className="mt-3 space-y-2">
                {task.steps.map((step) => (
                  <li key={step.id} className="flex items-center justify-between gap-2 text-sm">
                    <span className="text-slate-700">
                      {step.seq}. {step.name}
                    </span>
                    <Pill
                      tone={
                        step.status === "completed"
                          ? "green"
                          : step.status === "failed"
                            ? "red"
                            : step.status === "running"
                              ? "blue"
                              : "slate"
                      }
                    >
                      {STEP_STATUS[step.status] ?? step.status}
                    </Pill>
                  </li>
                ))}
              </ol>
            </div>
          </section>

          {pending ? (
            <ConfirmationCard
              confirmation={pending}
              busy={busy !== null}
              onResolve={(decision) => void handleResolve(decision)}
            />
          ) : null}

          <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
            <h2 className="text-base font-semibold text-slate-900">检查与建议</h2>
            <p className="mt-1 text-xs text-slate-500">
              审计读取已确认规则包的报告；关系检查只读；生成建议会调用模型（默认 mock 离线）。
            </p>
            <div className="mt-3 flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy !== null}
                onClick={handleAudit}
                className="rounded border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                读取审计报告
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={handleRelations}
                className="rounded border border-slate-300 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                图表/引用关系
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={handleGenerate}
                className="rounded border border-sky-300 px-3 py-1.5 text-sm text-sky-700 hover:bg-sky-50 disabled:opacity-50"
              >
                {busy === "生成润色建议" ? "生成中…" : "生成润色建议"}
              </button>
              <button
                type="button"
                disabled={busy !== null || accepted === 0}
                onClick={handleApply}
                className="rounded border border-emerald-300 px-3 py-1.5 text-sm text-emerald-700 hover:bg-emerald-50 disabled:opacity-40"
              >
                应用已接受建议（{accepted}）
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={handleExport}
                className="rounded bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {busy === "导出打包" ? "打包中…" : "导出 ZIP"}
              </button>
            </div>

            {audit ? (
              <div className="mt-4 rounded-lg border border-slate-200 p-3">
                <h3 className="text-sm font-semibold text-slate-800">
                  审计结果：P0 {audit.counts.P0 ?? 0} / P1 {audit.counts.P1 ?? 0} / P2{" "}
                  {audit.counts.P2 ?? 0} / P3 {audit.counts.P3 ?? 0}
                </h3>
                {audit.findings.length === 0 ? (
                  <p className="mt-1 text-sm text-emerald-700">未发现问题。</p>
                ) : (
                  <ul className="mt-2 max-h-64 space-y-2 overflow-auto">
                    {audit.findings.slice(0, 20).map((finding) => (
                      <li key={finding.id} className="text-sm">
                        <Pill tone={severityTone(finding.severity)}>{finding.severity}</Pill>
                        <span className="ml-2 font-mono text-xs text-slate-500">
                          {finding.rule_path}
                        </span>
                        <p className="text-slate-700">{finding.message}</p>
                        <p className="text-xs text-slate-400">{finding.locator}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ) : null}

            {relations ? (
              <div className="mt-4 rounded-lg border border-slate-200 p-3">
                <h3 className="text-sm font-semibold text-slate-800">
                  关系检查：图 {relations.counts.figures ?? 0} / 表 {relations.counts.tables ?? 0} /
                  公式 {relations.counts.equations ?? 0} / 题注 {relations.counts.captions ?? 0}
                </h3>
                {relations.issues.length === 0 ? (
                  <p className="mt-1 text-sm text-emerald-700">未发现问题。</p>
                ) : (
                  <ul className="mt-2 max-h-64 space-y-2 overflow-auto">
                    {relations.issues.slice(0, 20).map((issue) => (
                      <li
                        key={`${issue.code}-${issue.locator}-${issue.message}`}
                        className="text-sm"
                      >
                        <Pill tone={severityTone(issue.severity)}>{issue.severity}</Pill>
                        <span className="ml-2 font-mono text-xs text-slate-500">{issue.code}</span>
                        <p className="text-slate-700">{issue.message}</p>
                        <p className="text-xs text-slate-400">{issue.locator}</p>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            ) : null}
          </section>

          {suggestions && suggestions.suggestions.length > 0 ? (
            <section className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-base font-semibold text-slate-900">润色建议</h2>
                <div className="flex gap-2 text-xs text-slate-500">
                  <span>待决定 {suggestions.counts.pending ?? 0}</span>
                  <span>需复核 {suggestions.counts.needs_review ?? 0}</span>
                  <span>已接受 {suggestions.counts.accepted ?? 0}</span>
                  <span>已拒绝 {suggestions.counts.rejected ?? 0}</span>
                </div>
              </div>
              <ul className="mt-3 space-y-3">
                {suggestions.suggestions.map((suggestion) => (
                  <SuggestionCard
                    key={suggestion.id}
                    suggestion={suggestion}
                    busy={busy !== null}
                    onDecide={(id, decision) => void handleDecide(id, decision)}
                  />
                ))}
              </ul>
            </section>
          ) : null}

          {applied ? (
            <section className="rounded-xl border border-emerald-200 bg-emerald-50 p-5">
              <h2 className="text-base font-semibold text-emerald-900">已生成派生稿</h2>
              <p className="mt-1 text-sm text-emerald-800">
                {applied.artifact.name} · {applied.changes.length} 条变更
                {applied.reused ? "（复用已有副本）" : ""}
              </p>
              {applied.artifact.download_path ? (
                <a
                  className="mt-2 inline-block rounded border border-emerald-400 px-3 py-1.5 text-sm text-emerald-800 hover:bg-emerald-100"
                  href={fileUrl(applied.artifact.download_path)}
                >
                  下载派生 DOCX
                </a>
              ) : null}
            </section>
          ) : null}

          {exported ? (
            <section className="rounded-xl border border-slate-300 bg-white p-5">
              <h2 className="text-base font-semibold text-slate-900">导出包</h2>
              <p className="mt-1 text-sm text-slate-600">{exported.artifact.name}</p>
              {exported.artifact.download_path ? (
                <a
                  className="mt-2 inline-block rounded bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800"
                  href={fileUrl(exported.artifact.download_path)}
                >
                  下载 ZIP
                </a>
              ) : null}
              {exported.warnings.length > 0 ? (
                <ul className="mt-2 list-disc pl-5 text-xs text-amber-700">
                  {exported.warnings.map((warning) => (
                    <li key={warning}>{warning}</li>
                  ))}
                </ul>
              ) : null}
            </section>
          ) : null}

          <section className="grid gap-4 lg:grid-cols-2">
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <h2 className="text-base font-semibold text-slate-900">产物</h2>
              <ul className="mt-2 divide-y divide-slate-100">
                {task.artifacts.map((artifact) => (
                  <ArtifactRow key={artifact.id} artifact={artifact} />
                ))}
              </ul>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-5 shadow-sm">
              <h2 className="text-base font-semibold text-slate-900">最近事件</h2>
              <ol className="mt-2 space-y-1 text-xs text-slate-600">
                {recentEvents.map((event) => (
                  <li key={event.id} className="flex justify-between gap-2">
                    <span className="font-mono">{event.type}</span>
                    <span className="text-slate-400">
                      {new Date(event.occurred_at).toLocaleString("zh-CN")}
                    </span>
                  </li>
                ))}
              </ol>
            </div>
          </section>
        </>
      )}
    </main>
  );
}
