/**
 * 工作台前端 API 客户端：只依赖浏览器 fetch。
 *
 * 默认连本机 8000 端口；部署时设置 `NEXT_PUBLIC_TSW_API_BASE_URL`。
 * 所有错误都收敛成带 code 的 Error，供页面直接展示。
 */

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
  DraftCompileOut,
  DraftOut,
  DraftPreviewAuditOut,
  DraftSaveIn,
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
  ScaffoldIn,
  SendMessageResult,
  Suggestion,
  SuggestionList,
  Task,
  TaskDetail,
  TaskTextDiffOut,
  TimelineEvent,
  UsageLedgerPageOut,
  UsageSummaryOut,
  VisualDiffOut,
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
  DraftCompileOut,
  DraftOut,
  DraftPreviewAuditOut,
  DraftSaveIn,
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
  JobOut,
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
  ScaffoldIn,
  SendMessageResult,
  SpecEvidence,
  Step,
  Suggestion,
  SuggestionList,
  Task,
  TaskDetail,
  TaskTextDiffOut,
  TimelineEvent,
  ToolTrace,
  UsageFeatureBreakdownOut,
  UsageLedgerItemOut,
  UsageLedgerPageOut,
  UsageModelBreakdownOut,
  UsageSummaryOut,
  VisualDiffOut,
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

function stringDetail(details: Record<string, unknown>, key: string): string | null {
  const value = details[key];
  return typeof value === "string" && value.length > 0 ? value : null;
}

/**
 * 解析必须显式引导的 ChangeSet 409：
 * - changeset_review_required：需要批准绑定 changeset_id 的确认单；
 * - changeset_base_stale：论文基线已变更，草稿过期，需要基于最新基线重建；
 * - render_unavailable：当前环境未启用 LibreOffice，降级为 DOCX 块级预览与下载；
 * - rule_pack_not_confirmed / changeset_no_accepted_items / nothing_to_fix /
 *   changeset_not_applicable：M4-A 新增的可操作引导（前往确认规则包 / 去勾选可修项等）；
 * - llm_budget_exceeded：M4-B 任务级 LLM 预算熔断，展示已用/上限调用次数与 Token。
 */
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

export function parseChangeSetConflict(error: unknown): ChangeSetConflict | null {
  if (!(error instanceof ApiError) || error.status !== 409 || !error.code) return null;
  const kind = CONFLICT_KIND_BY_CODE[error.code];
  if (!kind) return null;
  const details = error.details ?? {};
  return {
    kind,
    code: error.code,
    status: error.status,
    message: error.message,
    changesetId: stringDetail(details, "changeset_id"),
    confirmationId: stringDetail(details, "confirmation_id"),
    details,
  };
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
    if (response.status === 402 || code === "quota_exceeded") {
      const used = details.used_tokens ?? "—";
      const limit = details.limit_tokens ?? "—";
      message = `AI 调用配额已用尽（quota_exceeded）：已用 ${String(used)} / 上限 ${String(limit)} Token，请提升配额或等待额度刷新后重试。`;
      code = "quota_exceeded";
    }
    throw new ApiError(message, response.status, code, details);
  }
  return (await response.json()) as T;
}

/** 兼容未来其他页面的配额提示：把 402/quota_exceeded 统一转成可读中文。 */
export function quotaErrorText(error: unknown): string {
  if (error instanceof ApiError && (error.status === 402 || error.code === "quota_exceeded")) {
    const used = error.details.used_tokens ?? "—";
    const limit = error.details.limit_tokens ?? "—";
    return `AI 调用配额已用尽：已用 ${String(used)} / 上限 ${String(limit)} Token，请提升配额或等待额度刷新后重试。`;
  }
  return error instanceof Error ? error.message : String(error);
}

function queryString(params: Record<string, string | number | boolean | undefined | null>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export function fetchTaskTextDiff(
  taskId: string,
  options: {
    baseArtifactId?: string | null;
    revisedArtifactId?: string | null;
    onlyChanges?: boolean;
  } = {},
) {
  return request<TaskTextDiffOut>(
    `/api/v1/tasks/${taskId}/diff${queryString({
      base_artifact_id: options.baseArtifactId,
      revised_artifact_id: options.revisedArtifactId,
      only_changes: options.onlyChanges ? true : undefined,
    })}`,
  );
}

export type UsageFilter = {
  ownerId?: string;
  taskId?: string;
  start?: string;
  end?: string;
  limit?: number;
  offset?: number;
};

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

  suggestions: (taskId: string) => request<SuggestionList>(`/api/v1/tasks/${taskId}/suggestions`),

  decide: (suggestionId: string, decision: "accepted" | "rejected") =>
    request<Suggestion>(`/api/v1/suggestions/${suggestionId}/decision`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),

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

  /** M4-B 异步作业：提交返回 202 + JobOut；进度经任务 SSE（job.* 事件）实时流出。 */
  createJob: (taskId: string, kind: string, payload: Record<string, unknown> = {}) =>
    request<JobOut>(`/api/v1/tasks/${taskId}/jobs`, {
      method: "POST",
      body: JSON.stringify({ kind, payload }),
    }),

  listJobs: (taskId: string) => request<JobOut[]>(`/api/v1/tasks/${taskId}/jobs`),

  job: (jobId: string) => request<JobOut>(`/api/v1/jobs/${jobId}`),

  cancelJob: (jobId: string) => request<JobOut>(`/api/v1/jobs/${jobId}/cancel`, { method: "POST" }),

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

  /** M4-C：生成基线稿与修复稿的 PDF 页级视觉对比（需后端 LibreOffice）。 */
  visualDiff: (changesetId: string) =>
    request<VisualDiffOut>(`/api/v1/changesets/${changesetId}/visual-diff`, {
      method: "POST",
    }),

  /** M4-C：视觉对比图片地址；prod 环境需附带后端签发的短期票据。 */
  visualDiffImageUrl: (path: string, ticket?: string) =>
    `${API_BASE}${path}${ticket ? `?ticket=${encodeURIComponent(ticket)}` : ""}`,

  // -------------------------------------------------------------------------
  // M5-B/M5-C：在线结构化草稿、全稿 Diff 与个人 Token 用量
  // -------------------------------------------------------------------------

  getDraft: (taskId: string) => request<DraftOut>(`/api/v1/tasks/${taskId}/draft`),

  scaffoldDraft: (taskId: string, payload: ScaffoldIn = {}) =>
    request<DraftOut>(`/api/v1/tasks/${taskId}/draft/scaffold`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  saveDraft: (taskId: string, payload: DraftSaveIn) =>
    request<DraftOut>(`/api/v1/tasks/${taskId}/draft`, {
      method: "PUT",
      body: JSON.stringify(payload),
    }),

  compileDraft: (taskId: string) =>
    request<DraftCompileOut>(`/api/v1/tasks/${taskId}/draft/compile`, { method: "POST" }),

  previewDraftAudit: (taskId: string) =>
    request<DraftPreviewAuditOut>(`/api/v1/tasks/${taskId}/draft/preview-audit`, {
      method: "POST",
    }),

  fetchTaskTextDiff,

  usageSummary: (filter: UsageFilter = {}) =>
    request<UsageSummaryOut>(
      `/api/v1/usage/summary${queryString({
        owner_id: filter.ownerId,
        task_id: filter.taskId,
        start: filter.start,
        end: filter.end,
      })}`,
    ),

  usageLedger: (filter: UsageFilter = {}) =>
    request<UsageLedgerPageOut>(
      `/api/v1/usage/ledger${queryString({
        owner_id: filter.ownerId,
        task_id: filter.taskId,
        start: filter.start,
        end: filter.end,
        limit: filter.limit,
        offset: filter.offset,
        format: "json",
      })}`,
    ),

  usageLedgerCsvUrl: (filter: UsageFilter = {}) =>
    `${API_BASE}/api/v1/usage/ledger${queryString({
      format: "csv",
      owner_id: filter.ownerId,
      task_id: filter.taskId,
      start: filter.start,
      end: filter.end,
    })}`,
};
