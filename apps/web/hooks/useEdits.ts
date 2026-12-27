"use client";

import { useCallback } from "react";
import type { ChangesetController } from "@/hooks/useChangeset";
import type { ConfirmationsController } from "@/hooks/useConfirmations";
import type { EditProposal } from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { useWorkspace, useWorkspaceAct } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type ProposalLoader = Pick<TaskLoaderController, "loadTask" | "loadTaskAndPreview">;

/** 修改提案：单条决策、自动应用偏好开关，以及经 edit ChangeSet 的应用闭环。 */
export function useEdits(
  loader: ProposalLoader,
  changesetCtl: ChangesetController,
  confirmationsCtl: ConfirmationsController,
) {
  const { state, dispatch } = useWorkspace();
  const act = useWorkspaceAct();

  const handleDecideEdit = useCallback(
    async (edit: EditProposal, decision: "accepted" | "rejected") => {
      if (!state.task) return;
      dispatch({ type: "patch", patch: { busyEditId: edit.id, error: null } });
      try {
        await workbench.decideEdit(edit.id, decision);
        await loader.loadTask(state.task.task.id);
      } catch (err) {
        dispatch({
          type: "patch",
          patch: { error: err instanceof Error ? err.message : String(err) },
        });
      } finally {
        dispatch({ type: "patch", patch: { busyEditId: null } });
      }
    },
    [dispatch, loader, state.task],
  );

  const startEditChangeset = useCallback(
    async (editIds?: string[]) => {
      if (!state.task) return;
      const ids =
        editIds && editIds.length > 0
          ? editIds
          : state.edits.filter((edit) => edit.status === "accepted").map((edit) => edit.id);
      if (ids.length === 0) {
        dispatch({ type: "patch", patch: { error: "没有可应用的修改提案" } });
        return;
      }
      const draft = await changesetCtl.createEditChangeset(ids);
      if (draft) await confirmationsCtl.confirmAndSubmitDraft(draft);
    },
    [changesetCtl, confirmationsCtl, dispatch, state.edits, state.task],
  );

  const handleToggleAutoApply = useCallback(
    async (enabled: boolean) => {
      if (!state.task) return;
      const taskId = state.task.task.id;
      await act(enabled ? "开启自动应用" : "关闭自动应用", async () => {
        try {
          const result = await workbench.setAutoApply(taskId, enabled);
          await loader.loadTaskAndPreview(taskId);
          dispatch({
            type: "patch",
            patch: {
              notice: enabled
                ? (result.actions[0] ??
                  "已开启自动应用：授权后 AI 的修改会直接写入副本，不再逐条确认。")
                : "已关闭自动应用：AI 的修改会先标红，等你逐条确认后再应用。",
            },
          });
        } catch (err) {
          if (await changesetCtl.handleConflict(err)) return;
          throw err;
        }
      });
    },
    [act, changesetCtl, dispatch, loader, state.task],
  );

  const handleApplyEdits = useCallback(async () => {
    await startEditChangeset(
      state.edits.filter((edit) => edit.status === "accepted").map((edit) => edit.id),
    );
  }, [startEditChangeset, state.edits]);

  const handleApplyPending = useCallback(async () => {
    await startEditChangeset(
      state.edits.filter((edit) => edit.status !== "rejected").map((edit) => edit.id),
    );
  }, [startEditChangeset, state.edits]);

  return {
    handleDecideEdit,
    startEditChangeset,
    handleToggleAutoApply,
    handleApplyEdits,
    handleApplyPending,
  };
}

export type EditsController = ReturnType<typeof useEdits>;
