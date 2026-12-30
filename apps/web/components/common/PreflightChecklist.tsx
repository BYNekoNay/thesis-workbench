import type { PreflightCheckItem } from "@/lib/types";
import { LocatorChip } from "./LocatorChip";

const STATUS_META: Record<
  PreflightCheckItem["status"],
  { icon: string; label: string; tone: string; dot: string }
> = {
  pass: {
    icon: "✓",
    label: "通过",
    tone: "bg-emerald-50 text-emerald-700",
    dot: "bg-emerald-500",
  },
  warn: {
    icon: "!",
    label: "提醒",
    tone: "bg-amber-50 text-amber-800",
    dot: "bg-amber-400",
  },
  fail: {
    icon: "×",
    label: "阻断",
    tone: "bg-rose-50 text-rose-700",
    dot: "bg-rose-500",
  },
};

export function PreflightChecklist({
  checks,
  onLocate,
}: {
  checks: PreflightCheckItem[];
  onLocate?: (locator: string) => void;
}) {
  const passCount = checks.filter((item) => item.status === "pass").length;
  const warnCount = checks.filter((item) => item.status === "warn").length;
  const failCount = checks.filter((item) => item.status === "fail").length;

  return (
    <section
      data-testid="preflight-checklist"
      className="rounded-xl border border-slate-200/80 bg-white p-3.5"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <h3 className="text-xs font-semibold tracking-wide text-slate-800">
            交稿前终审 Checklist
          </h3>
          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">
            60 秒放行扫描 · 只读
          </span>
        </div>
        {checks.length > 0 ? (
          <div className="flex items-center gap-1.5 text-[10px] tabular-nums">
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 text-emerald-700">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
              通过 {passCount}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2 py-0.5 text-amber-800">
              <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
              提醒 {warnCount}
            </span>
            <span className="inline-flex items-center gap-1 rounded-full bg-rose-50 px-2 py-0.5 text-rose-700">
              <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
              阻断 {failCount}
            </span>
          </div>
        ) : null}
      </div>

      {checks.length === 0 ? (
        <p className="mt-2 text-[11px] text-slate-500">
          打开导出预览后将自动执行 7 项交稿终审扫描。
        </p>
      ) : (
        <ul className="mt-2 grid grid-cols-1 gap-1.5 xl:grid-cols-2">
          {checks.map((check) => {
            const meta = STATUS_META[check.status];
            return (
              <li
                key={check.key}
                data-testid={`preflight-check-${check.key}`}
                className="flex min-w-0 items-start gap-2 rounded-lg border border-slate-100 bg-slate-50/60 px-2.5 py-2"
              >
                <span
                  className={`mt-0.5 inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full text-[9px] font-bold ${meta.tone}`}
                  title={meta.label}
                >
                  {meta.icon}
                </span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5">
                    <span className="text-[11px] font-medium leading-4 text-slate-800">
                      {check.label}
                    </span>
                    {(check.count ?? 0) > 0 ? (
                      <span className="rounded bg-slate-200/70 px-1 text-[10px] font-semibold tabular-nums text-slate-600">
                        {check.count}
                      </span>
                    ) : null}
                    {check.locator ? (
                      <LocatorChip locator={check.locator} onLocate={onLocate} />
                    ) : null}
                  </div>
                  <p className="mt-0.5 text-[10px] leading-4 text-slate-500">{check.detail}</p>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
