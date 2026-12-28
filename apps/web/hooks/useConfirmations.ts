"use client";

import { useCallback } from "react";
import type { ChangesetController } from "@/hooks/useChangeset";
import type {
  ChangeSet,
  ChangeSetApplyResult,
  ChangeSetConfirmResult,
  Confirmation,
  ConfirmationItem,
} from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { useWorkspace, useWorkspaceAct } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type ProposalLoader = Pick<TaskLoaderController, "loadTask" | "loadTaskAndPreview">;

/** 确认单审批：单条解析（含 export_review / Decision.edited）、仅批准、批准并继续应用。 */
export function useConfirmations(loader: ProposalLoader, changesetCtl: ChangesetController) {
  const { state, dispatch } = useWorkspace();
  const act = useWorkspaceAct();

  const resolvePending = useCallback(
    async (
      confirmation: Confirmation,
      decision: "approved" | "rejected" | "edited",
      items?: ConfirmationItem[],
    ) => {
      if (!state.task) return;
      const taskId = state.task.task.id;
      await act("处理确认", async () => {
        let exportArtifact: { id: string; download_path?: string | null } | null = null;
        if (confirmation.kind === "export_review" && decision !== "edited") {
          const result = await workbench.resolveExportRequest(taskId, confirmation.id, decision);
          if (result.artifact) {
            exportArtifact = result.artifact;
            dispatch({
              type: "patch",
              patch: {
                exported: {
                  artifact: result.artifact,
                  manifest: result.manifest ?? {},
                  warnings: result.warnings,
                },
              },
            });
          }
        } else {
          await workbench.resolve(
            taskId,
            confirmation.id,
            decision,
            undefined,
            items as Array<Record<string, unknown>> | undefined,
          );
        }
        if (confirmation.kind === "changeset_review") {
          const changesetId = String(confirmation.payload?.changeset_id ?? "");
          if (changesetId) {
            try {
              const fresh = await workbench.getChangeset(changesetId);
              dispatch({ type: "patch", patch: { changeset: fresh, changesetVerify: null } });
            } catch {
              // 状态刷新失败不掩盖确认单已处理的结果，下一次刷新会重新拉取。
            }
          }
          if (decision === "approved") {
            dispatch({
              type: "patch",
              patch: {
                notice:
                  "变更集确认单已批准，ChangeSet 状态已刷新；可在「体检勾选修复」一键继续应用。",
              },
            });
          } else if (decision === "rejected") {
            dispatch({
              type: "patch",
              patch: { notice: "已拒绝变更集确认单，ChangeSet 已标记为 rejected。" },
            });
          } else {
            dispatch({ type: "patch", patch: { notice: "确认单已修改并提交。" } });
          }
        } else if (confirmation.kind === "export_review" && decision === "approved") {
          dispatch({
            type: "patch",
            patch: {
              notice: exportArtifact
                ? "导出包已生成，可在第 4 步「对比导出」下载。"
                : "导出确认已批准。",
            },
          });
        }
        await loader.loadTask(taskId);
      });
    },
    [act, dispatch, loader, state.task],
  );

  const approveConfirmationOnly = useCallback(
    async (confirmation: Confirmation) => {
      if (!state.task) return;
      const taskId = state.task.task.id;
      await act("批准确认单", async () => {
        await workbench.resolve(taskId, confirmation.id, "approved");
        const changesetId = String(confirmation.payload?.changeset_id ?? "");
        if (confirmation.kind === "changeset_review" && changesetId) {
          try {
            const fresh = await workbench.getChangeset(changesetId);
            dispatch({ type: "patch", patch: { changeset: fresh, changesetVerify: null } });
          } catch {
            // 确认已生效，刷新失败交由下一次任务刷新兜底。
          }
          dispatch({
            type: "patch",
            patch: { notice: "变更集确认单已批准，可点击「继续应用变更集」。" },
          });
        }
        await loader.loadTask(taskId);
      });
    },
    [act, dispatch, loader, state.task],
  );

  const approveConfirmationAndApply = useCallback(
    async (
      confirmationId: string,
      changesetId?: string | null,
    ): Promise<ChangeSetApplyResult | null> => {
      if (!state.task) return null;
      const id = changesetId ?? state.changeset?.id;
      const taskId = state.task.task.id;
      dispatch({
        type: "patch",
        patch: { changesetBusy: true, error: null, notice: null, conflictGuide: null },
      });
      try {
        await workbench.resolve(taskId, confirmationId, "approved");
        let current: ChangeSet | null = state.changeset;
        if (id) {
          current = await workbench.getChangeset(id);
          dispatch({ type: "patch", patch: { changeset: current } });
        }
        await loader.loadTask(taskId);
        if (!current) {
          dispatch({
            type: "patch",
            patch: { notice: "确认单已批准；请到「体检勾选修复」继续应用变更集。" },
          });
          return null;
        }
        const applied = await workbench.applyChangeset(current.id);
        dispatch({
          type: "patch",
          patch: {
            changeset: applied.changeset,
            changesetVerify: null,
            notice: applied.reused
              ? "该变更集已经应用过，复用同一派生稿。"
              : `已批准并应用 ${applied.changes.length} 处修改（原稿未动）。`,
          },
        });
        await loader.loadTaskAndPreview(taskId);
        return applied;
      } catch (err) {
        if (!(await changesetCtl.handleConflict(err, id))) {
          dispatch({
            type: "patch",
            patch: { error: err instanceof Error ? err.message : String(err) },
          });
        }
        return null;
      } finally {
        dispatch({ type: "patch", patch: { changesetBusy: false } });
      }
    },
    [changesetCtl, dispatch, loader, state.changeset, state.task],
  );

  const confirmChangeset = useCallback(
    (changesetId?: string): Promise<ChangeSetConfirmResult | null> => {
      const id = changesetId ?? state.changeset?.id;
      if (!id || !state.task) return Promise.resolve(null);
      const taskId = state.task.task.id;
      return changesetCtl.runOp(
        async () => {
          const current =
            state.changeset?.id === id ? state.changeset : await workbench.getChangeset(id);
          if (current && current.status === "draft" && current.items.length > 0) {
            const accepted = current.items.filter((i) => i.status === "accepted").map((i) => i.id);
            const patched = await workbench.patchChangesetItems(id, {
              selected_item_ids: accepted,
            });
            dispatch({ type: "patch", patch: { changeset: patched } });
          }
          const result = await workbench.confirmChangeset(id);
          dispatch({
            type: "patch",
            patch: {
              changeset: result.changeset,
              notice: "已创建 changeset_review 确认单，请在确认单中批准后继续应用。",
            },
          });
          await loader.loadTask(taskId);
          return result;
        },
        { fallbackId: id, clearNotice: true },
      );
    },
    [changesetCtl, dispatch, loader, state.changeset, state.task],
  );

  const confirmAndSubmitDraft = useCallback(
    (row: ChangeSet): Promise<ChangeSetConfirmResult | null> => {
      if (!state.task) return Promise.resolve(null);
      const taskId = state.task.task.id;
      return changesetCtl.runOp(
        async () => {
          const accepted = row.items.filter((i) => i.status === "accepted").map((i) => i.id);
          let current = row;
          if (row.items.length > 0) {
            current = await workbench.patchChangesetItems(row.id, { selected_item_ids: accepted });
          }
          const confirmed = await workbench.confirmChangeset(current.id);
          dispatch({
            type: "patch",
            patch: {
              changeset: confirmed.changeset,
              notice: "已生成 ChangeSet 草稿并提交 changeset_review 确认单，批准后可一键继续应用。",
            },
          });
          await loader.loadTask(taskId);
          return confirmed;
        },
        { fallbackId: row.id, clearNotice: true },
      );
    },
    [changesetCtl, dispatch, loader, state.task],
  );

  return {
    resolvePending,
    approveConfirmationOnly,
    approveConfirmationAndApply,
    confirmChangeset,
    confirmAndSubmitDraft,
  };
}

export type ConfirmationsController = ReturnType<typeof useConfirmations>;
