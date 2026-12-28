/** 在线结构化论文草稿与段落 AI 辅助端点。 */

import type {
  DraftAiAssistIn,
  DraftAiAssistOut,
  DraftCompileOut,
  DraftOut,
  DraftPreviewAuditOut,
  DraftSaveIn,
  ScaffoldIn,
} from "@/lib/types";
import { requestJson } from "./client";

export function getDraft(taskId: string): Promise<DraftOut> {
  return requestJson<DraftOut>(`/api/v1/tasks/${taskId}/draft`);
}

export function scaffoldDraft(taskId: string, payload: ScaffoldIn = {}): Promise<DraftOut> {
  return requestJson<DraftOut>(`/api/v1/tasks/${taskId}/draft/scaffold`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function saveDraft(taskId: string, payload: DraftSaveIn): Promise<DraftOut> {
  return requestJson<DraftOut>(`/api/v1/tasks/${taskId}/draft`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function compileDraft(taskId: string): Promise<DraftCompileOut> {
  return requestJson<DraftCompileOut>(`/api/v1/tasks/${taskId}/draft/compile`, {
    method: "POST",
  });
}

export function previewDraftAudit(taskId: string): Promise<DraftPreviewAuditOut> {
  return requestJson<DraftPreviewAuditOut>(`/api/v1/tasks/${taskId}/draft/preview-audit`, {
    method: "POST",
  });
}

/** 段落 AI 改写：只返回色差建议，不覆盖草稿；费用由后端账本自动扣减。 */
export function aiAssistDraft(taskId: string, payload: DraftAiAssistIn): Promise<DraftAiAssistOut> {
  return requestJson<DraftAiAssistOut>(`/api/v1/tasks/${taskId}/draft/ai-assist`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export const draftApi = {
  getDraft,
  scaffoldDraft,
  saveDraft,
  compileDraft,
  previewDraftAudit,
  aiAssistDraft,
};
