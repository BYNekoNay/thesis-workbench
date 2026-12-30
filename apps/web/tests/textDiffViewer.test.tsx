import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  diffMinimapEntries,
  formatChangeLabel,
  stepChangeIndex,
  TextDiffViewer,
  visibleDiffParagraphs,
} from "../components/workspace/TextDiffViewer";
import type { TaskTextDiffOut } from "../lib/types";
import { workbench } from "../lib/workbench";

const diff: TaskTextDiffOut = {
  task_id: "task-1",
  base_artifact_id: "art-base",
  revised_artifact_id: "art-rev",
  has_revisions: true,
  only_changes: false,
  summary: {
    total_paragraphs: 4,
    modified_count: 1,
    deleted_count: 1,
    inserted_count: 1,
    unchanged_count: 1,
    total_deleted_chars: 12,
    total_inserted_chars: 8,
    format_only_count: 1,
    danger_count: 2,
    media_integrity: {
      intact: true,
      lost_objects_count: 0,
      revised_inline_formulas: 12,
      revised_figures: 2,
      revised_ole_objects: 1,
      revised_omml_formulas: 3,
      base_inline_formulas: 12,
      base_figures: 2,
      base_ole_objects: 1,
      base_omml_formulas: 3,
    },
  },
  paragraphs: [
    {
      index: 0,
      status: "modified",
      section_path: ["第一章 绪论", "1.1 研究背景"],
      spans: [
        { op: "equal", text: "按照" },
        { op: "delete", text: "旧要求" },
        { op: "insert", text: "新要求" },
        { op: "equal", text: "完成排版。" },
      ],
      format_changes: ["line_spacing: EXACTLY → AT_LEAST", "font: 宋体→仿宋"],
      danger_flags: ["large_deletion"],
    },
    {
      index: 1,
      status: "deleted",
      base_text: "整段被删除的原文内容。",
      revised_text: "",
      spans: [],
      danger_flags: ["whole_paragraph_deleted"],
      format_changes: [],
    },
    {
      index: 2,
      status: "inserted",
      revised_text: "新增段落内容。",
      spans: [{ op: "insert", text: "新增段落内容。" }],
      danger_flags: [],
      format_changes: [],
    },
    {
      index: 3,
      status: "unchanged",
      base_text: "未变化段落。",
      revised_text: "未变化段落。",
      spans: [{ op: "equal", text: "未变化段落。" }],
    },
  ],
};

describe("M5-C 步骤 4：TextDiffViewer 渲染", () => {
  it("渲染删除/新增重度色差样式、高危警示条、格式标签与绿色完整性盾牌", () => {
    const html = renderToStaticMarkup(
      <TextDiffViewer taskId="task-1" initialDiff={diff} autoLoad={false} />,
    );
    expect(html).toContain("bg-red-100 text-red-900 line-through decoration-red-600 decoration-2");
    expect(html).toContain(
      "bg-emerald-100 text-emerald-900 underline decoration-emerald-600 decoration-2",
    );
    expect(html).toContain('data-testid="diff-danger-alert"');
    expect(html).toContain("整段被删除");
    expect(html).toContain("大幅删减");
    expect(html).toContain("行距: EXACTLY → AT_LEAST");
    expect(html).toContain("字体: 宋体→仿宋");
    expect(html).toContain('data-testid="media-integrity-ok"');
    expect(html).toContain("图片与公式 100% 完整");
    expect(html.match(/data-testid="diff-paragraph"/g)?.length).toBe(4);
    expect(formatChangeLabel("line_spacing: EXACTLY → AT_LEAST")).toBe("行距: EXACTLY → AT_LEAST");
  });

  it("支持仅看改动与并排对照模式，并过滤未变化段落（前端兜底）", () => {
    const sideHtml = renderToStaticMarkup(
      <TextDiffViewer
        taskId="task-1"
        initialDiff={diff}
        initialOnlyChanges
        initialReadingMode="side"
        autoLoad={false}
      />,
    );
    expect(sideHtml).toContain("仅看改动：开");
    expect(sideHtml).toContain("当前：并排对照");
    expect(sideHtml).toContain('data-testid="diff-side-by-side"');
    expect(sideHtml).toContain("左：原稿");
    expect(sideHtml).toContain("右：成稿");
    expect(sideHtml.match(/data-testid="diff-paragraph"/g)?.length).toBe(3);
    expect(sideHtml).not.toContain("未变化段落。");

    const visible = visibleDiffParagraphs(diff.paragraphs ?? [], true);
    expect(visible.map((item) => item.index)).toEqual([0, 1, 2]);
    expect(visibleDiffParagraphs(diff.paragraphs ?? [], false)).toHaveLength(4);
  });

  it("media_integrity=false 时渲染红色丢失盾牌，且无修订稿时显示友好提示", () => {
    const lostDiff: TaskTextDiffOut = {
      ...diff,
      has_revisions: false,
      summary: {
        ...diff.summary,
        media_integrity: {
          intact: false,
          lost_objects_count: 5,
          revised_inline_formulas: 7,
          revised_figures: 1,
        },
      },
    };
    const html = renderToStaticMarkup(
      <TextDiffViewer taskId="task-1" initialDiff={lostDiff} autoLoad={false} />,
    );
    expect(html).toContain('data-testid="media-integrity-bad"');
    expect(html).toContain("检测到 5 个图片/公式对象丢失");
    expect(html).toContain('data-testid="diff-no-revisions"');
    expect(html).toContain("has_revisions=false");
  });

  it("Diff Minimap 按增/删/润色/仅格式配色，并悬浮跳改条可循环定位", () => {
    const entries = diffMinimapEntries(diff.paragraphs ?? []);
    expect(entries.filter((entry) => entry.tone !== null).map((entry) => entry.tone)).toEqual([
      "modify",
      "delete",
      "insert",
    ]);
    expect(
      entries.filter((entry) => entry.changeIndex !== null).map((entry) => entry.changeIndex),
    ).toEqual([0, 1, 2]);
    expect(stepChangeIndex(2, 3, 1)).toBe(0);
    expect(stepChangeIndex(0, 3, -1)).toBe(2);
    const formatOnly = diffMinimapEntries([
      { index: 9, status: "unchanged", format_changes: ["font: 宋体→仿宋"] },
    ]);
    expect(formatOnly[0]).toMatchObject({ tone: "format", changeIndex: 0 });

    const html = renderToStaticMarkup(
      <TextDiffViewer taskId="task-1" initialDiff={diff} autoLoad={false} />,
    );
    expect(html).toContain('data-testid="diff-minimap"');
    expect(html).toContain('data-testid="diff-minimap-block-0"');
    expect(html).toContain('data-minimap-tone="modify"');
    expect(html).toContain('data-minimap-tone="delete"');
    expect(html).toContain('data-minimap-tone="insert"');
    expect(html).toContain('data-testid="diff-jump-pill"');
    expect(html).toContain("当前改动");
    expect(html).toContain("↑ 上一处");
    expect(html).toContain("↓ 下一处");
    expect(html).toContain("/ 3");
  });

  it("fetchTaskTextDiff 透传 base/revised/only_changes 查询参数", async () => {
    const urls: string[] = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      urls.push(String(url));
      return {
        ok: true,
        status: 200,
        json: async () => ({ ...diff, has_revisions: true, only_changes: true }),
      } as unknown as Response;
    });
    try {
      await workbench.fetchTaskTextDiff("task-1", {
        baseArtifactId: "base-1",
        revisedArtifactId: "rev-1",
        onlyChanges: true,
      });
    } finally {
      fetchSpy.mockRestore();
    }
    expect(urls[0]).toContain("/api/v1/tasks/task-1/diff?");
    expect(urls[0]).toContain("base_artifact_id=base-1");
    expect(urls[0]).toContain("revised_artifact_id=rev-1");
    expect(urls[0]).toContain("only_changes=true");
  });
});
