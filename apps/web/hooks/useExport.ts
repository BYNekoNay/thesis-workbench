"use client";

import { workbench } from "@/lib/workbench";
import { useWorkspace, useWorkspaceAct } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type ExportLoader = Pick<TaskLoaderController, "loadTask">;

/** 导出预览、风险确认与导出确认单提交（不客户端静默自批）。 */
export function useExport(loader: ExportLoader) {
  const { state, dispatch } = useWorkspace();
  const act = useWorkspaceAct();

  async function handleOpenExportPreview(openModal = true) {
    const taskId = state.task?.task.id;
    if (!taskId) return;
    await act("读取导出预览", async () => {
      const previewData = await workbench.exportPreview(taskId);
      dispatch({
        type: "patch",
        patch: { exportPreviewData: previewData, exportPreviewOpen: openModal },
      });
    });
  }

  const closeExportPreview = () => {
    dispatch({ type: "patch", patch: { exportPreviewOpen: false } });
  };

  async function handleConfirmExport(acknowledgedRisks: boolean) {
    if (!state.task) return;
    const taskId = state.task.task.id;
    await act("导出打包", async () => {
      // 只提交导出确认单（透传风险勾选），由用户在待确认里批准后生成导出包。
      await workbench.requestExport(taskId, false, acknowledgedRisks);
      dispatch({
        type: "patch",
        patch: { exportPreviewData: null, exportPreviewOpen: false },
      });
      await loader.loadTask(taskId);
      dispatch({
        type: "patch",
        patch: {
          notice: "已提交导出确认，请在「选规范」的待确认里核对并批准后生成导出包。",
        },
      });
    });
  }

  async function handleRequestExport() {
    const taskId = state.task?.task.id;
    if (!taskId) return;
    await act("请求导出", async () => {
      await workbench.requestExport(taskId, false, false);
      await loader.loadTask(taskId);
      dispatch({
        type: "patch",
        patch: { notice: "已发起导出确认，请在「选规范」的待确认里批准。" },
      });
    });
  }

  return {
    handleOpenExportPreview,
    closeExportPreview,
    handleConfirmExport,
    handleRequestExport,
  };
}

export type ExportController = ReturnType<typeof useExport>;
