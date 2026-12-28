import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page, test } from "@playwright/test";

const apiUrl = process.env.TSW_E2E_API_URL ?? "http://127.0.0.1:8123";
const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, "../../..");
const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "tsw-e2e-"));

function resolvePython(): string {
  if (process.env.TSW_E2E_PYTHON) return process.env.TSW_E2E_PYTHON;
  const venv = path.join(
    repoRoot,
    ".venv",
    process.platform === "win32" ? "Scripts/python.exe" : "bin/python",
  );
  if (fs.existsSync(venv)) return venv;
  return process.platform === "win32" ? "python" : "python3";
}

function buildBadThesisDocx(): Buffer {
  const outPath = path.join(tmpDir, "e2e-bad-thesis.docx");
  const script = [
    "import sys",
    "from pathlib import Path",
    `sys.path.insert(0, ${JSON.stringify(repoRoot)})`,
    "from tests.fixtures.docx_files import build_bad_thesis",
    "build_bad_thesis(Path(sys.argv[1]))",
  ].join("\n");
  execFileSync(resolvePython(), ["-c", script, outPath], {
    cwd: repoRoot,
    env: {
      ...process.env,
      PYTHONPATH: [
        path.join(repoRoot, "packages"),
        path.join(repoRoot, "apps", "api"),
        repoRoot,
      ].join(path.delimiter),
    },
    stdio: "pipe",
  });
  return fs.readFileSync(outPath);
}

async function applyAndConfirmPack(page: Page) {
  const card = page.getByRole("button", { name: /工科通用论文规范/ });
  await expect(card).toBeVisible();
  await card.click();
  await expect(page.getByText("已应用内置规则包，请确认规则包后再运行体检。")).toBeVisible();
  await page.getByRole("button", { name: "打开规则包面板" }).click();
  const panel = page.locator("section").filter({
    has: page.getByRole("heading", { name: "规则包", exact: true }),
  });
  await expect(panel).toBeVisible();
  await panel.getByRole("button", { name: "确认规则包" }).click();
  await expect(
    panel.getByText(/已发起规则包确认，请在右侧「待确认」中核对摘要并批准/),
  ).toBeVisible();
  await panel.getByRole("button", { name: "关闭", exact: true }).click();
  await expect(panel).toBeHidden();

  const ruleCard = page.getByTestId("confirmation-card-rule_batch");
  const approve = ruleCard.getByRole("button", { name: "批准", exact: true });
  await expect(approve).toBeVisible();
  await approve.click();
  await expect(ruleCard).toBeHidden();

  await page.getByRole("button", { name: "打开规则包面板" }).click();
  await expect(panel).toBeVisible();
  await panel.getByRole("button", { name: "确认规则包" }).click();
  await expect(panel.getByText("规则包已确认，参与审计与自动修复")).toBeVisible();
  await panel.getByRole("button", { name: "关闭", exact: true }).click();
  await expect(panel).toBeHidden();
}

test.afterAll(() => {
  fs.rmSync(tmpDir, { recursive: true, force: true });
});

test("黄金路径 A：零上传在线写论文全流程", async ({ page }) => {
  const started = Date.now();
  await page.goto("/");
  await expect(page.getByTestId("create-task")).toBeVisible();
  await page.getByTestId("create-task").click();
  await expect(page.getByText("当前任务：在线撰写毕业论文")).toBeVisible();

  await applyAndConfirmPack(page);
  await page.getByTestId("go-write-step").click();
  await expect(page.getByTestId("write-empty-state")).toBeVisible();
  await page.getByTestId("scaffold-draft").click();
  await expect(page.getByTestId("write-thesis-layout")).toBeVisible();

  await page.getByRole("button", { name: /绪论/ }).first().click();
  const paragraph = page.getByLabel("正文段落").first();
  await expect(paragraph).toBeVisible();
  const originalText = await paragraph.inputValue();
  const editedText = `${originalText}（E2E 人工修订标记）。`;
  await paragraph.fill(editedText);
  await expect(page.getByTestId("draft-save-status")).toHaveText("有未保存修改");
  await page.getByTestId("save-draft").click();
  await expect(page.getByTestId("draft-save-status")).toHaveText("已保存", { timeout: 15_000 });

  await page.getByTestId("draft-ai-assist-0-polish").click();
  const modal = page.getByTestId("draft-ai-assist-modal");
  await expect(modal).toBeVisible();
  await expect(page.getByTestId("ai-assist-result")).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId("ai-assist-delete").first()).toBeVisible();
  await expect(page.getByTestId("ai-assist-insert").first()).toBeVisible();
  await expect(page.getByTestId("ai-assist-degraded")).toBeVisible();
  await page.getByTestId("ai-assist-adopt").click();
  await expect(modal).toBeHidden();
  await expect(paragraph).toHaveValue(`${editedText.slice(0, -1)}（模拟润色）`);

  await page.getByTestId("compile-draft").click();
  await expect(page.getByRole("heading", { name: "3. 体检勾选修复" })).toBeVisible({
    timeout: 30_000,
  });
  await expect(page.getByText("论文已编译为", { exact: false })).toBeVisible();
  console.info(`[golden-path-A] elapsed_ms=${Date.now() - started}`);
});

test("黄金路径 B：上传改稿 + 重度色差 Diff + 额度与账单看板", async ({ page, request }) => {
  const started = Date.now();
  const docx = buildBadThesisDocx();
  await page.goto("/");
  await page.locator("#thesis-file-input").setInputFiles({
    name: "e2e-bad-thesis.docx",
    mimeType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    buffer: docx,
  });
  await page.getByRole("button", { name: "上传并解析" }).click();
  await expect(page.getByText("当前任务：按学校模板检查并润色我的论文")).toBeVisible({
    timeout: 30_000,
  });

  await applyAndConfirmPack(page);
  await page.getByTestId("go-audit-step").click();
  await expect(page.getByRole("heading", { name: "3. 体检勾选修复" })).toBeVisible();
  await page.getByRole("button", { name: "运行体检" }).click();
  await expect(page.getByText(/已勾选 \d+ 条规则/).first()).toBeVisible({ timeout: 30_000 });
  const createChangeset = page.getByRole("button", { name: /生成体检修复 ChangeSet 草稿/ });
  await expect(createChangeset).toBeEnabled({ timeout: 20_000 });
  await createChangeset.click();

  const panel = page.getByTestId("changeset-panel");
  await expect(panel).toBeVisible({ timeout: 20_000 });
  await panel.getByRole("button", { name: "提交确认（发起 changeset_review）" }).click();
  const approveApply = panel.getByRole("button", { name: "批准并继续应用" });
  await expect(approveApply).toBeVisible({ timeout: 20_000 });
  await approveApply.click();
  await expect(panel.getByText("已应用到派生稿", { exact: false })).toBeVisible({
    timeout: 20_000,
  });

  const taskId = await page.evaluate(() => window.localStorage.getItem("tsw.lastTaskId"));
  expect(taskId).toBeTruthy();
  const createdCs = await request.post(`${apiUrl}/api/v1/tasks/${taskId}/changesets`, {
    data: {
      kind: "edit",
      title: "E2E 文本润色修订",
      items: [
        {
          locator: "docx:body/p[1]",
          operation: "rewrite_paragraph",
          before: "本文研究论文格式规范的自动化检查方法。",
          after: "本文研究论文格式规范自动化检查方法与评价体系。",
          reason: "E2E 黄金路径文本修订",
        },
      ],
    },
  });
  expect(createdCs.ok()).toBeTruthy();
  const cs = (await createdCs.json()) as { id: string };
  const confirmedCs = await request.post(`${apiUrl}/api/v1/changesets/${cs.id}/confirm`);
  expect(confirmedCs.ok()).toBeTruthy();
  const confirmBody = (await confirmedCs.json()) as { confirmation_id: string };
  const resolved = await request.post(
    `${apiUrl}/api/v1/tasks/${taskId}/confirmations/${confirmBody.confirmation_id}`,
    { data: { decision: "approved" } },
  );
  expect(resolved.ok()).toBeTruthy();
  const appliedText = await request.post(`${apiUrl}/api/v1/changesets/${cs.id}/apply`);
  if (!appliedText.ok()) {
    throw new Error(`手动文本变更集应用失败：${appliedText.status()} ${await appliedText.text()}`);
  }

  await page.getByTestId("step-export").click();

  await expect(page.getByRole("heading", { name: "4. 对比导出" })).toBeVisible();
  await page.getByTestId("compare-tab-text").click();
  await expect(page.getByTestId("text-diff-viewer")).toBeVisible();
  await expect(page.getByTestId("diff-delete").first()).toBeVisible({ timeout: 20_000 });
  await expect(page.getByTestId("diff-insert").first()).toBeVisible();
  const mediaShield = page.locator(
    '[data-testid="media-integrity-ok"], [data-testid="media-integrity-bad"]',
  );
  await expect(mediaShield).toBeVisible();
  await expect(mediaShield).toContainText("图片与公式");

  const onlyChanges = page.getByTestId("diff-only-changes-toggle");
  const beforeOnlyChanges = await onlyChanges.getAttribute("aria-pressed");
  await onlyChanges.click();
  await expect(onlyChanges).toHaveAttribute(
    "aria-pressed",
    beforeOnlyChanges === "true" ? "false" : "true",
  );
  await page.getByTestId("diff-reading-mode").click();
  await expect(page.getByTestId("diff-side-by-side").first()).toBeVisible();
  await expect(page.getByTestId("diff-side-base").first()).toBeVisible();

  await page.getByTestId("usage-badge").click();
  const dialog = page.getByTestId("usage-dialog");
  await expect(dialog).toBeVisible();
  await expect(page.getByTestId("wallet-balance-card")).toBeVisible();
  await expect(page.getByTestId("wallet-redeem-input")).toBeVisible();
  await expect(page.getByTestId("wallet-redeem-submit")).toBeVisible();
  await expect(page.getByTestId("wallet-balance-value")).not.toHaveText("—");
  console.info(`[golden-path-B] elapsed_ms=${Date.now() - started}`);
});
