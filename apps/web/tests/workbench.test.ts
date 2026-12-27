import { describe, expect, it, vi } from "vitest";
import { LOCATABLE_PATTERN, LOCATOR_PATTERN } from "../components/common/LocatorChip";
import { severityTone, suggestionTone, taskTone } from "../components/common/Pill";
import { ApiError, apiBaseUrl, fileUrl, workbench } from "../lib/workbench";

describe("Frontend Workbench & Utilities", () => {
  it("URL helper functions work as expected", () => {
    expect(typeof apiBaseUrl()).toBe("string");
    expect(fileUrl("/test/download")).toBe(`${apiBaseUrl()}/test/download`);
  });

  it("Tone mapping matches domain statuses", () => {
    expect(taskTone("completed")).toBe("green");
    expect(taskTone("failed")).toBe("red");
    expect(taskTone("paused")).toBe("amber");
    expect(taskTone("awaiting_confirmation")).toBe("blue");
    expect(taskTone("unknown")).toBe("slate");

    expect(suggestionTone("accepted")).toBe("green");
    expect(suggestionTone("rejected")).toBe("red");
    expect(suggestionTone("needs_review")).toBe("amber");
    expect(suggestionTone("pending")).toBe("blue");

    expect(severityTone("P0")).toBe("red");
    expect(severityTone("P1")).toBe("red");
    expect(severityTone("P2")).toBe("amber");
    expect(severityTone("P3")).toBe("slate");
  });

  it("Locator regex validation accurately identifies patterns", () => {
    expect(LOCATOR_PATTERN.test("docx:body/p[3]")).toBe(true);
    expect(LOCATOR_PATTERN.test("docx:body/p[3]/figure[1]")).toBe(true);
    expect(LOCATOR_PATTERN.test("docx:body/p[3]/equation[1]")).toBe(true);
    expect(LOCATOR_PATTERN.test("docx:body/tbl[2]")).toBe(true);
    expect(LOCATOR_PATTERN.test("docx:section[1]")).toBe(true);
    expect(LOCATOR_PATTERN.test("docx:header[1]")).toBe(true);
    expect(LOCATOR_PATTERN.test("docx:footer[1]")).toBe(true);
    expect(LOCATOR_PATTERN.test("docx:references")).toBe(true);

    // Non-locatable patterns
    expect(LOCATABLE_PATTERN.test("docx:section[1]")).toBe(false);
    expect(LOCATABLE_PATTERN.test("docx:references")).toBe(false);
    expect(LOCATABLE_PATTERN.test("docx:body/p[10]")).toBe(true);
    expect(LOCATABLE_PATTERN.test("docx:body/tbl[1]")).toBe(true);
  });

  it("requestExport posts acknowledged_risks and never auto-approves on the client", async () => {
    const requestedUrls: string[] = [];
    const requestBodies: string[] = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      requestedUrls.push(String(url));
      requestBodies.push(String(init?.body ?? ""));
      return {
        ok: true,
        status: 200,
        json: async () => ({ id: "req-1", task_id: "task-test-123", kind: "export_review", status: "pending" }),
      } as unknown as Response;
    });

    try {
      const request = await workbench.requestExport("task-test-123", true, true);
      expect(requestedUrls).toHaveLength(1);
      expect(requestedUrls[0]).toContain("/api/v1/tasks/task-test-123/export-requests");
      expect(requestedUrls.some((url) => url.endsWith("/resolve"))).toBe(false);
      const body = JSON.parse(requestBodies[0] ?? "{}");
      expect(body.include_pdf).toBe(true);
      expect(body.acknowledged_risks).toBe(true);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("adds an Idempotency-Key UUID to write requests but not to GET requests", async () => {
    const headersSeen: Headers[] = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
      headersSeen.push(new Headers(init?.headers));
      return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
    });

    try {
      await workbench.setAutoApply("task-1", true);
      await workbench.listTasks();
      const writeKey = headersSeen[0]?.get("idempotency-key") ?? "";
      expect(writeKey).toMatch(
        /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i,
      );
      expect(headersSeen[1]?.get("idempotency-key")).toBeNull();
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("does not depend on AbortSignal.any / AbortSignal.timeout", async () => {
    const anyDescriptor = Object.getOwnPropertyDescriptor(AbortSignal, "any");
    const timeoutDescriptor = Object.getOwnPropertyDescriptor(AbortSignal, "timeout");
    Object.defineProperty(AbortSignal, "any", { value: undefined, configurable: true });
    Object.defineProperty(AbortSignal, "timeout", { value: undefined, configurable: true });
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ tasks: [] }),
    } as unknown as Response);
    try {
      const result = await workbench.listTasks();
      expect(result.tasks).toEqual([]);
    } finally {
      if (anyDescriptor) Object.defineProperty(AbortSignal, "any", anyDescriptor);
      if (timeoutDescriptor) Object.defineProperty(AbortSignal, "timeout", timeoutDescriptor);
      fetchSpy.mockRestore();
    }
  });

  it("confirmation helper endpoints post to the expected URLs and resolve forwards edited items", async () => {
    const calls: Array<{ url: string; body: string; method: string }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({
        url: String(url),
        body: String(init?.body ?? ""),
        method: String(init?.method ?? "GET"),
      });
      return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
    });
    try {
      await workbench.requestEditBatchApproval("task-1");
      await workbench.requestRewriteScope("task-1");
      await workbench.requestApplyApproval("task-1");
      await workbench.resolve("task-1", "conf-1", "edited", undefined, [
        { id: "styles.body.size_pt", path: "styles.body.size_pt", value: 12 },
      ]);
      expect(calls.map((call) => call.url)).toEqual([
        expect.stringContaining("/api/v1/tasks/task-1/edits/request-confirmation"),
        expect.stringContaining("/api/v1/tasks/task-1/suggestions/request-rewrite-scope"),
        expect.stringContaining("/api/v1/tasks/task-1/suggestions/request-apply-approval"),
        expect.stringContaining("/api/v1/tasks/task-1/confirmations/conf-1"),
      ]);
      expect(calls.every((call) => call.method === "POST")).toBe(true);
      const resolveBody = JSON.parse(calls[3]?.body ?? "{}");
      expect(resolveBody.decision).toBe("edited");
      expect(resolveBody.items).toEqual([
        { id: "styles.body.size_pt", path: "styles.body.size_pt", value: 12 },
      ]);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("preserves HTTP status and error code on ApiError (e.g. 415 preview_unsupported)", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 415,
      json: async () => ({
        error: { code: "preview_unsupported", message: "PDF 不支持在线预览" },
      }),
    } as unknown as Response);

    try {
      await expect(workbench.preview("task-1", "art-1")).rejects.toMatchObject({
        name: "ApiError",
        status: 415,
        code: "preview_unsupported",
      });
      const error = await workbench.preview("task-1", "art-1").catch((err: unknown) => err);
      expect(error).toBeInstanceOf(ApiError);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("surfaces details.problems and FastAPI 422 detail arrays in error messages", async () => {
    let responseBody: unknown = {
      error: { code: "bad_request", message: "输入有误", details: { problems: ["缺少标题"] } },
    };
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
      return {
        ok: false,
        status: 409,
        json: async () => responseBody,
      } as unknown as Response;
    });

    try {
      await expect(workbench.preview("task-1", "art-1")).rejects.toThrow("缺少标题");
      responseBody = {
        detail: [{ loc: ["body", "goal"], msg: "字段必填" }],
      };
      await expect(workbench.preview("task-1", "art-1")).rejects.toThrow("body.goal: 字段必填");
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("adds Authorization header when NEXT_PUBLIC_TSW_API_TOKEN is configured", async () => {
    const previous = process.env.NEXT_PUBLIC_TSW_API_TOKEN;
    process.env.NEXT_PUBLIC_TSW_API_TOKEN = "secret-token";
    let authHeader = "";
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
      authHeader = new Headers(init?.headers).get("authorization") ?? "";
      return { ok: true, status: 200, json: async () => ({ tasks: [] }) } as unknown as Response;
    });
    try {
      await workbench.listTasks();
      expect(authHeader).toBe("Bearer secret-token");
    } finally {
      process.env.NEXT_PUBLIC_TSW_API_TOKEN = previous;
      fetchSpy.mockRestore();
    }
  });

  it("listTasks and runAudit hit the expected workspace endpoints", async () => {
    const requestedUrls: string[] = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      requestedUrls.push(String(url));
      return {
        ok: true,
        status: 200,
        json: async () =>
          String(url).endsWith("/audit/run")
            ? {
                task_id: "task-1",
                report: { findings: [] },
                counts: {},
                checksum: "x",
                warnings: [],
              }
            : { tasks: [{ id: "task-1", goal: "测试", status: "running" }] },
      } as unknown as Response;
    });

    try {
      const list = await workbench.listTasks();
      expect(requestedUrls[0]).toContain("/api/v1/tasks?limit=50");
      expect(list.tasks[0]?.id).toBe("task-1");

      const audit = await workbench.runAudit("task-1");
      expect(requestedUrls[1]).toContain("/api/v1/tasks/task-1/audit/run");
      expect(audit.warnings).toEqual([]);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("workbench exportPreview queries endpoint correctly", async () => {
    let requestedUrl = "";
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      requestedUrl = String(url);
      return {
        ok: true,
        json: async () => ({
          task_id: "task-1",
          audit_checksum: "abc123456789",
          requires_acknowledgement: true,
          warnings: [],
        }),
      } as unknown as Response;
    });

    try {
      const preview = await workbench.exportPreview("task-1");
      expect(requestedUrl).toContain("/api/v1/tasks/task-1/export-preview");
      expect(preview.requires_acknowledgement).toBe(true);
    } finally {
      fetchSpy.mockRestore();
    }
  });
});
