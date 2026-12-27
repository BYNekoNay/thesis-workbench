import { describe, expect, it, vi } from "vitest";
import { LOCATABLE_PATTERN, LOCATOR_PATTERN } from "../components/common/LocatorChip";
import { severityTone, suggestionTone, taskTone } from "../components/common/Pill";
import { ApiError, apiBaseUrl, fileUrl, parseChangeSetConflict, workbench } from "../lib/workbench";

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
        json: async () => ({
          id: "req-1",
          task_id: "task-test-123",
          kind: "export_review",
          status: "pending",
        }),
      } as unknown as Response;
    });

    try {
      await workbench.requestExport("task-test-123", true, true);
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
      expect(writeKey).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i);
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

  it("rewrite-scope helper posts to the expected URL and resolve forwards edited items", async () => {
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
      await workbench.requestRewriteScope("task-1");
      await workbench.resolve("task-1", "conf-1", "edited", undefined, [
        { id: "styles.body.size_pt", path: "styles.body.size_pt", value: 12 },
      ]);
      expect(calls.map((call) => call.url)).toEqual([
        expect.stringContaining("/api/v1/tasks/task-1/suggestions/request-rewrite-scope"),
        expect.stringContaining("/api/v1/tasks/task-1/confirmations/conf-1"),
      ]);
      expect(calls.every((call) => call.method === "POST")).toBe(true);
      const resolveBody = JSON.parse(calls[1]?.body ?? "{}");
      expect(resolveBody.decision).toBe("edited");
      expect(resolveBody.items).toEqual([
        { id: "styles.body.size_pt", path: "styles.body.size_pt", value: 12 },
      ]);
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("retired legacy write endpoints are no longer exposed on the client", () => {
    const retired = [
      "requestApplyApproval",
      "apply",
      "applyEdits",
      "applyPendingEdits",
      "requestEditBatchApproval",
    ];
    for (const method of retired) {
      expect(method in workbench).toBe(false);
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

  it("covers all 7 /changesets endpoints with exact URL, method and request body", async () => {
    const calls: Array<{ url: string; method: string; body: string | null }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({
        url: String(url),
        method: String(init?.method ?? "GET").toUpperCase(),
        body: init?.body === undefined ? null : String(init.body),
      });
      return { ok: true, status: 200, json: async () => ({}) } as unknown as Response;
    });

    try {
      await workbench.createChangeset("task-1", {
        kind: "layout",
        title: "体检修复",
        rule_paths: ["page.margin.top", "heading.format.h1"],
      });
      await workbench.getChangeset("cs-1");
      await workbench.patchChangesetItems("cs-1", { selected_item_ids: ["item-1"] });
      await workbench.confirmChangeset("cs-1");
      await workbench.applyChangeset("cs-1");
      await workbench.verifyChangeset("cs-1");
      await workbench.renderChangeset("cs-1");
    } finally {
      fetchSpy.mockRestore();
    }

    expect(calls).toHaveLength(7);
    expect(calls[0]?.url).toContain("/api/v1/tasks/task-1/changesets");
    expect(calls[0]?.method).toBe("POST");
    expect(JSON.parse(calls[0]?.body ?? "{}")).toEqual({
      kind: "layout",
      title: "体检修复",
      rule_paths: ["page.margin.top", "heading.format.h1"],
    });

    expect(calls[1]?.url).toContain("/api/v1/changesets/cs-1");
    expect(calls[1]?.method).toBe("GET");
    expect(calls[1]?.body).toBeNull();

    expect(calls[2]?.url).toContain("/api/v1/changesets/cs-1/items");
    expect(calls[2]?.method).toBe("PATCH");
    expect(JSON.parse(calls[2]?.body ?? "{}")).toEqual({ selected_item_ids: ["item-1"] });

    const expectedPosts: Array<[number, string]> = [
      [3, "/api/v1/changesets/cs-1/confirm"],
      [4, "/api/v1/changesets/cs-1/apply"],
      [5, "/api/v1/changesets/cs-1/verify"],
      [6, "/api/v1/changesets/cs-1/render"],
    ];
    for (const [index, suffix] of expectedPosts) {
      expect(calls[index]?.url).toContain(suffix);
      expect(calls[index]?.method).toBe("POST");
      expect(calls[index]?.body).toBeNull();
    }
  });

  it("parses 409 changeset_review_required details into changeSetId and confirmationId", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({
        error: {
          code: "changeset_review_required",
          message: "需要批准绑定的 changeset_review 确认单",
          details: { changeset_id: "cs_123", confirmation_id: "conf_456" },
        },
      }),
    } as unknown as Response);

    try {
      expect.assertions(5);
      try {
        await workbench.applyChangeset("cs_123");
      } catch (error) {
        expect(error).toBeInstanceOf(ApiError);
        const apiError = error as ApiError;
        expect(apiError.status).toBe(409);
        expect(apiError.code).toBe("changeset_review_required");
        expect(apiError.details).toEqual({
          changeset_id: "cs_123",
          confirmation_id: "conf_456",
        });
        expect(parseChangeSetConflict(apiError)).toMatchObject({
          kind: "review_required",
          changesetId: "cs_123",
          confirmationId: "conf_456",
        });
      }
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it("covers /rules/packs and from-spec extraction endpoints", async () => {
    const calls: Array<{
      url: string;
      method: string;
      body: string | null;
      idempotencyKey: string | null;
    }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({
        url: String(url),
        method: String(init?.method ?? "GET").toUpperCase(),
        body: init?.body === undefined ? null : String(init.body),
        idempotencyKey: new Headers(init?.headers).get("idempotency-key"),
      });
      if (String(url).endsWith("/rules/packs")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            packs: [
              {
                id: "gb_t_7713_1_undergrad",
                name: "GB/T 7713.1 通用本科毕业论文",
                description: "国标本科规范",
                category: "national",
                rule_count: 45,
                document_type: "thesis",
              },
            ],
          }),
        } as unknown as Response;
      }
      return {
        ok: true,
        status: 201,
        json: async () => ({
          pack: { pack_id: "spec-task-1", version: 1, status: "draft" },
          extracted_count: 12,
          evidence: [],
          unresolved_clauses: [],
          warnings: [],
          used_llm: false,
        }),
      } as unknown as Response;
    });

    try {
      const catalog = await workbench.rulePacks();
      expect(catalog.packs[0]?.id).toBe("gb_t_7713_1_undergrad");
      expect(catalog.packs[0]?.rule_count).toBe(45);

      const fromText = await workbench.extractRulesFromSpec("task-1", {
        spec_text: "正文：小四号宋体",
        use_llm: false,
      });
      expect(fromText.extracted_count).toBe(12);

      await workbench.extractRulesFromSpec("task-1", {
        spec_artifact_id: "art-spec-1",
        use_llm: true,
      });
    } finally {
      fetchSpy.mockRestore();
    }

    expect(calls).toHaveLength(3);
    expect(calls[0]?.url).toContain("/api/v1/rules/packs");
    expect(calls[0]?.method).toBe("GET");
    expect(calls[0]?.body).toBeNull();
    expect(calls[0]?.idempotencyKey).toBeNull();

    expect(calls[1]?.url).toContain("/api/v1/tasks/task-1/rules/from-spec");
    expect(calls[1]?.method).toBe("POST");
    expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({
      spec_text: "正文：小四号宋体",
      use_llm: false,
    });
    expect(calls[1]?.idempotencyKey).toBeTruthy();

    expect(calls[2]?.url).toContain("/api/v1/tasks/task-1/rules/from-spec");
    expect(JSON.parse(calls[2]?.body ?? "{}")).toEqual({
      spec_artifact_id: "art-spec-1",
      use_llm: true,
    });
  });

  it("parses 409 changeset_base_stale and render_unavailable conflicts", async () => {
    const stale = new ApiError("基线已变更", 409, "changeset_base_stale", {
      changeset_id: "cs_stale",
    });
    expect(parseChangeSetConflict(stale)).toMatchObject({
      kind: "base_stale",
      code: "changeset_base_stale",
      changesetId: "cs_stale",
      confirmationId: null,
    });

    const render = new ApiError("当前环境未启用 LibreOffice 渲染", 409, "render_unavailable", {});
    expect(parseChangeSetConflict(render)).toMatchObject({
      kind: "render_unavailable",
      code: "render_unavailable",
      changesetId: null,
    });

    const other = new ApiError("其他冲突", 409, "no_accepted_suggestions", {});
    expect(parseChangeSetConflict(other)).toBeNull();
    expect(parseChangeSetConflict(new Error("网络错误"))).toBeNull();

    for (const [code, kind] of [
      ["rule_pack_not_confirmed", "rule_pack_not_confirmed"],
      ["changeset_no_accepted_items", "no_accepted_items"],
      ["nothing_to_fix", "nothing_to_fix"],
      ["changeset_not_applicable", "not_applicable"],
    ] as const) {
      expect(parseChangeSetConflict(new ApiError("引导", 409, code, {}))).toMatchObject({
        kind,
        code,
      });
    }

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => ({
        error: {
          code: "changeset_base_stale",
          message: "基线已变更",
          details: { changeset_id: "cs_stale" },
        },
      }),
    } as unknown as Response);
    try {
      await expect(workbench.applyChangeset("cs_stale")).rejects.toMatchObject({
        status: 409,
        code: "changeset_base_stale",
        details: { changeset_id: "cs_stale" },
      });
    } finally {
      fetchSpy.mockRestore();
    }
  });
});
