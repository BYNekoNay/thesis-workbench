"use client";

import { useCallback, useEffect, useRef } from "react";
import type { Artifact, TaskDetail } from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";
import { previewTargetOf } from "@/lib/workspace/selectors";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

/**
 * 任务/预览加载与竞态保护。
 * loadTaskSeq / loadPreviewSeq 保证慢响应不会覆盖新任务或新版本的界面状态。
 */
export function useTaskLoader() {
  const { dispatch } = useWorkspace();
  const loadTaskSeq = useRef(0);
  const loadPreviewSeq = useRef(0);

  const loadTask = useCallback(
    async (taskId: string): Promise<TaskDetail> => {
      const seq = ++loadTaskSeq.current;
      const detail = await workbench.task(taskId);
      if (seq !== loadTaskSeq.current) return detail;
      dispatch({ type: "patch", patch: { task: detail } });
      const [editsList, manualList, suggestionList] = await Promise.all([
        workbench.edits(taskId).catch(() => null),
        workbench.manualItems(taskId).catch(() => null),
        workbench.suggestions(taskId).catch(() => null),
      ]);
      if (seq !== loadTaskSeq.current) return detail;
      dispatch({
        type: "patch",
        patch: {
          edits: editsList?.edits ?? [],
          manualItems: manualList?.issues ?? [],
          suggestions: suggestionList?.suggestions ?? [],
        },
      });
      return detail;
    },
    [dispatch],
  );

  const loadPreview = useCallback(
    async (taskId: string, artifact: Artifact): Promise<void> => {
      const seq = ++loadPreviewSeq.current;
      dispatch({ type: "patch", patch: { unsupportedArtifact: null } });
      try {
        const result = await workbench.preview(taskId, artifact.id);
        if (seq !== loadPreviewSeq.current) return;
        dispatch({ type: "patch", patch: { preview: result } });
      } catch (err) {
        if (seq !== loadPreviewSeq.current) return;
        dispatch({ type: "patch", patch: { preview: null } });
        if (err instanceof ApiError && (err.status === 415 || err.code === "preview_unsupported")) {
          dispatch({ type: "patch", patch: { unsupportedArtifact: artifact } });
        }
      }
      if (seq !== loadPreviewSeq.current) return;
      dispatch({ type: "patch", patch: { highlightLocator: null, locatorMiss: null } });
    },
    [dispatch],
  );

  const loadTaskAndPreview = useCallback(
    async (taskId: string): Promise<TaskDetail> => {
      const detail = await loadTask(taskId);
      const target = previewTargetOf(detail);
      if (target) await loadPreview(taskId, target);
      return detail;
    },
    [loadTask, loadPreview],
  );

  const refreshTasks = useCallback(async () => {
    try {
      const list = await workbench.listTasks();
      dispatch({ type: "patch", patch: { tasks: list.tasks } });
    } catch {
      // 历史任务列表失败不影响当前工作台。
    }
  }, [dispatch]);

  const resetTaskScopedState = useCallback(() => {
    // 让仍在途中的旧任务/旧版本响应失效，避免慢响应回写覆盖新状态。
    loadTaskSeq.current += 1;
    loadPreviewSeq.current += 1;
    dispatch({ type: "resetTaskScoped" });
  }, [dispatch]);

  // 初始加载与恢复（健康检查、任务列表、上次任务、预览与对话）。
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const report = await workbench.health();
        if (!cancelled) dispatch({ type: "patch", patch: { health: report } });
      } catch {
        if (!cancelled) dispatch({ type: "patch", patch: { health: null } });
      }
      void refreshTasks();
      const savedId = window.localStorage.getItem("tsw.lastTaskId");
      if (!savedId) return;
      try {
        const detail = await loadTask(savedId);
        if (cancelled) return;
        const target = previewTargetOf(detail);
        if (target) void loadPreview(savedId, target);
        try {
          const conversation = await workbench.messages(savedId);
          if (!cancelled) dispatch({ type: "patch", patch: { messages: conversation.messages } });
        } catch {
          if (!cancelled) dispatch({ type: "patch", patch: { messages: [] } });
        }
      } catch {
        window.localStorage.removeItem("tsw.lastTaskId");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [dispatch, loadTask, loadPreview, refreshTasks]);

  return {
    loadTask,
    loadPreview,
    loadTaskAndPreview,
    refreshTasks,
    resetTaskScopedState,
    loadTaskSeq,
    loadPreviewSeq,
  };
}

export type TaskLoaderController = ReturnType<typeof useTaskLoader>;
