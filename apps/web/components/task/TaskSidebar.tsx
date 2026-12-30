"use client";

import { useMemo } from "react";
import { openArtifactDownload } from "@/lib/access";
import type { Artifact, PreviewDocument, Task, TaskDetail } from "@/lib/types";
import { fileUrl } from "@/lib/workbench";
import { artifactKindLabel, displayArtifactName, locatorLabel } from "@/lib/workspace/display";
import { versionArtifactsOf } from "@/lib/workspace/selectors";
import { Pill, TASK_STATUS, taskTone } from "../common/Pill";

export type PreviewOutlineEntry = {
  locator: string;
  text: string;
  level: number;
};

export function extractPreviewOutline(preview: PreviewDocument | null): PreviewOutlineEntry[] {
  if (!preview) return [];
  const entries: PreviewOutlineEntry[] = [];
  for (const block of preview.blocks) {
    if (block.kind !== "heading" || !block.locator) continue;
    const text = (block.text ?? "").trim();
    if (!text) continue;
    entries.push({
      locator: block.locator,
      text,
      level: Math.max(1, Math.min(block.level ?? 1, 4)),
    });
  }
  return entries;
}

function artifactMetaTitle(artifact: Artifact): string {
  return `${artifact.name} · ${artifact.kind} · ${artifact.origin} · sha256 ${artifact.sha256} · ${artifact.size_bytes} B${
    artifact.role ? ` · 角色 ${artifact.role}` : ""
  }`;
}

function isPreviewable(artifact: Artifact): boolean {
  return (artifact.filename ?? artifact.name ?? "").toLowerCase().endsWith(".docx");
}

function VersionRow({
  artifact,
  active,
  activatable,
  onPreviewArtifact,
  onActivateArtifact,
}: {
  artifact: Artifact;
  active: boolean;
  activatable: boolean;
  onPreviewArtifact: (artifact: Artifact) => void;
  onActivateArtifact: (artifact: Artifact) => void;
}) {
  const previewable = isPreviewable(artifact);
  return (
    <li
      title={artifactMetaTitle(artifact)}
      className={`rounded-md border px-2 py-1.5 ${
        active ? "border-emerald-200 bg-emerald-50/60" : "border-slate-200 bg-white"
      }`}
    >
      <div className="flex items-center justify-between gap-1.5">
        <span className="min-w-0 truncate text-[11px] font-medium text-slate-800">
          {artifactKindLabel(artifact.kind)}
          {activatable ? "" : " · 只读"}
        </span>
        {active ? <Pill tone="green">当前</Pill> : null}
      </div>
      <p className="mt-0.5 truncate text-[10px] text-slate-400">
        {displayArtifactName(artifact.name)}
      </p>
      <div className="mt-1 flex flex-wrap items-center gap-1">
        <button
          type="button"
          disabled={!previewable}
          title={previewable ? "在线预览此版本" : "仅支持 DOCX 版本在线预览，PDF 请下载后查看"}
          onClick={() => onPreviewArtifact(artifact)}
          className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
        >
          预览
        </button>
        {activatable && !active ? (
          <button
            type="button"
            onClick={() => onActivateArtifact(artifact)}
            className="rounded border border-emerald-300 px-1.5 py-0.5 text-[10px] text-emerald-700 hover:bg-emerald-50"
          >
            回到此版本
          </button>
        ) : null}
        {artifact.download_path ? (
          <a
            className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-50"
            href={fileUrl(artifact.download_path)}
            onClick={(event) => {
              event.preventDefault();
              void openArtifactDownload(artifact.id, artifact.download_path);
            }}
          >
            下载
          </a>
        ) : null}
      </div>
    </li>
  );
}

export function TaskSidebar({
  task,
  tasks,
  preview,
  collapsed,
  width,
  onToggleCollapsed,
  onSwitchTask,
  onPreviewArtifact,
  onActivateArtifact,
  onFocusLocator,
  onOpenRules,
  onPauseTask,
  onResumeTask,
}: {
  task: TaskDetail | null;
  tasks: Task[];
  preview: PreviewDocument | null;
  collapsed: boolean;
  width?: number;
  onToggleCollapsed: () => void;
  onSwitchTask: (taskId: string) => void;
  onPreviewArtifact: (artifact: Artifact) => void;
  onActivateArtifact: (artifact: Artifact) => void;
  onFocusLocator: (locator: string) => void;
  onOpenRules?: () => void;
  onPauseTask?: () => void;
  onResumeTask?: () => void;
}) {
  const versionRows = useMemo(() => {
    if (!task) return [];
    const versions = versionArtifactsOf(task).map((artifact) => ({
      artifact,
      activatable: true,
    }));
    const redlines = task.artifacts
      .filter(
        (item) =>
          item.kind === "redline_docx" && Boolean(item.download_path) && item.origin !== "inline",
      )
      .map((artifact) => ({ artifact, activatable: false }));
    return [...versions, ...redlines];
  }, [task]);
  const outline = useMemo(() => extractPreviewOutline(preview), [preview]);
  const history = useMemo(() => tasks.slice(0, 12), [tasks]);

  return (
    <aside
      data-testid="workbench-sidebar"
      data-collapsed={collapsed ? "true" : "false"}
      style={!collapsed && width ? { width } : undefined}
      className={`flex h-full min-h-0 shrink-0 flex-col overflow-hidden border-r border-line bg-surface transition-[width] duration-150 ${
        collapsed ? "w-11" : "w-60"
      }`}
    >
      {collapsed ? (
        <div className="flex h-full flex-col items-center gap-2 py-2">
          <button
            type="button"
            aria-label="展开工作台边栏"
            aria-expanded={false}
            onClick={onToggleCollapsed}
            className="flex h-7 w-7 items-center justify-center rounded-md border border-slate-200 text-xs text-slate-500 hover:bg-slate-50 hover:text-slate-800"
          >
            »
          </button>
          <span className="mt-2 text-[10px] font-medium tracking-[0.22em] text-slate-400 [writing-mode:vertical-rl]">
            工作台
          </span>
        </div>
      ) : (
        <>
          <div className="flex h-9 shrink-0 items-center justify-between border-b border-slate-100 px-2.5">
            <span className="text-[10px] font-semibold uppercase tracking-[0.14em] text-slate-400">
              工作台
            </span>
            <button
              type="button"
              aria-label="收起工作台边栏"
              aria-expanded={true}
              onClick={onToggleCollapsed}
              className="flex h-6 w-6 items-center justify-center rounded-md text-xs text-slate-400 hover:bg-slate-100 hover:text-slate-700"
            >
              «
            </button>
          </div>

          <div className="min-h-0 flex-1 space-y-4 overflow-y-auto px-2.5 py-3">
            {task ? (
              <>
                <section className="space-y-1.5">
                  <div className="flex items-center justify-between gap-1.5">
                    <span className="text-[10px] font-semibold uppercase tracking-wide text-slate-400">
                      任务
                    </span>
                    <Pill tone={taskTone(task.task.status)}>
                      {TASK_STATUS[task.task.status] ?? task.task.status}
                    </Pill>
                  </div>
                  <p
                    className="truncate text-[11px] font-medium text-slate-700"
                    title={task.task.goal}
                  >
                    {task.task.goal}
                  </p>
                  <div className="flex flex-wrap items-center gap-1">
                    {task.task.content_review ? <Pill tone="blue">含润色</Pill> : null}
                    {task.task.status === "paused" && onResumeTask ? (
                      <button
                        type="button"
                        onClick={onResumeTask}
                        className="rounded border border-emerald-300 px-1.5 py-0.5 text-[10px] text-emerald-700 hover:bg-emerald-50"
                      >
                        继续任务
                      </button>
                    ) : task.task.status === "running" && onPauseTask ? (
                      <button
                        type="button"
                        onClick={onPauseTask}
                        className="rounded border border-amber-300 px-1.5 py-0.5 text-[10px] text-amber-700 hover:bg-amber-50"
                      >
                        暂停任务
                      </button>
                    ) : null}
                    {onOpenRules ? (
                      <button
                        type="button"
                        onClick={onOpenRules}
                        className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-50"
                      >
                        规则包
                      </button>
                    ) : null}
                  </div>
                </section>

                <section className="border-t border-slate-100 pt-3">
                  <div className="flex items-center justify-between gap-2">
                    <h2 className="text-[11px] font-semibold text-slate-700">文档版本切换</h2>
                    <span className="text-[10px] text-slate-400">{versionRows.length}</span>
                  </div>
                  {versionRows.length > 0 ? (
                    <ul className="mt-1.5 space-y-1.5">
                      {versionRows.map(({ artifact, activatable }) => (
                        <VersionRow
                          key={artifact.id}
                          artifact={artifact}
                          active={artifact.id === task.task.active_artifact_id}
                          activatable={activatable}
                          onPreviewArtifact={onPreviewArtifact}
                          onActivateArtifact={onActivateArtifact}
                        />
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1.5 text-[10px] leading-4 text-slate-400">暂无文档版本</p>
                  )}
                </section>

                <section className="border-t border-slate-100 pt-3">
                  <div className="flex items-center justify-between gap-2">
                    <h2 className="text-[11px] font-semibold text-slate-700">文档目录大纲</h2>
                    <span className="text-[10px] text-slate-400">{outline.length}</span>
                  </div>
                  {outline.length > 0 ? (
                    <ul className="mt-1.5 space-y-0.5" data-testid="sidebar-outline">
                      {outline.map((entry) => (
                        <li key={`${entry.locator}-${entry.text}`}>
                          <button
                            type="button"
                            title={`${entry.text} · ${locatorLabel(entry.locator)} · ${entry.locator}`}
                            onClick={() => onFocusLocator(entry.locator)}
                            className="block w-full truncate rounded px-1.5 py-0.5 text-left text-[10px] text-slate-500 transition hover:bg-slate-100 hover:text-slate-900"
                            style={{ paddingLeft: `${6 + Math.min(entry.level - 1, 3) * 9}px` }}
                          >
                            {entry.text}
                          </button>
                        </li>
                      ))}
                    </ul>
                  ) : (
                    <p className="mt-1.5 text-[10px] leading-4 text-slate-400">
                      暂无目录大纲；上传并预览论文后自动提取标题块。
                    </p>
                  )}
                </section>
              </>
            ) : (
              <section>
                <h2 className="text-[11px] font-semibold text-slate-700">最近任务</h2>
                {history.length > 0 ? (
                  <ul className="mt-1.5 space-y-1">
                    {history.map((item) => (
                      <li key={item.id}>
                        <button
                          type="button"
                          onClick={() => onSwitchTask(item.id)}
                          className="block w-full rounded-md border border-slate-200 px-2 py-1.5 text-left transition hover:border-slate-300 hover:bg-slate-50"
                        >
                          <span className="block truncate text-[11px] text-slate-600">
                            {item.goal}
                          </span>
                          <span className="mt-0.5 flex items-center gap-1.5">
                            <Pill tone={taskTone(item.status)}>
                              {TASK_STATUS[item.status] ?? item.status}
                            </Pill>
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="mt-1.5 text-[10px] leading-4 text-slate-400">
                    暂无历史任务，从中间启动台开始。
                  </p>
                )}
              </section>
            )}
          </div>
        </>
      )}
    </aside>
  );
}
