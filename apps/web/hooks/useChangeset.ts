"use client";

import { useCallback } from "react";
import { rebuildPayloadFor } from "@/lib/changesetPayload";
import type { ChangeSet, ChangeSetApplyResult, CreateChangeSetInput } from "@/lib/types";
import { parseChangeSetConflict, workbench } from "@/lib/workbench";
import { useWorkspace } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type ProposalLoader = Pick<TaskLoaderController, "loadTask" | "loadTaskAndPreview">;

const GUIDANCE_NOTICE: Record<string, string> = {
  rule_pack_not_confirmed: "规则包尚未确认：请先前往第 1 步确认规则包，再创建修复草稿。",
  no_accepted_items: "当前没有已采纳的可修项：请先在体检中勾选并采纳修复项。",
  nothing_to_fix: "当前论文没有可自动修复的违规项，无需创建修复草稿。",
  not_applicable: "当前变更集无可应用的变更项：请重建草稿或返回体检重新勾选。",
};

/** ChangeSet 全链路：创建/勾选/确认/应用/校验/渲染，以及 409 冲突的显式引导。 */
export function useChangeset(loader: ProposalLoader) {
  const { state, dispatch } = useWorkspace();

  const handleConflict = useCallback(
    async (err: unknown, fallbackChangesetId?: string | null): Promise<boolean> => {
      const parsed = parseChangeSetConflict(err);
      if (!parsed) return false;
      if (parsed.kind === "review_required") {
        let changesetId = parsed.changesetId ?? fallbackChangesetId ?? null;
        let confirmationId = parsed.confirmationId;
        const taskId = state.task?.task.id;
        if (!confirmationId && changesetId) {
          try {
            const confirmed = await workbench.confirmChangeset(changesetId);
            changesetId = confirmed.changeset.id;
            confirmationId = confirmed.confirmation_id;
            dispatch({ type: "patch", patch: { changeset: confirmed.changeset } });
            if (taskId) await loader.loadTask(taskId);
          } catch (confirmErr) {
            dispatch({
              type: "patch",
              patch: {
                error: confirmErr instanceof Error ? confirmErr.message : String(confirmErr),
              },
            });
          }
        }
        dispatch({
          type: "patch",
          patch: {
            error: null,
            conflictGuide: {
              ...parsed,
              changesetId,
              confirmationId,
              message: parsed.message || "应用变更集前需要先批准绑定的 changeset_review 确认单。",
            },
            notice: "需要先批准变更集确认单：批准后会自动刷新 ChangeSet 状态，可一键继续应用。",
          },
        });
        return true;
      }
      if (parsed.kind === "base_stale") {
        const changesetId =
          parsed.changesetId ?? fallbackChangesetId ?? state.changeset?.id ?? null;
        if (changesetId) {
          try {
            const fresh = await workbench.getChangeset(changesetId);
            dispatch({ type: "patch", patch: { changeset: fresh } });
          } catch {
            // 刷新失败不阻塞提示：409 本身已经明确告知基线漂移。
          }
        }
        dispatch({
          type: "patch",
          patch: {
            error: null,
            conflictGuide: { ...parsed, changesetId },
            notice: "论文基线已变更，当前草稿已过期；请点击「基于最新基线重建草稿」。",
          },
        });
        return true;
      }
      dispatch({
        type: "patch",
        patch: {
          error: null,
          conflictGuide: {
            ...parsed,
            changesetId: parsed.changesetId ?? fallbackChangesetId ?? null,
          },
          notice:
            GUIDANCE_NOTICE[parsed.kind] ??
            "当前环境未启用 LibreOffice 渲染，已降级为 DOCX 块级预览与下载。",
        },
      });
      return true;
    },
    [dispatch, loader, state.changeset?.id, state.task],
  );

  async function run<T>(
    fn: () => Promise<T>,
    opts?: { fallbackId?: string | null; clearNotice?: boolean },
  ): Promise<T | null> {
    dispatch({
      type: "patch",
      patch: {
        changesetBusy: true,
        error: null,
        conflictGuide: null,
        ...(opts?.clearNotice ? { notice: null } : {}),
      },
    });
    try {
      return await fn();
    } catch (err) {
      if (!(await handleConflict(err, opts?.fallbackId))) {
        dispatch({
          type: "patch",
          patch: { error: err instanceof Error ? err.message : String(err) },
        });
      }
      return null;
    } finally {
      dispatch({ type: "patch", patch: { changesetBusy: false } });
    }
  }

  async function loadChangeset(changesetId: string) {
    return run(async () => {
      const row = await workbench.getChangeset(changesetId);
      dispatch({ type: "patch", patch: { changeset: row, changesetVerify: null } });
      return row;
    });
  }

  async function createChangesetDraft(
    payload: CreateChangeSetInput,
    successNotice = "已生成 ChangeSet 草稿，请勾选要应用的变更项。",
  ): Promise<ChangeSet | null> {
    if (!state.task) return null;
    const taskId = state.task.task.id;
    return run(
      async () => {
        const row = await workbench.createChangeset(taskId, payload);
        dispatch({
          type: "patch",
          patch: { changeset: row, changesetVerify: null, notice: successNotice },
        });
        return row;
      },
      { clearNotice: true },
    );
  }

  async function createLayoutChangeset(rulePaths: string[]) {
    return createChangesetDraft(
      { kind: "layout", rule_paths: rulePaths, title: `体检修复（${rulePaths.length} 条规则）` },
      "已根据体检勾选项生成排版修复草稿，请核对逐项 before/after。",
    );
  }
  async function createEditChangeset(editIds: string[]) {
    return createChangesetDraft(
      { kind: "edit", edit_ids: editIds, title: `修改提案（${editIds.length} 条）` },
      "已生成修改提案 ChangeSet 草稿，请核对并提交确认。",
    );
  }
  async function createRewriteChangeset(suggestionIds: string[]) {
    return createChangesetDraft(
      {
        kind: "rewrite",
        suggestion_ids: suggestionIds,
        title: `润色应用（${suggestionIds.length} 条建议）`,
      },
      "已生成润色 ChangeSet 草稿，请核对并提交确认。",
    );
  }

  async function selectChangesetItems(selectedIds: string[]) {
    const id = state.changeset?.id;
    if (!id) return;
    await run(
      async () => {
        const row = await workbench.patchChangesetItems(id, { selected_item_ids: selectedIds });
        dispatch({ type: "patch", patch: { changeset: row, notice: "已更新勾选项。" } });
      },
      { fallbackId: id },
    );
  }

  async function decideChangesetItem(
    itemId: string,
    decision: "accepted" | "rejected" | "proposed",
  ) {
    const id = state.changeset?.id;
    if (!id) return;
    await run(
      async () => {
        const row = await workbench.patchChangesetItems(id, {
          decisions: [{ item_id: itemId, decision }],
        });
        dispatch({ type: "patch", patch: { changeset: row, notice: "已更新变更项状态。" } });
      },
      { fallbackId: id },
    );
  }

  async function applyChangeset(changesetId?: string): Promise<ChangeSetApplyResult | null> {
    const id = changesetId ?? state.changeset?.id;
    if (!id || !state.task) return null;
    const taskId = state.task.task.id;
    return run(
      async () => {
        const result = await workbench.applyChangeset(id);
        dispatch({
          type: "patch",
          patch: {
            changeset: result.changeset,
            changesetVerify: null,
            notice: result.reused
              ? "该变更集已经应用过，复用同一派生稿，未重复消费授权。"
              : `已把 ${result.changes.length} 处修改写入副本（原稿未动，绿色为改动段落）。`,
          },
        });
        await loader.loadTaskAndPreview(taskId);
        return result;
      },
      { fallbackId: id, clearNotice: true },
    );
  }

  async function rebuildStaleChangeset() {
    const stale = state.changeset;
    if (!stale) return null;
    return createChangesetDraft(
      rebuildPayloadFor(stale),
      "已基于最新基线重建 ChangeSet 草稿，请重新核对并提交确认。",
    );
  }

  async function verifyChangeset(changesetId?: string) {
    const id = changesetId ?? state.changeset?.id;
    if (!id) return;
    await run(
      async () => {
        const result = await workbench.verifyChangeset(id);
        dispatch({
          type: "patch",
          patch: {
            changesetVerify: result,
            notice: `复核完成：已解决 ${result.resolved.length} 条，残余 ${result.remaining.length} 条。`,
          },
        });
      },
      { fallbackId: id },
    );
  }

  async function renderChangeset(changesetId?: string) {
    const id = changesetId ?? state.changeset?.id;
    if (!id || !state.task) return;
    const taskId = state.task.task.id;
    await run(
      async () => {
        const result = await workbench.renderChangeset(id);
        await loader.loadTask(taskId);
        dispatch({
          type: "patch",
          patch: { notice: `已生成 ${result.page_count} 页 PDF 渲染结果。` },
        });
      },
      { fallbackId: id },
    );
  }

  return {
    handleConflict,
    runOp: run,
    loadChangeset,
    createChangesetDraft,
    createLayoutChangeset,
    createEditChangeset,
    createRewriteChangeset,
    selectChangesetItems,
    decideChangesetItem,
    applyChangeset,
    rebuildStaleChangeset,
    verifyChangeset,
    renderChangeset,
  };
}

export type ChangesetController = ReturnType<typeof useChangeset>;
