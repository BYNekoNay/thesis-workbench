/**
 * 工作台前端 API 客户端：只依赖浏览器 fetch。
 *
 * 默认连本机 8000 端口；部署时设置 `NEXT_PUBLIC_TSW_API_BASE_URL`。
 * 所有错误都收敛成带 code 的 Error，供页面直接展示。
 */

const API_BASE = process.env.NEXT_PUBLIC_TSW_API_BASE_URL ?? "http://127.0.0.1:8000";

export function apiBaseUrl(): string {
  return API_BASE;
}

export function fileUrl(path: string): string {
  return `${API_BASE}${path}`;
}

export type HealthCheck = {
  status: "ok" | "unavailable" | "disabled" | "error";
  detail: string;
  required: boolean;
  latency_ms: number | null;
};

export type HealthReport = {
  status: "ok" | "degraded" | "unavailable";
  version: string;
  app_env: string;
  checked_at: string;
  checks: Record<string, HealthCheck>;
};

export type Step = {
  id: string;
  seq: number;
  name: string;
  kind: string;
  status: string;
  started_at: string | null;
  completed_at: string | null;
  output: Record<string, unknown> | null;
};

export type Artifact = {
  id: string;
  kind: string;
  name: string;
  sha256: string;
  size_bytes: number;
  confirmed: boolean;
  created_at: string;
  role: string | null;
  filename: string | null;
  media_type: string | null;
  origin: string;
  download_path: string | null;
};

export type ConfirmationItem = {
  id?: string;
  label?: string;
  detail?: string;
  risk?: string;
  [key: string]: unknown;
};

export type Confirmation = {
  id: string;
  kind: string;
  status: string;
  title: string;
  summary: string | null;
  items: ConfirmationItem[];
  payload: Record<string, unknown> | null;
  result: Record<string, unknown> | null;
  requested_at: string;
  resolved_at: string | null;
  resolved_by: string | null;
  decision_note: string | null;
};

export type Task = {
  id: string;
  status: string;
  goal: string;
  current_step_id: string | null;
  pause_reason: string | null;
  failure_reason: string | null;
  source_artifact_ids: string[];
  content_review: boolean;
  created_at: string;
  updated_at: string;
};

export type TaskDetail = {
  task: Task;
  steps: Step[];
  artifacts: Artifact[];
  confirmations: Confirmation[];
  pending_confirmation: Confirmation | null;
};

export type DiffSegment = { op: "equal" | "insert" | "delete" | string; text: string };

export type Suggestion = {
  id: string;
  task_id: string;
  paragraph_node_id: string;
  locator: string;
  original: string;
  suggested: string;
  reason: string;
  risk: string;
  status: string;
  violations: string[];
  diff: DiffSegment[];
  model_provider: string | null;
  model_name: string | null;
  created_at: string;
  decided_at: string | null;
};

export type SuggestionList = {
  task_id: string;
  suggestions: Suggestion[];
  counts: Record<string, number>;
};

export type GenerateSuggestions = {
  suggestions: Suggestion[];
  pending: number;
  needs_review: number;
  skipped: Record<string, unknown>[];
  warnings: string[];
  sending_scope: { destination: string; external: boolean; paragraphs: string[] };
  degraded: boolean;
};

export type Finding = {
  id: string;
  severity: string;
  rule_path: string;
  message: string;
  locator: string;
  node_id?: string | null;
  current?: unknown;
  expected?: unknown;
  fixable?: boolean;
};

export type AuditReport = {
  counts: Record<string, number>;
  findings: Finding[];
  checksum: string;
  rule_pack?: Record<string, unknown>;
};

export type RelationIssue = {
  code: string;
  severity: string;
  message: string;
  locator: string;
  details?: Record<string, unknown>;
};

export type RelationsReport = {
  counts: Record<string, number>;
  issues: RelationIssue[];
  checksum: string;
};

export type ApplyResult = {
  artifact: Artifact;
  changes: { locator: string; op: string; old: unknown; new: unknown }[];
  applied_suggestion_ids: string[];
  reused: boolean;
};

export type ExportBundle = {
  artifact: Artifact;
  manifest: Record<string, unknown>;
  warnings: string[];
};

export type ExportRequest = {
  id: string;
  task_id: string;
  kind: string;
  status: string;
  include_pdf: boolean;
  artifact_id: string | null;
  created_at: string;
  resolved_at: string | null;
};

export type ExportRequestResult = {
  request: ExportRequest;
  artifact: Artifact | null;
  manifest: Record<string, unknown> | null;
  warnings: string[];
};

export type TimelineEvent = {
  id: string;
  seq: number;
  type: string;
  occurred_at: string;
  actor: string;
  payload: Record<string, unknown>;
};

/**
 * 阅读视图的块。与审计用的 IR 不同，这里保留段落全文与表格的全部单元格。
 */
export type PreviewBlock = {
  seq: number;
  kind: "heading" | "paragraph" | "table" | "figure" | string;
  text?: string;
  level?: number | null;
  style?: string | null;
  rows?: string[][];
  image_id?: string;
  caption?: string | null;
  /** 与 parser 同口径的原稿位置（docx:body/p[3]），点击后预览定位到它。 */
  locator?: string | null;
};

export type PreviewDocument = {
  artifact_id: string;
  role: string | null;
  filename: string;
  format: string;
  blocks: PreviewBlock[];
  stats: Record<string, number>;
  warnings: string[];
};

export type ToolTrace = {
  name: string;
  arguments: Record<string, unknown>;
  status: string;
  detail: string;
};

export type ChatMessage = {
  id: string;
  seq: number;
  role: string;
  content: string;
  tool_traces: ToolTrace[] | null;
  stopped_reason: string | null;
  created_at: string;
};

export type Conversation = {
  conversation_id: string;
  task_id: string;
  messages: ChatMessage[];
};

export type SendMessageResult = {
  conversation_id: string;
  user_message: ChatMessage;
  reply: ChatMessage;
  stopped_reason: string;
  pending_tool: string | null;
  pending_confirmation_id: string | null;
};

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

  exportBundle: (taskId: string) =>
    request<ExportBundle>(`/api/v1/tasks/${taskId}/exports`, {
      method: "POST",
      body: JSON.stringify({ acknowledged_risks: true }),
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
