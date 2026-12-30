"use client";

import { type RefObject, useCallback, useEffect, useRef, useState } from "react";
import { openArtifactDownload } from "@/lib/access";
import type { Artifact, EditProposal, PreviewDocument } from "@/lib/types";
import { fileUrl } from "@/lib/workbench";
import { displayArtifactName } from "@/lib/workspace/display";
import { PreviewBlockView } from "./PreviewBlockView";

export type PreviewSelectionAction = "polish" | "shorten" | "ask";
export type PreviewSelectionPayload = {
  text: string;
  locator: string | null;
  rect: { top: number; left: number; width: number; height: number };
};

type SelectionLike = {
  isCollapsed: boolean;
  rangeCount: number;
  toString(): string;
  getRangeAt(index: number): {
    commonAncestorContainer: Node;
    getBoundingClientRect(): { top: number; left: number; width: number; height: number };
  };
};

type ContainerLike = { contains(node: Node): boolean };

const MIN_SELECTION_CHARS = 4;
const PAPER_TONE_KEY = "tsw-paper-tone";

/** 把浏览器选区转成划词浮窗载荷；空闲、过短或不在预览容器内时返回 null。 */
export function selectionPayloadFrom(
  selection: SelectionLike | null | undefined,
  container: ContainerLike | null | undefined,
): PreviewSelectionPayload | null {
  if (!selection || !container) return null;
  if (selection.isCollapsed || selection.rangeCount < 1) return null;
  const text = selection.toString().trim();
  if (text.length < MIN_SELECTION_CHARS) return null;
  const range = selection.getRangeAt(0);
  if (!container.contains(range.commonAncestorContainer)) return null;
  const rect = range.getBoundingClientRect();
  const node = range.commonAncestorContainer;
  const element =
    node && "closest" in node
      ? (node as unknown as Element)
      : ((node as unknown as { parentElement?: Element | null })?.parentElement ?? null);
  const locator = element?.closest?.("[data-locator]")?.getAttribute("data-locator") ?? null;
  return {
    text,
    locator,
    rect: { top: rect.top, left: rect.left, width: rect.width, height: rect.height },
  };
}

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
  unsupportedArtifact,
  auditWarnings,
  scanning = false,
  scanLabel = "AI 正在通读全文结构…",
  onSelectionAction,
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
  unsupportedArtifact: Artifact | null;
  auditWarnings: string[];
  scanning?: boolean;
  scanLabel?: string;
  onSelectionAction?: (
    action: PreviewSelectionAction,
    payload: { text: string; locator: string | null },
  ) => void;
  onDecideEdit: (edit: EditProposal, decision: "accepted" | "rejected") => void;
  onApplyEdits: () => void;
  onApplyPending: () => void;
  onToggleAutoApply: (enabled: boolean) => void;
}) {
  const openEdits = edits.filter((edit) => edit.status !== "rejected");
  const acceptedCount = edits.filter((edit) => edit.status === "accepted").length;
  const pendingCount = edits.filter((edit) => edit.status === "pending").length;
  const appliedCount = edits.filter((edit) => edit.status === "applied").length;
  const selectionContainerRef = useRef<HTMLDivElement | null>(null);
  const [selectionBar, setSelectionBar] = useState<{
    text: string;
    locator: string | null;
    left: number;
    top: number;
  } | null>(null);
  const [paperTone, setPaperTone] = useState<"light" | "dark">("light");

  useEffect(() => {
    try {
      const stored = window.localStorage.getItem(PAPER_TONE_KEY);
      if (stored === "light" || stored === "dark") setPaperTone(stored);
    } catch {
      // 忽略存储不可用
    }
  }, []);

  function updatePaperTone(next: "light" | "dark") {
    setPaperTone(next);
    try {
      window.localStorage.setItem(PAPER_TONE_KEY, next);
    } catch {
      // 忽略持久化失败
    }
  }

  const handleSelectionUpdate = useCallback(() => {
    if (typeof window === "undefined") return;
    const selection = window.getSelection();
    const payload = selectionPayloadFrom(
      selection as unknown as SelectionLike | null,
      selectionContainerRef.current,
    );
    if (!payload) {
      setSelectionBar(null);
      return;
    }
    const viewport =
      typeof window !== "undefined" && window.innerWidth > 0 ? window.innerWidth : 1280;
    const halfWidth = 150;
    const left = Math.min(
      Math.max(payload.rect.left + payload.rect.width / 2, halfWidth),
      viewport - halfWidth,
    );
    setSelectionBar({
      text: payload.text,
      locator: payload.locator,
      left,
      top: Math.max(64, payload.rect.top - 10),
    });
  }, []);

  useEffect(() => {
    if (typeof document === "undefined") return;
    let timer: number | null = null;
    const onSelectionChange = () => {
      if (timer !== null) window.clearTimeout(timer);
      timer = window.setTimeout(() => handleSelectionUpdate(), 0);
    };
    document.addEventListener("selectionchange", onSelectionChange);
    return () => {
      if (timer !== null) window.clearTimeout(timer);
      document.removeEventListener("selectionchange", onSelectionChange);
    };
  }, [handleSelectionUpdate]);

  function runSelectionAction(action: PreviewSelectionAction) {
    if (!selectionBar) return;
    onSelectionAction?.(action, { text: selectionBar.text, locator: selectionBar.locator });
    setSelectionBar(null);
  }

  const bindingRef = (node: HTMLDivElement | null) => {
    selectionContainerRef.current = node;
    (previewScrollRef as { current: HTMLDivElement | null }).current = node;
  };

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: 点击空白处收起划词浮条，交互主体是文本选区
    <section
      data-testid="document-preview"
      data-scanning={scanning ? "true" : "false"}
      className="relative flex h-full min-h-0 flex-col overflow-hidden rounded-lg border border-line bg-slate-100/80"
      onMouseDown={(event) => {
        const target = event.target as HTMLElement;
        if (!target.closest('[data-testid="selection-toolbar"]')) setSelectionBar(null);
      }}
    >
      <div className="glass-bar shrink-0 border-b border-line px-4 py-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-baseline gap-2">
            <h2 className="text-sm font-semibold text-slate-900">论文预览</h2>
            <span className="text-[11px] text-slate-500" title={preview?.filename}>
              {preview ? displayArtifactName(preview.filename) : "尚未上传"}
            </span>
          </div>
          <span className="text-[11px] tabular-nums text-slate-500">
            {preview
              ? `已解析 ${preview.stats.paragraphs ?? 0} 段 · ${preview.stats.tables ?? 0} 表 · ${preview.stats.figures ?? 0} 图`
              : unsupportedArtifact
                ? "PDF 不支持在线预览（仅支持文本与结构核查）"
                : thesisArtifact
                  ? "当前版本暂无可预览内容"
                  : "尚未上传论文，AI 暂时无从查证"}
          </span>
          <div
            data-testid="paper-tone-toggle"
            role="toolbar"
            aria-label="纸张亮度"
            className="inline-flex items-center rounded-md border border-line bg-surface-2 p-0.5 text-[10px]"
          >
            <button
              type="button"
              data-testid="paper-tone-light"
              aria-pressed={paperTone === "light"}
              onClick={() => updatePaperTone("light")}
              className={`rounded px-1.5 py-0.5 transition ${
                paperTone === "light"
                  ? "bg-surface text-ink shadow-sm ring-1 ring-line"
                  : "text-ink-3 hover:text-ink"
              }`}
            >
              亮纸
            </button>
            <button
              type="button"
              data-testid="paper-tone-dark"
              aria-pressed={paperTone === "dark"}
              onClick={() => updatePaperTone("dark")}
              className={`rounded px-1.5 py-0.5 transition ${
                paperTone === "dark"
                  ? "bg-slate-900 text-white shadow-sm ring-1 ring-line"
                  : "text-ink-3 hover:text-ink"
              }`}
            >
              暗纸
            </button>
          </div>
          {unsupportedArtifact?.download_path ? (
            <a
              href={fileUrl(unsupportedArtifact.download_path)}
              onClick={(event) => {
                event.preventDefault();
                void openArtifactDownload(
                  unsupportedArtifact.id,
                  unsupportedArtifact.download_path,
                );
              }}
              title={unsupportedArtifact.name}
              className="rounded-lg bg-slate-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
            >
              下载原文件（{displayArtifactName(unsupportedArtifact.name)}）
            </a>
          ) : null}
          {editedArtifact?.download_path ? (
            <a
              href={fileUrl(editedArtifact.download_path)}
              onClick={(event) => {
                event.preventDefault();
                void openArtifactDownload(editedArtifact.id, editedArtifact.download_path);
              }}
              title={editedArtifact.name}
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700"
            >
              下载最新修复副本（{displayArtifactName(editedArtifact.name)}）
            </a>
          ) : null}
        </div>
        {unsupportedArtifact ? (
          <p className="mt-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] leading-5 text-amber-800">
            「{displayArtifactName(unsupportedArtifact.name)}」是 PDF
            文件：暂不支持在线预览与样式/页边距/页眉页脚等版式审计，
            仅能进行文本与结构核查。请下载原文件人工核对版式。
          </p>
        ) : null}
        {auditWarnings.length > 0 ? (
          <ul className="mt-2 space-y-1 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 text-[11px] text-amber-800">
            {auditWarnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        ) : null}
        {editedArtifact && preview && preview.artifact_id !== editedArtifact.id ? (
          <p className="mt-2 rounded-lg bg-amber-50 px-2.5 py-1.5 text-[11px] text-amber-800">
            当前预览的是 {displayArtifactName(preview.filename)}，不是最新副本；已应用的修改在{" "}
            {displayArtifactName(editedArtifact.name)} 里，点上方「下载最新修复副本」查看。
          </p>
        ) : null}
        {openEdits.length > 0 ? (
          <div className="mt-2 flex flex-wrap items-center gap-2 rounded-lg bg-slate-50 px-2.5 py-2 text-[11px] text-slate-600">
            <label className="flex items-center gap-1.5 text-slate-700">
              <input
                type="checkbox"
                checked={autoApply}
                disabled={applyingEdits}
                onChange={(event) => onToggleAutoApply(event.target.checked)}
              />
              自动应用修改（不再逐条确认）
            </label>
            <span className="text-slate-300">|</span>
            <span className="font-medium text-rose-600">红色 = 待确认修改</span>
            <span className="text-slate-300">|</span>
            <span className="font-medium text-emerald-600">绿色 = 已写入副本</span>
            <span className="ml-auto flex items-center gap-2">
              <span className="tabular-nums">
                待确认 {pendingCount} · 已接受 {acceptedCount} · 已应用 {appliedCount}
              </span>
              {pendingCount > 0 ? (
                <button
                  type="button"
                  disabled={applyingEdits}
                  onClick={onApplyPending}
                  className="rounded-lg bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-700 disabled:opacity-40"
                >
                  {applyingEdits ? "处理中…" : `全部接受并应用（${pendingCount}）`}
                </button>
              ) : null}
              <button
                type="button"
                disabled={acceptedCount === 0 || applyingEdits}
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
                onChange={(event) => onToggleAutoApply(event.target.checked)}
              />
              自动应用修改（AI 提出的修改直接写入副本）
            </label>
            <span className="text-slate-400">关闭后，AI 的修改会先标红，等你逐条确认。</span>
          </div>
        )}
      </div>
      {/* biome-ignore lint/a11y/noStaticElementInteractions: 监听文本划词结束与滚动收起浮条，无需变为按钮角色 */}
      <div
        ref={bindingRef}
        className="flex-1 overflow-y-auto bg-slate-100/80 px-4 py-5"
        onMouseUp={handleSelectionUpdate}
        onScroll={() => setSelectionBar(null)}
      >
        {locatorMiss ? (
          <p className="mx-auto mb-2 w-fit rounded-full bg-white/90 px-3 py-1 text-[11px] text-slate-500 shadow-sm">
            预览中找不到 {locatorMiss}（可能是节属性、页眉页脚或空段落）
          </p>
        ) : null}
        {preview ? (
          <div
            data-testid="paper-sheet"
            data-paper={paperTone}
            className="paper-sheet relative mx-auto min-h-full max-w-[820px] rounded-sm px-7 py-8 ring-1 ring-black/5 dark:ring-white/10"
          >
            {scanning ? (
              <div data-testid="scan-beam" className="scan-beam-track" aria-hidden="true">
                <div className="scan-beam" />
              </div>
            ) : null}
            {preview.blocks.map((block) => {
              const blockEdits = block.locator
                ? openEdits.filter((edit) => edit.locator === block.locator)
                : [];
              const pendingEdits = blockEdits.filter((edit) => edit.status === "pending");
              const acceptedEdits = blockEdits.filter((edit) => edit.status === "accepted");
              const appliedEdits = blockEdits.filter((edit) => edit.status === "applied");
              const tint =
                appliedEdits.length > 0
                  ? "bg-emerald-50 ring-1 ring-emerald-400"
                  : acceptedEdits.length > 0
                    ? "bg-emerald-50/60 ring-1 ring-emerald-300"
                    : pendingEdits.length > 0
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
                  <PreviewBlockView
                    block={block}
                    taskId={taskId}
                    artifactId={preview.artifact_id}
                  />
                  {pendingEdits.map((pendingEdit) => (
                    <div
                      key={pendingEdit.id}
                      className="mb-3 rounded-lg border border-rose-200 bg-rose-50/70 p-2.5"
                    >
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
                        <p className="text-xs leading-6 text-emerald-700">
                          {pendingEdit.suggested}
                        </p>
                      )}
                      {pendingEdit.reason ? (
                        <p className="mt-1 text-[11px] text-slate-500">
                          理由：{pendingEdit.reason}
                        </p>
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
                  ))}
                  {acceptedEdits.map((acceptedEdit) => (
                    <p key={acceptedEdit.id} className="mb-3 ml-1 text-[11px] text-emerald-700">
                      已接受，点上方「应用已接受的修改」写入副本
                    </p>
                  ))}
                  {appliedEdits.map((appliedEdit) => (
                    <p key={appliedEdit.id} className="mb-3 ml-1 text-[11px] text-emerald-700">
                      已写入副本
                    </p>
                  ))}
                </div>
              );
            })}
          </div>
        ) : unsupportedArtifact ? (
          <div className="mt-20 flex flex-col items-center gap-3 text-center">
            <p className="text-sm text-slate-600">
              PDF 文件暂不支持在线预览，请下载原文件查看；仍可在右侧对话中做文本与结构核查。
            </p>
            {unsupportedArtifact.download_path ? (
              <a
                href={fileUrl(unsupportedArtifact.download_path)}
                onClick={(event) => {
                  event.preventDefault();
                  void openArtifactDownload(
                    unsupportedArtifact.id,
                    unsupportedArtifact.download_path,
                  );
                }}
                className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
              >
                下载原文件
              </a>
            ) : null}
          </div>
        ) : (
          <div className="mt-20 flex flex-col items-center gap-3 text-center">
            <p className="text-sm text-slate-600">
              上传论文后这里显示全文；右侧可以随时向 AI 提问。
            </p>
            <button
              type="button"
              onClick={() => document.getElementById("thesis-file-input")?.click()}
              className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
            >
              选择论文文件
            </button>
          </div>
        )}
      </div>
      {scanning ? (
        <div
          data-testid="scan-status"
          className="pointer-events-none absolute bottom-4 left-1/2 z-30 flex -translate-x-1/2 items-center gap-2 rounded-full border border-white/10 bg-slate-950/82 px-3 py-1.5 text-[11px] font-medium text-white shadow-lg backdrop-blur-md"
        >
          <span className="scan-dot h-1.5 w-1.5 rounded-full bg-indigo-300" />
          {scanLabel}
        </div>
      ) : null}
      {selectionBar ? (
        // biome-ignore lint/a11y/noStaticElementInteractions: 阻止点击浮条按钮时清空浏览器选区
        <div
          data-testid="selection-toolbar"
          style={{ left: selectionBar.left, top: selectionBar.top }}
          className="glass-panel fixed z-50 flex -translate-x-1/2 -translate-y-full items-center gap-0.5 rounded-full border px-1.5 py-1 text-[11px] font-medium text-ink shadow-xl"
          onMouseDown={(event) => event.preventDefault()}
        >
          <button
            type="button"
            data-testid="selection-polish"
            onClick={() => runSelectionAction("polish")}
            className="rounded-full px-2.5 py-1 text-ink transition hover:bg-[var(--accent-soft)]"
          >
            ✦ 学术润色
          </button>
          <span className="h-3 w-px bg-line" aria-hidden="true" />
          <button
            type="button"
            data-testid="selection-shorten"
            onClick={() => runSelectionAction("shorten")}
            className="rounded-full px-2.5 py-1 text-ink transition hover:bg-[var(--accent-soft)]"
          >
            ≋ 精简降重
          </button>
          <span className="h-3 w-px bg-line" aria-hidden="true" />
          <button
            type="button"
            data-testid="selection-ask"
            onClick={() => runSelectionAction("ask")}
            className="rounded-full px-2.5 py-1 text-ink transition hover:bg-[var(--accent-soft)]"
          >
            ◎ 问 AI
          </button>
        </div>
      ) : null}
    </section>
  );
}
