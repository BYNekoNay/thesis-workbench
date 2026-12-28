"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useDraftAutoSave } from "@/hooks/useDraftAutoSave";
import type { DraftCompileOut, DraftOut, DraftPreviewAuditOut, ScaffoldIn } from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";
import {
  cloneDocument,
  type DraftBusy,
  type DraftConflict,
  type DraftController,
  type DraftDocument,
  type DraftPreviewOptions,
  draftErrorMessage,
  draftSavePayload,
  parseDraftConflict,
  runDraftCompile,
} from "@/lib/workspace/draftController";

export type { DraftBusy, DraftConflict, DraftController, DraftDocument, DraftPreviewOptions };
export { draftErrorMessage, draftSavePayload, parseDraftConflict, runDraftCompile };

export function useDraft(
  taskId: string | null | undefined,
  options: { onCompiled?: (out: DraftCompileOut) => void | Promise<void> } = {},
): DraftController {
  const [state, setState] = useState({
    draft: null as DraftOut | null,
    localDocument: null as DraftDocument | null,
    missing: false,
    loading: false,
    busy: null as DraftBusy,
    error: null as string | null,
    errorCode: null as string | null,
    conflict: null as DraftConflict | null,
    preview: null as DraftPreviewAuditOut | null,
    dirty: false,
  });
  const seqRef = useRef(0);
  const draftRef = useRef<DraftOut | null>(null);
  const localDocRef = useRef<DraftDocument | null>(null);
  const revisionRef = useRef(0);
  const conflictRef = useRef<DraftConflict | null>(null);
  const previewInFlightRef = useRef(false);
  const onCompiledRef = useRef(options.onCompiled);
  onCompiledRef.current = options.onCompiled;
  conflictRef.current = state.conflict;
  const patch = useCallback((partial: Partial<typeof state>) => {
    setState((prev) => ({ ...prev, ...partial }));
  }, []);
  const applyDraft = useCallback(
    (data: DraftOut) => {
      const cloned = cloneDocument(data.draft);
      draftRef.current = data;
      localDocRef.current = cloned;
      revisionRef.current = 0;
      patch({ draft: data, localDocument: cloned, dirty: false });
    },
    [patch],
  );
  const clearDraft = useCallback(() => {
    draftRef.current = null;
    localDocRef.current = null;
    revisionRef.current = 0;
    patch({ draft: null, localDocument: null, dirty: false });
  }, [patch]);
  const applyError = useCallback(
    (err: unknown) => {
      const parsed = parseDraftConflict(err);
      if (parsed) conflictRef.current = parsed;
      patch({
        error: draftErrorMessage(err),
        errorCode: err instanceof ApiError ? (err.code ?? null) : null,
        ...(parsed ? { conflict: parsed } : {}),
      });
    },
    [patch],
  );
  const resetError = useCallback(() => patch({ error: null, errorCode: null }), [patch]);
  const loadDraft = useCallback(async (): Promise<DraftOut | null> => {
    if (!taskId) {
      clearDraft();
      patch({ missing: false });
      return null;
    }
    const seq = ++seqRef.current;
    patch({ loading: true });
    try {
      const data = await workbench.getDraft(taskId);
      if (seq !== seqRef.current) return null;
      applyDraft(data);
      conflictRef.current = null;
      patch({ missing: false, conflict: null });
      resetError();
      return data;
    } catch (err) {
      if (seq !== seqRef.current) return null;
      if (err instanceof ApiError && err.status === 404) {
        clearDraft();
        conflictRef.current = null;
        patch({ missing: true, preview: null, conflict: null });
        resetError();
        return null;
      }
      applyError(err);
      return null;
    } finally {
      if (seq === seqRef.current) patch({ loading: false });
    }
  }, [applyDraft, applyError, clearDraft, patch, resetError, taskId]);
  const scaffoldDraft = useCallback(
    async (payload: ScaffoldIn = {}): Promise<DraftOut | null> => {
      if (!taskId) return null;
      conflictRef.current = null;
      patch({ busy: "scaffold", conflict: null });
      resetError();
      try {
        const data = await workbench.scaffoldDraft(taskId, payload);
        applyDraft(data);
        patch({ missing: false, preview: null });
        return data;
      } catch (err) {
        applyError(err);
        return null;
      } finally {
        patch({ busy: null });
      }
    },
    [applyDraft, applyError, patch, resetError, taskId],
  );
  const saveDraft = useCallback(
    async (document?: DraftDocument): Promise<DraftOut | null> => {
      const targetDoc = document ?? localDocRef.current;
      const currentDraft = draftRef.current;
      if (!taskId || !currentDraft || !targetDoc) return null;
      const revision = revisionRef.current;
      patch({ busy: "save" });
      resetError();
      try {
        const data = await workbench.saveDraft(taskId, draftSavePayload(currentDraft, targetDoc));
        draftRef.current = data;
        conflictRef.current = null;
        const clean = revisionRef.current === revision;
        if (clean) revisionRef.current = 0;
        patch({ draft: data, conflict: null, ...(clean ? { dirty: false } : {}) });
        return data;
      } catch (err) {
        applyError(err);
        return null;
      } finally {
        patch({ busy: null });
      }
    },
    [applyError, patch, resetError, taskId],
  );
  const previewAudit = useCallback(
    async (previewOptions: DraftPreviewOptions = {}): Promise<DraftPreviewAuditOut | null> => {
      if (!taskId) return null;
      if (previewOptions.silent) {
        if (previewInFlightRef.current) return null;
        previewInFlightRef.current = true;
        try {
          const data = await workbench.previewDraftAudit(taskId);
          patch({ preview: data });
          return data;
        } catch {
          return null;
        } finally {
          previewInFlightRef.current = false;
        }
      }
      patch({ busy: "preview" });
      resetError();
      try {
        const data = await workbench.previewDraftAudit(taskId);
        patch({ preview: data });
        return data;
      } catch (err) {
        applyError(err);
        return null;
      } finally {
        patch({ busy: null });
      }
    },
    [applyError, patch, resetError, taskId],
  );
  const compileDraft = useCallback(async (): Promise<DraftCompileOut | null> => {
    if (!taskId) return null;
    patch({ busy: "compile" });
    resetError();
    try {
      const out = await runDraftCompile(taskId, onCompiledRef.current);
      setState((prev) => {
        if (!prev.draft) return prev;
        const next = { ...prev.draft, version: out.version, compiled_artifact_id: out.artifact_id };
        draftRef.current = next;
        return { ...prev, draft: next };
      });
      return out;
    } catch (err) {
      applyError(err);
      return null;
    } finally {
      patch({ busy: null });
    }
  }, [applyError, patch, resetError, taskId]);
  const updateDocument = useCallback((updater: (document: DraftDocument) => DraftDocument) => {
    const base = localDocRef.current;
    if (!base) return;
    const next = updater(cloneDocument(base));
    localDocRef.current = next;
    revisionRef.current += 1;
    setState((prev) => ({ ...prev, localDocument: next, dirty: true }));
  }, []);
  const setDirty = useCallback((value: boolean) => patch({ dirty: value }), [patch]);
  const markDirty = useCallback(() => {
    if (localDocRef.current) patch({ dirty: true });
  }, [patch]);
  useEffect(() => {
    seqRef.current += 1;
    clearDraft();
    conflictRef.current = null;
    patch({ missing: false, conflict: null, preview: null, busy: null });
    resetError();
    void loadDraft();
  }, [clearDraft, loadDraft, patch, resetError]);
  useDraftAutoSave({
    taskId,
    conflict: state.conflict,
    dirty: state.dirty,
    localDocument: state.localDocument,
    draft: state.draft,
    busy: state.busy,
    saveDraft,
    previewAudit,
  });
  return {
    ...state,
    document: state.draft?.draft ?? null,
    noRulePack: state.errorCode === "no_rule_pack",
    loadDraft,
    scaffoldDraft,
    saveDraft,
    previewAudit,
    compileDraft,
    updateDocument,
    setDirty,
    markDirty,
  };
}
