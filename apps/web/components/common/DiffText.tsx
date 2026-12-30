import type { DiffSegment } from "@/lib/types";

export function DiffText({ segments }: { segments: DiffSegment[] }) {
  return (
    <p className="text-sm leading-7 text-slate-700">
      {segments.map((segment, index) => {
        const key = `${segment.op}-${index}`;
        if (segment.op === "insert") {
          return (
            <ins
              key={key}
              className="diff-insert rounded bg-emerald-50 px-0.5 text-emerald-800 no-underline dark:bg-emerald-500/20 dark:text-emerald-300"
            >
              {segment.text}
            </ins>
          );
        }
        if (segment.op === "delete") {
          return (
            <del key={key} className="rounded bg-rose-50 px-0.5 text-rose-700">
              {segment.text}
            </del>
          );
        }
        return <span key={key}>{segment.text}</span>;
      })}
    </p>
  );
}
