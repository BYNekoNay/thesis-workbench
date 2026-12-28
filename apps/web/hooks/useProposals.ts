"use client";

import { useEffect, useRef } from "react";
import { useChangeset } from "@/hooks/useChangeset";
import { useConfirmations } from "@/hooks/useConfirmations";
import { useEdits } from "@/hooks/useEdits";
import { useSuggestions } from "@/hooks/useSuggestions";
import type { TaskLoaderController } from "@/hooks/useTaskLoader";
import { workbench } from "@/lib/workbench";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

/**
 * 四步工作台「提案/变更」门面（M4-A 拆解，M5-C 扩展为四步）。
 *
 * 原 780 行单体 hook 已拆为 4 个高内聚小 hook：
 * - useChangeset：ChangeSet 创建/勾选/确认/应用/校验/渲染与 409 引导；
 * - useConfirmations：确认单审批、Decision.edited 与草稿提交确认；
 * - useSuggestions：润色建议生成/外发授权/单条决策；
 * - useEdits：修改提案决策与自动应用偏好开关。
 * 本门面仅组合并合并返回，保持 ProposalsController 对外 API 稳定，
 * 所有写动作 100% 走 /api/v1/changesets*，不再保留任何旧写端点调用。
 */
export function useProposals(
  loader: Pick<TaskLoaderController, "loadTask" | "loadTaskAndPreview">,
) {
  const { state, dispatch } = useWorkspace();
  const changeset = useChangeset(loader);
  const confirmations = useConfirmations(loader, changeset);
  const suggestions = useSuggestions(loader, changeset, confirmations);
  const edits = useEdits(loader, changeset, confirmations);
  const lastFetchedChangeset = useRef<string | null>(null);

  // 页面刷新/SSE 收到新确认单时，自动把关联 ChangeSet 拉回工作台。
  const task = state.task;
  useEffect(() => {
    if (!task) return;
    const review = [...task.confirmations]
      .reverse()
      .find(
        (item) =>
          item.kind === "changeset_review" && Boolean(String(item.payload?.changeset_id ?? "")),
      );
    if (!review) return;
    const changesetId = String(review.payload?.changeset_id ?? "");
    if (!changesetId || state.changeset?.id === changesetId) return;
    if (lastFetchedChangeset.current === changesetId) return;
    lastFetchedChangeset.current = changesetId;
    void workbench
      .getChangeset(changesetId)
      .then((row) => dispatch({ type: "patch", patch: { changeset: row } }))
      .catch(() => {});
  }, [dispatch, state.changeset?.id, task]);

  return { ...changeset, ...confirmations, ...suggestions, ...edits };
}

export type ProposalsController = ReturnType<typeof useProposals>;
