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
  TimelineEvent,
} from "./types";

export type {
  ApplyEditsResult,
  ApplyResult,
  Artifact,
  AuditReport,
  AutoApplyResult,
  ChangeSet,
  ChangeSetApplyResult,
  ChangeSetConfirmResult,
  ChangeSetItem,
  ChangeSetItemDecision,
  ChangeSetKind,
  ChangeSetRenderResult,
  ChangeSetStatus,
  ChangeSetVerifyResult,
  ChatMessage,
  Confirmation,
  ConfirmationItem,
  Conversation,
  CreateChangeSetInput,
  CreateChangeSetItemInput,
  DiffSegment,
  EditList,
  EditProposal,
  ExportBundle,
  ExportPreview,
  ExportRequest,
  ExportRequestResult,
  ExtractRulesFromSpecInput,
  ExtractRulesFromSpecResult,
  Finding,
  GenerateSuggestions,
  HealthCapabilities,
  HealthCheck,
  HealthReport,
  ManualItem,
  ManualItemList,
  PatchChangeSetItemsInput,
  PreviewBlock,
  PreviewDocument,
  RelationIssue,
  RelationsReport,
  RuleCompare,
  RulePack,
  RulePackCatalog,
  RulePackCatalogItem,
  RulePackExport,
  RuleVersions,
  SendMessageResult,
  SpecEvidence,
  Step,
  Suggestion,
  SuggestionList,
  Task,
  TaskDetail,
  TimelineEvent,
  ToolTrace,
} from "./types";

const API_BASE = process.env.NEXT_PUBLIC_TSW_API_BASE_URL ?? "http://127.0.0.1:8000";

export class ApiError extends Error {
  status: number;
  code: string | null;
  details: Record<string, unknown>;

  constructor(
    message: string,
    status: number,
    code: string | null = null,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export type ChangeSetConflictKind = "review_required" | "base_stale" | "render_unavailable";

export type ChangeSetConflict = {
  kind: ChangeSetConflictKind;
  code: string;
  status: number;
  message: string;
  changesetId: string | null;
  confirmationId: string | null;
  details: Record<string, unknown>;
};

function stringDetail(details: Record<string, unknown>, key: string): string | null {
  const value = details[key];
  return typeof value === "string" && value.length > 0 ? value : null;
}

/**
 * 解析 M2-C 三类必须显式引导的 ChangeSet 409：
 * - changeset_review_required：需要批准绑定 changeset_id 的确认单；
 * - changeset_base_stale：论文基线已变更，草稿过期，需要基于最新基线重建；
 * - render_unavailable：当前环境未启用 LibreOffice，降级为 DOCX 块级预览与下载。
 */
export function parseChangeSetConflict(error: unknown): ChangeSetConflict | null {
  if (!(error instanceof ApiError) || error.status !== 409 || !error.code) return null;
  const details = error.details ?? {};
  const changesetId = stringDetail(details, "changeset_id");
  const confirmationId = stringDetail(details, "confirmation_id");
  if (error.code === "changeset_review_required") {
    return {
      kind: "review_required",
      code: error.code,
      status: error.status,
      message: error.message,
      changesetId,
      confirmationId,
      details,
    };
  }
  if (error.code === "changeset_base_stale") {
    return {
      kind: "base_stale",
      code: error.code,
      status: error.status,
      message: error.message,
      changesetId,
      confirmationId,
      details,
    };
  }
  if (error.code === "render_unavailable") {
    return {
      kind: "render_unavailable",
      code: error.code,
      status: error.status,
      message: error.message,
      changesetId,
      confirmationId,
      details,
    };
  }
  return null;
}

export function apiBaseUrl(): string {
  return API_BASE;
}

/** 非 local/test 环境后端要求 Bearer Token；未配置时不附带该请求头。 */
export function apiToken(): string {
  return process.env.NEXT_PUBLIC_TSW_API_TOKEN ?? "";
}

export function fileUrl(path: string): string {
  return `${API_BASE}${path}`;
}

export type AccessTicket = {
  ticket: string;
  expires_in: number;
  url: string;
};

/** 本地/兼容环境可能没有 crypto.randomUUID，回退到 RFC4122 v4 生成器。 */
function newIdempotencyKey(): string {
  const cryptoObj = globalThis.crypto;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") {
    return cryptoObj.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (char) => {
    const rand = Math.floor(Math.random() * 16);
    const value = char === "x" ? rand : (rand & 0x3) | 0x8;
    return value.toString(16);
  });
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!(init?.body instanceof FormData)) {
    headers.set("content-type", "application/json");
  }
  const method = (init?.method ?? "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method) && !headers.has("idempotency-key")) {
    headers.set("idempotency-key", newIdempotencyKey());
  }
  const token = apiToken();
  if (token) headers.set("authorization", `Bearer ${token}`);
  // 不用 AbortSignal.any / AbortSignal.timeout：旧 Node 与部分浏览器内核没有这些 API。
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, 30_000);
  const externalSignal = init?.signal ?? null;
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
      signal: controller.signal,
      cache: "no-store",
    });
  } catch (err) {
    if (timedOut) throw new ApiError("请求超时（30 秒）", 408, "timeout");
    throw err;
  } finally {
    clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);
  }
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`;
    let code: string | null = null;
    let details: Record<string, unknown> = {};
    try {
      const body = (await response.json()) as {
        error?: {
          code?: string;
          message?: string;
          details?: Record<string, unknown> & {
            problems?: Array<{ path?: string; message?: string } | string>;
          };
        };
        detail?: string | Array<{ loc?: Array<string | number>; msg?: string }>;
      };
      if (body.error?.code) code = body.error.code;
      if (body.error?.details && typeof body.error.details === "object") {
        details = body.error.details;
      }
      if (body.error?.message) {
        message = `${body.error.code ?? "error"}：${body.error.message}`;
        const problems = body.error.details?.problems;
        if (Array.isArray(problems) && problems.length > 0) {
          const text = problems
            .map((item) =>
              typeof item === "string"
                ? item
                : `${item.path ?? "字段"} ${item.message ?? ""}`.trim(),
            )
            .join("；");
          message = `${message}（${text}）`;
        }
      } else if (Array.isArray(body.detail)) {
        const text = body.detail
          .map((item) => `${(item.loc ?? []).join(".")}: ${item.msg ?? ""}`)
          .join("；");
        message = `请求校验失败：${text}`;
        code = "validation_error";
      } else if (typeof body.detail === "string") {
        message = body.detail;
      }
    } catch {
      // 非 JSON 错误体：保留 HTTP 状态即可
    }
    throw new ApiError(message, response.status, code, details);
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

  listTasks: () => request<{ tasks: Task[] }>("/api/v1/tasks?limit=50"),

  runAudit: (taskId: string) =>
    request<{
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
    return request<Artifact>(`/api/v1/tasks/${taskId}/artifacts`, {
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
    request<TaskDetail>(`/api/v1/tasks/${taskId}/confirmations/${confirmationId}`, {
      method: "POST",
      body: JSON.stringify({ decision, note, ...(items ? { items } : {}) }),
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

  requestRewriteScope: (taskId: string) =>
    request<Confirmation>(`/api/v1/tasks/${taskId}/suggestions/request-rewrite-scope`, {
      method: "POST",
      body: "{}",
    }),

  requestApplyApproval: (taskId: string) =>
    request<Confirmation>(`/api/v1/tasks/${taskId}/suggestions/request-apply-approval`, {
      method: "POST",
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

  rulePacks: () => request<RulePackCatalog>("/api/v1/rules/packs"),

  extractRulesFromSpec: (taskId: string, payload: ExtractRulesFromSpecInput) =>
    request<ExtractRulesFromSpecResult>(`/api/v1/tasks/${taskId}/rules/from-spec`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  applySchoolPack: (taskId: string, preset: string) =>
    request<RulePack>(`/api/v1/tasks/${taskId}/rules/school`, {
      method: "POST",
      body: JSON.stringify({ preset }),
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

  requestEditBatchApproval: (taskId: string) =>
    request<Confirmation>(`/api/v1/tasks/${taskId}/edits/request-confirmation`, {
      method: "POST",
    }),

  setAutoApply: (taskId: string, enabled: boolean) =>
    request<AutoApplyResult>(`/api/v1/tasks/${taskId}/auto-apply`, {
      method: "POST",
      body: JSON.stringify({ enabled }),
    }),

  exportPreview: (taskId: string) =>
    request<ExportPreview>(`/api/v1/tasks/${taskId}/export-preview`),

  /** 只创建导出确认单，不自动批准；风险勾选随请求落库，由用户在待确认里批准。 */
  requestExport: (taskId: string, includePdf = false, acknowledgedRisks = false) =>
    request<ExportRequest>(`/api/v1/tasks/${taskId}/export-requests`, {
      method: "POST",
      body: JSON.stringify({ include_pdf: includePdf, acknowledged_risks: acknowledgedRisks }),
    }),

  eventsTicket: (taskId: string) =>
    request<AccessTicket>(`/api/v1/tasks/${taskId}/events-ticket`, { method: "POST" }),

  downloadTicket: (artifactId: string) =>
    request<AccessTicket>(`/api/v1/artifacts/${artifactId}/download-ticket`, { method: "POST" }),

  imageTicket: (taskId: string, artifactId: string) =>
    request<AccessTicket>(`/api/v1/tasks/${taskId}/artifacts/${artifactId}/images-ticket`, {
      method: "POST",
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

  previewImageUrl: (taskId: string, artifactId: string, imageId: string, ticket?: string) =>
    `${API_BASE}/api/v1/tasks/${taskId}/artifacts/${artifactId}/images/${imageId}${
      ticket ? `?ticket=${encodeURIComponent(ticket)}` : ""
    }`,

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

  // -------------------------------------------------------------------------
  // M2-B/M2-C 统一 ChangeSet 端点
  // -------------------------------------------------------------------------

  createChangeset: (taskId: string, payload: CreateChangeSetInput) =>
    request<ChangeSet>(`/api/v1/tasks/${taskId}/changesets`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  getChangeset: (changesetId: string) => request<ChangeSet>(`/api/v1/changesets/${changesetId}`),

  patchChangesetItems: (changesetId: string, payload: PatchChangeSetItemsInput) =>
    request<ChangeSet>(`/api/v1/changesets/${changesetId}/items`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),

  confirmChangeset: (changesetId: string) =>
    request<ChangeSetConfirmResult>(`/api/v1/changesets/${changesetId}/confirm`, {
      method: "POST",
    }),

  applyChangeset: (changesetId: string) =>
    request<ChangeSetApplyResult>(`/api/v1/changesets/${changesetId}/apply`, {
      method: "POST",
    }),

  verifyChangeset: (changesetId: string) =>
    request<ChangeSetVerifyResult>(`/api/v1/changesets/${changesetId}/verify`, {
      method: "POST",
    }),

  renderChangeset: (changesetId: string) =>
    request<ChangeSetRenderResult>(`/api/v1/changesets/${changesetId}/render`, {
      method: "POST",
    }),
};
