import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { DiffText } from "@/components/common/DiffText";
import { PreflightChecklist } from "@/components/common/PreflightChecklist";
import { ExportModal } from "@/components/task/ExportModal";
import { StepCompareExport } from "@/components/workspace/StepCompareExport";
import type { PreflightCheckItem } from "@/lib/types";

const { mockWorkspaceState } = vi.hoisted(() => {
  const checks: PreflightCheckItem[] = [
    {
      key: "p0_blockers",
      label: "P0 阻断项清零",
      status: "pass",
      detail: "P0 阻断项已清零",
      count: 0,
    },
    {
      key: "object_integrity",
      label: "图片、公式、文本框与嵌入对象零丢失",
      status: "pass",
      detail: "图片 2 · 公式 1 · 文本框 0 · 嵌入对象 0，均无丢失",
      count: 0,
    },
    {
      key: "text_protection",
      label: "正文文字保护",
      status: "warn",
      detail: "相对原稿删 2 字 / 增 4 字，请确认属于已批准润色或修订",
      count: 6,
    },
    {
      key: "toc_refresh",
      label: "目录域刷新状态",
      status: "warn",
      detail: "目录域仅带脏标记，请在 Word 中更新目录后重新导出",
      count: 1,
    },
    {
      key: "residual_marks",
      label: "残留批注与未接受修订",
      status: "warn",
      detail: "残留批注 1 条 · 未接受修订 0 处，请在交稿前清理",
      count: 1,
    },
    {
      key: "numbering_closure",
      label: "图/表/参考文献编号与引用闭环",
      status: "fail",
      detail: "图 2 · 表 1 · 公式 1 · 参考文献 4 条；闭环问题 1 项",
      count: 1,
      locator: "docx:body/p[3]",
    },
    {
      key: "layout_risk",
      label: "空白页与跨页高风险版式",
      status: "pass",
      detail: "未发现空白页或高风险跨页版式",
      count: 0,
    },
  ];
  return {
    mockWorkspaceState: {
      state: {
        task: {
          task: {
            id: "task_1",
            goal: "检查并导出论文",
            status: "running",
            active_artifact_id: "art_1",
            rule_pack_id: "pack",
            rule_pack_version: 1,
            auto_apply_edits: false,
            source_artifact_ids: [],
            created_at: "2026-01-01T00:00:00Z",
            updated_at: "2026-01-01T00:00:00Z",
          },
          artifacts: [
            {
              id: "art_1",
              task_id: "task_1",
              kind: "patched_docx",
              name: "修改稿.docx",
              filename: "修改稿.docx",
              media_type: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
              size_bytes: 1024,
              sha256: "a".repeat(64),
              origin: "derived",
              created_at: "2026-01-01T00:00:00Z",
              download_path: "/api/v1/artifacts/art_1/download",
            },
          ],
          confirmations: [],
          suggestions: [],
          issue_decisions: [],
          edits: [],
          rewrite_applications: [],
        },
        changeset: null,
        audit: { counts: { P0: 0, P1: 1, P2: 2, P3: 0 }, findings: [], checks: [] },
        exportPreviewData: {
          preflight_checks: checks,
          redline_diff: { included: false, reason: "no_derived" },
        },
        exported: null,
        health: {
          status: "degraded",
          version: "1.6.0",
          capabilities: { render_pdf: false },
        },
        busy: null,
        changesetBusy: false,
        conflictGuide: null,
        preview: null,
        edits: [],
        busyEditId: null,
        highlightLocator: null,
        locatorMiss: false,
        unsupportedArtifact: false,
        auditWarnings: [],
      },
    },
  };
});

vi.mock("@/lib/workspace/workspaceStore", () => ({
  useWorkspace: () => mockWorkspaceState,
}));

const CHECKS: PreflightCheckItem[] = [
  {
    key: "p0_blockers",
    label: "P0 阻断项清零",
    status: "pass",
    detail: "P0 阻断项已清零",
    count: 0,
  },
  {
    key: "text_protection",
    label: "正文文字保护",
    status: "warn",
    detail: "相对原稿删 2 字 / 增 4 字",
    count: 6,
    locator: "docx:body/p[2]",
  },
  {
    key: "numbering_closure",
    label: "图/表/参考文献编号与引用闭环",
    status: "fail",
    detail: "闭环问题 1 项",
    count: 1,
  },
];

describe("交稿前终审 Checklist 与审计报告入口", () => {
  it("渲染通过/提醒/阻断状态、计数与可点击 locator", () => {
    const html = renderToStaticMarkup(<PreflightChecklist checks={CHECKS} />);
    expect(html).toContain('data-testid="preflight-checklist"');
    expect(html).toContain("交稿前终审 Checklist");
    expect(html).toContain("通过 1");
    expect(html).toContain("提醒 1");
    expect(html).toContain("阻断 1");
    expect(html).toContain('data-testid="preflight-check-p0_blockers"');
    expect(html).toContain("P0 阻断项已清零");
    expect(html).toContain("相对原稿删 2 字 / 增 4 字");
    expect(html).toContain("第 2 段");
    expect(html).toContain("闭环问题 1 项");

    const withLocate = renderToStaticMarkup(
      <PreflightChecklist checks={CHECKS} onLocate={() => undefined} />,
    );
    expect(withLocate).toContain("docx:body/p[2] · 点击在右侧预览中定位");
  });

  it("第 4 步展示 Checklist 卡片、审计报告按钮与紧凑 LibreOffice 提示", () => {
    const html = renderToStaticMarkup(
      <StepCompareExport
        proposals={{} as never}
        exportCtl={{ handleOpenExportPreview: vi.fn() } as never}
        highlight={{ scrollToLocator: vi.fn() } as never}
      />,
    );
    expect(html).toContain("4. 对比导出");
    expect(html).toContain("交稿前终审 Checklist");
    expect(html).toContain('data-testid="preflight-check-object_integrity"');
    expect(html).toContain('data-testid="preflight-check-numbering_closure"');
    expect(html).toContain('data-testid="open-audit-report"');
    expect(html).toContain("查看/下载审计报告");
    expect(html).toContain('data-testid="render-capability-notice"');
    expect(html).toContain("当前环境未安装 LibreOffice");
  });

  it("导出确认弹层复用 Checklist 卡片", () => {
    const html = renderToStaticMarkup(
      <ExportModal
        preview={
          {
            task_id: "task_1",
            audit_checksum: "checksum",
            audit_counts: { P0: 0, P1: 1, P2: 2, P3: 0 },
            rule_pack: null,
            source: { name: "thesis.docx" },
            derived: null,
            pending_confirmation: null,
            pending_suggestions: 0,
            requires_acknowledgement: false,
            warnings: ["没有派生稿"],
            redline_diff: { included: false, reason: "no_derived" },
            preflight_checks: CHECKS,
          } as never
        }
        busy={false}
        onClose={() => undefined}
        onConfirmExport={() => undefined}
      />,
    );
    expect(html).toContain("导出打包预览");
    expect(html).toContain('data-testid="preflight-checklist"');
    expect(html).toContain("图/表/参考文献编号与引用闭环");
  });

  it("Diff 新增文字使用深色高对比柔和亮绿", () => {
    const html = renderToStaticMarkup(<DiffText segments={[{ op: "insert", text: "新增文字" }]} />);
    expect(html).toContain("diff-insert");
    expect(html).toContain("dark:bg-emerald-500/20");
    expect(html).toContain("dark:text-emerald-300");
    const css = readFileSync(new URL("../app/globals.css", import.meta.url), "utf-8");
    expect(css).toContain('[data-theme="dark"] .diff-insert');
    expect(css).toContain('[data-theme="dark"] .text-emerald-900');
    expect(css).toContain("rgba(16, 185, 129, 0.2)");
    expect(css).toContain("#6ee7b7");
    const viewer = readFileSync(
      new URL("../components/workspace/TextDiffViewer.tsx", import.meta.url),
      "utf-8",
    );
    expect(viewer).toContain("diff-insert bg-emerald-100 text-emerald-900");
    expect(viewer).toContain("dark:bg-emerald-500/20 dark:text-emerald-300");
  });
});
