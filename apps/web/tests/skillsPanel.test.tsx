import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { ProposalInbox } from "@/components/workspace/ProposalInbox";
import { SKILLS_BOUNDARY_NOTE, SkillsPanel } from "@/components/workspace/SkillsPanel";
import type { ChatController } from "@/hooks/useChat";
import type { LocatorHighlightController } from "@/hooks/useLocatorHighlight";
import type { ProposalsController } from "@/hooks/useProposals";
import { openCommentResponseTable } from "@/lib/access";
import { workbench } from "@/lib/workbench";
import { WorkspaceProvider } from "@/lib/workspace/workspaceStore";

const highlight = {
  previewScrollRef: { current: null },
  highlightLocator: null,
  locatorMiss: null,
  scrollToLocator: vi.fn(),
  clearHighlight: vi.fn(),
} as unknown as LocatorHighlightController;

function renderPanel(taskId = "task-1"): string {
  return renderToStaticMarkup(
    <WorkspaceProvider>
      <SkillsPanel taskId={taskId} highlight={highlight} />
    </WorkspaceProvider>,
  );
}

describe("v1.7 扩展技能面板（与一键格式修复物理隔离）", () => {
  it("渲染边界提示与三项技能卡片，且不预置任何提案按钮副作用", () => {
    const html = renderPanel();
    expect(html).toContain('data-testid="skills-panel"');
    expect(html).toContain('data-testid="skills-boundary-note"');
    expect(html).toContain(SKILLS_BOUNDARY_NOTE);
    expect(html).toContain('data-testid="skill-card-comments"');
    expect(html).toContain('data-testid="skill-card-references"');
    expect(html).toContain('data-testid="skill-card-academic"');
    expect(html).toContain("导师批注消化");
    expect(html).toContain("GB/T 7714 参考文献改写");
    expect(html).toContain("摘要对齐与学术表达体检");
    expect(html).toContain('data-testid="skills-propose-comments"');
    expect(html).toContain('data-testid="skills-propose-references"');
    expect(html).toContain('data-testid="skills-run-academic"');
    // 只读扫描必须由用户点击触发；扫描前不出现任何润色提案入口，改字提案按钮默认禁用。
    expect(html).toContain("开始只读扫描");
    expect(html).toContain("尚未扫描");
    expect(html).not.toContain('data-testid="skills-propose-academic"');
    expect(html).toContain("disabled");
    expect(html).not.toContain("一键修格式");
  });

  it("无任务时给出可读提示而不是空白面板", () => {
    const html = renderPanel("");
    expect(html).toContain("请先创建任务并上传论文");
    expect(html).not.toContain('data-testid="skill-card-comments"');
  });

  it("右侧抽屉新增第 4 个独立 Tab「扩展技能」", () => {
    const html = renderToStaticMarkup(
      <WorkspaceProvider>
        <ProposalInbox
          chat={{} as unknown as ChatController}
          proposals={{} as unknown as ProposalsController}
          highlight={highlight}
        />
      </WorkspaceProvider>,
    );
    expect(html).toContain("对话 Agent");
    expect(html).toContain("润色建议");
    expect(html).toContain("修改提案");
    expect(html).toContain("扩展技能");
  });
});

describe("v1.7 扩展技能 API 触发路径", () => {
  it("只读端点走 GET，改字提案端点走 POST 且只提交用户勾选条目", async () => {
    const calls: Array<{ url: string; method: string; body: string | null }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({
        url: String(url),
        method: (init?.method ?? "GET").toUpperCase(),
        body: typeof init?.body === "string" ? init.body : null,
      });
      return {
        ok: true,
        status: 200,
        json: async () => ({ task_id: "task-1", created: [], skipped: [], pending_edits: 0 }),
      } as unknown as Response;
    });
    try {
      await workbench.comments("task-1");
      await workbench.references("task-1");
      await workbench.proposeComments("task-1", { items: [{ comment_id: "0" }] });
      await workbench.proposeReferences("task-1", { items: [{ locator: "docx:body/p[11]" }] });
      await workbench.academicCheck("task-1");
      await workbench.proposeAcademic("task-1", {
        items: [{ locator: "docx:body/p[7]", matched_text: "我觉得", suggested_text: "本文认为" }],
      });
    } finally {
      fetchSpy.mockRestore();
    }

    expect(calls[0]).toMatchObject({
      method: "GET",
      url: expect.stringContaining("/api/v1/tasks/task-1/skills/comments"),
    });
    expect(calls[1]).toMatchObject({
      method: "GET",
      url: expect.stringContaining("/api/v1/tasks/task-1/skills/references"),
    });
    expect(calls[2]).toMatchObject({
      method: "POST",
      url: expect.stringContaining("/api/v1/tasks/task-1/skills/comments/propose"),
    });
    expect(calls[2]?.body ?? "").toContain('"comment_id":"0"');
    expect(calls[3]).toMatchObject({
      method: "POST",
      url: expect.stringContaining("/api/v1/tasks/task-1/skills/references/propose"),
    });
    expect(calls[3]?.body ?? "").toContain("docx:body/p[11]");
    expect(calls[4]).toMatchObject({
      method: "POST",
      url: expect.stringContaining("/api/v1/tasks/task-1/skills/academic-check"),
    });
    expect(calls[5]).toMatchObject({
      method: "POST",
      url: expect.stringContaining("/api/v1/tasks/task-1/skills/academic-check/propose"),
    });
    expect(calls[5]?.body ?? "").toContain("本文认为");
  });

  it("《导师意见逐条修改回复表》入口拉取自包含 HTML 并在新标签页打开", async () => {
    const urls: string[] = [];
    const anchor = {
      href: "",
      target: "",
      rel: "",
      download: "",
      style: { display: "" },
      click: vi.fn(),
      remove: vi.fn(),
    };
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) => {
      urls.push(String(url));
      return {
        ok: true,
        status: 200,
        text: async () => "<html>导师意见逐条修改回复表</html>",
      } as unknown as Response;
    });
    vi.stubGlobal("document", {
      createElement: () => anchor,
      body: { appendChild: vi.fn() },
    });
    vi.stubGlobal("window", { setTimeout: (fn: () => void) => setTimeout(fn, 0) });
    try {
      await openCommentResponseTable("task-1");
    } finally {
      fetchSpy.mockRestore();
      vi.unstubAllGlobals();
    }
    expect(urls[0]).toContain("/api/v1/tasks/task-1/skills/comments/response-table");
    expect(anchor.download).toBe("advisor-comment-response-table.html");
    expect(anchor.target).toBe("_blank");
    expect(anchor.click).toHaveBeenCalled();
  });
});
