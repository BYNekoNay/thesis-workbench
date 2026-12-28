import type {
  ArtifactOut,
  AuditOut,
  AutoApplyOut,
  ChangeSetApplyOut,
  ChangeSetConfirmOut,
  ChangeSetItemDecisionIn,
  ChangeSetItemIn,
  ChangeSetItemOut,
  ChangeSetOut,
  ChangeSetRenderOut,
  ChangeSetVerifyOut,
  CheckOut,
  ConfirmationOut,
  ConversationOut,
  CreateChangeSetIn,
  DiffSpan,
  DraftAiAssistIn,
  EditListOut,
  EditOut,
  EventOut,
  ExportBundleOut,
  ExportPreviewOut,
  ExportRequestOut,
  ExtractRulesFromSpecIn,
  ExtractRulesFromSpecOut,
  HealthCapabilitiesOut,
  HealthOut,
  IssueListOut,
  IssueOut,
  MessageOut,
  PatchChangeSetItemsIn,
  RelationsOut,
  ResolveExportRequestOut,
  RuleCompareOut,
  RuleOut,
  RulePackCatalogItemOut,
  RulePackCatalogOut,
  RulePackExportOut,
  RulePackOut,
  RuleSourceOut,
  RuleVersionOut,
  RuleVersionsOut,
  SendMessageOut,
  SpecEvidenceOut,
  StepOut,
  SuggestionBatchOut,
  SuggestionListOut,
  SuggestionOut,
  TaskDetailOut,
  TaskOut,
} from "./api.generated";

/**
 * 前端共享类型：后端 DTO 全部直接来自 api.generated.ts（唯一事实来源），
 * 本文件只保留前端视图语义别名与少量 UI 状态类型，不再手写重复 DTO。
 */
export type * from "./api.generated";

export type HealthCheck = CheckOut;
export type HealthCapabilities = HealthCapabilitiesOut;
export type HealthReport = HealthOut;
export type Step = StepOut;
export type Artifact = ArtifactOut;
export type AutoApplyResult = AutoApplyOut;
export type Task = Omit<
  TaskOut,
  | "active_artifact_id"
  | "auto_apply_edits"
  | "content_review"
  | "current_step_id"
  | "failure_reason"
  | "owner_id"
  | "pause_reason"
  | "source_artifact_ids"
> & {
  active_artifact_id: string | null;
  auto_apply_edits: boolean;
  content_review: boolean;
  current_step_id: string | null;
  failure_reason: string | null;
  owner_id: string;
  pause_reason: string | null;
  source_artifact_ids: string[];
};

export type ConfirmationItem = {
  id?: string;
  label?: string;
  detail?: string;
  risk?: string;
  [key: string]: unknown;
};

export type Confirmation = Omit<ConfirmationOut, "items"> & {
  items: ConfirmationItem[];
};

export type TaskDetail = Omit<TaskDetailOut, "task" | "confirmations" | "pending_confirmation"> & {
  task: Task;
  confirmations: Confirmation[];
  pending_confirmation: Confirmation | null;
};

export type DiffSegment = DiffSpan;

export type Suggestion = Omit<SuggestionOut, "diff"> & { diff: DiffSegment[] };
export type SuggestionList = Omit<SuggestionListOut, "suggestions"> & {
  suggestions: Suggestion[];
};
export type GenerateSuggestions = Omit<SuggestionBatchOut, "suggestions"> & {
  suggestions: Suggestion[];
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

export type AuditReport = Omit<
  AuditOut,
  "task_id" | "counts" | "findings" | "checksum" | "rule_pack"
> & {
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

export type RelationsReport = Omit<RelationsOut, "issues"> & { issues: RelationIssue[] };

export type ApplyResult = {
  artifact: Artifact;
  changes: { locator: string; op: string; old: unknown; new: unknown }[];
  applied_suggestion_ids: string[];
  reused: boolean;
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

export type EditProposal = EditOut;
export type EditList = EditListOut;
export type ManualItem = IssueOut;
export type ManualItemList = IssueListOut;

export type RedlineDiffInfo = {
  included: boolean;
  reason?: string | null;
  path?: string | null;
  text_changes?: number;
  format_changes?: number;
  skipped_complex?: number;
  paragraphs_inserted?: number;
  paragraphs_deleted?: number;
  summary_count?: number;
  error?: string | null;
  source_type?: string;
  result_type?: string;
};

export type ExportPreview = Omit<ExportPreviewOut, "pending_confirmation" | "redline_diff"> & {
  pending_confirmation: { id: string; kind: string; title: string } | null;
  redline_diff?: RedlineDiffInfo | null;
};

export type ExportBundle = ExportBundleOut;
export type ExportRequest = ExportRequestOut;
export type ExportRequestResult = Omit<
  ResolveExportRequestOut,
  "artifact" | "manifest" | "warnings"
> & {
  artifact: Artifact | null;
  manifest: Record<string, unknown> | null;
  warnings: string[];
};

export type TimelineEvent = EventOut;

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

export type ChatMessage = Omit<MessageOut, "tool_traces"> & {
  tool_traces: ToolTrace[] | null;
};

export type Conversation = Omit<ConversationOut, "messages"> & {
  messages: ChatMessage[];
};

export type SendMessageResult = Omit<SendMessageOut, "user_message" | "reply"> & {
  user_message: ChatMessage;
  reply: ChatMessage;
};

export type RuleSource = RuleSourceOut;
export type Rule = RuleOut;
export type RulePack = RulePackOut;
export type RuleVersion = RuleVersionOut;
export type RuleVersions = RuleVersionsOut;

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

export type RuleCompare = Omit<RuleCompareOut, "diff"> & { diff: RuleDiff };

export type RulePackExport = Omit<RulePackExportOut, "pack"> & { pack: RulePack };
export type RulePackCatalogItem = RulePackCatalogItemOut;
export type RulePackCatalog = RulePackCatalogOut;
export type ExtractRulesFromSpecInput = ExtractRulesFromSpecIn;
export type SpecEvidence = SpecEvidenceOut;
export type ExtractRulesFromSpecResult = ExtractRulesFromSpecOut;

export type ChangeSetKind = NonNullable<CreateChangeSetIn["kind"]>;
export type ChangeSetStatus =
  | "draft"
  | "pending_review"
  | "approved"
  | "rejected"
  | "applied"
  | "stale"
  | "superseded";
export type ChangeSetItemStatus =
  | "proposed"
  | "accepted"
  | "rejected"
  | "skipped"
  | "applied"
  | "conflict";
export type ChangeSetItemSource = NonNullable<ChangeSetItemIn["source"]>;
export type ChangeSetItem = ChangeSetItemOut;
export type ChangeSet = Omit<ChangeSetOut, "items"> & { items: ChangeSetItem[] };
export type CreateChangeSetItemInput = ChangeSetItemIn;
export type CreateChangeSetInput = CreateChangeSetIn;
export type ChangeSetItemDecision = ChangeSetItemDecisionIn;
export type PatchChangeSetItemsInput = PatchChangeSetItemsIn;
export type ChangeSetConfirmResult = Omit<ChangeSetConfirmOut, "changeset"> & {
  changeset: ChangeSet;
};

export type ChangeSetChange = {
  locator: string;
  op: string;
  old: unknown;
  new: unknown;
};

export type ChangeSetSkipped = {
  id?: string;
  reason: string;
  [key: string]: unknown;
};

export type ChangeSetApplyResult = Omit<ChangeSetApplyOut, "changeset" | "changes" | "skipped"> & {
  changeset: ChangeSet;
  changes: ChangeSetChange[];
  skipped: ChangeSetSkipped[];
};

export type ChangeSetVerifyResult = ChangeSetVerifyOut;
export type ChangeSetRenderResult = ChangeSetRenderOut;
export type DraftAiAssistMode = DraftAiAssistIn["mode"];
