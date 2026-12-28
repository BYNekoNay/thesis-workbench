import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { StepWriteThesisView } from "../components/workspace/StepWriteThesis";
import {
  type DraftController,
  draftErrorMessage,
  draftSavePayload,
  parseDraftConflict,
  runDraftCompile,
} from "../hooks/useDraft";
import type { DraftOut } from "../lib/types";
import { ApiError, workbench } from "../lib/workbench";

const baseDraft: DraftOut = {
  task_id: "task-1",
  rule_pack_id: "engineering_thesis_general",
  version: 3,
  draft: {
    meta: { title_zh: "工科论文测试", author: "测试者" },
    abstract_zh: "中文摘要",
    sections: [],
  },
  compiled_artifact_id: null,
  created_at: "2026-12-28T00:00:00Z",
  updated_at: "2026-12-28T00:00:00Z",
};

function viewProps(
  controller: Partial<DraftController>,
  localDoc: DraftOut["draft"] | null = null,
) {
  return {
    controller: {
      draft: null,
      missing: true,
      loading: false,
      busy: null,
      error: null,
      noRulePack: false,
      conflict: null,
      preview: null,
      ...controller,
    },
    localDoc,
    selected: "meta",
    dirty: false,
    onSelect: () => undefined,
    onScaffold: () => undefined,
    onSave: () => undefined,
    onCompile: () => undefined,
    onPreviewAudit: () => undefined,
    onRefreshDraft: () => undefined,
    onGoRules: () => undefined,
    onChange: () => undefined,
  };
}

describe("M5-C 步骤 2：在线写论文 / useDraft", () => {
  it("404 空态渲染初始化骨架入口，且 404 被转换为友好空态文案", () => {
    const html = renderToStaticMarkup(<StepWriteThesisView {...viewProps({ missing: true })} />);
    expect(html).toContain('data-testid="write-empty-state"');
    expect(html).toContain("还没有结构化论文草稿");
    expect(html).toContain('data-testid="scaffold-draft"');
    expect(html).toContain("按当前规范生成论文骨架");
    expect(draftErrorMessage(new ApiError("not found", 404, "not_found"))).toContain(
      "还没有结构化草稿",
    );
    const noPackHtml = renderToStaticMarkup(
      <StepWriteThesisView {...viewProps({ missing: true, noRulePack: true })} />,
    );
    expect(noPackHtml).toContain('data-testid="write-no-rule-pack"');
    expect(noPackHtml).toContain("返回第 1 步选择规范");
  });

  it("PUT /draft 请求体携带 expected_version，409 draft_version_conflict 给出冲突提示", async () => {
    const payload = draftSavePayload(baseDraft, baseDraft.draft ?? {});
    expect(payload.expected_version).toBe(3);

    const calls: Array<{ url: string; method: string; body: unknown }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({
        url: String(url),
        method: String(init?.method ?? "GET").toUpperCase(),
        body: init?.body ? JSON.parse(String(init.body)) : null,
      });
      return {
        ok: false,
        status: 409,
        json: async () => ({
          error: {
            code: "draft_version_conflict",
            message: "version conflict",
            details: { expected_version: 3, current_version: 4 },
          },
        }),
      } as unknown as Response;
    });
    let caught: unknown = null;
    try {
      await workbench.saveDraft("task-1", payload);
    } catch (err) {
      caught = err;
    } finally {
      fetchSpy.mockRestore();
    }
    expect(calls[0]?.url).toContain("/api/v1/tasks/task-1/draft");
    expect(calls[0]?.method).toBe("PUT");
    expect(calls[0]?.body).toMatchObject({ expected_version: 3 });
    const conflict = parseDraftConflict(caught);
    expect(conflict).toMatchObject({ expectedVersion: 3, currentVersion: 4 });
    const message = draftErrorMessage(caught);
    expect(message).toContain("409 draft_version_conflict");
    expect(message).toContain("v4");
    expect(message).toContain("刷新最新版本");

    const html = renderToStaticMarkup(
      <StepWriteThesisView
        {...viewProps(
          {
            draft: baseDraft,
            missing: false,
            conflict: {
              code: "draft_version_conflict",
              message: "conflict",
              expectedVersion: 3,
              currentVersion: 4,
            },
          },
          baseDraft.draft,
        )}
      />,
    );
    expect(html).toContain('data-testid="draft-conflict"');
    expect(html).toContain("当前最新版本为 v4");
    expect(html).toContain('data-testid="refresh-draft"');
  });

  it("编译成功后调用 onCompiled 回调并更新草稿版本", async () => {
    const out = {
      artifact_id: "art-authored",
      filename: "authored-thesis.docx",
      paragraph_count: 43,
      version: 2,
      rule_pack_id: "engineering_thesis_general",
      reused: false,
    };
    const calls: Array<{ url: string; method: string }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({ url: String(url), method: String(init?.method ?? "GET").toUpperCase() });
      return { ok: true, status: 200, json: async () => out } as unknown as Response;
    });
    const onCompiled = vi.fn();
    try {
      const result = await runDraftCompile("task-1", onCompiled);
      expect(result.artifact_id).toBe("art-authored");
      expect(onCompiled).toHaveBeenCalledTimes(1);
      expect(onCompiled).toHaveBeenCalledWith(out);
    } finally {
      fetchSpy.mockRestore();
    }
    expect(calls[0]?.url).toContain("/api/v1/tasks/task-1/draft/compile");
    expect(calls[0]?.method).toBe("POST");
  });
});
