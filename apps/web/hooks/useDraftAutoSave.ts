"use client";

import { useEffect, useMemo, useRef } from "react";
import type { DraftOut, DraftPreviewAuditOut } from "@/lib/types";
import {
  createDraftAutoSaveController,
  DRAFT_AUTO_PREVIEW_DELAY_MS,
} from "@/lib/workspace/draftAutoSave";
import type {
  DraftBusy,
  DraftConflict,
  DraftDocument,
  DraftPreviewOptions,
} from "@/lib/workspace/draftController";

/** useDraft 的防抖自动保存、静默自动体检与未保存离开提醒副作用。 */
export function useDraftAutoSave(args: {
  taskId: string | null | undefined;
  conflict: DraftConflict | null;
  dirty: boolean;
  localDocument: DraftDocument | null;
  draft: DraftOut | null;
  busy: DraftBusy;
  saveDraft: (document?: DraftDocument) => Promise<DraftOut | null>;
  previewAudit: (options?: DraftPreviewOptions) => Promise<DraftPreviewAuditOut | null>;
}): void {
  const { taskId, conflict, dirty, localDocument, draft, busy, saveDraft, previewAudit } = args;
  const conflictRef = useRef(conflict);
  conflictRef.current = conflict;
  const saveRef = useRef(saveDraft);
  saveRef.current = saveDraft;

  const autoSave = useMemo(
    () =>
      createDraftAutoSaveController<DraftDocument>({
        onSave: async (doc) => {
          if (conflictRef.current) return false;
          await saveRef.current(doc);
          return conflictRef.current === null;
        },
      }),
    [],
  );

  useEffect(() => {
    if (!taskId) {
      autoSave.cancel();
      return;
    }
    autoSave.cancel();
    autoSave.resume();
  }, [autoSave, taskId]);

  useEffect(() => {
    if (conflict) autoSave.pause("conflict");
    else autoSave.resume();
  }, [autoSave, conflict]);

  useEffect(() => {
    if (!dirty || !localDocument || !taskId || conflict) return;
    if (busy !== null) return;
    autoSave.schedule(localDocument);
    return () => autoSave.cancel();
  }, [autoSave, busy, conflict, dirty, localDocument, taskId]);

  // biome-ignore lint/correctness/useExhaustiveDependencies: dirty 变化用于编辑停顿后重新触发静默体检
  useEffect(() => {
    if (!taskId || !draft || conflict || busy !== null) return;
    const timer = setTimeout(
      () => void previewAudit({ silent: true }),
      DRAFT_AUTO_PREVIEW_DELAY_MS,
    );
    return () => clearTimeout(timer);
  }, [busy, conflict, dirty, draft, previewAudit, taskId]);

  useEffect(() => {
    if (!dirty || typeof window === "undefined") return;
    const handler = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", handler);
    return () => window.removeEventListener("beforeunload", handler);
  }, [dirty]);
}
