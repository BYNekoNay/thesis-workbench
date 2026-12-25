import { describe, expect, it, vi } from "vitest";
import { LOCATABLE_PATTERN, LOCATOR_PATTERN } from "../components/common/LocatorChip";
import { severityTone, suggestionTone, taskTone } from "../components/common/Pill";
import { apiBaseUrl, fileUrl, workbench } from "../lib/workbench";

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

  it("workbench exportBundle sends acknowledged_risks payload and supports safety gating", async () => {
    let requestedUrl = "";
    let requestBody = "";

    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      requestedUrl = String(url);
      requestBody = String(init?.body ?? "");
      return {
        ok: true,
        json: async () => ({
          artifact: { id: "art-1", name: "export.zip" },
          manifest: {},
          warnings: [],
        }),
      } as unknown as Response;
    });

    try {
      await workbench.exportBundle("task-test-123", true);
      expect(requestedUrl).toContain("/api/v1/tasks/task-test-123/exports");
      let parsed = JSON.parse(requestBody);
      expect(parsed.acknowledged_risks).toBe(true);

      await workbench.exportBundle("task-test-123", false);
      parsed = JSON.parse(requestBody);
      expect(parsed.acknowledged_risks).toBe(false);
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
