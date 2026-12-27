/**
 * 工作台纯函数选择器：所有派生状态集中在这里，组件与 hooks 不再各自重复推导。
 */

import type {
  Artifact,
  AuditReport,
  ChatMessage,
  Confirmation,
  Finding,
  TaskDetail,
} from "@/lib/types";

export const VERSIONABLE_KINDS: ReadonlySet<string> = new Set([
  "source_file",
  "edited_docx",
  "patched_docx",
  "rewritten_docx",
]);

export const DERIVED_KINDS: ReadonlySet<string> = new Set([
  "edited_docx",
  "patched_docx",
  "rewritten_docx",
]);

/** 优先展示论文原稿；刷新恢复与上传完成都走这里。 */
export function previewThesisOf(detail: TaskDetail | null | undefined): Artifact | undefined {
  if (!detail) return undefined;
  return detail.artifacts.find((item) => item.kind === "source_file" && item.role === "thesis");
}

/** 用户选中的当前版本；没有选过时返回 undefined。 */
export function activeArtifactOf(detail: TaskDetail | null | undefined): Artifact | undefined {
  if (!detail) return undefined;
  const id = detail.task.active_artifact_id;
  return id ? detail.artifacts.find((item) => item.id === id) : undefined;
}

/** 当前派生稿：优先 active 版本，界面用它作为“最新修复结果”的下载入口。 */
export function latestEditedOf(detail: TaskDetail | null | undefined): Artifact | undefined {
  if (!detail) return undefined;
  const active = activeArtifactOf(detail);
  // 用户显式选中了原稿：当前版本就是原稿，不再把派生稿当“最新副本”。
  if (active && VERSIONABLE_KINDS.has(active.kind)) {
    return DERIVED_KINDS.has(active.kind) ? active : undefined;
  }
  return [...detail.artifacts]
    .filter((item) => DERIVED_KINDS.has(item.kind))
    .sort((a, b) => {
      const byTime = b.created_at.localeCompare(a.created_at);
      return byTime !== 0 ? byTime : b.id.localeCompare(a.id);
    })[0];
}

/** 预览目标：active 版本优先；都没有时退回原稿。 */
export function previewTargetOf(detail: TaskDetail | null | undefined): Artifact | undefined {
  if (!detail) return undefined;
  const active = activeArtifactOf(detail);
  if (active && VERSIONABLE_KINDS.has(active.kind)) return active;
  return latestEditedOf(detail) ?? previewThesisOf(detail);
}

/** 版本历史列表：仅展示可下载的论文版本，按创建时间升序。 */
export function versionArtifactsOf(detail: TaskDetail | null | undefined): Artifact[] {
  if (!detail) return [];
  return detail.artifacts
    .filter(
      (item) =>
        VERSIONABLE_KINDS.has(item.kind) && Boolean(item.download_path) && item.origin !== "inline",
    )
    .sort((a, b) => {
      const byTime = a.created_at.localeCompare(b.created_at);
      return byTime !== 0 ? byTime : a.id.localeCompare(b.id);
    });
}

export type AuditSeverityCounts = {
  P0: number;
  P1: number;
  P2: number;
  P3: number;
  total: number;
};

function numericCount(counts: Record<string, number>, key: string): number {
  const value = counts[key];
  return typeof value === "number" && Number.isFinite(value) && value > 0 ? value : 0;
}

/** 审计概览计数：缺失的严重度补 0，total 为 P0–P3 之和。 */
export function auditCountsOf(report: AuditReport | null | undefined): AuditSeverityCounts {
  const counts = report?.counts ?? {};
  const P0 = numericCount(counts, "P0");
  const P1 = numericCount(counts, "P1");
  const P2 = numericCount(counts, "P2");
  const P3 = numericCount(counts, "P3");
  return { P0, P1, P2, P3, total: P0 + P1 + P2 + P3 };
}

export type SeverityFilter = "all" | "P0" | "P1" | "P2" | "P3";

export function findingsBySeverity(
  report: AuditReport | null | undefined,
  severity: SeverityFilter,
): Finding[] {
  const findings = report?.findings ?? [];
  if (severity === "all") return findings;
  return findings.filter((finding) => finding.severity === severity);
}

/** 可交给 ChangeSet 自动修复的规则路径（去重且保持出现顺序）。 */
export function fixableRulePathsOf(
  report: AuditReport | null | undefined,
  selectedFindingIds?: ReadonlySet<string>,
): string[] {
  const seen = new Set<string>();
  const paths: string[] = [];
  for (const finding of report?.findings ?? []) {
    if (!finding.fixable || !finding.rule_path) continue;
    if (selectedFindingIds && !selectedFindingIds.has(finding.id)) continue;
    if (seen.has(finding.rule_path)) continue;
    seen.add(finding.rule_path);
    paths.push(finding.rule_path);
  }
  return paths;
}

/** 折叠/待确认列表里的 pending 确认单：过滤挂在具体对话消息下的外部调用授权。 */
export function pendingConfirmationsOf(
  detail: TaskDetail | null | undefined,
  messages: ChatMessage[] = [],
): Confirmation[] {
  if (!detail) return [];
  const knownMessageIds = new Set(messages.map((message) => message.id));
  return detail.confirmations.filter((item) => {
    if (item.status !== "pending") return false;
    if (item.kind !== "agent_external_call") return true;
    const messageId = String(item.payload?.message_id ?? "");
    return !messageId || !knownMessageIds.has(messageId);
  });
}

/** 找到绑定某个 ChangeSet 的 changeset_review 确认单（优先待处理，其次最新）。 */
export function changesetConfirmationOf(
  detail: TaskDetail | null | undefined,
  changesetId: string | null | undefined,
): Confirmation | undefined {
  if (!detail || !changesetId) return undefined;
  const matches = detail.confirmations.filter(
    (item) =>
      item.kind === "changeset_review" && String(item.payload?.changeset_id ?? "") === changesetId,
  );
  return matches.find((item) => item.status === "pending") ?? matches[matches.length - 1];
}
