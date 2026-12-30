"use client";

import { useCallback, useEffect } from "react";
import type { RulePack } from "@/lib/types";
import { workbench } from "@/lib/workbench";
import { createBlankTask } from "@/lib/workspace/blankTask";
import { useWorkspace, useWorkspaceAct } from "@/lib/workspace/workspaceStore";
import type { ChatController } from "./useChat";
import type { TaskLoaderController } from "./useTaskLoader";

const DEFAULT_GOAL = "按学校模板检查并润色我的论文";

type RulesLoader = Pick<
  TaskLoaderController,
  "loadTask" | "loadPreview" | "loadTaskAndPreview" | "refreshTasks" | "resetTaskScopedState"
>;
type RulesChat = Pick<ChatController, "loadChat">;

/** 任务级操作 + 规则包状态：上传、切换任务、暂停/继续、规则面板开关。 */
export function useRules(loader: RulesLoader, chat: RulesChat) {
  const { state, dispatch } = useWorkspace();
  const act = useWorkspaceAct();
  const taskId = state.task?.task.id;

  const reloadRules = useCallback(async () => {
    if (!taskId) {
      dispatch({ type: "patch", patch: { rulePack: null } });
      return;
    }
    try {
      const pack = await workbench.rules(taskId);
      dispatch({ type: "patch", patch: { rulePack: pack } });
    } catch {
      dispatch({ type: "patch", patch: { rulePack: null } });
    }
  }, [dispatch, taskId]);

  useEffect(() => {
    void reloadRules();
  }, [reloadRules]);

  const pickTemplate = useCallback(
    (file: File | null) => dispatch({ type: "patch", patch: { templateFile: file } }),
    [dispatch],
  );
  const pickThesis = useCallback(
    (file: File | null) => dispatch({ type: "patch", patch: { thesisFile: file } }),
    [dispatch],
  );

  async function handleUpload() {
    if (!state.templateFile && !state.thesisFile) {
      dispatch({ type: "patch", patch: { error: "请选择要上传的模板或论文文件" } });
      return;
    }
    await act("上传文件", async () => {
      let currentTaskId = state.task?.task.id;
      if (!currentTaskId) {
        const created = await workbench.createTask(DEFAULT_GOAL, true);
        window.localStorage.setItem("tsw.lastTaskId", created.task.id);
        dispatch({
          type: "patch",
          patch: {
            task: created,
            messages: [],
            audit: null,
            relations: null,
            exported: null,
            suggestions: [],
            changeset: null,
          },
        });
        currentTaskId = created.task.id;
      }
      const template = state.templateFile;
      const thesis = state.thesisFile;
      if (template) await workbench.upload(currentTaskId, template, "template");
      const uploaded = thesis ? await workbench.upload(currentTaskId, thesis, "thesis") : null;
      dispatch({
        type: "patch",
        patch: { templateFile: null, thesisFile: null, fileKey: state.fileKey + 1 },
      });
      await loader.loadTask(currentTaskId);
      void loader.refreshTasks();
      void reloadRules();
      if (uploaded) {
        dispatch({
          type: "patch",
          patch: {
            audit: null,
            auditWarnings: [],
            relations: null,
            exported: null,
            exportPreviewData: null,
            exportPreviewOpen: false,
            suggestions: [],
            changeset: null,
            changesetVerify: null,
            conflictGuide: null,
          },
        });
        await loader.loadPreview(currentTaskId, uploaded);
        await chat.loadChat(currentTaskId);
        const isPdf = (uploaded.filename ?? uploaded.name).toLowerCase().endsWith(".pdf");
        dispatch({
          type: "patch",
          patch: {
            notice: isPdf
              ? "PDF 已上传：仅支持文本与结构核查，不支持样式/版式审计，请下载原文件人工核对。"
              : "论文已上传并解析完成，可直接进入第 3 步体检，或切换到第 2 步在线写论文，或在右侧向 AI 提问。",
          },
        });
      } else {
        dispatch({
          type: "patch",
          patch: { notice: "模板已上传。还需要上传论文原稿才能开始检查。" },
        });
      }
    });
  }

  async function handleCreateTask() {
    await act("创建任务", async () => {
      const patch = await createBlankTask(loader.resetTaskScopedState);
      dispatch({ type: "patch", patch });
      await loader.loadTask(patch.task?.task.id ?? "");
      void loader.refreshTasks();
      void reloadRules();
    });
  }

  async function handleSwitchTask(nextTaskId: string) {
    if (state.task?.task.id === nextTaskId) return;
    await act("切换任务", async () => {
      loader.resetTaskScopedState();
      window.localStorage.setItem("tsw.lastTaskId", nextTaskId);
      await loader.loadTaskAndPreview(nextTaskId);
      await chat.loadChat(nextTaskId);
      void loader.refreshTasks();
    });
  }

  async function handleNewTask() {
    window.localStorage.removeItem("tsw.lastTaskId");
    loader.resetTaskScopedState();
    dispatch({ type: "patch", patch: { task: null, rulePack: null } });
    void loader.refreshTasks();
  }

  async function handlePauseTask() {
    const taskId = state.task?.task.id;
    if (!taskId) return;
    await act("暂停任务", async () => {
      await workbench.pause(taskId);
      await loader.loadTask(taskId);
      dispatch({ type: "patch", patch: { notice: "任务已暂停，可随时点击「继续任务」。" } });
    });
  }

  async function handleResumeTask() {
    const taskId = state.task?.task.id;
    if (!taskId) return;
    await act("继续任务", async () => {
      await workbench.run(taskId);
      await loader.loadTaskAndPreview(taskId);
      dispatch({ type: "patch", patch: { notice: "任务已继续推进。" } });
    });
  }

  const openRulePack = useCallback(
    () => dispatch({ type: "patch", patch: { rulePackOpen: true } }),
    [dispatch],
  );
  const closeRulePack = useCallback(
    () => dispatch({ type: "patch", patch: { rulePackOpen: false } }),
    [dispatch],
  );
  async function handleRulePackChanged() {
    if (state.task) await loader.loadTask(state.task.task.id);
    await reloadRules();
  }

  return {
    rulePack: state.rulePack as RulePack | null,
    pickTemplate,
    pickThesis,
    handleUpload,
    handleCreateTask,
    handleSwitchTask,
    handleNewTask,
    handlePauseTask,
    handleResumeTask,
    openRulePack,
    closeRulePack,
    handleRulePackChanged,
    reloadRules,
  };
}

export type RulesController = ReturnType<typeof useRules>;
