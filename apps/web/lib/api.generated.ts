// 本文件由 scripts/gen_ts_types.py 从 packages/contracts/openapi.json 自动生成。
// 请勿手工编辑；运行 `python scripts/gen_ts_types.py` 重新生成。
/* eslint-disable */
// biome-ignore-all lint: generated file

export type AcademicCheckOut = {
  counts: Record<string, number>;
  issues: Array<AcademicIssueOut>;
  keyword_alignment: KeywordAlignmentOut;
  task_id: string;
  warnings?: Array<string>;
};

export type AcademicIssueOut = {
  category: string;
  category_label: string;
  code: string;
  locator: string;
  matched_text: string;
  node_id: string;
  paragraph_text: string;
};

export type AcademicProposeIn = {
  items: Array<AcademicProposeItemIn>;
};

export type AcademicProposeItemIn = {
  locator: string;
  matched_text: string;
  note?: string | null;
  suggested_text?: string | null;
};

export type ActivateArtifactIn = {
  artifact_id: string;
};

export type AppliedHeadingOut = {
  locator: string;
  new_level: 1 | 2 | 3;
  new_text: string;
  old_level?: number | null;
  old_text: string;
  restyled?: boolean;
  rewritten?: boolean;
  style_name?: string | null;
};

export type ApplyArtifactOut = {
  download_path?: string | null;
  filename?: string | null;
  id: string;
  kind: string;
  media_type?: string | null;
  name: string;
  origin?: string;
  parent_artifact_id?: string | null;
  reused?: boolean;
  sha256: string;
  size_bytes: number;
};

export type ApplyAuditOut = {
  artifact_id: string;
  checksum?: string | null;
  counts?: Record<string, number>;
  findings?: Array<Record<string, unknown>>;
  fixable_count?: number;
  rule_pack?: Record<string, unknown> | null;
  total?: number;
};

export type ApplyDiffOut = {
  summary: DiffSummary;
};

export type ApplySafetyOut = {
  body_deleted_chars?: number;
  lost_objects_count?: number;
  media_intact?: boolean;
  media_integrity: MediaIntegrity;
  object_loss_detected?: boolean;
  paragraph_count_after?: number;
  paragraph_count_before?: number;
};

export type ArtifactBriefOut = {
  download_path?: string | null;
  filename?: string | null;
  id: string;
  kind: string;
  media_type?: string | null;
  name: string;
  origin?: string;
  parent_artifact_id?: string | null;
  sha256: string;
  size_bytes: number;
};

export type ArtifactOut = {
  confirmed: boolean;
  created_at: string;
  download_path?: string | null;
  filename?: string | null;
  id: string;
  kind: string;
  media_type?: string | null;
  name: string;
  origin?: string;
  parent_artifact_id?: string | null;
  role?: string | null;
  sha256: string;
  size_bytes: number;
};

export type AuditExportOut = {
  artifacts: Array<Record<string, unknown>>;
  audit_reports: Array<Record<string, unknown>>;
  checksum: string;
  confirmations: Array<Record<string, unknown>>;
  derived_artifacts: Array<Record<string, unknown>>;
  documents: Array<Record<string, unknown>>;
  edits: Array<Record<string, unknown>>;
  events: Array<Record<string, unknown>>;
  generated_at: string;
  issue_decisions: Array<Record<string, unknown>>;
  model_calls: Array<Record<string, unknown>>;
  patch_plans: Array<Record<string, unknown>>;
  rewrite_applications: Array<Record<string, unknown>>;
  rule_pack: Record<string, unknown> | null;
  schema_version: string;
  suggestion_plans: Array<Record<string, unknown>>;
  suggestions: Array<Record<string, unknown>>;
  summary: Record<string, unknown>;
  task: Record<string, unknown>;
};

export type AuditOut = {
  checksum?: string | null;
  counts?: Record<string, number>;
  findings?: Array<Record<string, unknown>>;
  rule_pack?: Record<string, unknown> | null;
  task_id: string;
};

export type AuditRunOut = {
  checksum: string;
  counts: Record<string, number>;
  report: Record<string, unknown>;
  task_id: string;
  warnings?: Array<string>;
};

export type AuthTokenOut = {
  access_token: string;
  expires_in: number;
  token_type?: string;
  user: UserOut;
};

export type AutoApplyIn = {
  enabled: boolean;
};

export type AutoApplyOut = {
  actions: Array<string>;
  auto_apply_edits: boolean;
  task_id: string;
};

export type Body_upload_artifact_api_v1_tasks__task_id__artifacts_post = {
  file: string;
  role?: string;
};

export type CaptionApplyItemIn = {
  accepted?: boolean;
  id?: string | null;
  locator?: string | null;
  occurrence_index?: number | null;
  textbox?: boolean | null;
  textbox_index?: number | null;
};

export type CaptionDiagnosisOut = {
  action: "keep" | "renumber";
  chapter?: number | null;
  current_text: string;
  id: string;
  kind: "figure" | "table";
  locator: string;
  new_number: string;
  old_number: string;
  reason: string;
  seq: number;
  suggested_text: string;
  textbox?: boolean;
  textbox_index?: number | null;
};

export type CaptionReferenceOut = {
  caption_id: string;
  caption_locator: string;
  current_text: string;
  current_token: string;
  end: number;
  id: string;
  kind: "figure" | "table";
  locator: string;
  new_number: string;
  occurrence_index?: number;
  old_number: string;
  reason: string;
  replacement_text: string;
  start: number;
  suggested_text: string;
  suggested_token: string;
};

export type ChangeSetApplyOut = {
  applied_edit_ids: Array<string>;
  applied_item_ids: Array<string>;
  applied_suggestion_ids: Array<string>;
  artifact: ArtifactOut;
  changes: Array<Record<string, unknown>>;
  changeset: ChangeSetOut;
  reused: boolean;
  skipped: Array<Record<string, unknown>>;
};

export type ChangeSetConfirmOut = {
  changeset: ChangeSetOut;
  confirmation_id: string;
  confirmation_status: string;
};

export type ChangeSetItemDecisionIn = {
  decision: "accepted" | "proposed" | "rejected";
  item_id: string;
};

export type ChangeSetItemIn = {
  after?: unknown | null;
  before?: unknown | null;
  diff?: unknown | null;
  locator: string;
  node_id?: string | null;
  operation: string;
  order_no?: number | null;
  reason?: string;
  risk?: "high" | "low" | "medium";
  severity?: string | null;
  source?: "audit_rule" | "edit" | "layout_fix" | "manual" | "suggestion";
  source_ref?: string;
  status?: "accepted" | "proposed" | "rejected";
  target?: Record<string, unknown>;
};

export type ChangeSetItemOut = {
  after?: unknown | null;
  before?: unknown | null;
  changeset_id: string;
  created_at: string;
  decided_at?: string | null;
  diff?: unknown | null;
  id: string;
  locator: string;
  node_id?: string | null;
  operation: string;
  order_no: number;
  reason: string;
  risk: string;
  severity?: string | null;
  source: string;
  source_ref: string;
  status: string;
  target: Record<string, unknown>;
  task_id: string;
};

export type ChangeSetOut = {
  applied_artifact_id?: string | null;
  applied_at?: string | null;
  approval_id?: string | null;
  approved_at?: string | null;
  base_artifact_id: string;
  base_sha256: string;
  created_at: string;
  id: string;
  items?: Array<ChangeSetItemOut>;
  kind: string;
  result?: Record<string, unknown> | null;
  source_refs?: Record<string, unknown> | null;
  status: string;
  summary?: string | null;
  task_id: string;
  title: string;
  updated_at: string;
};

export type ChangeSetRenderOut = {
  artifact: ArtifactOut;
  changeset_id: string;
  page_count: number;
};

export type ChangeSetVerifyOut = {
  changeset_id: string;
  checksum: string;
  counts: Record<string, number>;
  needs_review: Array<Record<string, unknown>>;
  remaining: Array<Record<string, unknown>>;
  resolved: Array<Record<string, unknown>>;
};

export type CheckOut = {
  detail: string;
  latency_ms?: number | null;
  required?: boolean;
  status: "disabled" | "error" | "ok" | "unavailable";
};

export type CommentProposeIn = {
  items: Array<CommentProposeItemIn>;
};

export type CommentProposeItemIn = {
  comment_id: string;
  note?: string | null;
  suggested_text?: string | null;
};

export type ConfirmationOut = {
  decision_note?: string | null;
  id: string;
  items: Array<Record<string, unknown>>;
  kind: string;
  payload?: Record<string, unknown> | null;
  requested_at: string;
  resolved_at?: string | null;
  resolved_by?: string | null;
  result?: Record<string, unknown> | null;
  status: string;
  summary?: string | null;
  title: string;
};

export type ConversationOut = {
  conversation_id: string;
  messages: Array<MessageOut>;
  task_id: string;
};

export type CreateChangeSetIn = {
  base_artifact_id?: string | null;
  edit_ids?: Array<string> | null;
  items?: Array<ChangeSetItemIn> | null;
  kind?: "edit" | "layout" | "mixed" | "rewrite" | null;
  rule_paths?: Array<string>;
  source_refs?: Record<string, unknown>;
  suggestion_ids?: Array<string> | null;
  summary?: string | null;
  title?: string | null;
};

export type CreateExportIn = {
  acknowledged_risks?: boolean;
  include_pdf?: boolean;
};

export type CreateJobIn = {
  kind: "audit" | "changeset_apply" | "changeset_render" | "export_build" | "suggestions_generate";
  payload?: Record<string, unknown>;
};

export type CreateSuggestionsIn = {
  max_paragraphs?: number;
  min_chars?: number;
  page_from?: number | null;
  page_to?: number | null;
  paragraph_ids?: Array<string> | null;
  section_ids?: Array<string> | null;
};

export type CreateTaskIn = {
  content_review?: boolean;
  goal: string;
  max_llm_calls?: number | null;
  max_llm_tokens?: number | null;
};

export type DecideEditIn = {
  decision: "accepted" | "rejected";
};

export type DecideIssueIn = {
  note?: string | null;
  status: "acknowledged" | "fixed" | "ignored";
};

export type DecideSuggestionIn = {
  decision: "accepted" | "rejected";
};

export type Decision = "approved" | "edited" | "rejected";

export type DiffSpan = {
  op: "delete" | "equal" | "insert";
  text: string;
};

export type DiffSummary = {
  danger_count?: number;
  deleted_count?: number;
  format_only_count?: number;
  inserted_count?: number;
  media_integrity?: MediaIntegrity;
  modified_count?: number;
  total_deleted_chars?: number;
  total_inserted_chars?: number;
  total_paragraphs?: number;
  unchanged_count?: number;
};

export type DraftAiAssistIn = {
  instruction?: string | null;
  mode: "academic" | "condense" | "expand" | "polish";
  section_title?: string | null;
  text: string;
};

export type DraftAiAssistOut = {
  degraded?: boolean;
  mode: "academic" | "condense" | "expand" | "polish";
  note?: string;
  original_text: string;
  revised_text: string;
  spans?: Array<DiffSpan>;
};

export type DraftBlock = {
  caption?: string | null;
  formula?: string | null;
  headers?: Array<string>;
  kind?: "equation" | "figure" | "paragraph" | "table";
  rows?: Array<Array<string>>;
  text?: string;
};

export type DraftCompileOut = {
  artifact_id: string;
  filename: string;
  paragraph_count: number;
  reused?: boolean;
  rule_pack_id?: string | null;
  sha256: string;
  task_id: string;
  version: number;
};

export type DraftMeta = {
  advisor?: string;
  author?: string;
  college?: string;
  date?: string;
  major?: string;
  student_id?: string;
  title_en?: string;
  title_zh?: string;
};

export type DraftOut = {
  compiled_artifact_id?: string | null;
  created_at: string;
  draft: ThesisDraftDocument_Output;
  rule_pack_id?: string | null;
  task_id: string;
  updated_at: string;
  version: number;
};

export type DraftPreviewAuditOut = {
  compliant?: boolean;
  counts?: Record<string, number>;
  findings?: Array<Record<string, unknown>>;
  fixable_count?: number;
  paragraph_count: number;
  rule_pack_id?: string | null;
  rule_pack_version?: number | null;
  task_id: string;
  total?: number;
};

export type DraftSaveIn = {
  draft: ThesisDraftDocument_Input;
  expected_version: number;
};

export type DraftSection_Input = {
  blocks?: Array<DraftBlock>;
  children?: Array<DraftSection_Input>;
  id?: string;
  level?: number;
  title?: string;
};

export type DraftSection_Output = {
  blocks?: Array<DraftBlock>;
  children?: Array<DraftSection_Output>;
  id?: string;
  level?: number;
  title?: string;
};

export type EditListOut = {
  counts: Record<string, number>;
  edits: Array<EditOut>;
  task_id: string;
};

export type EditOut = {
  applied_artifact_id?: string | null;
  applied_at?: string | null;
  created_at: string;
  decided_at?: string | null;
  id: string;
  locator: string;
  operation: string;
  original: string;
  paragraph_node_id: string;
  reason: string;
  status: string;
  suggested: string;
  task_id: string;
};

export type EventListOut = {
  events: Array<EventOut>;
  last_seq: number;
  task_id: string;
};

export type EventOut = {
  actor: string;
  id: string;
  occurred_at: string;
  payload: Record<string, unknown>;
  schema_version: string;
  seq: number;
  type: string;
};

export type ExportBundleOut = {
  artifact: ArtifactOut;
  manifest: Record<string, unknown>;
  warnings: Array<string>;
};

export type ExportPreviewOut = {
  audit_checksum: string;
  audit_counts: Record<string, number> | null;
  derived: Record<string, unknown> | null;
  pending_confirmation: Record<string, unknown> | null;
  pending_suggestions: number;
  preflight_checks?: Array<PreflightCheckItem>;
  redline_diff?: Record<string, unknown>;
  requires_acknowledgement: boolean;
  rule_pack: Record<string, unknown> | null;
  source: Record<string, unknown> | null;
  task_id: string;
  warnings: Array<string>;
};

export type ExportRequestIn = {
  acknowledged_risks?: boolean;
  include_pdf?: boolean;
};

export type ExportRequestOut = {
  artifact_id?: string | null;
  created_at: string;
  id: string;
  include_pdf: boolean;
  kind: string;
  preview?: ExportPreviewOut | null;
  resolved_at?: string | null;
  status: string;
  task_id: string;
};

export type ExtractRulesFromSpecIn = {
  filename?: string | null;
  school?: string | null;
  spec_artifact_id?: string | null;
  spec_text?: string | null;
  use_llm?: boolean;
};

export type ExtractRulesFromSpecOut = {
  evidence: Array<SpecEvidenceOut>;
  extracted_count: number;
  pack: RulePackOut;
  unresolved_clauses: Array<string>;
  used_llm: boolean;
  warnings: Array<string>;
};

export type GenerateRedemptionCodesIn = {
  count?: number;
  expires_at?: string | null;
  grant_tokens: number;
  max_uses?: number;
  note?: string | null;
};

export type HTTPValidationError = {
  detail?: Array<ValidationError>;
};

export type HeadingDiagnosisOut = {
  action: "keep" | "rename" | "restyle" | "restyle_and_rename";
  current_text: string;
  level: 1 | 2 | 3;
  locator: string;
  reason: string;
  suggested_text: string;
};

export type HealthCapabilitiesOut = {
  render_pdf?: boolean;
};

export type HealthOut = {
  app_env: string;
  capabilities?: HealthCapabilitiesOut;
  checked_at: string;
  checks?: Record<string, CheckOut>;
  status: "degraded" | "ok" | "unavailable";
  version: string;
};

export type ImportRulePackIn = {
  pack: Record<string, unknown>;
  status?: "confirmed" | "draft";
  task_id: string;
};

export type IssueListOut = {
  counts: Record<string, number>;
  issues: Array<IssueOut>;
  task_id: string;
};

export type IssueOut = {
  category?: string | null;
  code: string;
  created_at: string;
  current?: unknown;
  expected?: unknown;
  fingerprint: string;
  id: string;
  locator?: string | null;
  message: string;
  note?: string | null;
  severity?: string | null;
  status: string;
  suggested_action?: string | null;
  task_id: string;
  updated_at: string;
};

export type JobOut = {
  cancel_requested: boolean;
  created_at: string;
  error?: Record<string, unknown> | null;
  finished_at?: string | null;
  id: string;
  kind: string;
  message: string;
  payload: Record<string, unknown>;
  progress: number;
  result?: Record<string, unknown> | null;
  stage: string;
  started_at?: string | null;
  status: "awaiting_review" | "cancelled" | "failed" | "queued" | "running" | "succeeded";
  task_id: string;
};

export type KeywordAlignmentOut = {
  count_match: boolean;
  differences: Array<string>;
  en_count: number;
  en_found: boolean;
  en_keywords: Array<string>;
  en_locator?: string | null;
  zh_count: number;
  zh_found: boolean;
  zh_keywords: Array<string>;
  zh_locator?: string | null;
};

export type LivenessOut = {
  status?: "ok";
  version: string;
};

export type LoginIn = {
  password: string;
  username: string;
};

export type MeOut = {
  auth_mode: string;
  created_at?: string | null;
  email?: string | null;
  id: string;
  is_active?: boolean;
  role: string;
  updated_at?: string | null;
  username: string;
};

export type MediaIntegrity = {
  base_figures?: number;
  base_inline_formulas?: number;
  base_ole_objects?: number;
  base_omml_formulas?: number;
  intact?: boolean;
  lost_objects_count?: number;
  revised_figures?: number;
  revised_inline_formulas?: number;
  revised_ole_objects?: number;
  revised_omml_formulas?: number;
};

export type MessageOut = {
  content: string;
  created_at: string;
  id: string;
  role: string;
  seq: number;
  stopped_reason?: string | null;
  tool_traces?: Array<Record<string, unknown>> | null;
};

export type ModelInfoOut = {
  allow_external: boolean;
  configured: boolean;
  destination: string;
  external: boolean;
  fallback?: string | null;
  max_attempts: number;
  model?: string | null;
  provider: string;
};

export type OutlineNodeOut = {
  action: "keep" | "rename" | "restyle" | "restyle_and_rename";
  children?: Array<OutlineNodeOut>;
  current_text: string;
  level: 1 | 2 | 3;
  locator: string;
  reason: string;
  suggested_text: string;
};

export type PageDiffOut = {
  base_image_url?: string | null;
  base_page?: number | null;
  diff_ratio: number;
  highlight_image_url?: string | null;
  page: number;
  revised_image_url?: string | null;
  revised_page?: number | null;
  status: "added" | "modified" | "removed" | "unchanged";
};

export type ParagraphDiffItem = {
  base_paragraph_id?: string | null;
  base_text?: string;
  danger_flags?: Array<string>;
  format_changes?: Array<string>;
  heading_title?: string | null;
  index: number;
  revised_paragraph_id?: string | null;
  revised_text?: string;
  section_path?: Array<string>;
  spans?: Array<DiffSpan>;
  status: "deleted" | "inserted" | "modified" | "unchanged";
};

export type PatchChangeSetItemsIn = {
  decisions?: Array<ChangeSetItemDecisionIn>;
  selected_item_ids?: Array<string> | null;
};

export type PreflightCheckItem = {
  count?: number;
  detail: string;
  key: string;
  label: string;
  locator?: string | null;
  status: "fail" | "pass" | "warn";
};

export type ProposedEditOut = {
  edit_id: string;
  locator: string;
  operation: string;
  original: string;
  reason: string;
  status: string;
  suggested: string;
};

export type RedeemIn = {
  code: string;
};

export type RedeemOut = {
  code: string;
  delta_tokens: number;
  granted_tokens: number;
  owner_id: string;
  token_balance: number;
  total_consumed_tokens: number;
  total_granted_tokens: number;
  transaction: WalletTransactionOut;
};

export type RedemptionCodeOut = {
  code: string;
  created_at: string;
  expires_at?: string | null;
  grant_tokens: number;
  id: string;
  is_active: boolean;
  max_uses: number;
  note?: string | null;
  used_count: number;
};

export type RedemptionCodesOut = {
  codes: Array<RedemptionCodeOut>;
};

export type RedlineBriefOut = {
  changed?: boolean;
  download_path?: string | null;
  filename?: string | null;
  format_changes?: number;
  id: string;
  kind: string;
  media_type?: string | null;
  name: string;
  origin?: string;
  parent_artifact_id?: string | null;
  sha256: string;
  size_bytes: number;
  skipped_complex?: number;
  text_changes?: number;
};

export type ReferenceIssueOut = {
  code: string;
  label: string;
};

export type ReferenceProposeIn = {
  items: Array<ReferenceProposeItemIn>;
};

export type ReferenceProposeItemIn = {
  locator: string;
  suggested_text?: string | null;
};

export type RegisterIn = {
  email?: string | null;
  password: string;
  username: string;
};

export type RelationsOut = {
  captions: Array<Record<string, unknown>>;
  checksum: string;
  citations: Array<Record<string, unknown>>;
  counts: Record<string, number>;
  issues: Array<Record<string, unknown>>;
  objects: Array<Record<string, unknown>>;
  reference_entries: Array<number>;
  reference_markers: Array<number>;
  task_id: string;
};

export type RelationsSummaryOut = {
  caption_chapter_mismatch?: number;
  caption_without_object?: number;
  captions?: number;
  citations?: number;
  dangling_citation?: number;
  duplicate_number?: number;
  figures?: number;
  issue_counts?: Record<string, number>;
  issues?: Array<Record<string, unknown>>;
  numbering_gap?: number;
  out_of_order?: number;
  tables?: number;
  total_issues?: number;
};

export type ResolveConfirmationIn = {
  decision: Decision;
  items?: Array<Record<string, unknown>> | null;
  note?: string | null;
};

export type ResolveExportRequestIn = {
  decision: "approved" | "rejected";
};

export type ResolveExportRequestOut = {
  artifact?: ArtifactOut | null;
  manifest?: Record<string, unknown> | null;
  request: ExportRequestOut;
  warnings?: Array<string>;
};

export type ResumeIn = {
  confirmation_id: string;
};

export type RewriteCandidateOut = {
  estimated_page?: number | null;
  id: string;
  locator: string;
  page?: number | null;
  section_id?: string | null;
  section_level?: number | null;
  section_title?: string | null;
  text: string;
};

export type RewriteCandidatesOut = {
  paragraphs: Array<RewriteCandidateOut>;
  sections: Array<RewriteSectionOut>;
  task_id: string;
};

export type RewriteSectionOut = {
  id: string;
  level?: number | null;
  paragraph_count: number;
  title?: string | null;
};

export type RuleCompareOut = {
  diff: Record<string, unknown>;
  from_version: number;
  pack_id: string;
  to_version: number;
};

export type RuleOut = {
  exceptions: Array<string>;
  path: string;
  scope: string;
  source: RuleSourceOut;
  status: string;
  value: unknown;
};

export type RuleOverrideIn = {
  path: string;
  status?: "confirmed" | "disabled" | "needs_review";
  value: unknown;
};

export type RulePackCatalogItemOut = {
  category: string;
  description: string;
  document_type?: string;
  id: string;
  name: string;
  rule_count: number;
};

export type RulePackCatalogOut = {
  packs: Array<RulePackCatalogItemOut>;
};

export type RulePackExportOut = {
  checksum: string;
  exported_at: string;
  pack: Record<string, unknown>;
  pack_id: string;
  schema_version?: string;
  status: string;
  version: number;
};

export type RulePackOut = {
  checksum: string;
  college?: string | null;
  conflicts: Record<string, Array<RuleOut>>;
  created_at: string;
  degree?: string | null;
  document_type: string;
  pack_id: string;
  parent_version?: number | null;
  rules: Array<RuleOut>;
  school: string;
  status: string;
  version: number;
  year?: number | null;
};

export type RuleSourceOut = {
  confidence: number;
  file?: string | null;
  kind: string;
  page?: number | null;
  quote?: string | null;
  style_name?: string | null;
};

export type RuleVersionOut = {
  checksum: string;
  confirmed_at?: string | null;
  created_at: string;
  rule_count: number;
  status: string;
  version: number;
};

export type RuleVersionsOut = {
  pack_id: string;
  versions: Array<RuleVersionOut>;
};

export type ScaffoldIn = {
  rule_pack_id?: string | null;
  template_id?: string | null;
  title?: string | null;
};

export type SchoolPackIn = {
  preset?: string;
};

export type SectionRoleOut = {
  reason: string;
  role: "back_matter" | "body" | "cover" | "front_matter";
  section_index: number;
};

export type SendMessageIn = {
  content: string;
};

export type SendMessageOut = {
  conversation_id: string;
  pending_confirmation_id?: string | null;
  pending_confirmation_ids?: Array<string>;
  pending_tool?: string | null;
  reply: MessageOut;
  stopped_reason: string;
  user_message: MessageOut;
};

export type SendingScopeOut = {
  destination: string;
  external: boolean;
  message_count: number;
  paragraphs: Array<string>;
  prompt_chars: number;
  purpose: string;
};

export type SkillCommentOut = {
  author?: string | null;
  comment_id: string;
  comment_text: string;
  date?: string | null;
  deterministic_available?: boolean;
  deterministic_note?: string;
  edit_id?: string | null;
  handled_status?: string;
  in_table?: boolean;
  paragraph_locator?: string | null;
  paragraph_text?: string;
  quoted_text?: string;
};

export type SkillCommentsOut = {
  artifact_id: string;
  artifact_name: string;
  comments: Array<SkillCommentOut>;
  task_id: string;
  total: number;
  warnings?: Array<string>;
};

export type SkillProposeOut = {
  created: Array<ProposedEditOut>;
  pending_edits: number;
  skipped: Array<SkippedItemOut>;
  task_id: string;
  warnings?: Array<string>;
};

export type SkillReferenceEntryOut = {
  deterministic_available: boolean;
  index: number;
  issues: Array<ReferenceIssueOut>;
  locator: string;
  marker_type: string;
  missing_fields: Array<string>;
  node_id: string;
  normalized_differs: boolean;
  normalized_text: string;
  number?: number | null;
  text: string;
};

export type SkillReferencesOut = {
  entries: Array<SkillReferenceEntryOut>;
  task_id: string;
  total: number;
  warnings?: Array<string>;
};

export type SkippedHeadingOut = {
  locator: string;
  reason: string;
};

export type SkippedItemOut = {
  key: string;
  needs_manual?: boolean;
  reason: string;
};

export type SpecEvidenceOut = {
  confidence: number;
  evidence: string;
  line?: number | null;
  page?: number | null;
  path: string;
  value: unknown;
};

export type StepOut = {
  completed_at?: string | null;
  id: string;
  kind: string;
  name: string;
  output?: Record<string, unknown> | null;
  seq: number;
  started_at?: string | null;
  status: string;
};

export type StructureApplyIn = {
  caption_references?: Array<CaptionApplyItemIn> | null;
  captions?: Array<CaptionApplyItemIn> | null;
  diagnosis_id?: string | null;
  items?: Array<StructureApplyItemIn> | null;
};

export type StructureApplyItemIn = {
  accepted?: boolean;
  level?: 1 | 2 | 3 | null;
  locator: string;
  suggested_text?: string | null;
};

export type StructureApplyOut = {
  applied_caption_references?: Array<Record<string, unknown>>;
  applied_captions?: Array<Record<string, unknown>>;
  applied_headings?: Array<AppliedHeadingOut>;
  artifact: ApplyArtifactOut;
  audit: ApplyAuditOut;
  base_artifact_id: string;
  changes?: Array<Record<string, unknown>>;
  diagnosis_id: string;
  diff: ApplyDiffOut;
  diff_summary: DiffSummary;
  elapsed_ms?: number;
  op_counts?: Record<string, number>;
  redline: RedlineBriefOut;
  relations_summary?: RelationsSummaryOut | null;
  safety: ApplySafetyOut;
  skipped?: Array<Record<string, unknown>>;
  skipped_caption_references?: Array<Record<string, unknown>>;
  skipped_captions?: Array<Record<string, unknown>>;
  skipped_headings?: Array<SkippedHeadingOut>;
  structure_changes?: Array<Record<string, unknown>>;
  task_id: string;
  toc_refresh_method?: "dirty_flag_only" | "libreoffice" | "word_com";
  toc_refreshed?: boolean;
};

export type StructureDiagnoseOut = {
  attempts?: number;
  base_artifact_id: string;
  base_sha256: string;
  caption_references?: Array<CaptionReferenceOut>;
  captions?: Array<CaptionDiagnosisOut>;
  degraded?: boolean;
  diagnosis: StructureDiagnosisOut;
  diagnosis_artifact: ArtifactBriefOut;
  diagnosis_id: string;
  document_sha256: string;
  elapsed_ms?: number;
  headings?: Array<HeadingDiagnosisOut>;
  latency_ms?: number;
  model: string;
  model_version?: string | null;
  non_body_locators?: Array<string>;
  outline?: Array<OutlineNodeOut>;
  provider: string;
  sections?: Array<SectionRoleOut>;
  task_id: string;
  token_usage: TokenUsageOut;
  total_tokens?: number;
  validation_warnings?: Array<string>;
};

export type StructureDiagnosisOut = {
  headings: Array<HeadingDiagnosisOut>;
  non_body_locators: Array<string>;
  sections: Array<SectionRoleOut>;
};

export type SuggestionBatchOut = {
  degraded: boolean;
  needs_review: number;
  pending: number;
  sending_scope: SendingScopeOut;
  skipped: Array<Record<string, unknown>>;
  suggestions: Array<SuggestionOut>;
  task_id: string;
  warnings: Array<string>;
};

export type SuggestionListOut = {
  counts: Record<string, number>;
  suggestions: Array<SuggestionOut>;
  task_id: string;
};

export type SuggestionOut = {
  created_at: string;
  decided_at?: string | null;
  diff: Array<Record<string, unknown>>;
  id: string;
  locator: string;
  model_name?: string | null;
  model_provider?: string | null;
  original: string;
  paragraph_node_id: string;
  reason: string;
  risk: string;
  status: string;
  suggested: string;
  task_id: string;
  violations: Array<string>;
};

export type TaskDetailOut = {
  artifacts: Array<ArtifactOut>;
  confirmations: Array<ConfirmationOut>;
  pending_confirmation?: ConfirmationOut | null;
  steps: Array<StepOut>;
  task: TaskOut;
};

export type TaskListOut = {
  tasks: Array<TaskOut>;
};

export type TaskOut = {
  active_artifact_id?: string | null;
  auto_apply_edits?: boolean;
  content_review?: boolean;
  created_at: string;
  current_step_id?: string | null;
  failure_reason?: string | null;
  goal: string;
  id: string;
  max_llm_calls?: number | null;
  max_llm_tokens?: number | null;
  owner_id?: string;
  pause_reason?: string | null;
  source_artifact_ids?: Array<string>;
  status: string;
  updated_at: string;
};

export type TaskTextDiffOut = {
  base_artifact_id?: string | null;
  base_sha256?: string | null;
  has_revisions?: boolean;
  only_changes?: boolean;
  paragraphs?: Array<ParagraphDiffItem>;
  revised_artifact_id?: string | null;
  revised_sha256?: string | null;
  summary: DiffSummary;
  task_id: string;
};

export type ThesisDraftDocument_Input = {
  abstract_en?: string;
  abstract_zh?: string;
  acknowledgement?: string;
  keywords_en?: Array<string>;
  keywords_zh?: Array<string>;
  meta?: DraftMeta;
  references?: Array<string>;
  sections?: Array<DraftSection_Input>;
  template_id?: string | null;
};

export type ThesisDraftDocument_Output = {
  abstract_en?: string;
  abstract_zh?: string;
  acknowledgement?: string;
  keywords_en?: Array<string>;
  keywords_zh?: Array<string>;
  meta?: DraftMeta;
  references?: Array<string>;
  sections?: Array<DraftSection_Output>;
  template_id?: string | null;
};

export type TicketOut = {
  expires_in: number;
  ticket: string;
  url: string;
};

export type TokenUsageOut = {
  completion_tokens?: number;
  cost_usd?: number;
  prompt_tokens?: number;
  total_tokens?: number;
};

export type ToolCatalogItem = {
  description: string;
  input_schema: Record<string, unknown>;
  metadata?: Record<string, unknown>;
  name: string;
  requires_confirmation: boolean;
};

export type ToolCatalogOut = {
  tools: Array<ToolCatalogItem>;
};

export type UpdateArtifactIn = {
  role: string;
};

export type UpdateRulesIn = {
  rules: Array<RuleOverrideIn>;
};

export type UsageFeatureBreakdownOut = {
  calls: number;
  completion_tokens: number;
  cost_amount: number;
  feature: string;
  prompt_tokens: number;
  total_tokens: number;
};

export type UsageLedgerItemOut = {
  completion_tokens: number;
  cost_amount: number;
  created_at: string;
  currency: string;
  feature: string;
  id: string;
  model_name: string;
  org_id?: string | null;
  owner_id: string;
  prompt_tokens: number;
  provider: string;
  task_id: string;
  token_source: string;
  total_tokens: number;
  unit_price_input_per_1k: number;
  unit_price_output_per_1k: number;
};

export type UsageLedgerPageOut = {
  items: Array<UsageLedgerItemOut>;
  limit: number;
  offset: number;
  total: number;
};

export type UsageModelBreakdownOut = {
  calls: number;
  completion_tokens: number;
  cost_amount: number;
  model_name: string;
  prompt_tokens: number;
  total_tokens: number;
};

export type UsageSummaryOut = {
  by_feature: Array<UsageFeatureBreakdownOut>;
  by_model: Array<UsageModelBreakdownOut>;
  completion_tokens: number;
  cost_amount: number;
  currency?: string;
  end?: string | null;
  owner_id?: string | null;
  prompt_tokens: number;
  start?: string | null;
  task_id?: string | null;
  total_calls: number;
  total_tokens: number;
};

export type UserOut = {
  created_at: string;
  email?: string | null;
  id: string;
  is_active: boolean;
  role: string;
  updated_at: string;
  username: string;
};

export type ValidationError = {
  ctx?: Record<string, unknown>;
  input?: unknown;
  loc: Array<string | number>;
  msg: string;
  type: string;
};

export type VisualDiffOut = {
  base_artifact_id: string;
  base_pages: number;
  changed_pages: number;
  changeset_id: string;
  page_delta: number;
  pages: Array<PageDiffOut>;
  revised_artifact_id: string;
  revised_pages: number;
  ticket?: string;
  ticket_expires_in?: number;
};

export type WalletOut = {
  owner_id: string;
  token_balance: number;
  total_consumed_tokens: number;
  total_granted_tokens: number;
  updated_at: string;
  wallet_enforce_balance: boolean;
};

export type WalletTransactionOut = {
  balance_after: number;
  created_at: string;
  delta_tokens: number;
  id: string;
  kind: string;
  note?: string | null;
  owner_id: string;
  ref_id?: string | null;
};

export type WalletTransactionsOut = {
  items: Array<WalletTransactionOut>;
  limit: number;
  offset: number;
  total: number;
};
