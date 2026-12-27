import type { Artifact } from "../types";

export function isSpecDocument(artifact: Artifact): boolean {
  const name = (artifact.filename ?? artifact.name ?? "").toLowerCase();
  return name.endsWith(".docx") || name.endsWith(".pdf");
}

/**
 * 规范文档候选列表：过滤论文源稿（role=thesis），优先展示 guideline 规范文档，
 * 其余可用文档保持原顺序排在后面。
 */
export function pickSpecArtifacts(artifacts: Artifact[]): Artifact[] {
  const candidates = artifacts.filter((item) => isSpecDocument(item) && item.role !== "thesis");
  const guidelines = candidates.filter((item) => item.role === "guideline");
  const others = candidates.filter((item) => item.role !== "guideline");
  return [...guidelines, ...others];
}

export function countHiddenThesisSpecs(artifacts: Artifact[]): number {
  return artifacts.filter((item) => isSpecDocument(item) && item.role === "thesis").length;
}
