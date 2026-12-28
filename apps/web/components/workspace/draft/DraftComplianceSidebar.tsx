"use client";

import type { DraftController } from "@/hooks/useDraft";
import type { DraftPreviewAuditOut } from "@/lib/types";

export function DraftComplianceSidebar({
  preview,
  busy,
  onPreviewAudit,
}: {
  preview: DraftPreviewAuditOut | null;
  busy: DraftController["busy"];
  onPreviewAudit: () => void;
}) {
  const counts = preview?.counts ?? {};
  const findings = preview?.findings ?? [];
  return (
    <aside className="rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-slate-900">实时合规</h3>
        <button
          type="button"
          data-testid="preview-audit-button"
          disabled={busy !== null}
          onClick={onPreviewAudit}
          className="rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {busy === "preview" ? "体检中…" : "即时体检"}
        </button>
      </div>
      {preview ? (
        <div className="mt-2 space-y-2" data-testid="preview-audit-result">
          <div className="flex items-center gap-2">
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                preview.compliant ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-800"
              }`}
            >
              {preview.compliant
                ? "合规 · 0 违规"
                : `存在违规 · ${preview.total ?? findings.length} 项`}
            </span>
            {preview.rule_pack_id ? (
              <span className="truncate text-[10px] text-slate-500">
                {preview.rule_pack_id} v{preview.rule_pack_version ?? "—"}
              </span>
            ) : null}
          </div>
          <div className="grid grid-cols-4 gap-1 text-center text-[11px]">
            {(["P0", "P1", "P2", "P3"] as const).map((severity) => (
              <div key={severity} className="rounded bg-slate-50 px-1 py-1">
                <div className="font-semibold text-slate-800">{counts[severity] ?? 0}</div>
                <div className="text-[10px] text-slate-500">{severity}</div>
              </div>
            ))}
          </div>
          <p className="text-[11px] text-slate-500">
            共解析 {preview.paragraph_count} 段 · 可自动修复 {preview.fixable_count ?? 0} 项
          </p>
          {findings.length > 0 ? (
            <ul className="max-h-96 space-y-1.5 overflow-auto">
              {findings.slice(0, 50).map((item) => (
                <li
                  key={`${String(item.rule_path ?? item.code ?? "finding")}-${String(item.message ?? "")}`}
                  className="rounded-lg border border-amber-200 bg-amber-50/60 px-2 py-1.5 text-[11px] leading-4 text-amber-900"
                >
                  <span className="mr-1 font-semibold">{String(item.severity ?? "P?")}</span>
                  <span>{String(item.message ?? "")}</span>
                  {item.rule_path ? (
                    <p className="mt-0.5 font-mono text-[10px] text-amber-700">
                      {String(item.rule_path)}
                    </p>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : (
            <p className="rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-[11px] text-emerald-800">
              当前草稿编译后未发现规则违规，可一键生成标准 Word 进入审阅。
            </p>
          )}
        </div>
      ) : (
        <p className="mt-2 text-[11px] leading-5 text-slate-500">
          点击「即时体检」会在内存中编译当前已保存草稿并跑轻量规则审计，不覆盖已编译原稿；保存完成后也会自动静默体检。
        </p>
      )}
    </aside>
  );
}
