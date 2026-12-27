"use client";

/**
 * 任务级异步作业进度订阅（M4-B）。
 *
 * 独立 hook（≤250 行）：管理当前任务下活跃异步作业的轮询/SSE 事件消费
 * （job.progress / job.completed / job.failed / job.cancelled）、进度状态与取消。
 * 不塞回 useChangeset/useConfirmations，避免膨胀破 300 行红线。
 *
 * 进度来源双保险：
 * - SSE：复用任务事件流（subscribeTaskEvents），job.* 事件实时推送；
 * - 轮询：低频 listJobs 兜底，SSE 不可用或漏事件时仍能收敛到终态。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { subscribeTaskEvents } from "../lib/taskEvents";
import { type JobOut, workbench } from "../lib/workbench";
import { useWorkspace } from "../lib/workspace/workspaceStore";

export const ACTIVE_JOB_STATUSES = ["queued", "running", "awaiting_review"] as const;
export const TERMINAL_JOB_STATUSES = ["succeeded", "failed", "cancelled"] as const;

export function isJobActive(status: string): boolean {
  return (ACTIVE_JOB_STATUSES as readonly string[]).includes(status);
}

/** 选出当前最相关的活跃作业：running > queued > awaiting_review，同级取最新。 */
export function pickActiveJob(jobs: JobOut[]): JobOut | null {
  const active = jobs.filter((job) => isJobActive(job.status));
  if (active.length === 0) return null;
  const rank = (status: string): number => (status === "running" ? 0 : status === "queued" ? 1 : 2);
  return (
    [...active].sort((a, b) => {
      const diff = rank(a.status) - rank(b.status);
      if (diff !== 0) return diff;
      return b.created_at.localeCompare(a.created_at);
    })[0] ?? null
  );
}

export type JobEventPayload = {
  job_id?: string;
  kind?: string;
  status?: string;
  progress?: number;
  stage?: string;
  message?: string;
  result?: Record<string, unknown> | null;
  error?: Record<string, unknown> | null;
};

/** 把一条 job.* 事件合并进作业列表（按 job_id  upsert），返回新数组。 */
export function applyJobEvent(jobs: JobOut[], payload: JobEventPayload): JobOut[] {
  const jobId = payload.job_id;
  if (!jobId) return jobs;
  const existing = jobs.find((job) => job.id === jobId);
  const merged: JobOut = {
    id: jobId,
    task_id: existing?.task_id ?? "",
    kind: payload.kind ?? existing?.kind ?? "",
    status: (payload.status ?? existing?.status ?? "queued") as JobOut["status"],
    progress: payload.progress ?? existing?.progress ?? 0,
    stage: payload.stage ?? existing?.stage ?? "",
    message: payload.message ?? existing?.message ?? "",
    payload: existing?.payload ?? {},
    result: payload.result ?? existing?.result ?? null,
    error: payload.error ?? existing?.error ?? null,
    cancel_requested: existing?.cancel_requested ?? false,
    created_at: existing?.created_at ?? new Date().toISOString(),
    started_at: existing?.started_at ?? null,
    finished_at: existing?.finished_at ?? null,
  };
  if (!existing) return [...jobs, merged];
  return jobs.map((job) => (job.id === jobId ? merged : job));
}

export type UseTaskProgress = {
  jobs: JobOut[];
  activeJob: JobOut | null;
  busy: boolean;
  error: string | null;
  submit: (kind: string, payload?: Record<string, unknown>) => Promise<JobOut | null>;
  cancel: (jobId: string) => Promise<void>;
  refresh: () => Promise<void>;
};

const POLL_INTERVAL_MS = 3000;

export function useTaskProgress(): UseTaskProgress {
  const { state, dispatch } = useWorkspace();
  const taskId = state.task?.task.id ?? null;
  const [jobs, setJobs] = useState<JobOut[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const jobsRef = useRef<JobOut[]>([]);
  jobsRef.current = jobs;

  const refresh = useCallback(async () => {
    if (!taskId) return;
    try {
      const list = await workbench.listJobs(taskId);
      setJobs(list);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, [taskId]);

  useEffect(() => {
    if (!taskId) {
      setJobs([]);
      return;
    }
    void refresh();

    let closed = false;
    const closeStream = subscribeTaskEvents(
      taskId,
      (_event, type) => {
        if (!type.startsWith("job.")) return;
        try {
          const raw = (_event as MessageEvent).data;
          const parsed = typeof raw === "string" ? JSON.parse(raw) : raw;
          const payload = (parsed?.payload ?? parsed) as JobEventPayload;
          if (!closed) setJobs((prev) => applyJobEvent(prev, payload));
        } catch {
          // 事件解析失败时退回轮询兜底。
        }
      },
      { onAuthError: (message) => dispatch({ type: "patch", patch: { error: message } }) },
    );

    // 轮询兜底：仅当存在活跃作业时持续刷新，全部终态后停止。
    const timer = window.setInterval(() => {
      if (closed) return;
      if (jobsRef.current.some((job) => isJobActive(job.status))) void refresh();
    }, POLL_INTERVAL_MS);

    return () => {
      closed = true;
      closeStream();
      window.clearInterval(timer);
    };
  }, [taskId, refresh, dispatch]);

  const submit = useCallback(
    async (kind: string, payload: Record<string, unknown> = {}) => {
      if (!taskId) return null;
      setBusy(true);
      setError(null);
      try {
        const job = await workbench.createJob(taskId, kind, payload);
        setJobs((prev) => applyJobEvent(prev, { ...job, job_id: job.id }));
        return job;
      } catch (err) {
        setError(err instanceof Error ? err.message : String(err));
        return null;
      } finally {
        setBusy(false);
      }
    },
    [taskId],
  );

  const cancel = useCallback(async (jobId: string) => {
    setError(null);
    try {
      const job = await workbench.cancelJob(jobId);
      setJobs((prev) => applyJobEvent(prev, { ...job, job_id: job.id }));
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  return { jobs, activeJob: pickActiveJob(jobs), busy, error, submit, cancel, refresh };
}
