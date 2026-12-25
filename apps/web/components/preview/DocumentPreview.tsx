import type { RefObject } from "react";
import type { Artifact, EditProposal, PreviewDocument } from "@/lib/types";
import { fileUrl } from "@/lib/workbench";
import { PreviewBlockView } from "./PreviewBlockView";

export function DocumentPreview({
  preview,
  taskId,
  thesisArtifact,
  editedArtifact,
  previewScrollRef,
  highlightLocator,
  locatorMiss,
  edits,
  busyEditId,
  applyingEdits,
  autoApply,
  templateFile,
  thesisFile,
  fileKey,
  busy,
  onPickTemplate,
  onPickThesis,
  onUpload,
  onDecideEdit,
  onApplyEdits,
  onApplyPending,
  onToggleAutoApply,
}: {
  preview: PreviewDocument | null;
  taskId: string;
  thesisArtifact?: Artifact;
  editedArtifact?: Artifact;
  previewScrollRef: RefObject<HTMLDivElement | null>;
  highlightLocator: string | null;
  locatorMiss: string | null;
  edits: EditProposal[];
  busyEditId: string | null;
  applyingEdits: boolean;
  autoApply: boolean;
  templateFile: File | null;
  thesisFile: File | null;
  fileKey: number;
  busy: boolean;
  onPickTemplate: (file: File | null) => void;
  onPickThesis: (file: File | null) => void;
  onUpload: () => void;
  onDecideEdit: (edit: EditProposal, decision: "accepted" | "rejected") => void;
  onApplyEdits: () => void;
  onApplyPending: () => void;
  onToggleAutoApply: (enabled: boolean) => void;
}) {
  const openEdits = edits.filter((edit) => edit.status !== "rejected");
  const acceptedCount = edits.filter((edit) => edit.status === "accepted").length;
  const pendingCount = edits.filter((edit) => edit.status === "pending").length;
  const appliedCount = edits.filter((edit) => edit.status === "applied").length;

  return (
    <section className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="border-b border-slate-200 px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-baseline gap-2">
            <h2 className="text-sm font-semibold text-slate-900">论文预览</h2>
            <span className="text-[11px] text-slate-500">
              {preview ? preview.filename : "尚未上传"}
            </span>
          </div>
          <span className="text-[11px] text-slate-500">
            {thesisArtifact
              ? `已解析 ${preview?.stats.paragraphs ?? 0} 段 · ${preview?.stats.tables ?? 0} 表 · ${preview?.stats.figures ?? 0} 图`
              : "尚未上传论文，AI 暂时无从查证"}
          </span>
          {editedArtifact?.download_path ? (
            <a
              href={fileUrl(editedArtifact.download_path)}
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700"
            >
              下载最新修复副本（{editedArtifact.name}）
            </a>
          ) : null}
        </div>
        {editedArtifact && preview && preview.artifact_id !== editedArtifact.id ? (
          <p className="mt-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800">
            当前预览的是 {preview.filename}，不是最新副本；已应用的修改在 {editedArtifact.name}{" "}
            里，点上方「下载最新修复副本」查看。
          </p>
        ) : null}
        {openEdits.length > 0 ? (
          <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-slate-50 px-2.5 py-2 text-[11px] text-slate-600">
            <label className="flex items-center gap-1.5 text-slate-700">
              <input
                type="checkbox"
                checked={autoApply}
                disabled={busy || applyingEdits}
                onChange={(event) => onToggleAutoApply(event.target.checked)}
              />
              自动应用修改（不再逐条确认）
            </label>
            <span className="text-slate-300">|</span>
            <span className="font-medium text-rose-600">红色 = 待确认修改</span>
            <span className="text-slate-300">|</span>
            <span className="font-medium text-emerald-600">绿色 = 已写入副本</span>
            <span className="ml-auto flex items-center gap-2">
              <span>
                待确认 {pendingCount} · 已接受 {acceptedCount} · 已应用 {appliedCount}
              </span>
              {pendingCount > 0 ? (
                <button
                  type="button"
                  disabled={applyingEdits || busy}
                  onClick={onApplyPending}
                  className="rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-700 disabled:opacity-40"
                >
                  {applyingEdits ? "处理中…" : `全部接受并应用（${pendingCount}）`}
                </button>
              ) : null}
              <button
                type="button"
                disabled={acceptedCount === 0 || applyingEdits || busy}
                onClick={onApplyEdits}
                className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
              >
                {applyingEdits ? "写入副本中…" : `应用已接受的修改（${acceptedCount}）`}
              </button>
            </span>
          </div>
        ) : (
          <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-slate-50 px-2.5 py-2 text-[11px] text-slate-600">
            <label className="flex items-center gap-1.5 text-slate-700">
              <input
                type="checkbox"
                checked={autoApply}
                disabled={busy}
                onChange={(event) => onToggleAutoApply(event.target.checked)}
              />
              自动应用修改（AI 提出的修改直接写入副本）
            </label>
            <span className="text-slate-400">关闭后，AI 的修改会先标红，等你逐条确认。</span>
          </div>
        )}
        <div className="mt-2 flex flex-wrap items-end gap-2">
          <label className="text-xs text-slate-600">
            学校模板
            <input
              key={`template-${fileKey}`}
              type="file"
              accept=".docx"
              onChange={(event) => onPickTemplate(event.target.files?.[0] ?? null)}
              className="mt-1 block w-36 text-xs text-slate-600"
            />
          </label>
          <label className="text-xs text-slate-600">
            论文原稿
            <input
              key={`thesis-${fileKey}`}
              type="file"
              accept=".docx,.pdf"
              onChange={(event) => onPickThesis(event.target.files?.[0] ?? null)}
              className="mt-1 block w-36 text-xs text-slate-600"
            />
          </label>
          <button
            type="button"
            disabled={busy || (!templateFile && !thesisFile)}
            onClick={onUpload}
            className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {busy ? "上传中…" : "上传"}
          </button>
        </div>
      </div>

      <div ref={previewScrollRef} className="flex-1 overflow-y-auto px-6 py-4">
        {locatorMiss ? (
          <p className="mx-auto mb-2 w-fit rounded-full bg-slate-100 px-3 py-1 text-[11px] text-slate-500">
            预览中找不到 {locatorMiss}（可能是节属性、页眉页脚或空段落）
          </p>
        ) : null}
        {preview ? (
          preview.blocks.map((block) => {
            const blockEdits = block.locator
              ? openEdits.filter((edit) => edit.locator === block.locator)
              : [];
            const pendingEdit = blockEdits.find((edit) => edit.status === "pending") ?? null;
            const acceptedEdit = blockEdits.find((edit) => edit.status === "accepted") ?? null;
            const appliedEdit = blockEdits.find((edit) => edit.status === "applied") ?? null;
            const tint = appliedEdit
              ? "bg-emerald-50 ring-1 ring-emerald-400"
              : acceptedEdit
                ? "bg-emerald-50/60 ring-1 ring-emerald-300"
                : pendingEdit
                  ? "bg-rose-50 ring-1 ring-rose-300"
                  : block.locator && block.locator === highlightLocator
                    ? "bg-amber-100 ring-1 ring-amber-300"
                    : "bg-transparent";
            return (
              <div
                key={block.seq}
                data-locator={block.locator}
                className={`rounded px-1 transition-colors duration-700 ${tint}`}
              >
                <PreviewBlockView block={block} taskId={taskId} artifactId={preview.artifact_id} />
                {pendingEdit ? (
                  <div className="mb-3 rounded-lg border border-rose-200 bg-rose-50/70 p-2.5">
                    <p className="text-[11px] font-medium text-rose-700">
                      {pendingEdit.operation === "delete"
                        ? "AI 建议删除这一段"
                        : pendingEdit.operation === "set_style"
                          ? "AI 建议设为标题样式"
                          : pendingEdit.operation === "rewrite_textbox"
                            ? "AI 建议修改图形文本框里的题注"
                            : "AI 建议修改这一段"}
                    </p>
                    {pendingEdit.operation === "set_style" ? null : (
                      <p className="mt-1 text-xs leading-6 text-rose-700 line-through">
                        {pendingEdit.original || "（空段落）"}
                      </p>
                    )}
                    {pendingEdit.operation === "delete" ? (
                      <p className="text-xs leading-6 text-slate-500">（整段删除）</p>
                    ) : pendingEdit.operation === "set_style" ? (
                      <p className="text-xs leading-6 text-emerald-700">
                        改为「{pendingEdit.suggested}」，文字不变
                      </p>
                    ) : (
                      <p className="text-xs leading-6 text-emerald-700">{pendingEdit.suggested}</p>
                    )}
                    {pendingEdit.reason ? (
                      <p className="mt-1 text-[11px] text-slate-500">理由：{pendingEdit.reason}</p>
                    ) : null}
                    <div className="mt-1.5 flex gap-2">
                      <button
                        type="button"
                        disabled={busyEditId === pendingEdit.id}
                        onClick={() => onDecideEdit(pendingEdit, "accepted")}
                        className="rounded bg-emerald-600 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
                      >
                        {busyEditId === pendingEdit.id ? "处理中…" : "接受修改"}
                      </button>
                      <button
                        type="button"
                        disabled={busyEditId === pendingEdit.id}
                        onClick={() => onDecideEdit(pendingEdit, "rejected")}
                        className="rounded border border-rose-300 bg-white px-2.5 py-1 text-[11px] text-rose-700 hover:bg-rose-100 disabled:opacity-50"
                      >
                        拒绝
                      </button>
                    </div>
                  </div>
                ) : null}
                {acceptedEdit ? (
                  <p className="mb-3 ml-1 text-[11px] text-emerald-700">
                    已接受，点上方「应用已接受的修改」写入副本
                  </p>
                ) : null}
                {appliedEdit ? (
                  <p className="mb-3 ml-1 text-[11px] text-emerald-700">已写入副本</p>
                ) : null}
              </div>
            );
          })
        ) : (
          <p className="mt-24 text-center text-sm text-slate-500">
            上传论文后这里显示全文；右侧可以随时向 AI 提问。
          </p>
        )}
      </div>
    </section>
  );
}
