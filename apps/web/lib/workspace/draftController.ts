/** 草稿控制器共享类型、错误解析与纯工具函数。 */

import type {
  DraftCompileOut,
  DraftOut,
  DraftPreviewAuditOut,
  DraftSaveIn,
  ScaffoldIn,
  ThesisDraftDocument_Input,
  ThesisDraftDocument_Output,
} from "@/lib/types";
import { ApiError, quotaErrorText, workbench } from "@/lib/workbench";

export type DraftDocument = ThesisDraftDocument_Output;
export type DraftBusy = "scaffold" | "save" | "preview" | "compile" | null;

export type DraftConflict = {
  code: "draft_version_conflict";
  message: string;
  expectedVersion: number | null;
  currentVersion: number | null;
};

export type DraftPreviewOptions = { silent?: boolean };

export type DraftController = {
  draft: DraftOut | null;
  document: DraftDocument | null;
  localDocument: DraftDocument | null;
  missing: boolean;
  loading: boolean;
  busy: DraftBusy;
  error: string | null;
  errorCode: string | null;
  noRulePack: boolean;
  conflict: DraftConflict | null;
  preview: DraftPreviewAuditOut | null;
  dirty: boolean;
  loadDraft: () => Promise<DraftOut | null>;
  scaffoldDraft: (payload?: ScaffoldIn) => Promise<DraftOut | null>;
  saveDraft: (document?: DraftDocument) => Promise<DraftOut | null>;
  previewAudit: (options?: DraftPreviewOptions) => Promise<DraftPreviewAuditOut | null>;
  compileDraft: () => Promise<DraftCompileOut | null>;
  updateDocument: (updater: (document: DraftDocument) => DraftDocument) => void;
  setDirty: (value: boolean) => void;
  markDirty: () => void;
};

export function cloneDocument(doc: DraftDocument): DraftDocument {
  return JSON.parse(JSON.stringify(doc)) as DraftDocument;
}

function numericDetail(details: Record<string, unknown>, key: string): number | null {
  const value = details[key];
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

/** 解析 409 draft_version_conflict，供 UI 明确提示并展示“刷新最新版本”。 */
export function parseDraftConflict(error: unknown): DraftConflict | null {
  if (!(error instanceof ApiError) || error.status !== 409) return null;
  if (error.code !== "draft_version_conflict") return null;
  const details = error.details ?? {};
  return {
    code: "draft_version_conflict",
    message: error.message,
    expectedVersion: numericDetail(details, "expected_version"),
    currentVersion: numericDetail(details, "current_version"),
  };
}

export function draftErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 404) return "当前任务还没有结构化草稿，请点击「按当前规范生成论文骨架」。";
    if (error.code === "no_rule_pack") {
      return "任务尚未选择规则包：请先返回第 1 步选择并确认规范，再生成论文骨架。";
    }
    const conflict = parseDraftConflict(error);
    if (conflict) {
      const current = conflict.currentVersion ? `当前最新版本为 v${conflict.currentVersion}` : "";
      return `草稿已被其他编辑更新（409 draft_version_conflict）${current ? `，${current}` : ""}，请点击「刷新最新版本」后再保存，系统不会静默覆盖。`;
    }
  }
  return quotaErrorText(error);
}

/** PUT /draft 请求体：必须携带当前最新 version 作为 expected_version。 */
export function draftSavePayload(draft: DraftOut, document: DraftDocument): DraftSaveIn {
  return {
    expected_version: draft.version,
    draft: JSON.parse(JSON.stringify(document)) as ThesisDraftDocument_Input,
  };
}

/** 编译并等待外部回调（刷新任务 Artifacts / 跳转审阅）。 */
export async function runDraftCompile(
  taskId: string,
  onCompiled?: (out: DraftCompileOut) => void | Promise<void>,
): Promise<DraftCompileOut> {
  const out = await workbench.compileDraft(taskId);
  if (onCompiled) await onCompiled(out);
  return out;
}
