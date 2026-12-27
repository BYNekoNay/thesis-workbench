"use client";

import { useCallback, useEffect, useRef } from "react";
import type {
  ChangeSet,
  ChangeSetApplyResult,
  ChangeSetConfirmResult,
  Confirmation,
  ConfirmationItem,
  CreateChangeSetInput,
  CreateChangeSetItemInput,
  EditProposal,
} from "@/lib/types";
import { ApiError, parseChangeSetConflict, workbench } from "@/lib/workbench";
import { useWorkspace, useWorkspaceAct } from "@/lib/workspace/workspaceStore";
import type { TaskLoaderController } from "./useTaskLoader";

type ProposalLoader = Pick<TaskLoaderController, "loadTask" | "loadTaskAndPreview">;

const ITEM_SOURCES = new Set(["audit_rule", "layout_fix", "suggestion", "edit", "manual"]);

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string" && item.length > 0)
    : [];
}

/** 基线漂移后，按原 ChangeSet 来源重建同语义草稿。 */
export function rebuildPayloadFor(changeset: ChangeSet): CreateChangeSetInput {
  const refs = changeset.source_refs ?? {};
  const base = {
    title: changeset.title,
    summary: changeset.summary ?? undefined,
    source_refs: refs,
  };
  if (changeset.kind === "layout") {
    return { ...base, kind: "layout", rule_paths: stringList(refs.rule_paths) };
  }
  if (changeset.kind === "rewrite") {
    return { ...base, kind: "rewrite", suggestion_ids: stringList(refs.suggestion_ids) };
  }
  if (changeset.kind === "edit") {
    return { ...base, kind: "edit", edit_ids: stringList(refs.edit_ids) };
  }
  const items: CreateChangeSetItemInput[] = changeset.items.map((item, index) => {
    const risk = item.risk === "high" || item.risk === "low" ? item.risk : "medium";
    const source = ITEM_SOURCES.has(item.source)
      ? (item.source as CreateChangeSetItemInput["source"])
      : "manual";
    const status =
      item.status === "rejected"
        ? "rejected"
        : item.status === "proposed"
          ? "proposed"
          : "accepted";
    return {
      locator: item.locator,
      node_id: item.node_id,
      operation: item.operation,
      target: item.target,
      before: item.before,
      after: item.after,
      reason: item.reason,
      source,
      source_ref: item.source_ref,
      severity: item.severity,
      risk,
      status,
      diff: item.diff,
      order_no: index,
    };
  });
  return { ...base, kind: "mixed", items };
}

/**
 * ChangeSet 全链路 + 提案（润色建议 / 修改提案）+ 确认单解析。
 *
 * 主修复链路严格走：
 *   POST /tasks/{id}/changesets
 *   → PATCH /changesets/{id}/items
 *   → POST /changesets/{id}/confirm
 *   → POST /tasks/{id}/confirmations/{confirmation_id}
 *   → POST /changesets/{id}/apply
 */
export function useProposals(loader: ProposalLoader) {
  const { state, dispatch } = useWorkspace();
  const act = useWorkspaceAct();
  const lastFetchedChangeset = useRef<string | null>(null);

  /** 统一处理三类必须显式引导的 409，其他错误仍抛给调用方展示。 */
  const handleConflict = useCallback(
    async (err: unknown, fallbackChangesetId?: string | null): Promise<boolean> => {
      const parsed = parseChangeSetConflict(err);
      if (!parsed) return false;
      if (parsed.kind === "review_required") {
        let changesetId = parsed.changesetId ?? fallbackChangesetId ?? null;
        let confirmationId = parsed.confirmationId;
        const taskId = state.task?.task.id;
        if (!confirmationId && changesetId) {
          // 某些旧入口只返回 changeset_id：自动发起 confirm 补出绑定确认单。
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
          notice: "当前环境未启用 LibreOffice 渲染，已降级为 DOCX 块级预览与下载。",
        },
      });
      return true;
    },
    [dispatch, loader, state.changeset?.id, state.task],
  );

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

  // ------------------------------------------------------------------ ChangeSet

  async function loadChangeset(changesetId: string) {
    dispatch({ type: "patch", patch: { changesetBusy: true, error: null } });
    try {
      const row = await workbench.getChangeset(changesetId);
      dispatch({ type: "patch", patch: { changeset: row, changesetVerify: null } });
      return row;
    } catch (err) {
      dispatch({
        type: "patch",
        patch: { error: err instanceof Error ? err.message : String(err) },
      });
      return null;
    } finally {
      dispatch({ type: "patch", patch: { changesetBusy: false } });
    }
  }

  async function createChangesetDraft(
    payload: CreateChangeSetInput,
    successNotice = "已生成 ChangeSet 草稿，请勾选要应用的变更项。",
  ): Promise<ChangeSet | null> {
    if (!state.task) return null;
    dispatch({
      type: "patch",
      patch: {
        changesetBusy: true,
        error: null,
        notice: null,
        conflictGuide: null,
      },
    });
    try {
      const row = await workbench.createChangeset(state.task.task.id, payload);
      dispatch({
        type: "patch",
        patch: {
          changeset: row,
          changesetVerify: null,
          notice: successNotice,
        },
      });
      return row;
    } catch (err) {
      if (!(await handleConflict(err))) {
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

  async function createLayoutChangeset(rulePaths: string[]) {
    return createChangesetDraft(
      {
        kind: "layout",
        rule_paths: rulePaths,
        title: `体检修复（${rulePaths.length} 条规则）`,
      },
      "已根据体检勾选项生成排版修复草稿，请核对逐项 before/after。",
    );
  }

  async function createEditChangeset(editIds: string[]) {
    return createChangesetDraft(
      {
        kind: "edit",
        edit_ids: editIds,
        title: `修改提案（${editIds.length} 条）`,
      },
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
    dispatch({ type: "patch", patch: { changesetBusy: true, error: null } });
    try {
      const row = await workbench.patchChangesetItems(id, { selected_item_ids: selectedIds });
      dispatch({ type: "patch", patch: { changeset: row, notice: "已更新勾选项。" } });
    } catch (err) {
      if (!(await handleConflict(err, id))) {
        dispatch({
          type: "patch",
          patch: { error: err instanceof Error ? err.message : String(err) },
        });
      }
    } finally {
      dispatch({ type: "patch", patch: { changesetBusy: false } });
    }
  }

  async function decideChangesetItem(
    itemId: string,
    decision: "accepted" | "rejected" | "proposed",
  ) {
    const id = state.changeset?.id;
    if (!id) return;
    dispatch({ type: "patch", patch: { changesetBusy: true, error: null } });
    try {
      const row = await workbench.patchChangesetItems(id, {
        decisions: [{ item_id: itemId, decision }],
      });
      dispatch({ type: "patch", patch: { changeset: row, notice: "已更新变更项状态。" } });
    } catch (err) {
      if (!(await handleConflict(err, id))) {
        dispatch({
          type: "patch",
          patch: { error: err instanceof Error ? err.message : String(err) },
        });
      }
    } finally {
      dispatch({ type: "patch", patch: { changesetBusy: false } });
    }
  }

  async function confirmChangeset(changesetId?: string): Promise<ChangeSetConfirmResult | null> {
    const id = changesetId ?? state.changeset?.id;
    if (!id || !state.task) return null;
    dispatch({
      type: "patch",
      patch: { changesetBusy: true, error: null, notice: null, conflictGuide: null },
    });
    try {
      // 主链路显式经过 PATCH items（勾选/拒绝），即使全部保持默认已勾选也落一次选择。
      const current =
        state.changeset?.id === id ? state.changeset : await workbench.getChangeset(id);
      if (current.status === "draft") {
        const accepted = current.items
          .filter((item) => item.status === "accepted")
          .map((item) => item.id);
        if (current.items.length > 0) {
          const patched = await workbench.patchChangesetItems(id, {
            selected_item_ids: accepted,
          });
          dispatch({ type: "patch", patch: { changeset: patched } });
        }
      }
      const result = await workbench.confirmChangeset(id);
      dispatch({
        type: "patch",
        patch: {
          changeset: result.changeset,
          notice: "已创建 changeset_review 确认单，请在确认单中批准后继续应用。",
        },
      });
      await loader.loadTask(state.task.task.id);
      return result;
    } catch (err) {
      if (!(await handleConflict(err, id))) {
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

  async function applyChangeset(changesetId?: string): Promise<ChangeSetApplyResult | null> {
    const id = changesetId ?? state.changeset?.id;
    if (!id || !state.task) return null;
    dispatch({
      type: "patch",
      patch: { changesetBusy: true, error: null, notice: null, conflictGuide: null },
    });
    try {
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
      await loader.loadTaskAndPreview(state.task.task.id);
      return result;
    } catch (err) {
      if (!(await handleConflict(err, id))) {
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

  async function approveConfirmationAndApply(
    confirmationId: string,
    changesetId?: string | null,
  ): Promise<ChangeSetApplyResult | null> {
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
      if (!(await handleConflict(err, id))) {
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

  async function rebuildStaleChangeset() {
    const stale = state.changeset;
    if (!stale) return null;
    const payload = rebuildPayloadFor(stale);
    return createChangesetDraft(
      payload,
      "已基于最新基线重建 ChangeSet 草稿，请重新核对并提交确认。",
    );
  }

  async function verifyChangeset(changesetId?: string) {
    const id = changesetId ?? state.changeset?.id;
    if (!id) return;
    dispatch({ type: "patch", patch: { changesetBusy: true, error: null } });
    try {
      const result = await workbench.verifyChangeset(id);
      dispatch({
        type: "patch",
        patch: {
          changesetVerify: result,
          notice: `复核完成：已解决 ${result.resolved.length} 条，残余 ${result.remaining.length} 条。`,
        },
      });
    } catch (err) {
      if (!(await handleConflict(err, id))) {
        dispatch({
          type: "patch",
          patch: { error: err instanceof Error ? err.message : String(err) },
        });
      }
    } finally {
      dispatch({ type: "patch", patch: { changesetBusy: false } });
    }
  }

  async function renderChangeset(changesetId?: string) {
    const id = changesetId ?? state.changeset?.id;
    if (!id || !state.task) return;
    dispatch({
      type: "patch",
      patch: { changesetBusy: true, error: null, conflictGuide: null },
    });
    try {
      const result = await workbench.renderChangeset(id);
      await loader.loadTask(state.task.task.id);
      dispatch({
        type: "patch",
        patch: { notice: `已生成 ${result.page_count} 页 PDF 渲染结果。` },
      });
    } catch (err) {
      if (!(await handleConflict(err, id))) {
        dispatch({
          type: "patch",
          patch: { error: err instanceof Error ? err.message : String(err) },
        });
      }
    } finally {
      dispatch({ type: "patch", patch: { changesetBusy: false } });
    }
  }

  async function confirmAndSubmitDraft(row: ChangeSet) {
    if (!state.task) return null;
    const taskId = state.task.task.id;
    dispatch({
      type: "patch",
      patch: { changesetBusy: true, error: null, notice: null, conflictGuide: null },
    });
    try {
      // 主链路统一经过 PATCH items 落勾选子集，再 POST confirm。
      const accepted = row.items
        .filter((item) => item.status === "accepted")
        .map((item) => item.id);
      let current = row;
      if (row.items.length > 0) {
        current = await workbench.patchChangesetItems(row.id, {
          selected_item_ids: accepted,
        });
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
    } catch (err) {
      if (!(await handleConflict(err, row.id))) {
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

  // ------------------------------------------------------------------ 确认单

  async function resolvePending(
    confirmation: Confirmation,
    decision: "approved" | "rejected" | "edited",
    items?: ConfirmationItem[],
  ) {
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
              ? "导出包已生成，可在第三步「对比导出」下载。"
              : "导出确认已批准。",
          },
        });
      }
      await loader.loadTask(taskId);
    });
  }

  async function approveConfirmationOnly(confirmation: Confirmation) {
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
          // 同上：确认已生效，刷新失败交由下一次任务刷新兜底。
        }
        dispatch({
          type: "patch",
          patch: { notice: "变更集确认单已批准，可点击「继续应用变更集」。" },
        });
      }
      await loader.loadTask(taskId);
    });
  }

  // ------------------------------------------------------------------ 润色建议

  async function handleGenerateSuggestions() {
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
  }

  async function handleDecideSuggestion(
    suggestion: { id: string },
    decision: "accepted" | "rejected",
  ) {
    const taskId = state.task?.task.id;
    if (!taskId) return;
    await act("处理润色建议", async () => {
      await workbench.decide(suggestion.id, decision);
      const list = await workbench.suggestions(taskId);
      dispatch({ type: "patch", patch: { suggestions: list.suggestions } });
    });
  }

  async function handleApplySuggestions() {
    if (!state.task) return;
    const accepted = state.suggestions.filter((item) => item.status === "accepted");
    if (accepted.length === 0) {
      dispatch({ type: "patch", patch: { error: "没有已接受的润色建议" } });
      return;
    }
    dispatch({ type: "patch", patch: { suggestionHint: null } });
    const draft = await createRewriteChangeset(accepted.map((item) => item.id));
    if (draft) await confirmAndSubmitDraft(draft);
  }

  // ------------------------------------------------------------------ 修改提案

  async function handleDecideEdit(edit: EditProposal, decision: "accepted" | "rejected") {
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
  }

  async function startEditChangeset(editIds?: string[]) {
    if (!state.task) return;
    const ids =
      editIds && editIds.length > 0
        ? editIds
        : state.edits.filter((edit) => edit.status === "accepted").map((edit) => edit.id);
    if (ids.length === 0) {
      dispatch({ type: "patch", patch: { error: "没有可应用的修改提案" } });
      return;
    }
    const draft = await createEditChangeset(ids);
    if (draft) await confirmAndSubmitDraft(draft);
  }

  async function handleToggleAutoApply(enabled: boolean) {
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
        if (await handleConflict(err)) return;
        throw err;
      }
    });
  }

  async function handleApplyEdits() {
    await startEditChangeset(
      state.edits.filter((edit) => edit.status === "accepted").map((edit) => edit.id),
    );
  }

  async function handleApplyPending() {
    await startEditChangeset(
      state.edits.filter((edit) => edit.status !== "rejected").map((edit) => edit.id),
    );
  }

  return {
    handleConflict,
    loadChangeset,
    createChangesetDraft,
    createLayoutChangeset,
    createEditChangeset,
    createRewriteChangeset,
    selectChangesetItems,
    decideChangesetItem,
    confirmChangeset,
    applyChangeset,
    approveConfirmationAndApply,
    rebuildStaleChangeset,
    verifyChangeset,
    renderChangeset,
    resolvePending,
    approveConfirmationOnly,
    handleGenerateSuggestions,
    handleDecideSuggestion,
    handleApplySuggestions,
    handleDecideEdit,
    startEditChangeset,
    handleToggleAutoApply,
    handleApplyEdits,
    handleApplyPending,
  };
}

export type ProposalsController = ReturnType<typeof useProposals>;
