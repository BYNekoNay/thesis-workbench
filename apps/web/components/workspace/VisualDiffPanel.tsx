"use client";

/**
 * M4-C PDF 页级视觉对比面板：
 * - `capabilities.render_pdf === true` 时一键生成并双栏对照（基线页 / 修复页 / 差异高亮页），
 *   支持页码跳转与「仅看变化页」筛选；
 * - `render_pdf === false` 时优雅降级：提示使用全功能 Docker 镜像解锁，
 *   当前继续使用 DOCX 块级预览与 redline-diff.docx 修订对比稿。
 */

import { useMemo, useState } from "react";
import type { PageDiffOut, VisualDiffOut } from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";

const STATUS_LABEL: Record<string, string> = {
  unchanged: "未变化",
  modified: "已修改",
  added: "新增页",
  removed: "已删除",
};

const STATUS_TONE: Record<string, string> = {
  unchanged: "bg-slate-200 text-slate-700",
  modified: "bg-amber-100 text-amber-800",
  added: "bg-emerald-100 text-emerald-800",
  removed: "bg-rose-100 text-rose-800",
};

function percent(ratio: number): string {
  return `${(ratio * 100).toFixed(2)}%`;
}

function VisualDiffFigure({
  label,
  url,
  emptyText,
  testId,
}: {
  label: string;
  url: string | null;
  emptyText: string;
  testId: string;
}) {
  return (
    <figure className="rounded-lg border border-slate-200 bg-white p-2" data-testid={testId}>
      <figcaption className="mb-1 text-[11px] font-medium text-slate-600">{label}</figcaption>
      {url ? (
        // biome-ignore lint/performance/noImgElement: 图片来自后端动态票据端点，尺寸未知，不走 next/image
        <img
          src={url}
          alt={label}
          loading="lazy"
          decoding="async"
          className="mx-auto max-h-[420px] w-full border border-slate-100 bg-white object-contain"
        />
      ) : (
        <p className="flex h-36 items-center justify-center rounded bg-slate-50 px-2 text-center text-[11px] text-slate-400">
          {emptyText}
        </p>
      )}
    </figure>
  );
}

function figureFor(item: PageDiffOut, role: "base" | "revised" | "highlight", ticket?: string) {
  if (role === "base") {
    return item.base_image_url ? workbench.visualDiffImageUrl(item.base_image_url, ticket) : null;
  }
  if (role === "revised") {
    return item.revised_image_url
      ? workbench.visualDiffImageUrl(item.revised_image_url, ticket)
      : null;
  }
  return item.highlight_image_url
    ? workbench.visualDiffImageUrl(item.highlight_image_url, ticket)
    : null;
}

export function VisualDiffPanel({
  changesetId,
  renderAvailable,
  busy,
}: {
  changesetId: string | null;
  renderAvailable: boolean | undefined;
  busy: boolean;
}) {
  const [result, setResult] = useState<VisualDiffOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(1);
  const [onlyChanged, setOnlyChanged] = useState(false);

  const pages = result?.pages ?? [];
  const visiblePages = useMemo(
    () => (onlyChanged ? pages.filter((item) => item.status !== "unchanged") : pages),
    [onlyChanged, pages],
  );
  const current = visiblePages.find((item) => item.page === page) ?? visiblePages[0] ?? null;
  const currentIndex = current ? visiblePages.findIndex((item) => item.page === current.page) : -1;
  const ticket = result?.ticket ? result.ticket : undefined;

  const generate = async () => {
    if (!changesetId) return;
    setLoading(true);
    setError(null);
    try {
      const data = await workbench.visualDiff(changesetId);
      setResult(data);
      setPage(data.pages[0]?.page ?? 1);
    } catch (err) {
      if (err instanceof ApiError && err.code === "render_unavailable") {
        setError(
          "当前环境未启用 LibreOffice 渲染（409 render_unavailable），无法生成 PDF 页级视觉对比；请切换全功能 Docker 镜像。",
        );
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setLoading(false);
    }
  };

  const toggleOnlyChanged = (checked: boolean) => {
    const next = checked ? pages.filter((item) => item.status !== "unchanged") : pages;
    setOnlyChanged(checked);
    if (next.length > 0 && !next.some((item) => item.page === page)) {
      setPage(next[0]?.page ?? 1);
    }
  };

  const stepPage = (delta: number) => {
    const target = visiblePages[currentIndex + delta];
    if (target) setPage(target.page);
  };

  const renderDisabled = renderAvailable !== true || loading || busy;

  return (
    <section
      className="mt-3 rounded-lg border border-slate-200 bg-slate-50/60 p-3"
      data-testid="visual-diff-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-xs font-semibold text-slate-800">页级视觉对比（PDF）</h3>
        {changesetId && renderAvailable === true ? (
          <button
            type="button"
            data-testid="visual-diff-generate"
            disabled={renderDisabled}
            onClick={() => void generate()}
            className="rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {loading ? "生成中…" : result ? "重新生成页级对比" : "生成页级视觉对比"}
          </button>
        ) : null}
      </div>

      {renderAvailable !== true ? (
        <p
          data-testid="visual-diff-fallback"
          className="mt-2 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-5 text-amber-800"
        >
          当前环境未启用
          LibreOffice（capabilities.render_pdf=false），页级视觉对比不可用。请使用内置 LibreOffice
          与中文字体的全功能 Docker 镜像（docker-compose.full.yml）解锁；当前可继续使用 DOCX
          块级预览与 redline-diff.docx 修订对比稿。
        </p>
      ) : null}

      {!changesetId ? (
        <p className="mt-2 text-[11px] leading-5 text-slate-500">
          应用 ChangeSet 后，可一键生成基线页 / 修复页 / 差异高亮页的页级对照。
        </p>
      ) : null}

      {error ? (
        <p
          data-testid="visual-diff-error"
          className="mt-2 rounded border border-rose-200 bg-rose-50 px-2.5 py-2 text-[11px] leading-5 text-rose-700"
        >
          {error}
        </p>
      ) : null}

      {result ? (
        <div className="mt-3 space-y-2">
          <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-600">
            <span>基线 {result.base_pages} 页</span>
            <span>· 修复 {result.revised_pages} 页</span>
            <span>
              · 页数偏移 {result.page_delta > 0 ? `+${result.page_delta}` : result.page_delta}
            </span>
            <span>· 变化页 {result.changed_pages} 页</span>
            <label className="ml-auto inline-flex items-center gap-1">
              <input
                type="checkbox"
                data-testid="visual-diff-only-changed"
                checked={onlyChanged}
                onChange={(event) => toggleOnlyChanged(event.target.checked)}
              />
              仅看变化页
            </label>
          </div>

          <div className="flex flex-wrap items-center gap-1">
            {visiblePages.map((item) => (
              <button
                key={item.page}
                type="button"
                onClick={() => setPage(item.page)}
                className={`rounded border px-2 py-0.5 text-[11px] ${
                  current?.page === item.page
                    ? "border-slate-800 bg-slate-900 text-white"
                    : "border-slate-300 bg-white text-slate-600 hover:bg-slate-100"
                }`}
              >
                P{item.page} · {STATUS_LABEL[item.status] ?? item.status}
              </button>
            ))}
          </div>

          {visiblePages.length === 0 ? (
            <p className="text-[11px] text-slate-500">当前筛选条件下没有页面（没有变化页）。</p>
          ) : null}

          {current ? (
            <>
              <div className="flex flex-wrap items-center gap-2 text-[11px]">
                <button
                  type="button"
                  disabled={currentIndex <= 0}
                  onClick={() => stepPage(-1)}
                  className="rounded border border-slate-300 bg-white px-2 py-0.5 text-slate-600 hover:bg-slate-100 disabled:opacity-40"
                >
                  上一页
                </button>
                <button
                  type="button"
                  disabled={currentIndex >= visiblePages.length - 1}
                  onClick={() => stepPage(1)}
                  className="rounded border border-slate-300 bg-white px-2 py-0.5 text-slate-600 hover:bg-slate-100 disabled:opacity-40"
                >
                  下一页
                </button>
                <span
                  className={`rounded px-1.5 py-0.5 ${STATUS_TONE[current.status] ?? "bg-slate-200 text-slate-700"}`}
                >
                  {STATUS_LABEL[current.status] ?? current.status}
                </span>
                <span>差异率 {percent(current.diff_ratio)}</span>
                <span className="text-slate-400">
                  基线页 {current.base_page ?? "—"} → 修复页 {current.revised_page ?? "—"}
                </span>
              </div>

              <div className="grid gap-2 lg:grid-cols-2" data-testid="visual-diff-compare">
                <VisualDiffFigure
                  label={`基线页${current.base_page ? ` P${current.base_page}` : ""}`}
                  url={figureFor(current, "base", ticket)}
                  emptyText="该页为修复稿新增，基线无此页"
                  testId="visual-diff-base"
                />
                <VisualDiffFigure
                  label={`修复页${current.revised_page ? ` P${current.revised_page}` : ""}`}
                  url={figureFor(current, "revised", ticket)}
                  emptyText="该页已在修复稿中删除"
                  testId="visual-diff-revised"
                />
              </div>

              <VisualDiffFigure
                label="差异高亮（标红为像素变化区域）"
                url={figureFor(current, "highlight", ticket)}
                emptyText="该页无像素差异"
                testId="visual-diff-highlight"
              />
            </>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
