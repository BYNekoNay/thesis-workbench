/**
 * 后端健康报告的读取端。
 *
 * 页面只依赖 /api/v1/health 的稳定字段；拿不到就返回 null，
 * 由页面显示“未连接”，绝不编造一份看起来正常的报告。
 */

export type HealthCheck = {
  status: "ok" | "unavailable" | "disabled" | "error";
  detail: string;
  required: boolean;
  latency_ms: number | null;
};

export type HealthReport = {
  status: "ok" | "degraded" | "unavailable";
  version: string;
  app_env: string;
  checked_at: string;
  checks: Record<string, HealthCheck>;
};

const DEFAULT_API_BASE = "http://127.0.0.1:8000";
const FETCH_TIMEOUT_MS = 3000;

export function apiBaseUrl(): string {
  return process.env.TSW_API_BASE_URL ?? DEFAULT_API_BASE;
}

export async function fetchHealth(): Promise<HealthReport | null> {
  try {
    const response = await fetch(`${apiBaseUrl()}/api/v1/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
    if (!response.ok) {
      return null;
    }
    return (await response.json()) as HealthReport;
  } catch {
    return null;
  }
}
