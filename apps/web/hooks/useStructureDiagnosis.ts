"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  buildCaptionRows,
  buildReferenceRows,
  flattenStructureOutline,
  type StructureCaptionRow,
  type StructureOutlineRow,
  type StructureReferenceRow,
} from "@/lib/structureOutline";
import type { StructureApplyOut, StructureDiagnoseOut } from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

export type { StructureCaptionRow, StructureOutlineRow, StructureReferenceRow };
export { flattenStructureOutline };

type StructureLoader = {
  loadTaskAndPreview?: (taskId: string) => Promise<unknown>;
  loadAudit?: () => Promise<void>;
};

/** AI 全文结构诊断：标题大纲 + 图表题注/正文引用联动确认 → 批量安全落盘并刷新复审。 */
export function useStructureDiagnosis({ loadTaskAndPreview, loadAudit }: StructureLoader = {}) {
  const { state, dispatch } = useWorkspace();
  const taskId = state.task?.task.id ?? "";
  const [diagnosis, setDiagnosis] = useState<StructureDiagnoseOut | null>(null);
  const [rows, setRows] = useState<StructureOutlineRow[]>([]);
  const [captions, setCaptions] = useState<StructureCaptionRow[]>([]);
  const [captionReferences, setCaptionReferences] = useState<StructureReferenceRow[]>([]);
  const [result, setResult] = useState<StructureApplyOut | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    void taskId;
    setDiagnosis(null);
    setRows([]);
    setCaptions([]);
    setCaptionReferences([]);
    setResult(null);
    setError(null);
  }, [taskId]);

  const runDiagnose = useCallback(async () => {
    if (!taskId) return;
    setBusy(true);
    setError(null);
    setResult(null);
    try {
      const data = await workbench.diagnoseStructure(taskId);
      setDiagnosis(data);
      setRows(flattenStructureOutline(data.outline ?? []));
      setCaptions(buildCaptionRows(data.captions));
      setCaptionReferences(buildReferenceRows(data.caption_references));
      dispatch({
        type: "patch",
        patch: {
          notice: `AI 结构诊断完成（${data.model}，${data.total_tokens} tokens），请确认大纲与图表编号后批量应用。`,
        },
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      setError(message);
      dispatch({ type: "patch", patch: { error: message } });
    } finally {
      setBusy(false);
    }
  }, [dispatch, taskId]);

  const updateRow = useCallback(
    (locator: string, patch: Partial<Pick<StructureOutlineRow, "checked" | "level">>) => {
      setRows((prev) => prev.map((row) => (row.locator === locator ? { ...row, ...patch } : row)));
    },
    [],
  );

  const toggleRow = useCallback((locator: string) => {
    setRows((prev) =>
      prev.map((row) => (row.locator === locator ? { ...row, checked: !row.checked } : row)),
    );
  }, []);

  const toggleCaption = useCallback(
    (id: string) => {
      const nextChecked = !(captions.find((item) => item.id === id)?.checked ?? false);
      setCaptions((prev) =>
        prev.map((item) => (item.id === id ? { ...item, checked: nextChecked } : item)),
      );
      if (!nextChecked) {
        // 取消题注时同步取消其正文引用，避免只改正文引用不改题注。
        setCaptionReferences((prev) =>
          prev.map((ref) => (ref.captionId === id ? { ...ref, checked: false } : ref)),
        );
      }
    },
    [captions],
  );

  const toggleReference = useCallback((id: string) => {
    setCaptionReferences((prev) =>
      prev.map((item) => (item.id === id ? { ...item, checked: !item.checked } : item)),
    );
  }, []);

  const applySelected = useCallback(async () => {
    if (!taskId || !diagnosis) return;
    setBusy(true);
    setError(null);
    try {
      const data = await workbench.applyStructure(taskId, {
        diagnosis_id: diagnosis.diagnosis_id,
        items: rows.map((row) => ({
          locator: row.locator,
          accepted: row.checked,
          level: row.level,
          suggested_text: row.suggestedText,
        })),
        captions: captions.map((item) => ({
          id: item.id,
          locator: item.locator,
          accepted: item.checked,
        })),
        caption_references: captionReferences.map((item) => ({
          id: item.id,
          locator: item.locator,
          accepted: item.checked,
        })),
      });
      setResult(data);
      await loadTaskAndPreview?.(taskId);
      await loadAudit?.();
      dispatch({
        type: "patch",
        patch: {
          notice: `AI 结构修复已安全落盘：标题 ${data.applied_headings?.length ?? 0} 条、题注 ${
            data.applied_captions?.length ?? 0
          } 条、引用 ${data.applied_caption_references?.length ?? 0} 条，复审可修 ${
            data.audit.fixable_count
          } 条，正文删字 ${data.safety.body_deleted_chars}。`,
        },
      });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      setError(message);
      dispatch({ type: "patch", patch: { error: message } });
    } finally {
      setBusy(false);
    }
  }, [
    captionReferences,
    captions,
    diagnosis,
    dispatch,
    loadAudit,
    loadTaskAndPreview,
    rows,
    taskId,
  ]);

  const checkedCount = useMemo(
    () =>
      rows.filter((row) => row.checked).length +
      captions.filter((item) => item.checked).length +
      captionReferences.filter((item) => item.checked).length,
    [captionReferences, captions, rows],
  );

  return {
    taskId,
    diagnosis,
    rows,
    captions,
    captionReferences,
    result,
    busy,
    error,
    checkedCount,
    runDiagnose,
    toggleRow,
    updateRow,
    toggleCaption,
    toggleReference,
    applySelected,
  };
}

export type StructureDiagnosisController = ReturnType<typeof useStructureDiagnosis>;
