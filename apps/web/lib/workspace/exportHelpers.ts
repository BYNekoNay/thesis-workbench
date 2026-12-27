import type { RedlineDiffInfo } from "../types";

export function redlineDiffFromManifest(
  manifest: Record<string, unknown> | null | undefined,
): RedlineDiffInfo | null {
  const raw = manifest?.redline_diff;
  if (!raw || typeof raw !== "object") return null;
  return raw as RedlineDiffInfo;
}

export function redlineReasonLabel(reason: string | null | undefined): string | null {
  if (!reason) return null;
  const labels: Record<string, string> = {
    no_source: "尚无论文原稿",
    no_derived: "尚无派生稿",
    no_differences: "原稿与派生稿没有差异",
    not_applicable: "源稿或派生稿不是 DOCX 格式",
    generation_failed: "修订对比稿生成失败，已降级跳过",
    storage_unavailable: "产物存储暂不可用",
    artifact_file_missing: "源稿或派生稿文件缺失",
  };
  return labels[reason] ?? reason;
}
