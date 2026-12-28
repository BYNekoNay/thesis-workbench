import type { ReactNode } from "react";
import type { HealthReport, Task, TaskDetail } from "@/lib/types";
import { apiBaseUrl } from "@/lib/workbench";
import { FileField } from "../common/FileField";

export function TaskHeader({
  health,
  task,
  tasks,
  templateFile,
  thesisFile,
  fileKey,
  busy,
  error,
  notice,
  onPickTemplate,
  onPickThesis,
  onUpload,
  onNewTask,
  onCreateTask,
  onSwitchTask,
  headerExtra,
}: {
  health: HealthReport | null;
  task: TaskDetail | null;
  tasks: Task[];
  templateFile: File | null;
  thesisFile: File | null;
  fileKey: number;
  busy: string | null;
  error: string | null;
  notice: string | null;
  onPickTemplate: (file: File | null) => void;
  onPickThesis: (file: File | null) => void;
  onUpload: () => void;
  onNewTask: () => void;
  onCreateTask: () => void;
  onSwitchTask: (taskId: string) => void;
  headerExtra?: ReactNode;
}) {
  return (
    <>
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-xs font-medium uppercase tracking-wide text-slate-500">
            论文规范工作台
          </p>
          <h1 className="mt-1 text-2xl font-semibold tracking-tight text-slate-900">
            上传论文，直接对话
          </h1>
          <p className="mt-1 text-sm text-slate-600">
            后端 {apiBaseUrl()}；AI 自己调用工具查证，需要外发或写文件时会停下来等你授权。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-sm">
          {headerExtra}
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
          {task ? (
            <button
              type="button"
              onClick={onNewTask}
              className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
            >
              新建任务
            </button>
          ) : (
            <button
              type="button"
              data-testid="create-task"
              disabled={busy !== null}
              onClick={onCreateTask}
              className="rounded bg-slate-900 px-2 py-1 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              创建任务
            </button>
          )}
          {tasks.length > 0 ? (
            <select
              aria-label="切换历史任务"
              value={task?.task.id ?? ""}
              onChange={(event) => {
                if (event.target.value) onSwitchTask(event.target.value);
              }}
              className="max-w-[220px] rounded border border-slate-300 px-2 py-1 text-xs text-slate-700"
            >
              <option value="">切换历史任务…</option>
              {tasks.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.goal} · {item.status}
                </option>
              ))}
            </select>
          ) : null}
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

      <section className="rounded-xl border border-slate-200 bg-white px-4 py-3 shadow-sm">
        <div className="flex flex-wrap items-end gap-3">
          <FileField
            key={`template-${fileKey}`}
            label="学校模板（.docx）"
            accept=".docx"
            file={templateFile}
            onPick={onPickTemplate}
          />
          <FileField
            key={`thesis-${fileKey}`}
            label="论文原稿（.docx / .pdf）"
            accept=".docx,.pdf"
            file={thesisFile}
            inputId="thesis-file-input"
            onPick={onPickThesis}
          />
          <button
            type="button"
            disabled={busy !== null}
            onClick={onUpload}
            className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {busy === "上传文件" ? "上传并解析中…" : "上传并解析"}
          </button>
          <p className="min-w-0 flex-1 truncate text-[11px] text-slate-500">
            {task ? `当前任务：${task.task.goal}` : "还没有任务：选好文件点上传，会自动创建一个。"}
          </p>
        </div>
      </section>
    </>
  );
}
