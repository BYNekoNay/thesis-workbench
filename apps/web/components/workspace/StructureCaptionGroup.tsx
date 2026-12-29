"use client";

import type { StructureDiagnosisController } from "@/hooks/useStructureDiagnosis";

/** 图表题注重编号 + 正文图表引用联动预览（红删绿增、逐条勾选）。 */
export function StructureCaptionGroup({
  controller,
}: {
  controller: StructureDiagnosisController;
}) {
  const { captions, captionReferences, busy } = controller;
  if (captions.length === 0 && captionReferences.length === 0) return null;

  return (
    <div
      className="mt-3 rounded-lg border border-sky-200 bg-sky-50/40 p-2"
      data-testid="structure-caption-group"
    >
      <div className="flex flex-wrap items-center justify-between gap-2 px-1">
        <h4 className="text-xs font-semibold text-slate-800">图表编号与引用联动</h4>
        <span className="text-[10px] text-slate-500">
          题注 {captions.length} 条 · 正文引用 {captionReferences.length} 条（默认全选）
        </span>
      </div>

      {captions.length > 0 ? (
        <div className="mt-2" data-testid="structure-caption-section">
          <p className="px-1 text-[11px] font-medium text-slate-600">
            图表题注重编号（含图形文本框题注）
          </p>
          <ul className="mt-1 max-h-56 space-y-1 overflow-auto">
            {captions.map((item) => {
              const changed = item.currentText !== item.suggestedText;
              return (
                <li
                  key={item.id}
                  data-testid="structure-caption-row"
                  className={`flex flex-wrap items-start gap-2 rounded border px-2 py-1 text-[11px] leading-5 ${
                    item.checked ? "border-sky-200 bg-white" : "border-slate-200 bg-slate-50/60"
                  }`}
                >
                  <input
                    type="checkbox"
                    aria-label={`勾选题注 ${item.currentText}`}
                    checked={item.checked}
                    disabled={busy}
                    onChange={() => controller.toggleCaption(item.id)}
                    data-testid="structure-caption-checkbox"
                  />
                  <span className="min-w-0 flex-1 break-words">
                    {changed ? (
                      <>
                        <span
                          className="text-rose-600 line-through"
                          data-testid="structure-caption-old"
                        >
                          {item.currentText}
                        </span>
                        <span className="mx-1 text-slate-400">→</span>
                        <span
                          className="font-medium text-emerald-700"
                          data-testid="structure-caption-new"
                        >
                          {item.suggestedText}
                        </span>
                      </>
                    ) : (
                      <span className="text-slate-700">{item.suggestedText}</span>
                    )}
                    {item.textbox ? (
                      <span
                        className="ml-1 rounded bg-violet-50 px-1 py-0.5 text-[10px] text-violet-700"
                        data-testid="structure-caption-textbox"
                      >
                        图形文本框
                      </span>
                    ) : null}
                  </span>
                  <span className="font-mono text-[10px] text-slate-400">{item.locator}</span>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}

      {captionReferences.length > 0 ? (
        <div className="mt-2" data-testid="structure-reference-section">
          <p className="px-1 text-[11px] font-medium text-slate-600">正文图表引用同步联动</p>
          <ul className="mt-1 max-h-56 space-y-1 overflow-auto">
            {captionReferences.map((item) => {
              const changed = item.currentText !== item.suggestedText;
              return (
                <li
                  key={item.id}
                  data-testid="structure-reference-row"
                  className={`flex flex-wrap items-start gap-2 rounded border px-2 py-1 text-[11px] leading-5 ${
                    item.checked ? "border-sky-200 bg-white" : "border-slate-200 bg-slate-50/60"
                  }`}
                >
                  <input
                    type="checkbox"
                    aria-label={`勾选引用 ${item.tokenCurrent}`}
                    checked={item.checked}
                    disabled={busy}
                    onChange={() => controller.toggleReference(item.id)}
                    data-testid="structure-reference-checkbox"
                  />
                  <span className="min-w-0 flex-1 break-words">
                    {changed ? (
                      <>
                        <span
                          className="text-rose-600 line-through"
                          data-testid="structure-reference-old"
                        >
                          {item.currentText}
                        </span>
                        <span className="mx-1 text-slate-400">→</span>
                        <span
                          className="font-medium text-emerald-700"
                          data-testid="structure-reference-new"
                        >
                          {item.suggestedText}
                        </span>
                      </>
                    ) : (
                      <span className="text-slate-700">{item.currentText}</span>
                    )}
                  </span>
                  <span className="text-[10px] text-slate-400">{item.reason}</span>
                </li>
              );
            })}
          </ul>
        </div>
      ) : null}
    </div>
  );
}
