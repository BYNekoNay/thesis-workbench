import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { UsageSummaryDialog } from "../components/common/UsageSummaryDialog";
import { PreviewBlockView } from "../components/preview/PreviewBlockView";
import type { PreviewBlock, UsageLedgerPageOut, UsageSummaryOut } from "../lib/types";
import { ApiError, quotaErrorText, workbench } from "../lib/workbench";

describe("M5-C 预览图加固与 Token 看板", () => {
  it("WMF/EMF 与 MIME 矢量图渲染占位提示，普通图片启用 loading=lazy decoding=async", () => {
    const wmfHtml = renderToStaticMarkup(
      <PreviewBlockView
        block={{
          seq: 1,
          kind: "figure",
          image_id: "formula-001.wmf",
          caption: "式 (1-1)",
        }}
        taskId="task-1"
        artifactId="art-1"
      />,
    );
    expect(wmfHtml).toContain('data-testid="vector-image-placeholder"');
    expect(wmfHtml).toContain("Word 矢量公式/图元（WMF/EMF）");
    expect(wmfHtml).toContain("浏览器无法直接渲染该矢量格式");
    expect(wmfHtml).not.toContain("<img");

    const emfHtml = renderToStaticMarkup(
      <PreviewBlockView
        block={
          {
            seq: 2,
            kind: "figure",
            image_id: "object-002.bin",
            mime_type: "image/emf",
            caption: "图 2-1",
          } as unknown as PreviewBlock
        }
        taskId="task-1"
        artifactId="art-1"
      />,
    );
    expect(emfHtml).toContain('data-testid="vector-image-placeholder"');

    const pngHtml = renderToStaticMarkup(
      <PreviewBlockView
        block={{ seq: 3, kind: "figure", image_id: "photo.png", caption: "实验结果图" }}
        taskId="task-1"
        artifactId="art-1"
      />,
    );
    expect(pngHtml).toContain("<img");
    expect(pngHtml).toContain('loading="lazy"');
    expect(pngHtml).toContain('decoding="async"');
  });

  it("Token 看板展示总量、5 类功能明细、费用、实测/估算说明与 CSV 链接", () => {
    const summary: UsageSummaryOut = {
      owner_id: "local-user",
      task_id: null,
      total_calls: 10,
      prompt_tokens: 7000,
      completion_tokens: 2100,
      total_tokens: 9100,
      cost_amount: 0.2,
      currency: "CNY",
      by_feature: [],
      by_model: [],
    };
    const taskSummary: UsageSummaryOut = {
      owner_id: "local-user",
      task_id: "task-1",
      total_calls: 6,
      prompt_tokens: 4000,
      completion_tokens: 1500,
      total_tokens: 5500,
      cost_amount: 0.1234,
      currency: "CNY",
      by_feature: [
        {
          feature: "chat",
          calls: 1,
          prompt_tokens: 1000,
          completion_tokens: 500,
          total_tokens: 1500,
          cost_amount: 0.03,
        },
        {
          feature: "rewrite",
          calls: 2,
          prompt_tokens: 1500,
          completion_tokens: 600,
          total_tokens: 2100,
          cost_amount: 0.05,
        },
        {
          feature: "spec_extract",
          calls: 1,
          prompt_tokens: 500,
          completion_tokens: 200,
          total_tokens: 700,
          cost_amount: 0.02,
        },
        {
          feature: "audit",
          calls: 1,
          prompt_tokens: 800,
          completion_tokens: 100,
          total_tokens: 900,
          cost_amount: 0.015,
        },
        {
          feature: "export",
          calls: 1,
          prompt_tokens: 200,
          completion_tokens: 100,
          total_tokens: 300,
          cost_amount: 0.0084,
        },
      ],
      by_model: [],
    };
    const ledger: UsageLedgerPageOut = {
      total: 2,
      limit: 10,
      offset: 0,
      items: [
        {
          id: "u1",
          task_id: "task-1",
          owner_id: "local-user",
          feature: "rewrite",
          provider: "mock",
          model_name: "mock-model",
          prompt_tokens: 100,
          completion_tokens: 50,
          total_tokens: 150,
          token_source: "reported",
          unit_price_input_per_1k: 0.01,
          unit_price_output_per_1k: 0.02,
          cost_amount: 0.002,
          currency: "CNY",
          created_at: "2026-12-28T00:00:00Z",
        },
        {
          id: "u2",
          task_id: "task-1",
          owner_id: "local-user",
          feature: "chat",
          provider: "mock",
          model_name: "mock-model",
          prompt_tokens: 80,
          completion_tokens: 40,
          total_tokens: 120,
          token_source: "estimated",
          unit_price_input_per_1k: 0.01,
          unit_price_output_per_1k: 0.02,
          cost_amount: 0.0016,
          currency: "CNY",
          created_at: "2026-12-28T00:01:00Z",
        },
      ],
    };
    const html = renderToStaticMarkup(
      <UsageSummaryDialog
        taskId="task-1"
        initialOpen
        initialSummary={summary}
        initialTaskSummary={taskSummary}
        initialLedger={ledger}
      />,
    );
    expect(html).toContain('data-testid="usage-dialog"');
    expect(html).toContain("5,500");
    expect(html).toContain("9,100");
    expect(html).toContain("4,000");
    expect(html).toContain("1,500");
    expect(html).toContain("¥0.1234");
    for (const label of ["对话", "改写/润色", "规范抽取", "审计体检", "导出"]) {
      expect(html).toContain(label);
    }
    expect(html).toContain("实测");
    expect(html).toContain("估算");
    expect(html).toContain("按字符数兜底估算");
    expect(html).toContain('data-testid="usage-csv-link"');
    expect(html).toContain("/api/v1/usage/ledger?format=csv");
    expect(html).toContain("task_id=task-1");
  });

  it("402 quota_exceeded 转换为包含已用/上限 Token 的友好中文提示", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        ({
          ok: false,
          status: 402,
          json: async () => ({
            error: {
              code: "quota_exceeded",
              message: "quota exceeded",
              details: { owner_id: "local-user", used_tokens: 120345, limit_tokens: 120000 },
            },
          }),
        }) as unknown as Response,
    );
    let caught: unknown = null;
    try {
      await workbench.usageSummary({});
    } catch (err) {
      caught = err;
    } finally {
      fetchSpy.mockRestore();
    }
    expect(caught).toBeInstanceOf(ApiError);
    expect((caught as ApiError).status).toBe(402);
    expect((caught as ApiError).code).toBe("quota_exceeded");
    expect((caught as Error).message).toContain("配额已用尽");
    expect((caught as Error).message).toContain("已用 120345 / 上限 120000 Token");
    expect(quotaErrorText(caught)).toContain("已用 120345 / 上限 120000 Token");
  });
});
