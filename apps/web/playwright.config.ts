import path from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

const here = path.dirname(fileURLToPath(import.meta.url));
const apiPort = process.env.TSW_E2E_API_PORT ?? "8123";
const webPort = process.env.TSW_E2E_WEB_PORT ?? "3123";
const apiUrl = process.env.TSW_E2E_API_URL ?? `http://127.0.0.1:${apiPort}`;
const webUrl = process.env.TSW_E2E_WEB_URL ?? `http://127.0.0.1:${webPort}`;
const reuseExistingServer = process.env.TSW_E2E_REUSE_SERVERS === "1";

export default defineConfig({
  testDir: "./e2e",
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"]],
  outputDir: "test-results",
  use: {
    baseURL: webUrl,
    browserName: "chromium",
    headless: true,
    trace: "retain-on-failure",
    screenshot: "only-on-failure",
    video: "retain-on-failure",
  },
  webServer: [
    {
      command: "node e2e/start-api.mjs",
      url: `${apiUrl}/api/v1/health`,
      cwd: here,
      reuseExistingServer,
      timeout: 180_000,
      env: {
        ...process.env,
        TSW_E2E_API_PORT: apiPort,
        TSW_E2E_WEB_PORT: webPort,
      },
    },
    {
      command: `pnpm exec next dev --hostname 127.0.0.1 --port ${webPort}`,
      url: webUrl,
      cwd: here,
      reuseExistingServer,
      timeout: 180_000,
      env: {
        ...process.env,
        NEXT_PUBLIC_TSW_API_BASE_URL: apiUrl,
        NEXT_TELEMETRY_DISABLED: "1",
      },
    },
  ],
});
