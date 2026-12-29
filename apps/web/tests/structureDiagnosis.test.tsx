import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { StructureOutlineCard } from "../components/workspace/StructureOutlineCard";
import {
  flattenStructureOutline,
  type StructureDiagnosisController,
} from "../hooks/useStructureDiagnosis";
import { structureApi } from "../lib/api/structure";
import type { OutlineNodeOut, StructureApplyOut, StructureDiagnoseOut } from "../lib/types";
import { workbench } from "../lib/workbench";

const outline: OutlineNodeOut[] = [
  {
    locator: "docx:body/p[98]",
    level: 1,
    current_text: "1 绪 论",
    suggested_text: "1 绪 论",
    action: "keep",
    reason: "保持不变",
    children: [
      {
        locator: "docx:body/p[128]",
        level: 3,
        current_text: "2.31 Eclipse",
        suggested_text: "2.3.1 Eclipse",
        action: "restyle_and_rename",
        reason: "漏点笔误",
        children: [],
      },
    ],
  },
];

const diagnosis: StructureDiagnoseOut = {
  task_id: "task-1",
  diagnosis_id: "diag_1",
  diagnosis_artifact: {
    id: "art-diag",
    kind: "structure_diagnosis",
    name: "structure_diagnosis-diag_1.json",
    sha256: "a".repeat(64),
    size_bytes: 100,
  },
  base_artifact_id: "art-base",
  base_sha256: "b".repeat(64),
  document_sha256: "b".repeat(64),
  provider: "openai_compatible",
  model: "test-model",
  model_version: "v1",
  degraded: false,
  attempts: 1,
  token_usage: { prompt_tokens: 100, completion_tokens: 20, total_tokens: 120, cost_usd: 0.001 },
  total_tokens: 120,
  latency_ms: 1234,
  elapsed_ms: 1500,
  sections: [
    { section_index: 0, role: "cover", reason: "封面" },
    { section_index: 1, role: "body", reason: "正文" },
  ],
  headings: [
    {
      locator: "docx:body/p[98]",
      level: 1,
      current_text: "1 绪 论",
      suggested_text: "1 绪 论",
      action: "keep",
      reason: "保持不变",
    },
    {
      locator: "docx:body/p[128]",
      level: 3,
      current_text: "2.31 Eclipse",
      suggested_text: "2.3.1 Eclipse",
      action: "restyle_and_rename",
      reason: "漏点笔误",
    },
  ],
  non_body_locators: [],
  outline,
  diagnosis: {
    sections: [
      { section_index: 0, role: "cover", reason: "封面" },
      { section_index: 1, role: "body", reason: "正文" },
    ],
    headings: [],
    non_body_locators: [],
  },
  validation_warnings: [],
};

const applyResult: StructureApplyOut = {
  task_id: "task-1",
  diagnosis_id: "diag_1",
  base_artifact_id: "art-base",
  artifact: {
    id: "art-fixed",
    kind: "patched_docx",
    name: "structure-key.docx",
    sha256: "c".repeat(64),
    size_bytes: 1000,
    download_path: "/api/v1/artifacts/art-fixed/download",
    reused: false,
  },
  redline: {
    id: "art-redline",
    kind: "redline_docx",
    name: "structure-redline-key.docx",
    sha256: "d".repeat(64),
    size_bytes: 1000,
    download_path: "/api/v1/artifacts/art-redline/download",
    changed: true,
    text_changes: 2,
    format_changes: 3,
    skipped_complex: 0,
  },
  applied_headings: [],
  skipped_headings: [],
  skipped: [],
  changes: [],
  structure_changes: [],
  op_counts: {},
  diff: { summary: {} },
  diff_summary: {},
  audit: {
    artifact_id: "audit-1",
    counts: { P0: 0, P1: 0, P2: 1, P3: 0 },
    findings: [],
    total: 1,
    fixable_count: 0,
  },
  safety: {
    media_intact: true,
    lost_objects_count: 0,
    media_integrity: { intact: true, lost_objects_count: 0 },
    body_deleted_chars: 0,
    object_loss_detected: false,
    paragraph_count_before: 573,
    paragraph_count_after: 573,
  },
  elapsed_ms: 20,
};

function fakeController(overrides: Partial<StructureDiagnosisController> = {}) {
  const rows = flattenStructureOutline(outline);
  return {
    taskId: "task-1",
    diagnosis,
    rows,
    result: applyResult,
    busy: false,
    error: null,
    checkedCount: rows.filter((row) => row.checked).length,
    runDiagnose: vi.fn(async () => undefined),
    toggleRow: vi.fn(),
    updateRow: vi.fn(),
    applySelected: vi.fn(async () => undefined),
    ...overrides,
  } satisfies StructureDiagnosisController;
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("v1.4.0-alpha 结构诊断大纲树与批量应用", () => {
  it("flattenStructureOutline preserves tree depth and only pre-checks changed headings", () => {
    const rows = flattenStructureOutline(outline);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toMatchObject({ depth: 0, checked: false, level: 1 });
    expect(rows[1]).toMatchObject({
      depth: 1,
      checked: true,
      level: 3,
      currentText: "2.31 Eclipse",
      suggestedText: "2.3.1 Eclipse",
    });
  });

  it("renders tree, red old / green new highlight, level select, apply button and safety result", () => {
    const html = renderToStaticMarkup(
      <StructureOutlineCard controller={fakeController()} onLocate={() => undefined} />,
    );
    expect(html).toContain('data-testid="structure-outline-card"');
    expect(html).toContain('data-testid="structure-diagnose-btn"');
    expect(html).toContain('data-testid="structure-outline-tree"');
    expect(html).toContain("2.31 Eclipse");
    expect(html).toContain("2.3.1 Eclipse");
    expect(html).toContain("line-through");
    expect(html).toContain("→ 标题3");
    expect(html).toContain('data-testid="structure-level-select"');
    expect(html).toContain("确认批量应用（已勾选 1 项）");
    expect(html).toContain("确定性数学/文本红线自检通过");
    expect(html).toContain("test-model");
    expect(html).toContain("120 tokens");
    expect(html).toContain('data-testid="structure-apply-result"');
    expect(html).toContain("媒体完整：是");
    expect(html).toContain("正文删字：0");
    expect(html).toContain("下载 AI 修复稿");
    expect(html).toContain("下载红绿修订对比稿");
  });

  it("shows validation warnings and error states", () => {
    const html = renderToStaticMarkup(
      <StructureOutlineCard
        controller={fakeController({
          diagnosis: {
            ...diagnosis,
            validation_warnings: ["headings: docx:body/p[128] 改写了标题核心文字"],
          },
          error: "余额不足，请充值后再试",
        })}
      />,
    );
    expect(html).toContain('data-testid="structure-error"');
    expect(html).toContain("余额不足");
    expect(html).toContain('data-testid="structure-warnings"');
    expect(html).toContain("改写了标题核心文字");
  });

  it("structureApi posts diagnose/apply to exact endpoints with confirmed items payload", async () => {
    const calls: Array<{ url: string; method: string; body: string | null }> = [];
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      calls.push({
        url: String(url),
        method: String(init?.method ?? "GET").toUpperCase(),
        body: init?.body === undefined ? null : String(init.body),
      });
      return {
        ok: true,
        status: 200,
        json: async () => (String(url).endsWith("/diagnose") ? diagnosis : applyResult),
      } as unknown as Response;
    });
    try {
      await workbench.diagnoseStructure("task-1");
      await workbench.applyStructure("task-1", {
        diagnosis_id: "diag_1",
        items: [
          {
            locator: "docx:body/p[128]",
            accepted: true,
            level: 3,
            suggested_text: "2.3.1 Eclipse",
          },
        ],
      });
      expect(calls).toHaveLength(2);
      expect(calls[0]?.url.endsWith("/api/v1/tasks/task-1/structure/diagnose")).toBe(true);
      expect(calls[0]?.method).toBe("POST");
      expect(calls[0]?.body).toBeNull();
      expect(calls[1]?.url.endsWith("/api/v1/tasks/task-1/structure/apply")).toBe(true);
      expect(calls[1]?.method).toBe("POST");
      expect(JSON.parse(calls[1]?.body ?? "{}")).toEqual({
        diagnosis_id: "diag_1",
        items: [
          {
            locator: "docx:body/p[128]",
            accepted: true,
            level: 3,
            suggested_text: "2.3.1 Eclipse",
          },
        ],
      });
    } finally {
      fetchSpy.mockRestore();
    }
    expect(typeof structureApi.applyStructure).toBe("function");
  });
});
