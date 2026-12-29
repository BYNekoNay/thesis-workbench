"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import type { OutlineNodeOut, StructureApplyOut, StructureDiagnoseOut } from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

export type StructureOutlineRow = {
  locator: string;
  level: 1 | 2 | 3;
  currentText: string;
  suggestedText: string;
  action: string;
  reason: string;
  checked: boolean;
  depth: number;
};

export function flattenStructureOutline(nodes: OutlineNodeOut[], depth = 0): StructureOutlineRow[] {
  const rows: StructureOutlineRow[] = [];
  for (const node of nodes) {
    rows.push({
      locator: node.locator,
      level: node.level,
      currentText: node.current_text,
      suggestedText: node.suggested_text,
      action: node.action,
      reason: node.reason,
      checked: node.action !== "keep",
      depth,
    });
    if (node.children?.length) rows.push(...flattenStructureOutline(node.children, depth + 1));
  }
  return rows;
}

type StructureLoader = {
  loadTaskAndPreview?: (taskId: string) => Promise<unknown>;
  loadAudit?: () => Promise<void>;
};

/** AI 全文结构诊断：诊断 → 勾选/层级微调 → 确认批量安全落盘并刷新复审/预览。 */
export function useStructureDiagnosis({ loadTaskAndPreview, loadAudit }: StructureLoader = {}) {
  const { state, dispatch } = useWorkspace();
  const taskId = state.task?.task.id ?? "";
  const [diagnosis, setDiagnosis] = useState<StructureDiagnoseOut | null>(null);
  const [rows, setRows] = useState<StructureOutlineRow[]>([]);
  const [result, setResult] = useState<StructureApplyOut | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // taskId 变化时清空旧任务的大纲/结果，避免串任务展示。
    void taskId;
    setDiagnosis(null);
    setRows([]);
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
      dispatch({
        type: "patch",
        patch: {
          notice: `AI 结构诊断完成（${data.model}，${data.total_tokens} tokens），请确认大纲后批量应用。`,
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
      });
      setResult(data);
      await loadTaskAndPreview?.(taskId);
      await loadAudit?.();
      dispatch({
        type: "patch",
        patch: {
          notice: `AI 结构修复已安全落盘：应用 ${data.applied_headings?.length ?? 0} 条，复审可修 ${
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
  }, [diagnosis, dispatch, loadAudit, loadTaskAndPreview, rows, taskId]);

  const checkedCount = useMemo(() => rows.filter((row) => row.checked).length, [rows]);

  return {
    taskId,
    diagnosis,
    rows,
    result,
    busy,
    error,
    checkedCount,
    runDiagnose,
    toggleRow,
    updateRow,
    applySelected,
  };
}

export type StructureDiagnosisController = ReturnType<typeof useStructureDiagnosis>;
