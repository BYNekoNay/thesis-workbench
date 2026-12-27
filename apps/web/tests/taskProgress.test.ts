import { describe, expect, it, vi } from "vitest";
import { applyJobEvent, isJobActive, pickActiveJob } from "../hooks/useTaskProgress";
import type { JobOut } from "../lib/api.generated";
import { ApiError, parseChangeSetConflict, workbench } from "../lib/workbench";

function job(overrides: Partial<JobOut> = {}): JobOut {
  return {
    id: "job-1",
    task_id: "task-1",
    kind: "audit",
    status: "running",
    progress: 40,
    stage: "auditing",
    message: "正在审计",
    payload: {},
    result: null,
    error: null,
    cancel_requested: false,
    created_at: "2026-12-27T10:00:00Z",
    started_at: null,
    finished_at: null,
    ...overrides,
  };
}

describe("useTaskProgress pure helpers", () => {
  it("isJobActive distinguishes active from terminal statuses", () => {
    for (const status of ["queued", "running", "awaiting_review"]) {
      expect(isJobActive(status)).toBe(true);
    }
    for (const status of ["succeeded", "failed", "cancelled"]) {
      expect(isJobActive(status)).toBe(false);
    }
  });

  it("pickActiveJob prefers running over queued over awaiting_review", () => {
    const queued = job({ id: "q", status: "queued", created_at: "2026-12-27T10:00:03Z" });
    const running = job({ id: "r", status: "running", created_at: "2026-12-27T10:00:01Z" });
    const awaiting = job({ id: "a", status: "awaiting_review" });
    expect(pickActiveJob([queued, awaiting, running])?.id).toBe("r");
    expect(pickActiveJob([queued, awaiting])?.id).toBe("q");
    expect(pickActiveJob([awaiting])?.id).toBe("a");
    expect(pickActiveJob([job({ status: "succeeded" })])).toBeNull();
    expect(pickActiveJob([])).toBeNull();
  });

  it("applyJobEvent upserts progress and terminal status by job_id", () => {
    const initial = [job()];
    const progressed = applyJobEvent(initial, {
      job_id: "job-1",
      status: "running",
      progress: 80,
      stage: "summarizing",
      message: "汇总",
    });
    expect(progressed).toHaveLength(1);
    expect(progressed[0]?.progress).toBe(80);
    expect(progressed[0]?.stage).toBe("summarizing");

    const completed = applyJobEvent(progressed, {
      job_id: "job-1",
      status: "succeeded",
      progress: 100,
      result: { counts: { P0: 0 } },
    });
    expect(completed[0]?.status).toBe("succeeded");
    expect(completed[0]?.result).toEqual({ counts: { P0: 0 } });

    const inserted = applyJobEvent(completed, { job_id: "job-2", kind: "audit", status: "queued" });
    expect(inserted).toHaveLength(2);
    expect(inserted[1]?.id).toBe("job-2");

    // 无 job_id 的事件被忽略。
    expect(applyJobEvent(initial, { progress: 5 })).toBe(initial);
  });
});

describe("M4-B job client & budget conflict", () => {
  it("job client methods hit the expected URLs and methods", async () => {
    const calls: Array<{ url: string; method: string; body: string | null }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({
        url: String(url),
        method: String(init?.method ?? "GET").toUpperCase(),
        body: init?.body === undefined ? null : String(init.body),
      });
      return { ok: true, status: 202, json: async () => ({}) } as unknown as Response;
    });
    try {
      await workbench.createJob("task-1", "changeset_apply", { changeset_id: "cs-1" });
      await workbench.listJobs("task-1");
      await workbench.job("job-1");
      await workbench.cancelJob("job-1");
    } finally {
      fetchSpy.mockRestore();
    }
    expect(calls[0]?.url).toContain("/api/v1/tasks/task-1/jobs");
    expect(calls[0]?.method).toBe("POST");
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      kind: "changeset_apply",
      payload: { changeset_id: "cs-1" },
    });
    expect(calls[1]?.url).toContain("/api/v1/tasks/task-1/jobs");
    expect(calls[1]?.method).toBe("GET");
    expect(calls[2]?.url).toContain("/api/v1/jobs/job-1");
    expect(calls[2]?.method).toBe("GET");
    expect(calls[3]?.url).toContain("/api/v1/jobs/job-1/cancel");
    expect(calls[3]?.method).toBe("POST");
  });

  it("parses 409 llm_budget_exceeded into budget_exceeded guide with usage details", () => {
    const error = new ApiError("模型用量已达上限", 409, "llm_budget_exceeded", {
      used_calls: 30,
      max_calls: 30,
      used_tokens: 120000,
      max_tokens: 120000,
    });
    const conflict = parseChangeSetConflict(error);
    expect(conflict).toMatchObject({
      kind: "budget_exceeded",
      code: "llm_budget_exceeded",
      status: 409,
    });
    expect(conflict?.details.used_calls).toBe(30);
    expect(conflict?.details.max_calls).toBe(30);
    expect(conflict?.details.used_tokens).toBe(120000);
    expect(conflict?.details.max_tokens).toBe(120000);
  });
});
