"use client";

import { useCallback } from "react";
import type { ChatMessage, Confirmation } from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { useWorkspace } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type ChatLoader = Pick<TaskLoaderController, "loadTaskAndPreview">;

/** 对话 Agent：消息发送、授权确认与恢复执行。 */
export function useChat(loader: ChatLoader) {
  const { state, dispatch } = useWorkspace();

  const loadChat = useCallback(
    async (taskId: string) => {
      try {
        const conversation = await workbench.messages(taskId);
        dispatch({ type: "patch", patch: { messages: conversation.messages } });
      } catch {
        dispatch({ type: "patch", patch: { messages: [] } });
      }
    },
    [dispatch],
  );

  const setInput = useCallback(
    (value: string) => {
      dispatch({ type: "patch", patch: { input: value } });
    },
    [dispatch],
  );

  async function handleSend() {
    if (!state.task || state.chatBusy) return;
    const text = state.input.trim();
    if (!text) return;
    const taskId = state.task.task.id;
    const previous = state.messages;
    dispatch({ type: "patch", patch: { chatBusy: true, error: null, input: "" } });
    try {
      const result = await workbench.sendMessage(taskId, text);
      dispatch({
        type: "patch",
        patch: { messages: [...previous, result.user_message, result.reply] },
      });
      await loader.loadTaskAndPreview(taskId);
      if (result.stopped_reason === "needs_confirmation") {
        dispatch({
          type: "patch",
          patch: {
            notice: "这一步需要你授权后才会继续，请看右侧对话里的确认卡。",
            drawerOpen: true,
            drawerTab: "chat",
          },
        });
      }
    } catch (err) {
      dispatch({
        type: "patch",
        patch: {
          error: err instanceof Error ? err.message : String(err),
          input: text,
        },
      });
    } finally {
      dispatch({ type: "patch", patch: { chatBusy: false } });
    }
  }

  async function handleDecide(
    message: ChatMessage,
    confirmation: Confirmation,
    decision: "approved" | "rejected",
  ) {
    if (!state.task) return;
    const taskId = state.task.task.id;
    const previous = state.messages;
    dispatch({ type: "patch", patch: { chatBusy: true, error: null } });
    try {
      await workbench.resolve(taskId, confirmation.id, decision);
      if (decision === "approved") {
        const result = await workbench.resumeMessage(taskId, message.id, confirmation.id);
        dispatch({ type: "patch", patch: { messages: [...previous, result.reply] } });
      } else {
        dispatch({
          type: "patch",
          patch: {
            messages: [
              ...previous,
              {
                id: `local-${confirmation.id}`,
                seq: -1,
                role: "system",
                content: "已拒绝授权，这一步没有执行，原稿未受影响。",
                tool_traces: null,
                stopped_reason: null,
                created_at: new Date().toISOString(),
              },
            ],
          },
        });
      }
      await loader.loadTaskAndPreview(taskId);
    } catch (err) {
      dispatch({
        type: "patch",
        patch: { error: err instanceof Error ? err.message : String(err) },
      });
    } finally {
      dispatch({ type: "patch", patch: { chatBusy: false } });
    }
  }

  function confirmationFor(message: ChatMessage): Confirmation | null {
    if (!state.task) return null;
    const found = state.task.confirmations.find((item) => {
      if (item.kind !== "agent_external_call" || item.status !== "pending") return false;
      const payload = (item.payload ?? {}) as Record<string, unknown>;
      return String(payload.message_id ?? "") === message.id;
    });
    return found ?? null;
  }

  return {
    loadChat,
    setInput,
    handleSend,
    handleDecide,
    confirmationFor,
  };
}

export type ChatController = ReturnType<typeof useChat>;
