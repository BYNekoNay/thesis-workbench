import { describe, expect, it, vi } from "vitest";
import { apiBaseUrl, workbench } from "../lib/workbench";

describe("M4-C visual diff client", () => {
  it("visualDiff posts to the changeset visual-diff endpoint and returns pages", async () => {
    const calls: Array<{ url: string; method: string }> = [];
    const payload = {
      changeset_id: "cs-1",
      base_artifact_id: "art-base",
      revised_artifact_id: "art-rev",
      base_pages: 2,
      revised_pages: 2,
      page_delta: 0,
      changed_pages: 1,
      pages: [
        {
          page: 1,
          base_page: 1,
          revised_page: 1,
          status: "modified",
          diff_ratio: 0.0123,
          base_image_url: "/api/v1/changesets/cs-1/visual-diff/images/base-001",
          revised_image_url: "/api/v1/changesets/cs-1/visual-diff/images/revised-001",
          highlight_image_url: "/api/v1/changesets/cs-1/visual-diff/images/highlight-001",
        },
      ],
      ticket: "tk",
      ticket_expires_in: 120,
    };
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({ url: String(url), method: String(init?.method ?? "GET").toUpperCase() });
      return { ok: true, status: 200, json: async () => payload } as unknown as Response;
    });
    try {
      const result = await workbench.visualDiff("cs-1");
      expect(result.pages[0]?.status).toBe("modified");
      expect(result.ticket).toBe("tk");
    } finally {
      fetchSpy.mockRestore();
    }
    expect(calls[0]?.url).toContain("/api/v1/changesets/cs-1/visual-diff");
    expect(calls[0]?.method).toBe("POST");
  });

  it("visualDiffImageUrl appends the short-lived ticket only when provided", () => {
    const path = "/api/v1/changesets/cs-1/visual-diff/images/highlight-001";
    expect(workbench.visualDiffImageUrl(path)).toBe(`${apiBaseUrl()}${path}`);
    expect(workbench.visualDiffImageUrl(path, "a b")).toBe(`${apiBaseUrl()}${path}?ticket=a%20b`);
  });
});
