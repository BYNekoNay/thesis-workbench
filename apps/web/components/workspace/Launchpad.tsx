"use client";

import { type DragEvent, type PointerEvent, useState } from "react";

function isDocx(file: File): boolean {
  return file.name.toLowerCase().endsWith(".docx");
}

function isPdf(file: File): boolean {
  return file.name.toLowerCase().endsWith(".pdf");
}

function updateSpotlight(event: PointerEvent<HTMLElement>) {
  const target = event.currentTarget;
  const rect = target.getBoundingClientRect();
  target.style.setProperty("--spot-x", `${event.clientX - rect.left}px`);
  target.style.setProperty("--spot-y", `${event.clientY - rect.top}px`);
}

function FileDropZone({
  label,
  accept,
  inputId,
  file,
  hint,
  onPick,
}: {
  label: string;
  accept: string;
  inputId: string;
  file: File | null;
  hint: string;
  onPick: (file: File | null) => void;
}) {
  return (
    <div
      className="spotlight-card flex min-w-0 flex-col rounded-xl border border-line bg-surface-2/70 p-3"
      onPointerMove={updateSpotlight}
    >
      <div className="flex items-center justify-between gap-2">
        <label htmlFor={inputId} className="cursor-pointer text-xs font-semibold text-slate-800">
          {label}
        </label>
        <span className="rounded-full bg-surface px-2 py-0.5 text-[10px] text-slate-400">
          {hint}
        </span>
      </div>
      <label
        htmlFor={inputId}
        className="mt-2 flex min-h-[62px] cursor-pointer flex-col items-center justify-center rounded-lg border border-dashed border-line-strong bg-surface px-3 py-2 text-center transition hover:border-accent/60 hover:bg-surface-2"
      >
        <input
          id={inputId}
          type="file"
          accept={accept}
          className="hidden"
          onChange={(event) => {
            const picked = event.target.files?.[0] ?? null;
            event.currentTarget.value = "";
            onPick(picked);
          }}
        />
        {file ? (
          <>
            <span className="max-w-full truncate text-xs font-medium text-slate-800">
              {file.name}
            </span>
            <span className="mt-0.5 text-[10px] text-slate-400">点击可重新选择</span>
          </>
        ) : (
          <>
            <span className="text-xs text-slate-600">拖拽文件到启动台，或点击选择</span>
            <span className="mt-1 text-[10px] text-slate-400">{accept}</span>
          </>
        )}
      </label>
      {file ? (
        <button
          type="button"
          onClick={() => onPick(null)}
          className="mt-1.5 self-start text-[10px] text-slate-400 hover:text-slate-700"
        >
          移除已选文件
        </button>
      ) : null}
    </div>
  );
}

export function Launchpad({
  templateFile,
  thesisFile,
  fileKey,
  busy,
  onPickTemplate,
  onPickThesis,
  onUpload,
  onCreateTask,
}: {
  templateFile: File | null;
  thesisFile: File | null;
  fileKey: number;
  busy: string | null;
  onPickTemplate: (file: File | null) => void;
  onPickThesis: (file: File | null) => void;
  onUpload: () => void;
  onCreateTask: () => void;
}) {
  const [dragging, setDragging] = useState(false);

  function handleDrop(event: DragEvent<HTMLElement>) {
    event.preventDefault();
    setDragging(false);
    const files = Array.from(event.dataTransfer.files).filter(
      (file) => isDocx(file) || isPdf(file),
    );
    if (files.length === 0) return;
    if (files.length === 1) {
      const only = files[0];
      if (!only) return;
      if (isPdf(only) || !thesisFile) {
        onPickThesis(only);
        return;
      }
      if (!templateFile) {
        onPickTemplate(only);
        return;
      }
      onPickThesis(only);
      return;
    }
    const templateCandidate =
      files.find((file) => isDocx(file) && /模板|template|学校|规范/i.test(file.name)) ??
      files.find((file) => isDocx(file));
    const thesisCandidate = files.find((file) => file !== templateCandidate);
    if (templateCandidate) onPickTemplate(templateCandidate);
    if (thesisCandidate) onPickThesis(thesisCandidate);
  }

  return (
    <div
      data-testid="launchpad"
      className="launchpad-surface mx-auto flex min-h-full w-full flex-col items-center justify-center"
    >
      <div className="mx-auto flex min-h-full w-full max-w-5xl flex-col items-center justify-center px-4 py-8 sm:px-6">
        <div className="mb-5 text-center">
          <span className="glass-panel inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10px] font-medium uppercase tracking-[0.16em] text-ink-2">
            <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
            论文工作台 · Local-first
          </span>
          <h1 className="mt-3 text-2xl font-semibold tracking-tight text-slate-900 sm:text-[28px]">
            从论文原稿开始，或在线新建
          </h1>
          <p className="mx-auto mt-2 max-w-xl text-xs leading-6 text-slate-500">
            拖入学校模板与论文原稿，AI
            按规则包完成体检、修复与对比导出；也可以不传文件，直接用结构化编辑器从空白模板开始。
          </p>
        </div>

        <section
          aria-label="拖拽上传启动台"
          className={`launchpad-upload w-full max-w-3xl rounded-2xl border bg-white/95 p-1.5 shadow-[0_1px_2px_rgba(15,23,42,0.04),0_18px_44px_-24px_rgba(15,23,42,0.25)] ${
            dragging ? "drag-active" : "border-line hover:border-line-strong"
          }`}
          onDragEnter={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
              setDragging(false);
            }
          }}
          onDrop={handleDrop}
        >
          <div
            className={`rounded-[14px] border border-dashed p-4 sm:p-5 ${
              dragging ? "border-transparent bg-transparent" : "border-slate-300 bg-slate-50/40"
            }`}
          >
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <p className="text-xs font-semibold text-slate-800">拖拽上传，或选择文件</p>
                <p className="mt-1 text-[11px] leading-5 text-slate-500">
                  支持学校模板（.docx）与论文原稿（.docx / .pdf）；模板可选，原稿用于解析与体检。
                </p>
              </div>
              <span
                className={`rounded-full px-2 py-0.5 text-[10px] transition ${
                  dragging
                    ? "bg-indigo-600 text-white"
                    : "bg-surface text-slate-400 ring-1 ring-line"
                }`}
              >
                {dragging ? "松开即可导入" : "Drag & Drop"}
              </span>
            </div>

            <div className="mt-3 grid gap-3 sm:grid-cols-2">
              <FileDropZone
                key={`launch-template-${fileKey}`}
                label="学校模板（.docx）"
                accept=".docx"
                inputId="template-file-input"
                file={templateFile}
                hint="可选"
                onPick={onPickTemplate}
              />
              <FileDropZone
                key={`launch-thesis-${fileKey}`}
                label="论文原稿（.docx / .pdf）"
                accept=".docx,.pdf"
                inputId="thesis-file-input"
                file={thesisFile}
                hint="必需"
                onPick={onPickThesis}
              />
            </div>

            <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-3">
              <p className="min-w-0 flex-1 text-[11px] leading-5 text-slate-400">
                上传后自动创建任务并解析原稿；原始文件不会在解析中被修改。
              </p>
              <button
                type="button"
                data-testid="launchpad-upload-button"
                disabled={busy !== null}
                onClick={onUpload}
                className="rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white shadow-sm transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
              >
                {busy === "上传文件" ? "上传并解析中…" : "上传并解析"}
              </button>
            </div>
          </div>
        </section>

        <button
          type="button"
          data-testid="launchpad-blank-create"
          disabled={busy !== null}
          onClick={onCreateTask}
          onPointerMove={updateSpotlight}
          className="spotlight-card mt-4 flex w-full max-w-3xl items-center justify-between gap-4 rounded-2xl border border-line bg-surface px-4 py-3.5 text-left shadow-[0_1px_2px_rgba(15,23,42,0.03)] transition hover:border-line-strong disabled:cursor-not-allowed disabled:opacity-50"
        >
          <span className="flex min-w-0 items-center gap-3">
            <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-emerald-50 text-base text-emerald-700">
              ✎
            </span>
            <span className="min-w-0">
              <span className="block text-xs font-semibold text-slate-800">
                从空白模板在线写论文
              </span>
              <span className="mt-0.5 block text-[11px] text-slate-500">
                零上传创建任务，直接生成结构化章节、图表与标准 Word 草稿
              </span>
            </span>
          </span>
          <span className="shrink-0 text-sm text-slate-400" aria-hidden="true">
            →
          </span>
        </button>

        <div className="mt-4 flex flex-wrap items-center justify-center gap-x-4 gap-y-1 text-[10px] text-slate-400">
          <span>本地确定性解析</span>
          <span>规则包可追溯</span>
          <span>版本与原稿分离</span>
          <span>支持 DOCX / PDF 原稿</span>
        </div>
      </div>
    </div>
  );
}
