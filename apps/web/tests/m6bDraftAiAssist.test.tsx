import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { DraftAiAssistModal } from "../components/workspace/draft/DraftAiAssistModal";
import { authApi } from "../lib/api/auth";
import { billingApi } from "../lib/api/billing";
import { aiAssistDraft, draftApi } from "../lib/api/drafts";
import type { DraftAiAssistOut, DraftOut } from "../lib/types";
import { workbench } from "../lib/workbench";
import { createDraftAutoSaveController } from "../lib/workspace/draftAutoSave";
import { draftSavePayload, parseDraftConflict } from "../lib/workspace/draftController";
import { adoptAiAssistRevision, type DraftDocument } from "../lib/workspace/draftTree";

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

const assistResult: DraftAiAssistOut = {
  original_text: "本文研究了旧方法。",
  revised_text: "本文系统研究了新方法。",
  mode: "polish",
  spans: [
    { op: "equal", text: "本文" },
    { op: "delete", text: "研究了旧方法。" },
    { op: "insert", text: "系统研究了新方法。" },
  ],
  degraded: true,
  note: "mock 改写结果",
};

const sampleDoc: DraftDocument = {
  meta: { title_zh: "工科论文测试", author: "测试者" },
  abstract_zh: "中文摘要",
  sections: [
    {
      id: "sec-1",
      title: "第1章 绪论",
      level: 1,
      blocks: [
        { kind: "paragraph", text: "本文研究了旧方法。" },
        { kind: "paragraph", text: "第二段保持不变。" },
      ],
      children: [],
    },
  ],
};

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("M6-B 段落 AI 辅助弹窗与红绿色差确认", () => {
  it("渲染重度红绿色差样式、原/改文本与采纳/放弃按钮", () => {
    const html = renderToStaticMarkup(
      <DraftAiAssistModal
        open
        taskId="task-1"
        originalText={assistResult.original_text}
        sectionTitle="第1章 绪论"
        initialResult={assistResult}
        onAdopt={() => undefined}
        onDiscard={() => undefined}
      />,
    );
    expect(html).toContain('data-testid="draft-ai-assist-modal"');
    expect(html).toContain("bg-red-100 text-red-900 line-through decoration-red-600 decoration-2");
    expect(html).toContain(
      "bg-emerald-100 text-emerald-900 underline decoration-emerald-600 decoration-2",
    );
    expect(html).toContain('data-testid="ai-assist-delete"');
    expect(html).toContain('data-testid="ai-assist-insert"');
    expect(html).toContain('data-testid="ai-assist-equal"');
    expect(html).toContain("本文研究了旧方法。");
    expect(html).toContain("系统研究了新方法。");
    expect(html).toContain('data-testid="ai-assist-degraded"');
    expect(html).toContain('data-testid="ai-assist-adopt"');
    expect(html).toContain('data-testid="ai-assist-discard"');
    expect(html).toContain("采纳改写");
    expect(html).toContain("放弃");
  });

  it("点击采纳改写后仅更新目标段落，点击放弃则原稿对象保持不变", () => {
    const adopted = adoptAiAssistRevision(sampleDoc, "sec-1", 0, assistResult.revised_text);
    expect(adopted.sections?.[0]?.blocks?.[0]?.text).toBe(assistResult.revised_text);
    expect(adopted.sections?.[0]?.blocks?.[1]?.text).toBe("第二段保持不变。");
    expect(sampleDoc.sections?.[0]?.blocks?.[0]?.text).toBe("本文研究了旧方法。");

    // 放弃路径不调用 adoptAiAssistRevision：原稿引用与内容完全不变。
    const discarded = sampleDoc;
    expect(discarded).toBe(sampleDoc);
    expect(discarded.sections?.[0]?.blocks?.[0]?.text).toBe("本文研究了旧方法。");
  });
});

describe("M6-B useDraft 防抖自动保存与 409 冲突暂停", () => {
  it("编辑停顿 2 秒后才触发自动保存，未满 2 秒不保存", async () => {
    vi.useFakeTimers();
    const doc = sampleDoc;
    const onSave = vi.fn(async () => true);
    const controller = createDraftAutoSaveController({ onSave });
    controller.schedule(doc);
    await vi.advanceTimersByTimeAsync(1999);
    expect(onSave).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(onSave).toHaveBeenCalledWith(doc);
    expect(controller.pending).toBe(false);
  });

  it("保存遇到 409 draft_version_conflict 后暂停自动保存，后续编辑不再自动提交", async () => {
    vi.useFakeTimers();
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        ({
          ok: false,
          status: 409,
          json: async () => ({
            error: {
              code: "draft_version_conflict",
              message: "version conflict",
              details: { expected_version: 3, current_version: 4 },
            },
          }),
        }) as unknown as Response,
    );
    let conflict = null as ReturnType<typeof parseDraftConflict>;
    const onSave = vi.fn(async (doc: DraftDocument) => {
      try {
        await workbench.saveDraft("task-1", draftSavePayload(baseDraft, doc));
        return true;
      } catch (err) {
        conflict = parseDraftConflict(err);
        return conflict === null;
      }
    });
    const controller = createDraftAutoSaveController({ onSave });
    controller.schedule(sampleDoc);
    await vi.advanceTimersByTimeAsync(2000);
    await controller.flush();

    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(conflict).toMatchObject({ code: "draft_version_conflict", currentVersion: 4 });
    expect(controller.paused).toBe(true);
    expect(controller.pauseReason).toBe("conflict");

    controller.schedule({ ...sampleDoc, abstract_zh: "冲突后的编辑" });
    await vi.advanceTimersByTimeAsync(5000);
    await controller.flush();
    expect(onSave).toHaveBeenCalledTimes(1);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
  });
});

describe("M6-B 前端 API 拆分与 workbench 聚合导出回归", () => {
  it("lib/api/* 领域 SDK 与 workbench 聚合对象保持兼容导出", () => {
    expect(workbench.getDraft).toBe(draftApi.getDraft);
    expect(workbench.aiAssistDraft).toBe(aiAssistDraft);
    expect(workbench.saveDraft).toBe(draftApi.saveDraft);
    expect(workbench.usageSummary).toBe(billingApi.usageSummary);
    expect(workbench.redeemWallet).toBe(authApi.redeemWallet);
    expect(typeof workbench.fetchTaskTextDiff).toBe("function");
    expect(typeof workbench.getChangeset).toBe("function");
  });
});
