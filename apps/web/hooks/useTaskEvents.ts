"use client";

import { useEffect } from "react";
import { watchTaskEvents } from "@/lib/taskEvents";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

/**
 * 实时 SSE 订阅：仅在 taskId 或终态变化时重建连接，并对高频事件轻量防抖。
 * 遇 401/403 由 watchTaskEvents 立即停流，这里把鉴权错误写入全局告警条。
 */
export function useTaskEvents(loadTask: (taskId: string) => Promise<unknown>) {
  const { state, dispatch } = useWorkspace();
  const taskId = state.task?.task.id;
  const terminal = state.task ? ["completed", "failed"].includes(state.task.task.status) : false;

  useEffect(() => {
    if (!taskId || terminal) return;

    let closeStream: (() => void) | null = null;
    let timer: number | null = null;
    const scheduleReload = (id: string) => {
      if (timer !== null) return;
      timer = window.setTimeout(() => {
        timer = null;
        void loadTask(id).catch(() => {});
      }, 350);
    };
    try {
      // 后端发送的是具名事件，必须按事件名订阅，不能只挂 onmessage。
      // 非 local/test 环境会先取短期票据；遇 401/403 立即停流并提示鉴权错误。
      closeStream = watchTaskEvents(taskId, scheduleReload, {
        onAuthError: (message) => dispatch({ type: "patch", patch: { error: message } }),
      });
    } catch {
      // 浏览器环境不支持或网络异常时不阻塞主流程。
    }

    return () => {
      if (timer !== null) window.clearTimeout(timer);
      closeStream?.();
    };
  }, [dispatch, loadTask, taskId, terminal]);
}
