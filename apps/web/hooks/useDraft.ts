"use client";
import { useCallback, useEffect, useRef, useState } from "react";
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
export type DraftController = {
  draft: DraftOut | null;
  document: DraftDocument | null;
  missing: boolean;
  loading: boolean;
  busy: DraftBusy;
  error: string | null;
  errorCode: string | null;
  noRulePack: boolean;
  conflict: DraftConflict | null;
  preview: DraftPreviewAuditOut | null;
  loadDraft: () => Promise<DraftOut | null>;
  scaffoldDraft: (payload?: ScaffoldIn) => Promise<DraftOut | null>;
  saveDraft: (document: DraftDocument) => Promise<DraftOut | null>;
  previewAudit: () => Promise<DraftPreviewAuditOut | null>;
  compileDraft: () => Promise<DraftCompileOut | null>;
};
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
export function useDraft(
  taskId: string | null | undefined,
  options: { onCompiled?: (out: DraftCompileOut) => void | Promise<void> } = {},
): DraftController {
  const [draft, setDraft] = useState<DraftOut | null>(null);
  const [missing, setMissing] = useState(false);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState<DraftBusy>(null);
  const [error, setError] = useState<string | null>(null);
  const [errorCode, setErrorCode] = useState<string | null>(null);
  const [conflict, setConflict] = useState<DraftConflict | null>(null);
  const [preview, setPreview] = useState<DraftPreviewAuditOut | null>(null);
  const seqRef = useRef(0);
  const onCompiledRef = useRef(options.onCompiled);
  onCompiledRef.current = options.onCompiled;
  const applyError = useCallback((err: unknown) => {
    setError(draftErrorMessage(err));
    setErrorCode(err instanceof ApiError ? (err.code ?? null) : null);
    const parsed = parseDraftConflict(err);
    if (parsed) setConflict(parsed);
  }, []);
  const resetError = useCallback(() => {
    setError(null);
    setErrorCode(null);
  }, []);
  const loadDraft = useCallback(async (): Promise<DraftOut | null> => {
    if (!taskId) {
      setDraft(null);
      setMissing(false);
      return null;
    }
    const seq = ++seqRef.current;
    setLoading(true);
    try {
      const data = await workbench.getDraft(taskId);
      if (seq !== seqRef.current) return null;
      setDraft(data);
      setMissing(false);
      setConflict(null);
      resetError();
      return data;
    } catch (err) {
      if (seq !== seqRef.current) return null;
      if (err instanceof ApiError && err.status === 404) {
        setDraft(null);
        setMissing(true);
        setPreview(null);
        setConflict(null);
        resetError();
        return null;
      }
      applyError(err);
      return null;
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, [applyError, resetError, taskId]);
  useEffect(() => {
    setDraft(null);
    setMissing(false);
    setConflict(null);
    setPreview(null);
    setBusy(null);
    resetError();
    void loadDraft();
  }, [loadDraft, resetError]);
  const scaffoldDraft = useCallback(
    async (payload: ScaffoldIn = {}): Promise<DraftOut | null> => {
      if (!taskId) return null;
      setBusy("scaffold");
      resetError();
      setConflict(null);
      try {
        const data = await workbench.scaffoldDraft(taskId, payload);
        setDraft(data);
        setMissing(false);
        setPreview(null);
        return data;
      } catch (err) {
        applyError(err);
        return null;
      } finally {
        setBusy(null);
      }
    },
    [applyError, resetError, taskId],
  );
  const saveDraft = useCallback(
    async (document: DraftDocument): Promise<DraftOut | null> => {
      if (!taskId || !draft) return null;
      setBusy("save");
      resetError();
      try {
        const data = await workbench.saveDraft(taskId, draftSavePayload(draft, document));
        setDraft(data);
        setConflict(null);
        return data;
      } catch (err) {
        applyError(err);
        return null;
      } finally {
        setBusy(null);
      }
    },
    [applyError, draft, resetError, taskId],
  );
  const previewAudit = useCallback(async (): Promise<DraftPreviewAuditOut | null> => {
    if (!taskId) return null;
    setBusy("preview");
    resetError();
    try {
      const data = await workbench.previewDraftAudit(taskId);
      setPreview(data);
      return data;
    } catch (err) {
      applyError(err);
      return null;
    } finally {
      setBusy(null);
    }
  }, [applyError, resetError, taskId]);
  const compileDraft = useCallback(async (): Promise<DraftCompileOut | null> => {
    if (!taskId) return null;
    setBusy("compile");
    resetError();
    try {
      const out = await runDraftCompile(taskId, onCompiledRef.current);
      setDraft((prev) =>
        prev ? { ...prev, version: out.version, compiled_artifact_id: out.artifact_id } : prev,
      );
      return out;
    } catch (err) {
      applyError(err);
      return null;
    } finally {
      setBusy(null);
    }
  }, [applyError, resetError, taskId]);
  return {
    draft,
    document: draft?.draft ?? null,
    missing,
    loading,
    busy,
    error,
    errorCode,
    noRulePack: errorCode === "no_rule_pack",
    conflict,
    preview,
    loadDraft,
    scaffoldDraft,
    saveDraft,
    previewAudit,
    compileDraft,
  };
}
