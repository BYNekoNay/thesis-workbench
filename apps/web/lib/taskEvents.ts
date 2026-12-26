/**
 * 任务事件流（SSE）订阅。
 *
 * 后端通过具名事件（`event: task.status_changed` 等）发送事件；
 * `EventSource.onmessage` 只接收未命名事件，必须按事件名逐一 addEventListener。
 */

import { apiBaseUrl } from "./workbench";

export const TASK_EVENT_TYPES = [
  "task.created",
  "task.status_changed",
  "task.paused",
  "task.resumed",
  "task.completed",
  "task.failed",
  "step.started",
  "step.completed",
  "step.failed",
  "confirmation.requested",
  "confirmation.resolved",
  "artifact.created",
  "artifact.activated",
  "artifact.role_updated",
  "tool.called",
  "audit.updated",
] as const;

export type TaskEventType = (typeof TASK_EVENT_TYPES)[number];

export type TaskEventSourceLike = {
  addEventListener(type: string, listener: (event: Event) => void): void;
  close(): void;
  onerror: ((event: Event) => void) | null;
};

export type TaskEventSourceFactory = (url: string) => TaskEventSourceLike;

export type TaskEventSubscriptionOptions = {
  baseUrl?: string;
  createEventSource?: TaskEventSourceFactory;
};

/** 按后端发出的具名事件逐项订阅；返回关闭函数。 */
export function subscribeTaskEvents(
  taskId: string,
  onEvent: (event: Event, type: TaskEventType) => void,
  options: TaskEventSubscriptionOptions = {},
): () => void {
  const baseUrl = options.baseUrl ?? apiBaseUrl();
  const createSource: TaskEventSourceFactory =
    options.createEventSource ?? ((url) => new EventSource(url));
  const source = createSource(`${baseUrl}/api/v1/tasks/${taskId}/events`);
  for (const type of TASK_EVENT_TYPES) {
    source.addEventListener(type, (event) => onEvent(event, type));
  }
  // 不在 onerror 里永久 close：断线重连由浏览器 EventSource 负责，
  // 调用方卸载或切换任务时通过返回的 close 函数显式释放。
  return () => source.close();
}

/** 收到任意具名任务事件后重新加载任务详情。 */
export function watchTaskEvents(
  taskId: string,
  reload: (taskId: string) => unknown,
  options: TaskEventSubscriptionOptions = {},
): () => void {
  return subscribeTaskEvents(
    taskId,
    () => {
      void Promise.resolve(reload(taskId)).catch(() => {});
    },
    options,
  );
}
