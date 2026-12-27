import { useEffect, useState } from "react";
import type { PreviewBlock } from "@/lib/types";
import { apiToken, workbench } from "@/lib/workbench";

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
  const needsTicket = Boolean(apiToken());

  useEffect(() => {
    if (!needsTicket) return;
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
  }, [artifactId, needsTicket, taskId]);

  if (!block.image_id) {
    return <p className="my-2 text-xs text-slate-400">（此处有图，但未取到图像数据）</p>;
  }
  if (failed) {
    return <p className="my-2 text-xs text-rose-600">（图片加载失败：{failed}）</p>;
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
