import { useState } from "react";
import { PreflightChecklist } from "@/components/common/PreflightChecklist";
import { RedlineSummary } from "@/components/common/RedlineSummary";
import type { ExportPreview } from "@/lib/types";
import { displayArtifactName } from "@/lib/workspace/display";

export function ExportModal({
  preview,
  busy,
  onClose,
  onConfirmExport,
}: {
  preview: ExportPreview;
  busy: boolean;
  onClose: () => void;
  onConfirmExport: (acknowledgedRisks: boolean) => void;
}) {
  const [acknowledged, setAcknowledged] = useState(!preview.requires_acknowledgement);

  const p0 = preview.audit_counts?.P0 ?? 0;
  const p1 = preview.audit_counts?.P1 ?? 0;
  const p2 = preview.audit_counts?.P2 ?? 0;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="w-full max-w-lg overflow-y-auto rounded-xl bg-white p-5 shadow-xl">
        <div className="flex items-center justify-between border-b border-slate-100 pb-3">
          <h3 className="text-base font-semibold text-slate-900">导出打包预览</h3>
          <button type="button" onClick={onClose} className="text-slate-400 hover:text-slate-600">
            ✕
          </button>
        </div>

        <div className="mt-4 space-y-3 text-xs text-slate-600">
          <div className="rounded-lg bg-slate-50 p-3">
            <p className="font-medium text-slate-800">导出内容概要：</p>
            <ul className="mt-1.5 list-disc space-y-1 pl-4">
              <li title={preview.source?.name ? `原稿：${String(preview.source.name)}` : undefined}>
                原稿：
                {preview.source?.name ? displayArtifactName(String(preview.source.name)) : "（无）"}
              </li>
              <li
                title={
                  preview.derived?.name ? `派生稿：${String(preview.derived.name)}` : undefined
                }
              >
                最新派生稿：
                {preview.derived?.name
                  ? displayArtifactName(String(preview.derived.name))
                  : "与原稿相同"}
              </li>
              <li title={`审计校验和：${preview.audit_checksum}`}>
                审计校验已完成 · 待决定润色建议：{preview.pending_suggestions}{" "}
                条（可在右侧「润色建议」面板审阅）
              </li>
            </ul>
            <RedlineSummary redline={preview.redline_diff} testId="export-modal-redline" />
          </div>

          <PreflightChecklist checks={preview.preflight_checks ?? []} />

          {preview.warnings.length > 0 ? (
            <div className="rounded-lg border border-amber-200 bg-amber-50/60 p-3 text-amber-800">
              <p className="font-medium">注意事项：</p>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {preview.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </div>
          ) : null}

          {preview.requires_acknowledgement ? (
            <div className="rounded-lg border border-rose-200 bg-rose-50/70 p-3 text-rose-800">
              <p className="font-semibold text-rose-900">存在高风险或未决议项：</p>
              <p className="mt-1">
                {p0 > 0 ? `P0 严重问题 ${p0} 项；` : ""}
                {p1 > 0 ? `P1 问题 ${p1} 项；` : ""}
                {p2 > 0 ? `P2 问题 ${p2} 项；` : ""}
                {preview.pending_confirmation
                  ? `存在待处理确认单「${preview.pending_confirmation.title}」；`
                  : ""}
              </p>
              <label className="mt-2.5 flex cursor-pointer items-start gap-2 text-rose-900">
                <input
                  type="checkbox"
                  checked={acknowledged}
                  onChange={(e) => setAcknowledged(e.target.checked)}
                  className="mt-0.5 rounded border-rose-300 text-rose-600 focus:ring-rose-500"
                />
                <span className="font-medium">我已知晓上述风险，确认直接导出当前进度打包</span>
              </label>
            </div>
          ) : null}
        </div>

        <div className="mt-5 flex justify-end gap-2 border-t border-slate-100 pt-3">
          <button
            type="button"
            disabled={busy}
            onClick={onClose}
            className="rounded-lg border border-slate-300 px-3 py-1.5 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            取消
          </button>
          <button
            type="button"
            disabled={busy || !acknowledged}
            onClick={() => onConfirmExport(acknowledged)}
            className="rounded-lg bg-slate-900 px-3.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {busy ? "正在提交…" : "提交导出确认"}
          </button>
        </div>
      </div>
    </div>
  );
}
