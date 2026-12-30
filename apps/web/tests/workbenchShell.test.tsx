import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { TaskHeader } from "@/components/task/TaskHeader";
import { TaskSidebar } from "@/components/task/TaskSidebar";
import { Launchpad } from "@/components/workspace/Launchpad";
import { WorkbenchStatusBar } from "@/components/workspace/WorkbenchStatusBar";
import {
  shouldShowApprovedBanner,
  shouldShowExportPreviewModal,
  WorkspaceShell,
} from "@/components/workspace/WorkspaceShell";
import type {
  Artifact,
  AuditReport,
  HealthReport,
  PreviewDocument,
  RulePack,
  Task,
  TaskDetail,
} from "@/lib/types";
import {
  artifactKindLabel,
  changesetKindLabel,
  displayArtifactName,
  locatorLabel,
  operationLabel,
} from "@/lib/workspace/display";
import {
  initialWorkspaceState,
  WorkspaceProvider,
  workspaceReducer,
} from "@/lib/workspace/workspaceStore";

const noop = vi.fn();

function fakeArtifact(overrides: Partial<Artifact>): Artifact {
  return {
    id: "a-source",
    kind: "source_file",
    origin: "upload",
    name: "thesis.docx",
    filename: "thesis.docx",
    sha256: "abc123def456",
    size_bytes: 12345,
    role: "thesis",
    download_path: "artifacts/a-source.docx",
    created_at: "2026-12-30T10:00:00",
    ...overrides,
  } as Artifact;
}

function fakeTaskDetail(): TaskDetail {
  return {
    task: {
      id: "task-1",
      goal: "按学校模板检查并润色我的论文",
      status: "running",
      content_review: false,
      active_artifact_id: "a-source",
      auto_apply_edits: false,
      current_step_id: null,
      failure_reason: null,
      owner_id: "owner",
      pause_reason: null,
      source_artifact_ids: [],
    },
    artifacts: [
      fakeArtifact({}),
      fakeArtifact({
        id: "a-patched",
        kind: "patched_docx",
        origin: "derived",
        name: "thesis_patched.docx",
        filename: "thesis_patched.docx",
        sha256: "patched-sha",
        size_bytes: 22000,
        download_path: "artifacts/a-patched.docx",
      }),
      fakeArtifact({
        id: "a-redline",
        kind: "redline_docx",
        origin: "derived",
        name: "thesis_redline.docx",
        filename: "thesis_redline.docx",
        sha256: "redline-sha",
        size_bytes: 23000,
        download_path: "artifacts/a-redline.docx",
      }),
    ],
    confirmations: [],
    pending_confirmation: null,
  } as unknown as TaskDetail;
}

function fakePreview(): PreviewDocument {
  return {
    artifact_id: "a-source",
    role: "thesis",
    filename: "thesis.docx",
    format: "docx",
    stats: {},
    warnings: [],
    blocks: [
      { seq: 0, kind: "heading", locator: "p[1]", text: "第1章 绪论", level: 1 },
      { seq: 1, kind: "paragraph", locator: "p[2]", text: "正文", level: 0 },
    ],
  } as unknown as PreviewDocument;
}

describe("Workbench shell components", () => {
  it("空态启动台保留拖拽/选择双入口与黄金路径文案", () => {
    const html = renderToStaticMarkup(
      <Launchpad
        templateFile={null}
        thesisFile={null}
        fileKey={0}
        busy={null}
        onPickTemplate={noop}
        onPickThesis={noop}
        onUpload={noop}
        onCreateTask={noop}
      />,
    );
    expect(html).toContain('data-testid="launchpad"');
    expect(html).toContain('id="thesis-file-input"');
    expect(html).toContain("学校模板（.docx）");
    expect(html).toContain("论文原稿（.docx / .pdf）");
    expect(html).toContain("上传并解析");
    expect(html).toContain("从空白模板在线写论文");
    expect(html).toContain('data-testid="launchpad-blank-create"');
  });

  it("一体化顶栏保留步骤、创建与任务态操作入口", () => {
    const tasks = [{ ...fakeTaskDetail().task }] as Task[];
    const empty = renderToStaticMarkup(
      <TaskHeader
        task={null}
        tasks={[]}
        templateFile={null}
        thesisFile={null}
        fileKey={0}
        busy={null}
        step="rules"
        pendingCount={0}
        changesetStatus={null}
        exportReady={false}
        drawerOpen={false}
        onPickTemplate={noop}
        onPickThesis={noop}
        onUpload={noop}
        onNewTask={noop}
        onCreateTask={noop}
        onSwitchTask={noop}
        onStepChange={noop}
        onOpenRules={noop}
        onToggleDrawer={noop}
      />,
    );
    expect(empty).toContain('data-testid="create-task"');
    expect(empty).toContain('data-testid="step-rules"');
    expect(empty).toContain('data-testid="step-write"');
    expect(empty).toContain('data-testid="step-audit"');
    expect(empty).toContain('data-testid="step-export"');
    expect(empty).toContain("h-12");
    expect(empty).not.toContain("上传论文，直接对话");

    const filled = renderToStaticMarkup(
      <TaskHeader
        task={fakeTaskDetail()}
        tasks={tasks}
        templateFile={null}
        thesisFile={null}
        fileKey={0}
        busy={null}
        step="audit"
        pendingCount={2}
        changesetStatus="draft"
        exportReady
        drawerOpen
        onPickTemplate={noop}
        onPickThesis={noop}
        onUpload={noop}
        onNewTask={noop}
        onCreateTask={noop}
        onSwitchTask={noop}
        onStepChange={noop}
        onOpenRules={noop}
        onToggleDrawer={noop}
      />,
    );
    expect(filled).toContain('aria-label="切换历史任务"');
    expect(filled).toContain("上传/替换文件");
    expect(filled).toContain('data-testid="header-open-rules"');
    expect(filled).toContain('data-testid="toggle-drawer"');
    expect(filled).toContain("2 条待确认");
    expect(filled).toContain("变更集 · 草稿");
    expect(filled).toContain("导出包可下载");
  });

  it("左侧工作台边栏支持折叠、版本切换与目录大纲", () => {
    const task = fakeTaskDetail();
    const collapsed = renderToStaticMarkup(
      <TaskSidebar
        task={task}
        tasks={[]}
        preview={null}
        collapsed
        onToggleCollapsed={noop}
        onSwitchTask={noop}
        onPreviewArtifact={noop}
        onActivateArtifact={noop}
        onFocusLocator={noop}
      />,
    );
    expect(collapsed).toContain('data-collapsed="true"');
    expect(collapsed).toContain('aria-label="展开工作台边栏"');
    expect(collapsed).toContain("w-11");

    const expanded = renderToStaticMarkup(
      <TaskSidebar
        task={task}
        tasks={[]}
        preview={fakePreview()}
        collapsed={false}
        onToggleCollapsed={noop}
        onSwitchTask={noop}
        onPreviewArtifact={noop}
        onActivateArtifact={noop}
        onFocusLocator={noop}
      />,
    );
    expect(expanded).toContain('data-collapsed="false"');
    expect(expanded).toContain('aria-label="收起工作台边栏"');
    expect(expanded).toContain("w-60");
    expect(expanded).toContain("文档版本切换");
    expect(expanded).toContain("原稿");
    expect(expanded).toContain("排版稿");
    expect(expanded).toContain("红线稿");
    expect(expanded).toContain("sha256 abc123def456");
    expect(expanded).toContain("12345 B");
    expect(expanded).toContain("文档目录大纲");
    expect(expanded).toContain("第1章 绪论");
  });

  it("28px 底部状态栏展示 API、当前任务、规则包、体检与版本", () => {
    const html = renderToStaticMarkup(
      <WorkbenchStatusBar
        health={{ status: "ok", version: "v1.4.1" } as HealthReport}
        task={fakeTaskDetail()}
        rulePack={
          {
            school: "工科通用论文规范",
            version: "1.0.0",
            status: "confirmed",
          } as unknown as RulePack
        }
        audit={{ counts: { P0: 0, P1: 1, P2: 2 } } as unknown as AuditReport}
        activeArtifact={fakeTaskDetail().artifacts[0]}
      />,
    );
    expect(html).toContain('data-testid="workbench-status-bar"');
    expect(html).toContain("h-7");
    expect(html).toContain("服务就绪 · v1.4.1");
    expect(html).toContain("当前任务：按学校模板检查并润色我的论文");
    expect(html).toContain("规则包：工科通用论文规范 · 已确认");
    expect(html).toContain("P0:0 · P1:1 · P2:2 · P3:0");
    expect(html).toContain("版本：原稿 · thesis.docx");
    expect(html).toContain("后端地址：");
    expect(html).toContain("v1.4.1");
  });

  it("底部状态栏将 degraded 显示为本地轻量模式，并把原始状态与 LibreOffice 说明放到悬停提示", () => {
    const html = renderToStaticMarkup(
      <WorkbenchStatusBar
        health={
          {
            status: "degraded",
            version: "1.4.0",
            capabilities: { render_pdf: false },
          } as unknown as HealthReport
        }
        task={null}
        rulePack={null}
        audit={null}
        activeArtifact={null}
      />,
    );
    expect(html).toContain("本地轻量模式 · v1.4.0");
    expect(html).not.toContain(">API degraded");
    expect(html).toContain("API degraded");
    expect(html).toContain("LibreOffice");
    expect(html).toContain("bg-amber-400");
    expect(html).toContain("当前任务：未选择");
  });

  it("底部状态栏未连接时保持用户可读的 API 未连接提示", () => {
    const html = renderToStaticMarkup(
      <WorkbenchStatusBar
        health={null}
        task={null}
        rulePack={null}
        audit={null}
        activeArtifact={null}
      />,
    );
    expect(html).toContain("API 未连接");
    expect(html).not.toContain("服务受限");
  });

  it("深色主题补齐 red-* 色阶并压柔 -100 亮底徽章", () => {
    const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf-8");
    expect(css).toContain('[data-theme="dark"] .bg-red-50,');
    expect(css).toContain('[data-theme="dark"] .bg-red-50\\/60,');
    expect(css).toContain('[data-theme="dark"] .border-red-200');
    expect(css).toContain('[data-theme="dark"] .text-red-800');
    expect(css).toContain('[data-theme="dark"] .text-red-700');
    for (const badge of ["rose", "sky", "emerald", "blue", "indigo"]) {
      expect(css).toContain(`[data-theme="dark"] .bg-${badge}-100`);
      expect(css).toMatch(
        new RegExp(`\\[data-theme="dark"\\] \\.bg-${badge}-100[^{]*\\{[^}]*rgba\\(`),
      );
    }
    expect(css).toContain('[data-theme="dark"] .text-sky-700');
    expect(css).toContain('[data-theme="dark"] .text-blue-700');
    expect(css).toContain('[data-theme="dark"] .text-indigo-700');
  });

  it("第 4 步不重复显示已批准变更集横幅，其他步骤保留提示", () => {
    const base = {
      changesetStatus: "approved",
      appliedArtifactId: null,
      guideKind: null,
    };
    expect(shouldShowApprovedBanner({ ...base, step: "audit" })).toBe(true);
    expect(shouldShowApprovedBanner({ ...base, step: "export" })).toBe(false);
    expect(
      shouldShowApprovedBanner({ ...base, step: "export", appliedArtifactId: "a-patched" }),
    ).toBe(false);
    expect(shouldShowApprovedBanner({ ...base, step: "audit", guideKind: "review_required" })).toBe(
      false,
    );
  });

  it("第 4 步静默预取导出预览时不自动弹出导出确认弹层", () => {
    expect(
      shouldShowExportPreviewModal({
        exportPreviewData: { warnings: [] },
        exportPreviewOpen: false,
      }),
    ).toBe(false);
    expect(shouldShowExportPreviewModal({ exportPreviewData: { warnings: [] } })).toBe(false);
    expect(
      shouldShowExportPreviewModal({
        exportPreviewData: { warnings: [] },
        exportPreviewOpen: true,
      }),
    ).toBe(true);
    expect(shouldShowExportPreviewModal({ exportPreviewData: null, exportPreviewOpen: true })).toBe(
      false,
    );
  });

  it("进入体检步骤默认收起右侧 AI 抽屉，避免四栏挤压", () => {
    const opened = workspaceReducer(
      { ...initialWorkspaceState, drawerOpen: true, step: "write" },
      { type: "setStep", step: "audit" },
    );
    expect(opened.step).toBe("audit");
    expect(opened.drawerOpen).toBe(false);
    const other = workspaceReducer(opened, { type: "setStep", step: "export" });
    expect(other.step).toBe("export");
  });

  it("界面展示文案去掉哈希前缀、接口操作名与 locator 技术格式", () => {
    expect(displayArtifactName("69272605:林虹雨.docx")).toBe("林虹雨.docx");
    expect(displayArtifactName("edited-69272605.docx")).toBe("修改稿.docx");
    expect(displayArtifactName("layout-e07ae8361199.docx")).toBe("排版稿.docx");
    expect(displayArtifactName("changeset-abcdef123456.docx")).toBe("修改稿.docx");
    expect(displayArtifactName("rewrite-abcdef123456.docx")).toBe("润色稿.docx");
    expect(displayArtifactName("redline-69272605.docx")).toBe("红线稿.docx");
    expect(displayArtifactName("structure-redline-abcdef123456.docx")).toBe("红线稿.docx");
    expect(artifactKindLabel("patched_docx")).toBe("排版稿");
    expect(operationLabel("rewrite_paragraph")).toBe("改写段落");
    expect(changesetKindLabel("layout")).toBe("排版修复");
    expect(locatorLabel("docx:body/p[2]")).toBe("第 2 段");
    expect(locatorLabel("docx:body/tbl[1]")).toBe("第 1 个表格");
    expect(locatorLabel("docx:references")).toBe("参考文献区");
  });

  it("WorkspaceShell 在无任务时渲染锁屏三栏骨架与启动台", () => {
    const html = renderToStaticMarkup(
      <WorkspaceProvider>
        <WorkspaceShell />
      </WorkspaceProvider>,
    );
    expect(html).toContain("h-screen");
    expect(html).toContain("overflow-hidden");
    expect(html).toContain('data-testid="launchpad"');
    expect(html).toContain('data-testid="workbench-sidebar"');
    expect(html).toContain('data-collapsed="true"');
    expect(html).toContain('data-testid="workbench-status-bar"');
    expect(html).toContain('data-testid="create-task"');
    expect(html).toContain("当前任务：未选择");
  });
});
