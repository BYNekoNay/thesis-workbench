import { useState } from "react";
import type { Suggestion } from "@/lib/types";
import { DiffText } from "../common/DiffText";
import { LocatorChip } from "../common/LocatorChip";
import { Pill, severityTone } from "../common/Pill";

export function SuggestionPanel({
  suggestions,
  busy,
  hint,
  onGenerate,
  onDecide,
  onApply,
  onLocate,
}: {
  suggestions: Suggestion[];
  busy: string | null;
  hint?: string | null;
  onGenerate: () => void;
  onDecide: (suggestion: Suggestion, decision: "accepted" | "rejected") => void;
  onApply: () => void;
  onLocate: (locator: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const pending = suggestions.filter((item) => item.status === "pending");
  const accepted = suggestions.filter((item) => item.status === "accepted");
  const open = suggestions.filter((item) => item.status !== "rejected");
  const visible = expanded ? open : open.slice(0, 3);

  return (
    <section className="shrink-0 rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-xs font-semibold text-slate-900">
          润色建议
          <span className="ml-1 font-normal text-slate-500">
            待决定 {pending.length} · 已接受 {accepted.length}
          </span>
        </h2>
        <div className="flex gap-1">
          <button
            type="button"
            disabled={busy !== null}
            onClick={onGenerate}
            className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            {busy === "生成润色建议" ? "生成中…" : "生成润色建议"}
          </button>
          <button
            type="button"
            disabled={busy !== null || accepted.length === 0}
            onClick={onApply}
            className="rounded bg-emerald-600 px-1.5 py-0.5 text-[10px] text-white hover:bg-emerald-700 disabled:opacity-40"
          >
            {busy === "应用润色建议" ? "写入中…" : `应用已接受（${accepted.length}）`}
          </button>
        </div>
      </div>

      {hint ? (
        <p className="mt-2 rounded border border-amber-200 bg-amber-50 px-2 py-1.5 text-[11px] leading-5 text-amber-800">
          {hint}
        </p>
      ) : null}

      {visible.length === 0 ? (
        <p className="mt-2 text-[11px] text-slate-400">
          还没有润色建议；点击「生成润色建议」让模型对正文提出修改意见。
        </p>
      ) : (
        <ul className="mt-2 max-h-[28vh] space-y-2 overflow-y-auto">
          {visible.map((suggestion) => (
            <li
              key={suggestion.id}
              className="rounded-lg border border-slate-200 px-2 py-1.5 text-[11px]"
            >
              <div className="flex flex-wrap items-center gap-1.5">
                <Pill tone={severityTone(suggestion.risk === "high" ? "P1" : "P3")}>
                  {suggestion.risk || "low"}
                </Pill>
                <LocatorChip locator={suggestion.locator} onLocate={onLocate} />
                <span className="ml-auto text-slate-400">{suggestion.status}</span>
              </div>
              {suggestion.diff && suggestion.diff.length > 0 ? (
                <div className="mt-1">
                  <DiffText segments={suggestion.diff} />
                </div>
              ) : (
                <p className="mt-1 leading-5 text-slate-700">{suggestion.suggested}</p>
              )}
              {suggestion.reason ? (
                <p className="mt-1 text-[10px] text-slate-500">理由：{suggestion.reason}</p>
              ) : null}
              {suggestion.status === "pending" ? (
                <div className="mt-1 flex gap-1.5">
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => onDecide(suggestion, "accepted")}
                    className="rounded bg-emerald-600 px-2 py-0.5 text-[10px] text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    接受
                  </button>
                  <button
                    type="button"
                    disabled={busy !== null}
                    onClick={() => onDecide(suggestion, "rejected")}
                    className="rounded border border-slate-300 px-2 py-0.5 text-[10px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                  >
                    拒绝
                  </button>
                </div>
              ) : null}
            </li>
          ))}
        </ul>
      )}
      {open.length > 3 ? (
        <button
          type="button"
          onClick={() => setExpanded((value) => !value)}
          className="mt-1 text-[10px] text-sky-700 hover:underline"
        >
          {expanded ? "收起" : `展开全部 ${open.length} 条`}
        </button>
      ) : null}
    </section>
  );
}
