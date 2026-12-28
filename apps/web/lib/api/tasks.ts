/** 任务、规则、审计、ChangeSet、Diff、导出与对话等既有工作台端点。 */

import type {
  Artifact,
  AuditReport,
  AutoApplyResult,
  ChangeSet,
  ChangeSetApplyResult,
  ChangeSetConfirmResult,
  ChangeSetRenderResult,
  ChangeSetVerifyResult,
  Confirmation,
  Conversation,
  CreateChangeSetInput,
  EditList,
  EditProposal,
  ExportPreview,
  ExportRequest,
  ExportRequestResult,
  ExtractRulesFromSpecInput,
  ExtractRulesFromSpecResult,
  GenerateSuggestions,
  HealthReport,
  JobOut,
  ManualItem,
  ManualItemList,
  PatchChangeSetItemsInput,
  PreviewDocument,
  RelationsReport,
  RuleCompare,
  RulePack,
  RulePackCatalog,
  RulePackExport,
  RuleVersions,
  SendMessageResult,
  Suggestion,
  SuggestionList,
  Task,
  TaskDetail,
  TaskTextDiffOut,
  TimelineEvent,
  VisualDiffOut,
} from "@/lib/types";
import { type AccessTicket, API_BASE, queryString, requestJson } from "./client";

export type ChangeSetConflictKind =
  | "review_required"
  | "base_stale"
  | "render_unavailable"
  | "rule_pack_not_confirmed"
  | "no_accepted_items"
  | "nothing_to_fix"
  | "not_applicable"
  | "budget_exceeded";

export type ChangeSetConflict = {
  kind: ChangeSetConflictKind;
  code: string;
  status: number;
  message: string;
  changesetId: string | null;
  confirmationId: string | null;
  details: Record<string, unknown>;
};

const CONFLICT_KIND_BY_CODE: Record<string, ChangeSetConflictKind> = {
  changeset_review_required: "review_required",
  changeset_base_stale: "base_stale",
  render_unavailable: "render_unavailable",
  rule_pack_not_confirmed: "rule_pack_not_confirmed",
  changeset_no_accepted_items: "no_accepted_items",
  nothing_to_fix: "nothing_to_fix",
  changeset_not_applicable: "not_applicable",
  llm_budget_exceeded: "budget_exceeded",
};

function stringDetail(details: Record<string, unknown>, key: string): string | null {
  const value = details[key];
  return typeof value === "string" && value.length > 0 ? value : null;
}

export function parseChangeSetConflict(error: unknown): ChangeSetConflict | null {
  if (!(error instanceof Error) || !("status" in error) || !("code" in error)) return null;
  const apiError = error as {
    status: number;
    code: string | null;
    message: string;
    details?: Record<string, unknown>;
  };
  if (apiError.status !== 409 || !apiError.code) return null;
  const kind = CONFLICT_KIND_BY_CODE[apiError.code];
  if (!kind) return null;
  const details = apiError.details ?? {};
  return {
    kind,
    code: apiError.code,
    status: apiError.status,
    message: apiError.message,
    changesetId: stringDetail(details, "changeset_id"),
    confirmationId: stringDetail(details, "confirmation_id"),
    details,
  };
}

export function fetchTaskTextDiff(
  taskId: string,
  options: {
    baseArtifactId?: string | null;
    revisedArtifactId?: string | null;
    onlyChanges?: boolean;
  } = {},
) {
  return requestJson<TaskTextDiffOut>(
    `/api/v1/tasks/${taskId}/diff${queryString({
      base_artifact_id: options.baseArtifactId,
      revised_artifact_id: options.revisedArtifactId,
      only_changes: options.onlyChanges ? true : undefined,
    })}`,
  );
}

export const taskApi = {
  health: () => requestJson<HealthReport>("/api/v1/health"),

  createTask: (goal: string, contentReview: boolean) =>
    requestJson<TaskDetail>("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({ goal, content_review: contentReview }),
    }),

  task: (taskId: string) => requestJson<TaskDetail>(`/api/v1/tasks/${taskId}`),

  listTasks: () => requestJson<{ tasks: Task[] }>("/api/v1/tasks?limit=50"),

  runAudit: (taskId: string) =>
    requestJson<{
      task_id: string;
      report: AuditReport;
      counts: Record<string, number>;
      checksum: string;
      warnings: string[];
    }>(`/api/v1/tasks/${taskId}/audit/run`, { method: "POST" }),

  upload: (taskId: string, file: File, role: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("role", role);
    return requestJson<Artifact>(`/api/v1/tasks/${taskId}/artifacts`, {
      method: "POST",
      body: form,
    });
  },

  resolve: (
    taskId: string,
    confirmationId: string,
    decision: string,
    note?: string,
    items?: Array<Record<string, unknown>>,
  ) =>
    requestJson<TaskDetail>(`/api/v1/tasks/${taskId}/confirmations/${confirmationId}`, {
      method: "POST",
      body: JSON.stringify({ decision, note, ...(items ? { items } : {}) }),
    }),

  run: (taskId: string) =>
    requestJson<TaskDetail>(`/api/v1/tasks/${taskId}/run`, { method: "POST" }),

  pause: (taskId: string) =>
    requestJson<TaskDetail>(`/api/v1/tasks/${taskId}/pause`, { method: "POST" }),

  audit: (taskId: string) => requestJson<AuditReport>(`/api/v1/tasks/${taskId}/audit`),

  relations: (taskId: string) =>
    requestJson<RelationsReport>(`/api/v1/tasks/${taskId}/relations`, { method: "POST" }),

  generateSuggestions: (taskId: string) =>
    requestJson<GenerateSuggestions>(`/api/v1/tasks/${taskId}/suggestions`, {
      method: "POST",
      body: "{}",
    }),

  requestRewriteScope: (taskId: string) =>
    requestJson<Confirmation>(`/api/v1/tasks/${taskId}/suggestions/request-rewrite-scope`, {
      method: "POST",
      body: "{}",
    }),

  suggestions: (taskId: string) =>
    requestJson<SuggestionList>(`/api/v1/tasks/${taskId}/suggestions`),

  decide: (suggestionId: string, decision: "accepted" | "rejected") =>
    requestJson<Suggestion>(`/api/v1/suggestions/${suggestionId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),

  edits: (taskId: string) => requestJson<EditList>(`/api/v1/tasks/${taskId}/edits`),

  rules: (taskId: string) => requestJson<RulePack>(`/api/v1/tasks/${taskId}/rules`),

  updateRules: (taskId: string, rules: { path: string; value: unknown; status: string }[]) =>
    requestJson<RulePack>(`/api/v1/tasks/${taskId}/rules`, {
      method: "PUT",
      body: JSON.stringify({ rules }),
    }),

  requestRuleConfirmation: (taskId: string) =>
    requestJson<Confirmation>(`/api/v1/tasks/${taskId}/rules/request-confirmation`, {
      method: "POST",
    }),

  rulePacks: () => requestJson<RulePackCatalog>("/api/v1/rules/packs"),

  extractRulesFromSpec: (taskId: string, payload: ExtractRulesFromSpecInput) =>
    requestJson<ExtractRulesFromSpecResult>(`/api/v1/tasks/${taskId}/rules/from-spec`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  applySchoolPack: (taskId: string, preset: string) =>
    requestJson<RulePack>(`/api/v1/tasks/${taskId}/rules/school`, {
      method: "POST",
      body: JSON.stringify({ preset }),
    }),

  confirmRules: (taskId: string) =>
    requestJson<RulePack>(`/api/v1/tasks/${taskId}/rules/confirm`, { method: "POST" }),

  ruleVersions: (packId: string) =>
    requestJson<RuleVersions>(`/api/v1/rule-packs/${packId}/versions`),

  compareRuleVersions: (packId: string, fromVersion: number, toVersion: number) =>
    requestJson<RuleCompare>(
      `/api/v1/rule-packs/${packId}/compare?from_version=${fromVersion}&to_version=${toVersion}`,
    ),

  exportRulePack: (packId: string, version?: number) =>
    requestJson<RulePackExport>(
      `/api/v1/rule-packs/${packId}/export${version ? `?version=${version}` : ""}`,
    ),

  importRulePack: (taskId: string, pack: Record<string, unknown>, status = "draft") =>
    requestJson<RulePack>("/api/v1/rule-packs/import", {
      method: "POST",
      body: JSON.stringify({ task_id: taskId, pack, status }),
    }),

  activateArtifact: (taskId: string, artifactId: string) =>
    requestJson<TaskDetail>(`/api/v1/tasks/${taskId}/active-artifact`, {
      method: "POST",
      body: JSON.stringify({ artifact_id: artifactId }),
    }),

  manualItems: (taskId: string) =>
    requestJson<ManualItemList>(`/api/v1/tasks/${taskId}/manual-items`),

  decideManualItem: (
    taskId: string,
    issueId: string,
    status: "acknowledged" | "ignored" | "fixed",
    note?: string,
  ) =>
    requestJson<ManualItem>(`/api/v1/tasks/${taskId}/manual-items/${issueId}/decision`, {
      method: "POST",
      body: JSON.stringify({ status, note }),
    }),

  decideEdit: (editId: string, decision: "accepted" | "rejected") =>
    requestJson<EditProposal>(`/api/v1/edits/${editId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),

  setAutoApply: (taskId: string, enabled: boolean) =>
    requestJson<AutoApplyResult>(`/api/v1/tasks/${taskId}/auto-apply`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),

  exportPreview: (taskId: string) =>
    requestJson<ExportPreview>(`/api/v1/tasks/${taskId}/export-preview`),

  requestExport: (taskId: string, includePdf = false, acknowledgedRisks = false) =>
    requestJson<ExportRequest>(`/api/v1/tasks/${taskId}/export-requests`, {
      method: "POST",
      body: JSON.stringify({ include_pdf: includePdf, acknowledged_risks: acknowledgedRisks }),
    }),

  eventsTicket: (taskId: string) =>
    requestJson<AccessTicket>(`/api/v1/tasks/${taskId}/events-ticket`, { method: "POST" }),

  downloadTicket: (artifactId: string) =>
    requestJson<AccessTicket>(`/api/v1/artifacts/${artifactId}/download-ticket`, {
      method: "POST",
    }),

  imageTicket: (taskId: string, artifactId: string) =>
    requestJson<AccessTicket>(`/api/v1/tasks/${taskId}/artifacts/${artifactId}/images-ticket`, {
      method: "POST",
    }),

  resolveExportRequest: (taskId: string, requestId: string, decision: "approved" | "rejected") =>
    requestJson<ExportRequestResult>(
      `/api/v1/tasks/${taskId}/export-requests/${requestId}/resolve`,
      {
        method: "POST",
        body: JSON.stringify({ decision }),
      },
    ),

  timeline: (taskId: string) =>
    requestJson<{ events: TimelineEvent[] }>(`/api/v1/tasks/${taskId}/timeline`),

  createJob: (taskId: string, kind: string, payload: Record<string, unknown> = {}) =>
    requestJson<JobOut>(`/api/v1/tasks/${taskId}/jobs`, {
      method: "POST",
      body: JSON.stringify({ kind, payload }),
    }),

  listJobs: (taskId: string) => requestJson<JobOut[]>(`/api/v1/tasks/${taskId}/jobs`),

  job: (jobId: string) => requestJson<JobOut>(`/api/v1/jobs/${jobId}`),

  cancelJob: (jobId: string) =>
    requestJson<JobOut>(`/api/v1/jobs/${jobId}/cancel`, { method: "POST" }),

  preview: (taskId: string, artifactId: string) =>
    requestJson<PreviewDocument>(`/api/v1/tasks/${taskId}/artifacts/${artifactId}/preview`),

  previewImageUrl: (taskId: string, artifactId: string, imageId: string, ticket?: string) =>
    `${API_BASE}/api/v1/tasks/${taskId}/artifacts/${artifactId}/images/${imageId}${
      ticket ? `?ticket=${encodeURIComponent(ticket)}` : ""
    }`,

  messages: (taskId: string, afterSeq = 0) =>
    requestJson<Conversation>(`/api/v1/tasks/${taskId}/messages?after_seq=${afterSeq}`),

  sendMessage: (taskId: string, content: string) =>
    requestJson<SendMessageResult>(`/api/v1/tasks/${taskId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),

  resumeMessage: (taskId: string, messageId: string, confirmationId: string) =>
    requestJson<SendMessageResult>(`/api/v1/tasks/${taskId}/messages/${messageId}/resume`, {
      method: "POST",
      body: JSON.stringify({ confirmation_id: confirmationId }),
    }),

  createChangeset: (taskId: string, payload: CreateChangeSetInput) =>
    requestJson<ChangeSet>(`/api/v1/tasks/${taskId}/changesets`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getChangeset: (changesetId: string) =>
    requestJson<ChangeSet>(`/api/v1/changesets/${changesetId}`),

  patchChangesetItems: (changesetId: string, payload: PatchChangeSetItemsInput) =>
    requestJson<ChangeSet>(`/api/v1/changesets/${changesetId}/items`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  confirmChangeset: (changesetId: string) =>
    requestJson<ChangeSetConfirmResult>(`/api/v1/changesets/${changesetId}/confirm`, {
      method: "POST",
    }),

  applyChangeset: (changesetId: string) =>
    requestJson<ChangeSetApplyResult>(`/api/v1/changesets/${changesetId}/apply`, {
      method: "POST",
    }),

  verifyChangeset: (changesetId: string) =>
    requestJson<ChangeSetVerifyResult>(`/api/v1/changesets/${changesetId}/verify`, {
      method: "POST",
    }),

  renderChangeset: (changesetId: string) =>
    requestJson<ChangeSetRenderResult>(`/api/v1/changesets/${changesetId}/render`, {
      method: "POST",
    }),

  visualDiff: (changesetId: string) =>
    requestJson<VisualDiffOut>(`/api/v1/changesets/${changesetId}/visual-diff`, {
      method: "POST",
    }),

  visualDiffImageUrl: (path: string, ticket?: string) =>
    `${API_BASE}${path}${ticket ? `?ticket=${encodeURIComponent(ticket)}` : ""}`,

  fetchTaskTextDiff,
};
