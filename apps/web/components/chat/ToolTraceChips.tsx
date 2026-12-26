import type { ToolTrace } from "@/lib/types";

const TOOL_STATUS_LABEL: Record<string, string> = {
  ok: "完成",
  error: "报错",
  unknown_tool: "未知工具",
  needs_confirmation: "待授权",
};

export function ToolTraceChips({ traces }: { traces: ToolTrace[] }) {
  return (
    <div className="mt-2 flex flex-wrap gap-1">
      {traces.map((trace, index) => (
        <span
          // biome-ignore lint/suspicious/noArrayIndexKey: 工具调用可能没有稳定 id，位置作兜底
          key={`${trace.name}-${trace.status}-${index}`}
          title={trace.detail || undefined}
          className={`rounded px-1.5 py-0.5 text-[11px] ${
            trace.status === "ok"
              ? "bg-slate-100 text-slate-600"
              : trace.status === "needs_confirmation"
                ? "bg-amber-100 text-amber-800"
                : "bg-rose-50 text-rose-700"
          }`}
        >
          {trace.name} · {TOOL_STATUS_LABEL[trace.status] ?? trace.status}
        </span>
      ))}
    </div>
  );
}
