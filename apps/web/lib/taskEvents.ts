/**
 * 任务事件流（SSE）订阅。
 *
 * 后端通过具名事件（`event: task.status_changed` 等）发送事件；
 * `EventSource.onmessage` 只接收未命名事件，必须按事件名逐一 addEventListener。
 */

import { ApiError, apiBaseUrl, apiToken, workbench } from "./workbench";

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
  "job.progress",
  "job.completed",
  "job.failed",
  "job.cancelled",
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
  /** 取票或流探测确认 401/403 时回调；回调后已立即关闭连接，不再重连。 */
  onAuthError?: (message: string) => void;
};

function isAuthError(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 401 || err.status === 403);
}

const AUTH_ERROR_MESSAGE =
  "实时事件流鉴权失败（401/403）：请检查 NEXT_PUBLIC_TSW_API_TOKEN 是否有效，已停止重连。";

/** 按后端发出的具名事件逐项订阅；返回关闭函数。 */
export function subscribeTaskEvents(
  taskId: string,
  onEvent: (event: Event, type: TaskEventType) => void,
  options: TaskEventSubscriptionOptions = {},
): () => void {
  const baseUrl = options.baseUrl ?? apiBaseUrl();
  const createSource: TaskEventSourceFactory =
    options.createEventSource ?? ((url) => new EventSource(url));
  let closed = false;
  let source: TaskEventSourceLike | null = null;
  let probing = false;

  const reportAuthFailure = () => {
    if (closed) return;
    const current = source;
    source = null;
    current?.close();
    options.onAuthError?.(AUTH_ERROR_MESSAGE);
  };

  const probeAuth = async () => {
    if (probing || closed) return;
    probing = true;
    try {
      // 用带 Authorization 的取票端点探测：401/403 说明凭据已失效，必须停止重连。
      await workbench.eventsTicket(taskId);
    } catch (err) {
      if (!closed && isAuthError(err)) reportAuthFailure();
    } finally {
      probing = false;
    }
  };

  const attach = (url: string) => {
    if (closed) return;
    const next = createSource(url);
    source = next;
    for (const type of TASK_EVENT_TYPES) {
      next.addEventListener(type, (event) => onEvent(event, type));
    }
    next.onerror = () => {
      if (closed || next !== source) return;
      if (!apiToken()) {
        // 本地零配置：断线重连交给浏览器 EventSource
        return;
      }
      void probeAuth();
    };
  };

  if (!apiToken()) {
    attach(`${baseUrl}/api/v1/tasks/${taskId}/events`);
  } else {
    // 非 local/test：先用 Bearer 换取短期票据，再把票据拼进 SSE URL（长效 Token 不进 URL）。
    void workbench
      .eventsTicket(taskId)
      .then((ticket) => {
        if (closed) return;
        attach(`${baseUrl}${ticket.url}`);
      })
      .catch((err: unknown) => {
        if (closed) return;
        if (isAuthError(err)) {
          reportAuthFailure();
          return;
        }
        // 非鉴权失败（如短暂网络抖动）：退回无票据 URL，后续 onerror 再探测鉴权
        attach(`${baseUrl}/api/v1/tasks/${taskId}/events`);
      });
  }

  return () => {
    closed = true;
    const current = source;
    source = null;
    current?.close();
  };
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
