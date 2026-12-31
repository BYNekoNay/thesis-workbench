"use client";

import type { ReactNode } from "react";
import { useMemo, useRef, useState } from "react";
import { AnimatedNumber, prefersReducedMotion } from "@/components/common/AnimatedNumber";
import { useTextDiff } from "@/hooks/useTextDiff";
import type { Artifact, DiffSpan, ParagraphDiffItem, TaskTextDiffOut } from "@/lib/types";
import { artifactKindLabel, displayArtifactName } from "@/lib/workspace/display";
import { DERIVED_KINDS } from "@/lib/workspace/selectors";

export type ReadingMode = "inline" | "side";

const STATUS_LABEL: Record<string, string> = {
  unchanged: "未变化",
  modified: "已修改",
  deleted: "整段删除",
  inserted: "新增段落",
};

const STATUS_TONE: Record<string, string> = {
  unchanged: "bg-slate-100 text-slate-600",
  modified: "bg-amber-100 text-amber-800",
  deleted: "bg-red-100 text-red-800",
  inserted: "bg-emerald-100 text-emerald-800",
};

const DANGER_LABEL: Record<string, string> = {
  whole_paragraph_deleted: "整段被删除",
  large_deletion: "大幅删减（删除 ≥15 字且占比 ≥30%）",
  object_count_changed: "内嵌图片/公式对象数量变化",
};

const FORMAT_PREFIX: Array<[string, string]> = [
  ["font_latin:", "西文字体:"],
  ["font:", "字体:"],
  ["font_size:", "字号:"],
  ["line_spacing:", "行距:"],
  ["alignment:", "对齐:"],
  ["style:", "样式:"],
  ["indent:", "缩进:"],
  ["spacing:", "段距:"],
  ["bold:", "加粗:"],
  ["keep_with_next:", "与下段同页:"],
];

/** 把后端 format_changes 的机器前缀转成中文可读标签（例如 line_spacing → 行距）。 */
export function formatChangeLabel(change: string): string {
  for (const [prefix, label] of FORMAT_PREFIX) {
    if (change.startsWith(prefix)) return `${label}${change.slice(prefix.length)}`;
  }
  return change;
}

export type DiffMinimapTone = "delete" | "insert" | "format" | "modify";
export type DiffMinimapEntry = {
  index: number;
  changeIndex: number | null;
  tone: DiffMinimapTone | null;
  weight: number;
};

/** 将全部段落映射为 Minimap 色块：红=删、绿=增、蓝=仅格式变动、红绿渐变=段落内润色。 */
export function diffMinimapEntries(paragraphs: ParagraphDiffItem[]): DiffMinimapEntry[] {
  let changeCursor = 0;
  return paragraphs.map((item) => {
    const formatOnly = item.status === "unchanged" && (item.format_changes?.length ?? 0) > 0;
    let tone: DiffMinimapTone | null = null;
    if (item.status === "deleted") tone = "delete";
    else if (item.status === "inserted") tone = "insert";
    else if (item.status === "modified") tone = "modify";
    else if (formatOnly) tone = "format";
    const text =
      item.revised_text || item.base_text || (item.spans ?? []).map((span) => span.text).join("");
    const weight = Math.max(1, Math.min(80, text.trim().length || 1));
    if (tone) {
      changeCursor += 1;
      return { index: item.index, changeIndex: changeCursor - 1, tone, weight };
    }
    return { index: item.index, changeIndex: null, tone: null, weight };
  });
}

export function stepChangeIndex(current: number, total: number, delta: number): number {
  if (total <= 0) return 0;
  return (((current + delta) % total) + total) % total;
}

const MINIMAP_TONE_CLASS: Record<DiffMinimapTone, string> = {
  delete: "bg-rose-500",
  insert: "bg-emerald-500",
  format: "bg-sky-500",
  modify: "bg-gradient-to-b from-rose-500 to-emerald-500",
};

/** 仅看改动时的前端兜底过滤（后端 only_changes=true 已过滤，前端再防御一次）。 */
export function visibleDiffParagraphs(
  paragraphs: ParagraphDiffItem[],
  onlyChanges: boolean,
): ParagraphDiffItem[] {
  if (!onlyChanges) return paragraphs;
  return paragraphs.filter(
    (item) =>
      item.status !== "unchanged" ||
      (item.format_changes?.length ?? 0) > 0 ||
      (item.danger_flags?.length ?? 0) > 0,
  );
}

const DELETE_CLASS = "bg-red-100 text-red-900 line-through decoration-red-600 decoration-2";
const INSERT_CLASS =
  "diff-insert bg-emerald-100 text-emerald-900 underline decoration-emerald-600 decoration-2 dark:bg-emerald-500/20 dark:text-emerald-300";

function keyedSpans(spans: DiffSpan[]): Array<{ key: string; span: DiffSpan }> {
  let cursor = 0;
  return spans.map((span) => {
    const key = `${span.op}:${cursor}`;
    cursor += span.text.length + 1;
    return { key, span };
  });
}

function InlineSpans({ spans }: { spans: DiffSpan[] }) {
  return (
    <>
      {keyedSpans(spans).map(({ span, key }) => {
        if (span.op === "delete") {
          return (
            <span
              key={key}
              data-testid="diff-delete"
              className={`${DELETE_CLASS} rounded-sm px-0.5`}
            >
              {span.text}
            </span>
          );
        }
        if (span.op === "insert") {
          return (
            <span
              key={key}
              data-testid="diff-insert"
              className={`${INSERT_CLASS} rounded-sm px-0.5`}
            >
              {span.text}
            </span>
          );
        }
        return <span key={key}>{span.text}</span>;
      })}
    </>
  );
}

function SideSpans({ spans, side }: { spans: DiffSpan[]; side: "base" | "revised" }) {
  return (
    <>
      {keyedSpans(spans).map(({ key, span }) => {
        if (span.op === "equal") {
          return <span key={key}>{span.text}</span>;
        }
        if (side === "base" && span.op === "delete") {
          return (
            <span
              key={key}
              data-testid="diff-delete"
              className={`${DELETE_CLASS} rounded-sm px-0.5`}
            >
              {span.text}
            </span>
          );
        }
        if (side === "revised" && span.op === "insert") {
          return (
            <span
              key={key}
              data-testid="diff-insert"
              className={`${INSERT_CLASS} rounded-sm px-0.5`}
            >
              {span.text}
            </span>
          );
        }
        return null;
      })}
    </>
  );
}

function ParagraphBody({ item }: { item: ParagraphDiffItem }) {
  const spans = item.spans ?? [];
  if (spans.length > 0) return <InlineSpans spans={spans} />;
  if (item.status === "deleted") {
    return (
      <span data-testid="diff-delete" className={`${DELETE_CLASS} rounded-sm px-0.5`}>
        {item.base_text ?? ""}
      </span>
    );
  }
  if (item.status === "inserted") {
    return (
      <span data-testid="diff-insert" className={`${INSERT_CLASS} rounded-sm px-0.5`}>
        {item.revised_text ?? ""}
      </span>
    );
  }
  return <span>{item.revised_text || item.base_text || ""}</span>;
}

function SideColumn({
  label,
  side,
  item,
}: {
  label: string;
  side: "base" | "revised";
  item: ParagraphDiffItem;
}) {
  const spans = item.spans ?? [];
  let body: ReactNode;
  if (item.status === "deleted" && side === "revised") {
    body = <span className="text-slate-400">（成稿无对应段落）</span>;
  } else if (item.status === "inserted" && side === "base") {
    body = <span className="text-slate-400">（原稿无对应段落）</span>;
  } else if (spans.length > 0) {
    body = <SideSpans spans={spans} side={side} />;
  } else if (item.status === "deleted") {
    body = (
      <span data-testid="diff-delete" className={`${DELETE_CLASS} rounded-sm px-0.5`}>
        {item.base_text ?? ""}
      </span>
    );
  } else if (item.status === "inserted") {
    body = (
      <span data-testid="diff-insert" className={`${INSERT_CLASS} rounded-sm px-0.5`}>
        {item.revised_text ?? ""}
      </span>
    );
  } else {
    body = <span>{side === "base" ? (item.base_text ?? "") : (item.revised_text ?? "")}</span>;
  }
  return (
    <div
      data-testid={side === "base" ? "diff-side-base" : "diff-side-revised"}
      className="min-w-0 rounded-lg border border-slate-200 bg-slate-50/50 p-2"
    >
      <div className="mb-1 text-[10px] font-medium text-slate-500">{label}</div>
      <p className="whitespace-pre-wrap break-words text-xs leading-6 text-slate-800">{body}</p>
    </div>
  );
}

function DiffParagraphCard({ item, mode }: { item: ParagraphDiffItem; mode: ReadingMode }) {
  const dangerFlags = item.danger_flags ?? [];
  const danger = dangerFlags.length > 0;
  const formatChanges = item.format_changes ?? [];
  const path = (item.section_path ?? []).join(" / ");
  return (
    <article
      data-testid="diff-paragraph"
      data-diff-index={item.index}
      data-diff-status={item.status}
      data-diff-danger={danger ? "true" : "false"}
      className={`rounded-xl border bg-white p-3 shadow-sm ${
        danger
          ? "border-l-4 border-l-red-600 border-red-200 bg-red-50/60"
          : item.status === "modified"
            ? "border-slate-200"
            : "border-slate-100"
      }`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-xs font-semibold text-slate-800">段落 {item.index + 1}</span>
        <span
          data-testid="diff-status-badge"
          className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
            STATUS_TONE[item.status] ?? "bg-slate-100 text-slate-600"
          }`}
        >
          {STATUS_LABEL[item.status] ?? item.status}
        </span>
        {path || item.heading_title ? (
          <span className="truncate text-[11px] text-slate-500">
            {[path, item.heading_title].filter(Boolean).join(" · ")}
          </span>
        ) : null}
        {item.status === "unchanged" && formatChanges.length === 0 && dangerFlags.length === 0 ? (
          <span className="text-[10px] text-slate-400">内容一致</span>
        ) : null}
      </div>

      {danger ? (
        <div
          data-testid="diff-danger-alert"
          role="alert"
          className="mt-2 rounded-lg border border-red-400 bg-red-100 px-2.5 py-1.5 text-[11px] font-semibold leading-5 text-red-900"
        >
          ⚠ 高风险删改警示：{dangerFlags.map((flag) => DANGER_LABEL[flag] ?? flag).join("；")}
        </div>
      ) : null}

      {formatChanges.length > 0 ? (
        <div className="mt-2 flex flex-wrap gap-1.5">
          {formatChanges.map((change) => (
            <span
              key={change}
              data-testid="format-change-badge"
              className="rounded border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-[11px] text-amber-800"
            >
              {formatChangeLabel(change)}
            </span>
          ))}
        </div>
      ) : null}

      {mode === "side" ? (
        <div data-testid="diff-side-by-side" className="mt-2 grid gap-2 md:grid-cols-2">
          <SideColumn label="左：原稿" side="base" item={item} />
          <SideColumn label="右：成稿" side="revised" item={item} />
        </div>
      ) : (
        <p
          data-testid="diff-inline-body"
          className="mt-2 whitespace-pre-wrap break-words rounded-lg bg-slate-50/70 px-2.5 py-2 text-xs leading-6 text-slate-800"
        >
          <ParagraphBody item={item} />
        </p>
      )}
    </article>
  );
}

export function TextDiffViewer({
  taskId,
  initialDiff = null,
  initialOnlyChanges = false,
  initialReadingMode = "inline",
  autoLoad = true,
  artifacts,
}: {
  taskId: string;
  initialDiff?: TaskTextDiffOut | null;
  initialOnlyChanges?: boolean;
  initialReadingMode?: ReadingMode;
  autoLoad?: boolean;
  /** 可选版本列表：提供两个及以上版本时渲染「基准版本 → 对比版本」双下拉。 */
  artifacts?: Artifact[];
}) {
  const [baseArtifactId, setBaseArtifactId] = useState<string | null>(null);
  const [revisedArtifactId, setRevisedArtifactId] = useState<string | null>(null);
  const controller = useTextDiff(taskId, {
    initialDiff,
    initialOnlyChanges,
    autoLoad,
    baseArtifactId,
    revisedArtifactId,
  });
  const [readingMode, setReadingMode] = useState<ReadingMode>(initialReadingMode);
  const diff = controller.diff;
  const summary = diff?.summary;
  const media = summary?.media_integrity;
  const versionOptions = useMemo(() => artifacts ?? [], [artifacts]);
  const showVersionPicker = versionOptions.length >= 2;
  const defaultBaseId = useMemo(
    () =>
      versionOptions.find((item) => item.kind === "source_file" && item.role === "thesis")?.id ??
      versionOptions[0]?.id ??
      null,
    [versionOptions],
  );
  const defaultRevisedId = useMemo(() => {
    const derived = versionOptions.filter((item) => DERIVED_KINDS.has(item.kind));
    return derived[derived.length - 1]?.id ?? null;
  }, [versionOptions]);
  const resolvedBaseId = baseArtifactId ?? diff?.base_artifact_id ?? defaultBaseId;
  const resolvedRevisedId = revisedArtifactId ?? diff?.revised_artifact_id ?? defaultRevisedId;
  const versionLabel = (artifactId: string | null | undefined): string => {
    if (!artifactId) return "默认（原稿 → 当前派生稿）";
    const found = versionOptions.find((item) => item.id === artifactId);
    return found ? `${artifactKindLabel(found.kind)} · ${displayArtifactName(found.name)}` : "默认";
  };
  const paragraphs = useMemo(
    () => visibleDiffParagraphs(diff?.paragraphs ?? [], controller.onlyChanges),
    [controller.onlyChanges, diff?.paragraphs],
  );
  const minimapEntries = useMemo(() => diffMinimapEntries(paragraphs), [paragraphs]);
  const changeEntries = useMemo(
    () => minimapEntries.filter((entry) => entry.changeIndex !== null),
    [minimapEntries],
  );
  const totalChanges = changeEntries.length;
  const listRef = useRef<HTMLDivElement | null>(null);
  const [activeChangeState, setActiveChange] = useState(0);
  const activeChange = totalChanges > 0 ? Math.min(activeChangeState, totalChanges - 1) : 0;

  const jumpToChange = (targetChange: number) => {
    if (totalChanges === 0) return;
    const next = stepChangeIndex(targetChange, totalChanges, 0);
    setActiveChange(next);
    const entry = changeEntries.find((item) => item.changeIndex === next);
    if (!entry) return;
    const root = listRef.current;
    if (!root) return;
    const node = root.querySelector(`[data-diff-index="${entry.index}"]`);
    if (node && "scrollIntoView" in node && typeof node.scrollIntoView === "function") {
      node.scrollIntoView({
        behavior: prefersReducedMotion() ? "auto" : "smooth",
        block: "center",
      });
    }
  };

  const jumpToDanger = () => {
    if (typeof document === "undefined") return;
    const node = document.querySelector("[data-diff-danger='true']");
    if (node && "scrollIntoView" in node && typeof node.scrollIntoView === "function") {
      node.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  };

  return (
    <section data-testid="text-diff-viewer" className="space-y-3">
      {controller.error ? (
        <div
          role="alert"
          data-testid="diff-error"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-300 bg-rose-50 px-3 py-2.5 text-xs text-rose-800"
        >
          <span>{controller.error}</span>
          <button
            type="button"
            onClick={() => void controller.refresh()}
            className="rounded border border-rose-300 bg-white px-2.5 py-1 text-xs font-medium text-rose-700 hover:bg-rose-100"
          >
            重试
          </button>
        </div>
      ) : null}

      {controller.noThesisArtifact ? (
        <div
          data-testid="diff-no-thesis"
          className="rounded-xl border border-dashed border-slate-300 bg-white px-4 py-6 text-center text-xs leading-6 text-slate-500"
        >
          尚无论文原稿：请先上传论文，或在第 2 步在线写论文并编译后再查看全稿色差 Diff。
        </div>
      ) : null}

      {diff ? (
        <>
          <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
            <button
              type="button"
              data-testid="diff-refresh"
              disabled={controller.loading}
              onClick={() => void controller.refresh()}
              className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {controller.loading ? "对比中…" : "刷新差异"}
            </button>
            <button
              type="button"
              data-testid="diff-only-changes-toggle"
              aria-pressed={controller.onlyChanges}
              onClick={() => controller.setOnlyChanges(!controller.onlyChanges)}
              className={`rounded border px-2.5 py-1 text-xs ${
                controller.onlyChanges
                  ? "border-slate-900 bg-slate-900 text-white"
                  : "border-slate-300 bg-white text-slate-700 hover:bg-slate-50"
              }`}
            >
              {controller.onlyChanges ? "仅看改动：开（点击看全文）" : "仅看有改动"}
            </button>
            <button
              type="button"
              data-testid="diff-reading-mode"
              onClick={() => setReadingMode((mode) => (mode === "inline" ? "side" : "inline"))}
              className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
            >
              {readingMode === "inline"
                ? "当前：行内红绿（切换并排模式）"
                : "当前：并排对照（切换行内模式）"}
            </button>
            <span className="ml-auto text-[11px] text-slate-500">
              共 {summary?.total_paragraphs ?? paragraphs.length} 段 · 展示 {paragraphs.length} 段
            </span>
            {showVersionPicker ? (
              <div
                data-testid="diff-version-picker"
                className="flex w-full flex-wrap items-center gap-1.5 text-[11px] text-slate-600"
              >
                <label className="flex items-center gap-1">
                  <span>基准版本</span>
                  <select
                    data-testid="diff-base-select"
                    value={baseArtifactId ?? ""}
                    onChange={(event) => setBaseArtifactId(event.target.value || null)}
                    className="max-w-[200px] rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[11px] text-slate-700"
                  >
                    <option value="">默认（原稿 → 当前派生稿）</option>
                    {versionOptions.map((item) => (
                      <option key={item.id} value={item.id}>
                        {versionLabel(item.id)}
                      </option>
                    ))}
                  </select>
                </label>
                <span aria-hidden="true">→</span>
                <label className="flex items-center gap-1">
                  <span>对比版本</span>
                  <select
                    data-testid="diff-revised-select"
                    value={revisedArtifactId ?? ""}
                    onChange={(event) => setRevisedArtifactId(event.target.value || null)}
                    className="max-w-[200px] rounded border border-slate-300 bg-white px-1.5 py-0.5 text-[11px] text-slate-700"
                  >
                    <option value="">默认（原稿 → 当前派生稿）</option>
                    {versionOptions.map((item) => (
                      <option key={item.id} value={item.id}>
                        {versionLabel(item.id)}
                      </option>
                    ))}
                  </select>
                </label>
                <button
                  type="button"
                  data-testid="diff-version-swap"
                  onClick={() => {
                    setBaseArtifactId(resolvedRevisedId ?? null);
                    setRevisedArtifactId(resolvedBaseId ?? null);
                  }}
                  className="rounded border border-slate-300 bg-white px-2 py-0.5 text-[11px] text-slate-700 hover:bg-slate-50"
                >
                  对调方向
                </button>
                <span data-testid="diff-version-current" className="text-[10px] text-slate-500">
                  当前对比：{versionLabel(resolvedBaseId)} → {versionLabel(resolvedRevisedId)}
                </span>
              </div>
            ) : null}
          </div>

          {!diff.has_revisions ? (
            <p
              data-testid="diff-no-revisions"
              className="rounded-xl border border-sky-200 bg-sky-50 px-3 py-2 text-xs leading-5 text-sky-800"
            >
              暂无修订稿（has_revisions=false）：当前展示原稿自对比，应用 ChangeSet
              修改后会显示红绿差异。
            </p>
          ) : null}

          <div className="rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
            <div className="grid gap-2 sm:grid-cols-5">
              {[
                [
                  "修改段落",
                  summary?.modified_count ?? 0,
                  "text-amber-800 bg-amber-50 border-amber-200",
                ],
                [
                  "删除字数",
                  summary?.total_deleted_chars ?? 0,
                  "text-red-800 bg-red-50 border-red-200",
                ],
                [
                  "新增字数",
                  summary?.total_inserted_chars ?? 0,
                  "text-emerald-800 bg-emerald-50 border-emerald-200",
                ],
                [
                  "仅格式变动",
                  summary?.format_only_count ?? 0,
                  "text-sky-800 bg-sky-50 border-sky-200",
                ],
                ["高危告警", summary?.danger_count ?? 0, "text-red-900 bg-red-100 border-red-300"],
              ].map(([label, value, tone]) => (
                <div
                  key={String(label)}
                  className={`rounded-lg border px-2.5 py-2 tabular-nums ${String(tone)}`}
                >
                  <div className="text-[10px] opacity-80">{String(label)}</div>
                  <div className="mt-0.5 font-mono text-lg font-semibold">
                    <AnimatedNumber value={Number(value)} />
                  </div>
                </div>
              ))}
            </div>

            <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
              {media ? (
                <div
                  data-testid={
                    media.intact === false ? "media-integrity-bad" : "media-integrity-ok"
                  }
                  className={`flex flex-wrap items-center gap-2 rounded-lg border px-3 py-2 text-[11px] font-medium ${
                    media.intact === false
                      ? "border-red-400 bg-red-100 text-red-900"
                      : "border-emerald-300 bg-emerald-50 text-emerald-800"
                  }`}
                >
                  <span>{media.intact === false ? "🛑" : "🛡"}</span>
                  <span>
                    {media.intact === false
                      ? `检测到 ${media.lost_objects_count ?? 0} 个图片/公式对象丢失`
                      : "图片与公式 100% 完整（0 丢失）"}
                  </span>
                  <span className="font-mono text-[10px] opacity-80">
                    行内公式图 {media.revised_inline_formulas ?? 0} · 插图{" "}
                    {media.revised_figures ?? 0} · OLE {media.revised_ole_objects ?? 0} · OMML{" "}
                    {media.revised_omml_formulas ?? 0} · 丢失 {media.lost_objects_count ?? 0}
                  </span>
                </div>
              ) : null}
              {(summary?.danger_count ?? 0) > 0 ? (
                <button
                  type="button"
                  data-testid="diff-danger-jump"
                  onClick={jumpToDanger}
                  className="rounded-lg border border-red-400 bg-red-100 px-3 py-1.5 text-[11px] font-semibold text-red-900 hover:bg-red-200"
                >
                  定位首个高危段落（{summary?.danger_count ?? 0} 处）
                </button>
              ) : null}
            </div>
          </div>

          {paragraphs.length === 0 ? (
            <p className="rounded-xl border border-slate-200 bg-white px-3 py-6 text-center text-xs text-slate-500">
              {controller.onlyChanges
                ? "当前没有有改动的段落，关闭「仅看改动」可查看全文。"
                : "暂无可展示的段落。"}
            </p>
          ) : (
            <div className="grid grid-cols-[minmax(0,1fr)_14px] gap-2">
              <div ref={listRef} className="min-w-0 space-y-2">
                {paragraphs.map((item) => (
                  <DiffParagraphCard key={item.index} item={item} mode={readingMode} />
                ))}
              </div>
              <div className="relative">
                <nav
                  data-testid="diff-minimap"
                  aria-label="全文改动分布缩略图"
                  className="sticky top-4 ml-auto flex h-[320px] w-3.5 flex-col gap-0.5 overflow-hidden rounded-full border border-line bg-slate-100/80 p-0.5"
                >
                  {minimapEntries.map((entry) =>
                    entry.tone ? (
                      <button
                        key={entry.index}
                        type="button"
                        data-testid={`diff-minimap-block-${entry.index}`}
                        data-minimap-tone={entry.tone}
                        title={`跳到第 ${entry.index + 1} 段改动`}
                        onClick={() => jumpToChange(entry.changeIndex ?? 0)}
                        style={{ flexGrow: entry.weight, flexBasis: 0 }}
                        className={`min-h-[5px] w-full rounded-full transition hover:brightness-110 ${MINIMAP_TONE_CLASS[entry.tone]}`}
                      />
                    ) : (
                      <span
                        key={entry.index}
                        aria-hidden="true"
                        style={{ flexGrow: entry.weight, flexBasis: 0 }}
                        className="min-h-[2px] w-full rounded-full bg-transparent"
                      />
                    ),
                  )}
                </nav>
              </div>
            </div>
          )}

          {totalChanges > 0 ? (
            <div
              data-testid="diff-jump-pill"
              className="glass-bar fixed bottom-10 right-[var(--workbench-right-inset,1rem)] z-40 flex w-fit items-center gap-1 rounded-full border border-line px-2 py-1 text-[11px] text-ink shadow-lg"
            >
              <span className="px-1 tabular-nums">
                当前改动 <span className="font-semibold">{activeChange + 1}</span> / {totalChanges}
              </span>
              <button
                type="button"
                data-testid="diff-jump-prev"
                onClick={() => jumpToChange(activeChange - 1)}
                className="rounded-full px-2 py-0.5 transition hover:bg-[var(--accent-soft)]"
              >
                ↑ 上一处
              </button>
              <button
                type="button"
                data-testid="diff-jump-next"
                onClick={() => jumpToChange(activeChange + 1)}
                className="rounded-full px-2 py-0.5 transition hover:bg-[var(--accent-soft)]"
              >
                ↓ 下一处
              </button>
            </div>
          ) : null}
        </>
      ) : null}

      {controller.loading && !diff ? (
        <div className="rounded-xl border border-slate-200 bg-white px-4 py-8 text-center text-xs text-slate-500">
          正在计算全稿文字与格式色差 Diff…
        </div>
      ) : null}
    </section>
  );
}
