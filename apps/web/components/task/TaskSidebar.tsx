import type { Artifact, TaskDetail } from "@/lib/types";
import { openArtifactDownload } from "@/lib/access";
import { fileUrl } from "@/lib/workbench";
import { Pill, STEP_STATUS, TASK_STATUS, taskTone } from "../common/Pill";

function isPreviewable(artifact: Artifact): boolean {
  return (artifact.filename ?? "").toLowerCase().endsWith(".docx");
}

function ArtifactRow({
  artifact,
  onPreview,
}: {
  artifact: Artifact;
  onPreview: (artifact: Artifact) => void;
}) {
  const previewable = artifact.kind === "source_file" && isPreviewable(artifact);
  return (
    <li className="flex flex-wrap items-center justify-between gap-2 py-2">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium text-slate-800">{artifact.name}</p>
        <p className="text-xs text-slate-500">
          {artifact.kind} · {artifact.origin} · {artifact.sha256.slice(0, 12)} ·{" "}
          {artifact.size_bytes} B{artifact.role ? ` · 角色 ${artifact.role}` : ""}
        </p>
      </div>
      <div className="flex items-center gap-2">
        {previewable ? (
          <button
            type="button"
            onClick={() => onPreview(artifact)}
            className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
          >
            阅读
          </button>
        ) : null}
        {artifact.download_path ? (
          <a
            className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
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

const VERSION_KINDS = new Set(["source_file", "edited_docx", "patched_docx", "rewritten_docx"]);

const VERSION_LABEL: Record<string, string> = {
  source_file: "原稿",
  edited_docx: "修改稿",
  patched_docx: "排版稿",
  rewritten_docx: "润色稿",
};

function VersionList({
  task,
  onPreviewArtifact,
  onActivateArtifact,
}: {
  task: TaskDetail;
  onPreviewArtifact: (artifact: Artifact) => void;
  onActivateArtifact: (artifact: Artifact) => void;
}) {
  const versions = task.artifacts
    .filter(
      (item) => VERSION_KINDS.has(item.kind) && item.download_path && item.origin !== "inline",
    )
    .sort((a, b) => a.created_at.localeCompare(b.created_at));
  if (versions.length === 0) return null;

  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <h2 className="text-sm font-semibold text-slate-900">版本历史</h2>
      <p className="mt-1 text-[11px] text-slate-500">预览与导出使用当前版本</p>
      <ul className="mt-2 space-y-2">
        {versions.map((artifact) => {
          const active = artifact.id === task.task.active_artifact_id;
          const previewable = isPreviewable(artifact);
          return (
            <li
              key={artifact.id}
              className={`rounded-lg border p-2 ${
                active ? "border-emerald-300 bg-emerald-50/60" : "border-slate-200"
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <p className="min-w-0 truncate text-xs font-medium text-slate-800">
                  {VERSION_LABEL[artifact.kind] ?? artifact.kind} · {artifact.name}
                </p>
                {active ? <Pill tone="green">当前</Pill> : null}
              </div>
              <p className="mt-0.5 text-[11px] text-slate-500">
                {artifact.created_at.slice(0, 19).replace("T", " ")} · {artifact.sha256.slice(0, 8)}
              </p>
              <div className="mt-1 flex flex-wrap gap-2">
                <button
                  type="button"
                  disabled={!previewable}
                  title={
                    previewable ? "在线预览此版本" : "仅支持 DOCX 版本在线预览，PDF 请下载后查看"
                  }
                  onClick={() => onPreviewArtifact(artifact)}
                  className="rounded border border-slate-300 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50 disabled:cursor-not-allowed disabled:opacity-40"
                >
                  预览
                </button>
                {!active ? (
                  <button
                    type="button"
                    onClick={() => onActivateArtifact(artifact)}
                    className="rounded border border-emerald-300 px-2 py-1 text-[11px] text-emerald-700 hover:bg-emerald-50"
                  >
                    回到此版本
                  </button>
                ) : null}
                {artifact.download_path ? (
                  <a
                    className="rounded border border-slate-300 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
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
        })}
      </ul>
    </div>
  );
}

export function TaskSidebar({
  task,
  onPreviewArtifact,
  onActivateArtifact,
  onOpenRules,
  onPauseTask,
  onResumeTask,
}: {
  task: TaskDetail;
  onPreviewArtifact: (artifact: Artifact) => void;
  onActivateArtifact: (artifact: Artifact) => void;
  onOpenRules: () => void;
  onPauseTask: () => void;
  onResumeTask: () => void;
}) {
  return (
    <aside className="flex flex-col gap-3 lg:min-h-0 lg:overflow-y-auto">
      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <p className="text-[11px] uppercase tracking-wide text-slate-500">任务</p>
        <p className="mt-1 text-sm font-medium text-slate-900">{task.task.goal}</p>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <Pill tone={taskTone(task.task.status)}>
            {TASK_STATUS[task.task.status] ?? task.task.status}
          </Pill>
          {task.task.content_review ? <Pill tone="blue">含润色</Pill> : null}
          {task.task.status === "paused" ? (
            <button
              type="button"
              onClick={onResumeTask}
              className="rounded border border-emerald-300 px-2 py-1 text-[11px] text-emerald-700 hover:bg-emerald-50"
            >
              继续任务
            </button>
          ) : task.task.status === "running" ? (
            <button
              type="button"
              onClick={onPauseTask}
              className="rounded border border-amber-300 px-2 py-1 text-[11px] text-amber-700 hover:bg-amber-50"
            >
              暂停任务
            </button>
          ) : null}
          <button
            type="button"
            onClick={onOpenRules}
            className="ml-auto rounded border border-slate-300 px-2 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
          >
            规则包
          </button>
        </div>
      </div>

      {task.steps.length > 0 ? (
        <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <h2 className="text-sm font-semibold text-slate-900">流水线步骤</h2>
          <ol className="mt-2 space-y-1">
            {task.steps.map((step) => (
              <li key={step.id} className="flex items-center justify-between gap-2 text-xs">
                <span className="text-slate-600">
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
      ) : null}

      <VersionList
        task={task}
        onPreviewArtifact={onPreviewArtifact}
        onActivateArtifact={onActivateArtifact}
      />

      <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <h2 className="text-sm font-semibold text-slate-900">产物</h2>
        <ul className="mt-1 divide-y divide-slate-100">
          {task.artifacts.map((artifact) => (
            <ArtifactRow key={artifact.id} artifact={artifact} onPreview={onPreviewArtifact} />
          ))}
        </ul>
      </div>
    </aside>
  );
}
