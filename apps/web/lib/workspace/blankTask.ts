import { workbench } from "@/lib/workbench";
import type { WorkspaceState } from "./workspaceStore";

const BLANK_TASK_GOAL = "在线撰写毕业论文";

/** 零上传创建空白在线写作任务，返回需要合入工作区的状态补丁。 */
export async function createBlankTask(resetScoped: () => void): Promise<Partial<WorkspaceState>> {
  resetScoped();
  const created = await workbench.createTask(BLANK_TASK_GOAL, true);
  window.localStorage.setItem("tsw.lastTaskId", created.task.id);
  return {
    task: created,
    messages: [],
    audit: null,
    relations: null,
    exported: null,
    suggestions: [],
    changeset: null,
    notice: "空白任务已创建（零上传在线写作），请继续选择并确认规则包。",
  };
}
