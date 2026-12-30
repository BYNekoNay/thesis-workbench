"use client";

import { useCallback, useEffect } from "react";
import type { Artifact, AuditReport, ManualItem } from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { useWorkspace, useWorkspaceAct } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type AuditLoader = Pick<TaskLoaderController, "loadTask" | "loadTaskAndPreview">;

/** 体检、引用关系、人工项与版本切换。 */
export function useAudit(loader: AuditLoader) {
  const { state, dispatch } = useWorkspace();
  const act = useWorkspaceAct();
  const taskId = state.task?.task.id;

  const loadAudit = useCallback(async () => {
    if (!taskId) return;
    try {
      const report: AuditReport = await workbench.audit(taskId);
      dispatch({
        type: "patch",
        patch: { audit: report, auditWarnings: report.warnings ?? [] },
      });
    } catch {
      // 尚未运行过审计时保持空报告，不覆盖已有错误提示。
    }
  }, [dispatch, taskId]);

  useEffect(() => {
    void loadAudit();
  }, [loadAudit]);

  async function handleAudit() {
    const currentTaskId = state.task?.task.id;
    if (!currentTaskId) return;
    await act("重新审计", async () => {
      const result = await workbench.runAudit(currentTaskId);
      dispatch({
        type: "patch",
        patch: { audit: result.report, auditWarnings: result.warnings ?? [] },
      });
      await loader.loadTask(currentTaskId);
      if (result.warnings.length > 0) {
        dispatch({ type: "patch", patch: { notice: result.warnings.join("；") } });
      }
    });
  }

  async function handleRelations() {
    const currentTaskId = state.task?.task.id;
    if (!currentTaskId) return;
    await act("检查引用关系", async () => {
      const report = await workbench.relations(currentTaskId);
      dispatch({ type: "patch", patch: { relations: report } });
    });
  }

  async function handleDecideManualItem(
    item: ManualItem,
    status: "acknowledged" | "ignored" | "fixed",
    note?: string,
  ) {
    const currentTaskId = state.task?.task.id;
    if (!currentTaskId) return;
    await act("处理人工项", async () => {
      await workbench.decideManualItem(currentTaskId, item.id, status, note);
      await loader.loadTask(currentTaskId);
      dispatch({
        type: "patch",
        patch: {
          notice:
            status === "ignored"
              ? "已忽略该人工项；它不会再阻止批量验收。"
              : status === "fixed"
                ? "已标记为已修复；报告会保留处理记录与备注。"
                : "已标记为已处理；报告会保留这条记录。",
        },
      });
    });
  }

  async function handleActivateArtifact(artifact: Artifact) {
    if (!state.task) return;
    const currentTaskId = state.task.task.id;
    await act("切换版本", async () => {
      await workbench.activateArtifact(currentTaskId, artifact.id);
      dispatch({
        type: "patch",
        patch: {
          audit: null,
          auditWarnings: [],
          relations: null,
          exported: null,
          exportPreviewData: null,
          exportPreviewOpen: false,
          changeset: null,
          changesetVerify: null,
          conflictGuide: null,
        },
      });
      await loader.loadTaskAndPreview(currentTaskId);
      dispatch({
        type: "patch",
        patch: { notice: "已切换当前版本，请重新运行审计与导出。" },
      });
    });
  }

  return {
    loadAudit,
    handleAudit,
    handleRelations,
    handleDecideManualItem,
    handleActivateArtifact,
  };
}

export type AuditController = ReturnType<typeof useAudit>;
