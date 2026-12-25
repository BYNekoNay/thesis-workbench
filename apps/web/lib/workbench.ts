/**
 * 工作台前端 API 客户端：只依赖浏览器 fetch。
 *
 * 默认连本机 8000 端口；部署时设置 `NEXT_PUBLIC_TSW_API_BASE_URL`。
 * 所有错误都收敛成带 code 的 Error，供页面直接展示。
 */

import type {
  ApplyEditsResult,
  ApplyResult,
  Artifact,
  AuditReport,
  AutoApplyResult,
  ChatMessage,
  Confirmation,
  ConfirmationItem,
  Conversation,
  DiffSegment,
  EditList,
  EditProposal,
  ExportBundle,
  ExportPreview,
  ExportRequest,
  ExportRequestResult,
  Finding,
  GenerateSuggestions,
  HealthCheck,
  HealthReport,
  ManualItem,
  ManualItemList,
  PreviewBlock,
  PreviewDocument,
  RelationIssue,
  RelationsReport,
  RuleCompare,
  RulePack,
  RulePackExport,
  RuleVersions,
  SendMessageResult,
  Step,
  Suggestion,
  SuggestionList,
  Task,
  TaskDetail,
  TimelineEvent,
  ToolTrace,
} from "./types";

export type {
  ApplyEditsResult,
  ApplyResult,
  Artifact,
  AuditReport,
  AutoApplyResult,
  ChatMessage,
  Confirmation,
  ConfirmationItem,
  Conversation,
  DiffSegment,
  EditList,
  EditProposal,
  ExportBundle,
  ExportPreview,
  ExportRequest,
  ExportRequestResult,
  Finding,
  GenerateSuggestions,
  HealthCheck,
  HealthReport,
  ManualItem,
  ManualItemList,
  PreviewBlock,
  PreviewDocument,
  RelationIssue,
  RelationsReport,
  RuleCompare,
  RulePack,
  RulePackExport,
  RuleVersions,
  SendMessageResult,
  Step,
  Suggestion,
  SuggestionList,
  Task,
  TaskDetail,
  TimelineEvent,
  ToolTrace,
};

const API_BASE = process.env.NEXT_PUBLIC_TSW_API_BASE_URL ?? "http://127.0.0.1:8000";

export function apiBaseUrl(): string {
  return API_BASE;
}

export function fileUrl(path: string): string {
  return `${API_BASE}${path}`;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!(init?.body instanceof FormData)) {
    headers.set("content-type", "application/json");
  }
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers,
    cache: "no-store",
  });
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`;
    try {
      const body = (await response.json()) as {
        error?: { code?: string; message?: string };
      };
      if (body.error?.message) {
        message = `${body.error.code ?? "error"}：${body.error.message}`;
      }
    } catch {
      // 非 JSON 错误体：保留 HTTP 状态即可
    }
    throw new Error(message);
  }
  return (await response.json()) as T;
}

export const workbench = {
  health: () => request<HealthReport>("/api/v1/health"),

  createTask: (goal: string, contentReview: boolean) =>
    request<TaskDetail>("/api/v1/tasks", {
      method: "POST",
      body: JSON.stringify({ goal, content_review: contentReview }),
    }),

  task: (taskId: string) => request<TaskDetail>(`/api/v1/tasks/${taskId}`),

  upload: (taskId: string, file: File, role: string) => {
    const form = new FormData();
    form.append("file", file);
    form.append("role", role);
    return request<Artifact>(`/api/v1/tasks/${taskId}/artifacts`, {
      method: "POST",
      body: form,
    });
  },

  resolve: (taskId: string, confirmationId: string, decision: string, note?: string) =>
    request<TaskDetail>(`/api/v1/tasks/${taskId}/confirmations/${confirmationId}`, {
      method: "POST",
      body: JSON.stringify({ decision, note }),
    }),

  run: (taskId: string) => request<TaskDetail>(`/api/v1/tasks/${taskId}/run`, { method: "POST" }),

  pause: (taskId: string) =>
    request<TaskDetail>(`/api/v1/tasks/${taskId}/pause`, { method: "POST" }),

  audit: (taskId: string) => request<AuditReport>(`/api/v1/tasks/${taskId}/audit`),

  relations: (taskId: string) =>
    request<RelationsReport>(`/api/v1/tasks/${taskId}/relations`, { method: "POST" }),

  generateSuggestions: (taskId: string) =>
    request<GenerateSuggestions>(`/api/v1/tasks/${taskId}/suggestions`, {
      method: "POST",
      body: "{}",
    }),

  suggestions: (taskId: string) => request<SuggestionList>(`/api/v1/tasks/${taskId}/suggestions`),

  decide: (suggestionId: string, decision: "accepted" | "rejected") =>
    request<Suggestion>(`/api/v1/suggestions/${suggestionId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),

  apply: (taskId: string) =>
    request<ApplyResult>(`/api/v1/tasks/${taskId}/suggestions/apply`, { method: "POST" }),

  edits: (taskId: string) => request<EditList>(`/api/v1/tasks/${taskId}/edits`),

  rules: (taskId: string) => request<RulePack>(`/api/v1/tasks/${taskId}/rules`),

  updateRules: (taskId: string, rules: { path: string; value: unknown; status: string }[]) =>
    request<RulePack>(`/api/v1/tasks/${taskId}/rules`, {
      method: "PUT",
      body: JSON.stringify({ rules }),
    }),

  requestRuleConfirmation: (taskId: string) =>
    request<Confirmation>(`/api/v1/tasks/${taskId}/rules/request-confirmation`, {
      method: "POST",
    }),

  confirmRules: (taskId: string) =>
    request<RulePack>(`/api/v1/tasks/${taskId}/rules/confirm`, { method: "POST" }),

  ruleVersions: (packId: string) => request<RuleVersions>(`/api/v1/rule-packs/${packId}/versions`),

  compareRuleVersions: (packId: string, fromVersion: number, toVersion: number) =>
    request<RuleCompare>(
      `/api/v1/rule-packs/${packId}/compare?from_version=${fromVersion}&to_version=${toVersion}`,
    ),

  exportRulePack: (packId: string, version?: number) =>
    request<RulePackExport>(
      `/api/v1/rule-packs/${packId}/export${version ? `?version=${version}` : ""}`,
    ),

  importRulePack: (taskId: string, pack: Record<string, unknown>, status = "draft") =>
    request<RulePack>("/api/v1/rule-packs/import", {
      method: "POST",
      body: JSON.stringify({ task_id: taskId, pack, status }),
    }),

  activateArtifact: (taskId: string, artifactId: string) =>
    request<TaskDetail>(`/api/v1/tasks/${taskId}/active-artifact`, {
      method: "POST",
      body: JSON.stringify({ artifact_id: artifactId }),
    }),

  manualItems: (taskId: string) => request<ManualItemList>(`/api/v1/tasks/${taskId}/manual-items`),

  decideManualItem: (
    taskId: string,
    issueId: string,
    status: "acknowledged" | "ignored" | "fixed",
    note?: string,
  ) =>
    request<ManualItem>(`/api/v1/tasks/${taskId}/manual-items/${issueId}/decision`, {
      method: "POST",
      body: JSON.stringify({ status, note }),
    }),

  decideEdit: (editId: string, decision: "accepted" | "rejected") =>
    request<EditProposal>(`/api/v1/edits/${editId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),

  applyEdits: (taskId: string) =>
    request<ApplyEditsResult>(`/api/v1/tasks/${taskId}/edits/apply`, { method: "POST" }),

  applyPendingEdits: (taskId: string) =>
    request<ApplyEditsResult>(`/api/v1/tasks/${taskId}/edits/apply-pending`, {
      method: "POST",
    }),

  setAutoApply: (taskId: string, enabled: boolean) =>
    request<AutoApplyResult>(`/api/v1/tasks/${taskId}/auto-apply`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),

  exportPreview: (taskId: string) =>
    request<ExportPreview>(`/api/v1/tasks/${taskId}/export-preview`),

  exportBundle: (taskId: string, acknowledgedRisks = false) =>
    request<ExportBundle>(`/api/v1/tasks/${taskId}/exports`, {
      method: "POST",
      body: JSON.stringify({ acknowledged_risks: acknowledgedRisks }),
    }),

  requestExport: (taskId: string, includePdf = false) =>
    request<ExportRequest>(`/api/v1/tasks/${taskId}/export-requests`, {
      method: "POST",
      body: JSON.stringify({ include_pdf: includePdf }),
    }),

  resolveExportRequest: (taskId: string, requestId: string, decision: "approved" | "rejected") =>
    request<ExportRequestResult>(`/api/v1/tasks/${taskId}/export-requests/${requestId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),

  timeline: (taskId: string) =>
    request<{ events: TimelineEvent[] }>(`/api/v1/tasks/${taskId}/timeline`),

  preview: (taskId: string, artifactId: string) =>
    request<PreviewDocument>(`/api/v1/tasks/${taskId}/artifacts/${artifactId}/preview`),

  previewImageUrl: (taskId: string, artifactId: string, imageId: string) =>
    `${API_BASE}/api/v1/tasks/${taskId}/artifacts/${artifactId}/images/${imageId}`,

  messages: (taskId: string, afterSeq = 0) =>
    request<Conversation>(`/api/v1/tasks/${taskId}/messages?after_seq=${afterSeq}`),

  sendMessage: (taskId: string, content: string) =>
    request<SendMessageResult>(`/api/v1/tasks/${taskId}/messages`, {
      method: "POST",
      body: JSON.stringify({ content }),
    }),

  resumeMessage: (taskId: string, messageId: string, confirmationId: string) =>
    request<SendMessageResult>(`/api/v1/tasks/${taskId}/messages/${messageId}/resume`, {
      method: "POST",
      body: JSON.stringify({ confirmation_id: confirmationId }),
    }),
};
