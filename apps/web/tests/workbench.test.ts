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

  it("exportWithApproval goes through export-requests and resolve instead of raw /exports", async () => {
    const requestedUrls: string[] = [];
    const requestBodies: string[] = [];
    const responses = [
      { id: "req-1", task_id: "task-test-123", kind: "export_review", status: "pending" },
      {
        request: { id: "req-1", status: "approved" },
        artifact: { id: "art-1", name: "export.zip" },
        manifest: { files: [] },
        warnings: ["注意风险"],
      },
    ];

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      requestedUrls.push(String(url));
      requestBodies.push(String(init?.body ?? ""));
      return {
        ok: true,
        status: 200,
        json: async () => responses.shift(),
      } as unknown as Response;
    });

    try {
      const bundle = await workbench.exportWithApproval("task-test-123");
      expect(requestedUrls[0]).toContain("/api/v1/tasks/task-test-123/export-requests");
      expect(requestedUrls[1]).toContain(
        "/api/v1/tasks/task-test-123/export-requests/req-1/resolve",
      );
      expect(requestedUrls.some((url) => url.endsWith("/exports"))).toBe(false);
      expect(JSON.parse(requestBodies[0] ?? "{}").include_pdf).toBe(false);
      expect(JSON.parse(requestBodies[1] ?? "{}").decision).toBe("approved");
      expect(bundle.artifact.id).toBe("art-1");
      expect(bundle.warnings).toEqual(["注意风险"]);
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
