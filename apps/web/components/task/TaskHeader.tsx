"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import type { Task, TaskDetail } from "@/lib/types";
import { useTheme } from "@/lib/workspace/theme";
import type { WorkspaceStep } from "@/lib/workspace/workspaceStore";
import { FileField } from "../common/FileField";

export const WORKBENCH_STEPS: Array<{
  key: WorkspaceStep;
  index: string;
  title: string;
}> = [
  { key: "rules", index: "1", title: "选规范" },
  { key: "write", index: "2", title: "写论文" },
  { key: "audit", index: "3", title: "体检修复" },
  { key: "export", index: "4", title: "对比导出" },
];

const CHANGESET_BADGE_LABEL: Record<string, string> = {
  draft: "草稿",
  pending_review: "待批准",
  approved: "已批准",
  applied: "已应用",
  rejected: "已拒绝",
  stale: "已过期",
  superseded: "已替换",
};

export function TaskHeader({
  task,
  tasks,
  templateFile,
  thesisFile,
  fileKey,
  busy,
  step,
  pendingCount,
  changesetStatus,
  exportReady,
  drawerOpen,
  onPickTemplate,
  onPickThesis,
  onUpload,
  onNewTask,
  onCreateTask,
  onSwitchTask,
  onStepChange,
  onOpenRules,
  onOpenCommandPalette,
  onToggleDrawer,
  headerExtra,
}: {
  task: TaskDetail | null;
  tasks: Task[];
  templateFile: File | null;
  thesisFile: File | null;
  fileKey: number;
  busy: string | null;
  step: WorkspaceStep;
  pendingCount: number;
  changesetStatus: string | null;
  exportReady: boolean;
  drawerOpen: boolean;
  onPickTemplate: (file: File | null) => void;
  onPickThesis: (file: File | null) => void;
  onUpload: () => void;
  onNewTask: () => void;
  onCreateTask: () => void;
  onSwitchTask: (taskId: string) => void;
  onStepChange: (step: WorkspaceStep) => void;
  onOpenRules: () => void;
  onOpenCommandPalette?: () => void;
  onToggleDrawer: () => void;
  headerExtra?: ReactNode;
}) {
  const [uploadOpen, setUploadOpen] = useState(false);
  const [theme, toggleTheme] = useTheme();
  const navTrackRef = useRef<HTMLDivElement | null>(null);
  const [pill, setPill] = useState<{ left: number; width: number } | null>(null);

  // biome-ignore lint/correctness/useExhaustiveDependencies: step、任务与角标变化时需重新测量激活按钮位置
  useEffect(() => {
    const track = navTrackRef.current;
    if (!track) return;
    const measure = () => {
      const active = track.querySelector<HTMLElement>('[data-step-active="true"]');
      if (!active) {
        setPill(null);
        return;
      }
      setPill({ left: active.offsetLeft, width: active.offsetWidth });
    };
    measure();
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(measure) : null;
    observer?.observe(track);
    window.addEventListener("resize", measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener("resize", measure);
    };
  }, [step, task, pendingCount, changesetStatus, exportReady]);

  return (
    <>
      <header className="workbench-header glass-bar flex h-12 shrink-0 items-center gap-2 border-b border-line px-3">
        <div className="flex shrink-0 items-center gap-1.5">
          <span className="flex h-7 w-7 items-center justify-center rounded-md bg-slate-900 text-[11px] font-bold text-white">
            论
          </span>
          <span className="hidden text-[13px] font-semibold tracking-tight text-slate-900 sm:inline">
            论文工作台
          </span>
          {tasks.length > 0 ? (
            <select
              aria-label="切换历史任务"
              value={task?.task.id ?? ""}
              onChange={(event) => {
                if (event.target.value) onSwitchTask(event.target.value);
              }}
              className="ml-1 h-7 max-w-[190px] rounded-md border border-line bg-surface-2 px-1.5 text-[11px] text-ink-2 outline-none transition hover:border-line-strong focus:border-accent"
            >
              <option value="">切换历史任务…</option>
              {tasks.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.goal} · {item.status}
                </option>
              ))}
            </select>
          ) : null}
          {task ? (
            <button
              type="button"
              onClick={onNewTask}
              className="h-7 rounded-md border border-line px-2 text-[11px] text-ink-2 transition hover:bg-slate-50"
            >
              新建任务
            </button>
          ) : (
            <button
              type="button"
              data-testid="create-task"
              disabled={busy !== null}
              onClick={onCreateTask}
              className="h-7 rounded-md bg-slate-900 px-2.5 text-[11px] font-medium text-white transition hover:bg-slate-800 disabled:opacity-50"
            >
              创建任务
            </button>
          )}
        </div>

        <nav
          aria-label="工作台步骤"
          className="flex min-w-0 flex-1 items-center justify-center px-1"
        >
          <div
            ref={navTrackRef}
            className="relative flex max-w-full items-center gap-0.5 overflow-x-auto rounded-lg border border-line bg-slate-100 p-0.5 [scrollbar-width:none]"
          >
            <span
              aria-hidden="true"
              data-testid="step-indicator"
              className="pointer-events-none absolute bottom-0.5 left-0 top-0.5 rounded-md bg-white shadow-sm ring-1 ring-line transition-[transform,width,opacity] duration-300 ease-[cubic-bezier(0.22,1,0.36,1)]"
              style={{
                width: pill?.width ?? 0,
                transform: `translateX(${pill?.left ?? 0}px)`,
                opacity: pill ? 1 : 0,
              }}
            />
            {WORKBENCH_STEPS.map((item) => {
              const active = step === item.key;
              const badge =
                item.key === "rules" && pendingCount > 0
                  ? `${pendingCount} 条待确认`
                  : item.key === "audit" && changesetStatus
                    ? `变更集 · ${CHANGESET_BADGE_LABEL[changesetStatus] ?? "处理中"}`
                    : item.key === "export" && exportReady
                      ? "导出包可下载"
                      : null;
              return (
                <button
                  key={item.key}
                  type="button"
                  data-testid={`step-${item.key}`}
                  data-step-active={active ? "true" : "false"}
                  disabled={!task}
                  onClick={() => onStepChange(item.key)}
                  className={`relative z-10 flex h-7 shrink-0 items-center gap-1 rounded-md px-2 text-[11px] font-medium transition-colors duration-200 ${
                    active
                      ? "text-slate-900"
                      : "text-slate-500 hover:bg-white/70 hover:text-slate-800"
                  } disabled:cursor-not-allowed disabled:opacity-45`}
                >
                  <span>
                    {item.index} {item.title}
                  </span>
                  {badge ? (
                    <span className="max-w-[105px] truncate rounded-full bg-slate-900/5 px-1.5 py-0.5 text-[9px] font-normal text-slate-500">
                      {badge}
                    </span>
                  ) : null}
                </button>
              );
            })}
          </div>
        </nav>

        <div className="flex shrink-0 items-center gap-1.5">
          {task ? (
            <>
              <button
                type="button"
                data-testid="header-upload-toggle"
                onClick={() => setUploadOpen(true)}
                className="h-7 rounded-md border border-line px-2 text-[11px] text-ink-2 transition hover:bg-slate-50"
              >
                上传/替换文件
              </button>
              <button
                type="button"
                data-testid="header-open-rules"
                onClick={onOpenRules}
                className="h-7 rounded-md border border-line px-2 text-[11px] text-ink-2 transition hover:bg-slate-50"
                title="规则包快捷入口"
              >
                规则包
              </button>
            </>
          ) : null}
          {headerExtra}
          <button
            type="button"
            data-testid="command-palette-trigger"
            onClick={onOpenCommandPalette}
            disabled={!onOpenCommandPalette}
            aria-label="打开命令面板"
            title="命令面板（⌘K / Ctrl K）"
            className="flex h-7 items-center gap-1.5 rounded-md border border-line bg-surface-2 px-2 text-[11px] text-ink-2 transition hover:border-line-strong hover:bg-slate-50 disabled:opacity-40"
          >
            <span className="hidden lg:inline">命令</span>
            <kbd className="rounded border border-line bg-surface px-1.5 py-0.5 font-sans text-[10px] leading-none text-ink-3">
              ⌘K / Ctrl K
            </kbd>
          </button>
          <button
            type="button"
            data-testid="theme-toggle"
            data-theme-current={theme}
            onClick={() => toggleTheme()}
            aria-label="切换浅/深色主题"
            title={theme === "dark" ? "切换为浅色主题" : "切换为深色主题"}
            className="flex h-7 w-7 items-center justify-center rounded-md border border-line text-xs text-ink-2 transition hover:bg-slate-50"
          >
            <span aria-hidden="true">{theme === "dark" ? "☀" : "☾"}</span>
          </button>
          {task ? (
            <button
              type="button"
              data-testid="toggle-drawer"
              onClick={onToggleDrawer}
              aria-expanded={drawerOpen}
              title={drawerOpen ? "收起右侧抽屉" : "打开右侧抽屉：对话 Agent / 润色建议 / 修改提案"}
              className={`h-7 rounded-md border px-2 text-[11px] font-medium transition ${
                drawerOpen
                  ? "border-slate-900 bg-slate-900 text-white"
                  : "border-line text-ink-2 hover:bg-slate-50"
              }`}
            >
              AI 助手
            </button>
          ) : null}
        </div>
      </header>

      {task && uploadOpen ? (
        <div className="fixed inset-0 z-[65] flex items-center justify-center bg-slate-900/35 p-4 backdrop-blur-sm">
          <div
            role="dialog"
            aria-modal="true"
            aria-label="上传或替换文件"
            className="glass-panel w-full max-w-xl rounded-xl border p-4 shadow-2xl"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h2 className="text-sm font-semibold text-slate-900">上传 / 替换文件</h2>
                <p className="mt-1 text-[11px] leading-5 text-slate-500">
                  为当前任务补充或替换学校模板与论文原稿；既有版本会保留在左侧版本历史中。
                </p>
              </div>
              <button
                type="button"
                aria-label="关闭上传弹窗"
                onClick={() => setUploadOpen(false)}
                className="rounded-md px-1.5 py-0.5 text-xs text-slate-400 hover:bg-slate-100 hover:text-slate-600"
              >
                ✕
              </button>
            </div>
            <div className="mt-4 grid gap-3 sm:grid-cols-2">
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
            </div>
            <div className="mt-4 flex items-center justify-end gap-2 border-t border-slate-100 pt-3">
              <button
                type="button"
                onClick={() => setUploadOpen(false)}
                className="rounded-md border border-line px-3 py-1.5 text-xs text-ink-2 hover:bg-slate-50"
              >
                取消
              </button>
              <button
                type="button"
                disabled={busy !== null}
                onClick={() => {
                  onUpload();
                  setUploadOpen(false);
                }}
                className="rounded-md bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                {busy === "上传文件" ? "上传并解析中…" : "上传并解析"}
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </>
  );
}
