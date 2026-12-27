import type { RedlineDiffInfo } from "@/lib/types";
import { redlineReasonLabel } from "@/lib/workspace/exportHelpers";

/**
 * 导出预览与导出结果中的 Word 修订对比稿状态徽标。
 * 透出 text_changes / format_changes / skipped_complex 统计；复杂段落被跳过时提醒人工核对。
 */
export function RedlineSummary({
  redline,
  testId = "redline-summary",
}: {
  redline?: RedlineDiffInfo | null;
  testId?: string;
}) {
  if (!redline) return null;
  if (!redline.included) {
    const reason = redlineReasonLabel(redline.reason);
    if (!reason) return null;
    return (
      <p
        data-testid={testId}
        className="mt-2 rounded border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-[11px] leading-5 text-slate-500"
      >
        未生成 Word 修订对比稿：{reason}
      </p>
    );
  }
  const textChanges = redline.text_changes ?? 0;
  const formatChanges = redline.format_changes ?? 0;
  const skippedComplex = redline.skipped_complex ?? 0;
  return (
    <div
      data-testid={testId}
      className="mt-2 rounded-lg border border-emerald-200 bg-emerald-50/70 px-2.5 py-2 text-[11px] leading-5 text-emerald-900"
    >
      <span className="inline-flex items-center rounded-full bg-emerald-600 px-2 py-0.5 text-[10px] font-medium text-white">
        含 Word 原生修订对比稿（redline-diff.docx）
      </span>
      <p data-testid={`${testId}-stats`} className="mt-1 text-emerald-800">
        文本修订 {textChanges} 处 · 版式说明 {formatChanges} 处 · 跳过复杂段落 {skippedComplex} 处
      </p>
      {skippedComplex > 0 ? (
        <p
          data-testid={`${testId}-skipped-warning`}
          className="mt-1 rounded bg-amber-50 px-2 py-1 text-amber-800"
        >
          有 {skippedComplex} 个含图片 / 公式 / 超链接 / 批注等复杂元素的段落未做自动重写，请在 Word
          中打开修订对比稿逐条人工核对。
        </p>
      ) : null}
    </div>
  );
}
