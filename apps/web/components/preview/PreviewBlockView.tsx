import { useEffect, useState } from "react";
import type { PreviewBlock } from "@/lib/types";
import { apiToken, workbench } from "@/lib/workbench";

const VECTOR_FORMULA_PATTERN = /\.(wmf|emf)(?:$|[?#])/i;
const VECTOR_MIME_PATTERN = /^image\/(?:x-)?(?:wmf|emf)(?:\+xml)?$/i;

function vectorMeta(block: PreviewBlock): { mime: string; isVector: boolean } {
  const extra = block as PreviewBlock & {
    mime_type?: string;
    mime?: string;
    content_type?: string;
    image_mime?: string;
  };
  const mime = extra.mime_type ?? extra.image_mime ?? extra.mime ?? extra.content_type ?? "";
  const imageId = block.image_id ?? "";
  return {
    mime,
    isVector: VECTOR_MIME_PATTERN.test(mime.trim()) || VECTOR_FORMULA_PATTERN.test(imageId),
  };
}

function VectorPlaceholder({ caption }: { caption?: string | null }) {
  return (
    <div
      data-testid="vector-image-placeholder"
      role="img"
      aria-label={caption ?? "Word 矢量公式或图元"}
      className="mx-auto my-3 flex max-w-xl flex-col items-center gap-1.5 rounded-xl border border-dashed border-amber-300 bg-amber-50 px-4 py-5 text-center"
    >
      <span className="rounded-full bg-amber-100 px-2 py-0.5 text-[11px] font-medium text-amber-800">
        Word 矢量公式/图元（WMF/EMF）
      </span>
      <span className="text-xs font-medium text-slate-700">{caption ?? "论文插图"}</span>
      <span className="text-[11px] leading-5 text-slate-500">
        浏览器无法直接渲染该矢量格式，已保留原始公式/图元数据，导出 Word 时原样保留；可下载 DOCX
        查看。
      </span>
    </div>
  );
}

function PreviewFigure({
  block,
  taskId,
  artifactId,
}: {
  block: PreviewBlock;
  taskId: string;
  artifactId: string;
}) {
  const [ticket, setTicket] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const needsTicket = Boolean(apiToken());
  const vector = vectorMeta(block);

  useEffect(() => {
    if (!needsTicket || vector.isVector) return;
    let cancelled = false;
    void workbench
      .imageTicket(taskId, artifactId)
      .then((data) => {
        if (cancelled) return;
        setTicket(data.ticket);
        setFailed(null);
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        setFailed(err instanceof Error ? err.message : String(err));
      });
    return () => {
      cancelled = true;
    };
  }, [artifactId, needsTicket, taskId, vector.isVector]);

  if (vector.isVector) {
    return <VectorPlaceholder caption={block.caption} />;
  }
  if (!block.image_id) {
    return <p className="my-2 text-xs text-slate-400">（此处有图，但未取到图像数据）</p>;
  }
  if (failed) {
    return <p className="my-2 text-xs text-rose-600">（图片加载失败：{failed}）</p>;
  }
  if (loadFailed) {
    return <VectorPlaceholder caption={block.caption} />;
  }
  if (needsTicket && !ticket) {
    return <p className="my-2 text-xs text-slate-400">（正在加载图片…）</p>;
  }
  const encodedId = block.image_id.split("/").map(encodeURIComponent).join("/");
  return (
    <div className="my-3 text-center">
      {/* biome-ignore lint/performance/noImgElement: 图片来自后端动态端点，尺寸未知，不走 next/image */}
      <img
        src={workbench.previewImageUrl(taskId, artifactId, encodedId, ticket ?? undefined)}
        alt={block.caption ?? "论文插图"}
        loading="lazy"
        decoding="async"
        onError={() => setLoadFailed(true)}
        className="mx-auto max-h-80 max-w-full border border-slate-200"
      />
    </div>
  );
}

export const HEADING_SIZE = ["text-xl", "text-lg", "text-base", "text-sm"];

export function PreviewBlockView({
  block,
  taskId,
  artifactId,
}: {
  block: PreviewBlock;
  taskId: string;
  artifactId: string;
}) {
  if (block.kind === "heading") {
    const level = Math.min(Math.max(block.level ?? 1, 1), HEADING_SIZE.length);
    if (!block.text) {
      // 空标题占位：原稿里真实存在的段落，也是审计发现的对象
      return (
        <p
          className={`mb-1 mt-5 font-semibold italic text-slate-400 first:mt-1 ${HEADING_SIZE[level - 1]}`}
        >
          （空标题）
        </p>
      );
    }
    return (
      <p className={`mb-1 mt-5 font-semibold text-slate-900 first:mt-1 ${HEADING_SIZE[level - 1]}`}>
        {block.text}
      </p>
    );
  }

  if (block.kind === "table") {
    const cells = block.cells ?? [];
    const rows = block.rows ?? [];
    if (cells.length === 0 && rows.length === 0) {
      return <p className="my-2 text-xs text-slate-400">（空表格）</p>;
    }
    return (
      <div className="my-3 overflow-x-auto">
        <table className="w-full border-collapse text-xs">
          <tbody>
            {cells.length > 0
              ? cells.map((row, rowIndex) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: 表格行无天然标识，位置即标识
                  <tr key={rowIndex} className={rowIndex === 0 ? "bg-slate-50 font-medium" : ""}>
                    {row.map((cell, cellIndex) => (
                      <td
                        // biome-ignore lint/suspicious/noArrayIndexKey: 单元格位置即标识
                        key={cellIndex}
                        colSpan={cell.colspan ?? 1}
                        rowSpan={cell.rowspan ?? 1}
                        className="border border-slate-300 px-2 py-1 align-top text-slate-700"
                      >
                        {cell.text || "\u00a0"}
                      </td>
                    ))}
                  </tr>
                ))
              : rows.map((row, rowIndex) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: 表格行无天然标识，位置即标识
                  <tr key={rowIndex} className={rowIndex === 0 ? "bg-slate-50 font-medium" : ""}>
                    {row.map((cell, cellIndex) => (
                      <td
                        // biome-ignore lint/suspicious/noArrayIndexKey: 单元格位置即标识
                        key={cellIndex}
                        className="border border-slate-300 px-2 py-1 align-top text-slate-700"
                      >
                        {cell || "\u00a0"}
                      </td>
                    ))}
                  </tr>
                ))}
          </tbody>
        </table>
      </div>
    );
  }

  if (block.kind === "figure") {
    return <PreviewFigure block={block} taskId={taskId} artifactId={artifactId} />;
  }

  if (!block.text) {
    // 公式/空段落占位：保证 equation 类 locator 的回退链有落点
    return <p className="my-2 text-sm italic text-slate-400">（公式或空段落）</p>;
  }
  return <p className="my-2 text-sm leading-7 text-slate-700">{block.text}</p>;
}
