"use client";

import { useCallback } from "react";
import type { ChangesetController } from "@/hooks/useChangeset";
import type { ConfirmationsController } from "@/hooks/useConfirmations";
import { ApiError, workbench } from "@/lib/workbench";
import { useWorkspace, useWorkspaceAct } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type ProposalLoader = Pick<TaskLoaderController, "loadTask" | "loadTaskAndPreview">;

/** 润色建议：生成（含外发授权 rewrite_scope_required 引导）、单条决策、经 rewrite ChangeSet 应用。 */
export function useSuggestions(
  loader: ProposalLoader,
  changesetCtl: ChangesetController,
  confirmationsCtl: ConfirmationsController,
) {
  const { state, dispatch } = useWorkspace();
  const act = useWorkspaceAct();

  const handleGenerateSuggestions = useCallback(async () => {
    if (!state.task) return;
    const taskId = state.task.task.id;
    dispatch({ type: "patch", patch: { suggestionHint: null } });
    await act("生成润色建议", async () => {
      try {
        const result = await workbench.generateSuggestions(taskId);
        const list = await workbench.suggestions(taskId);
        dispatch({ type: "patch", patch: { suggestions: list.suggestions } });
        await loader.loadTask(taskId);
        dispatch({
          type: "patch",
          patch: {
            notice:
              result.warnings.length > 0
                ? `已生成润色建议：${result.suggestions.length} 条；${result.warnings.join("；")}`
                : `已生成润色建议：新生成 ${result.suggestions.length} 条，待决定 ${result.pending} 条。`,
          },
        });
      } catch (err) {
        if (
          err instanceof ApiError &&
          err.status === 409 &&
          err.code === "rewrite_scope_required"
        ) {
          await workbench.requestRewriteScope(taskId);
          await loader.loadTask(taskId);
          dispatch({
            type: "patch",
            patch: {
              suggestionHint:
                "已发起「确认润色发送范围」确认单：请先在「选规范」的待确认里批准，再点击「生成润色建议」。",
              drawerOpen: true,
              drawerTab: "suggestions",
            },
          });
          return;
        }
        throw err;
      }
    });
  }, [act, dispatch, loader, state.task]);

  const handleDecideSuggestion = useCallback(
    async (suggestion: { id: string }, decision: "accepted" | "rejected") => {
      const taskId = state.task?.task.id;
      if (!taskId) return;
      await act("处理润色建议", async () => {
        await workbench.decide(suggestion.id, decision);
        const list = await workbench.suggestions(taskId);
        dispatch({ type: "patch", patch: { suggestions: list.suggestions } });
      });
    },
    [act, dispatch, state.task],
  );

  const handleApplySuggestions = useCallback(async () => {
    if (!state.task) return;
    const accepted = state.suggestions.filter((item) => item.status === "accepted");
    if (accepted.length === 0) {
      dispatch({ type: "patch", patch: { error: "没有已接受的润色建议" } });
      return;
    }
    dispatch({ type: "patch", patch: { suggestionHint: null } });
    const draft = await changesetCtl.createRewriteChangeset(accepted.map((item) => item.id));
    if (draft) await confirmationsCtl.confirmAndSubmitDraft(draft);
  }, [changesetCtl, confirmationsCtl, dispatch, state.suggestions, state.task]);

  return { handleGenerateSuggestions, handleDecideSuggestion, handleApplySuggestions };
}

export type SuggestionsController = ReturnType<typeof useSuggestions>;
