/**
 * 共享类型定义：供工作台前端 API 客户端与页面组件使用。
 */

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
  parent_artifact_id: string | null;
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
  active_artifact_id: string | null;
  content_review: boolean;
  auto_apply_edits: boolean;
  created_at: string;
  updated_at: string;
};

export type AutoApplyResult = {
  task_id: string;
  auto_apply_edits: boolean;
  actions: string[];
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
  checksum: string | null;
  rule_pack?: Record<string, unknown>;
  warnings?: string[];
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

export type EditProposal = {
  id: string;
  task_id: string;
  paragraph_node_id: string;
  locator: string;
  operation: string;
  original: string;
  suggested: string;
  reason: string;
  status: string;
  applied_artifact_id: string | null;
  created_at: string;
  decided_at: string | null;
  applied_at: string | null;
};

export type EditList = {
  task_id: string;
  edits: EditProposal[];
  counts: Record<string, number>;
};

export type ManualItem = {
  id: string;
  task_id: string;
  fingerprint: string;
  category: string | null;
  code: string;
  severity: string | null;
  locator: string | null;
  message: string;
  current: unknown;
  expected: unknown;
  suggested_action: string | null;
  status: string;
  note: string | null;
  created_at: string;
  updated_at: string;
};

export type ManualItemList = {
  task_id: string;
  issues: ManualItem[];
  counts: Record<string, number>;
};

export type ApplyEditsResult = {
  task_id: string;
  artifact: Artifact;
  changes: { locator: string; op: string; old: unknown; new: unknown }[];
  applied_edit_ids: string[];
  skipped: { id?: string; reason: string }[];
  reused: boolean;
  applied_locators: string[];
};

export type ExportPreview = {
  task_id: string;
  audit_checksum: string;
  audit_counts: Record<string, number> | null;
  rule_pack: Record<string, unknown> | null;
  source: Record<string, unknown> | null;
  derived: Record<string, unknown> | null;
  pending_confirmation: { id: string; kind: string; title: string } | null;
  pending_suggestions: number;
  requires_acknowledgement: boolean;
  warnings: string[];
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

export type PreviewCell = {
  text: string;
  colspan?: number;
  rowspan?: number;
};

export type PreviewBlock = {
  seq: number;
  kind: "heading" | "paragraph" | "table" | "figure" | string;
  text?: string;
  level?: number | null;
  style?: string | null;
  rows?: string[][];
  cells?: PreviewCell[][];
  image_id?: string;
  caption?: string | null;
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

export type RuleSource = {
  kind: string;
  file: string | null;
  page: number | null;
  style_name: string | null;
  quote: string | null;
  confidence: number;
};

export type Rule = {
  path: string;
  value: unknown;
  status: string;
  scope: string;
  exceptions: string[];
  source: RuleSource;
};

export type RulePack = {
  pack_id: string;
  version: number;
  status: string;
  school: string;
  college: string | null;
  degree: string | null;
  year: number | null;
  document_type: string;
  checksum: string;
  parent_version: number | null;
  created_at: string;
  rules: Rule[];
  conflicts: Record<string, Rule[]>;
};

export type RuleVersion = {
  version: number;
  status: string;
  checksum: string;
  rule_count: number;
  created_at: string;
  confirmed_at: string | null;
};

export type RuleVersions = {
  pack_id: string;
  versions: RuleVersion[];
};

export type RuleChange = {
  path: string;
  old: unknown;
  new: unknown;
  old_status: string;
  new_status: string;
};

export type RuleDiff = {
  added: string[];
  removed: string[];
  modified: RuleChange[];
};

export type RuleCompare = {
  pack_id: string;
  from_version: number;
  to_version: number;
  diff: RuleDiff;
};

export type RulePackExport = {
  schema_version: string;
  pack_id: string;
  version: number;
  status: string;
  checksum: string;
  exported_at: string;
  pack: RulePack;
};
