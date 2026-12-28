/**
 * 前端 API 基础设施：本机 8000 端口，部署时设置 NEXT_PUBLIC_TSW_API_BASE_URL。
 * 统一处理 Auth Header、幂等键、超时与 402/429 错误解析。
 */

import type { TicketOut } from "@/lib/types";

export const API_BASE = process.env.NEXT_PUBLIC_TSW_API_BASE_URL ?? "http://127.0.0.1:8000";

const USER_TOKEN_STORAGE_KEY = "tsw_access_token";
let memoryUserToken: string | null = null;

export class ApiError extends Error {
  status: number;
  code: string | null;
  details: Record<string, unknown>;

  constructor(
    message: string,
    status: number,
    code: string | null = null,
    details: Record<string, unknown> = {},
  ) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

export function apiBaseUrl(): string {
  return API_BASE;
}

/** 静态环境 Token（兼容 local/test 与管理员基础能力；优先用户登录 Token）。 */
export function apiToken(): string {
  return process.env.NEXT_PUBLIC_TSW_API_TOKEN ?? "";
}

export function getAuthToken(): string {
  if (typeof window !== "undefined") {
    try {
      const stored = window.localStorage.getItem(USER_TOKEN_STORAGE_KEY);
      if (stored) return stored;
    } catch {
      // 私密模式或禁用存储时退回内存 Token
    }
  }
  return memoryUserToken ?? apiToken();
}

export function setAuthToken(token: string | null): void {
  memoryUserToken = token?.trim() ? token.trim() : null;
  if (typeof window === "undefined") return;
  try {
    if (memoryUserToken) window.localStorage.setItem(USER_TOKEN_STORAGE_KEY, memoryUserToken);
    else window.localStorage.removeItem(USER_TOKEN_STORAGE_KEY);
  } catch {
    // 忽略浏览器存储不可用
  }
}

export function clearAuthToken(): void {
  setAuthToken(null);
}

export function fileUrl(path: string): string {
  return `${API_BASE}${path}`;
}

export type AccessTicket = TicketOut;

function newIdempotencyKey(): string {
  const cryptoObj = globalThis.crypto;
  if (cryptoObj && typeof cryptoObj.randomUUID === "function") {
    return cryptoObj.randomUUID();
  }
  return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (char) => {
    const rand = Math.floor(Math.random() * 16);
    const value = char === "x" ? rand : (rand & 0x3) | 0x8;
    return value.toString(16);
  });
}

export function queryString(
  params: Record<string, string | number | boolean | undefined | null>,
): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

/** 统一请求入口：保留幂等键、超时、401/402/409/429 错误语义。 */
export async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers);
  if (!(init?.body instanceof FormData)) {
    headers.set("content-type", "application/json");
  }
  const method = (init?.method ?? "GET").toUpperCase();
  if (!["GET", "HEAD", "OPTIONS"].includes(method) && !headers.has("idempotency-key")) {
    headers.set("idempotency-key", newIdempotencyKey());
  }
  const token = getAuthToken();
  if (token) headers.set("authorization", `Bearer ${token}`);
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, 30_000);
  const externalSignal = init?.signal ?? null;
  const onExternalAbort = () => controller.abort();
  if (externalSignal) {
    if (externalSignal.aborted) controller.abort();
    else externalSignal.addEventListener("abort", onExternalAbort, { once: true });
  }
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
      signal: controller.signal,
      cache: "no-store",
    });
  } catch (err) {
    if (timedOut) throw new ApiError("请求超时（30 秒）", 408, "timeout");
    throw err;
  } finally {
    clearTimeout(timer);
    externalSignal?.removeEventListener("abort", onExternalAbort);
  }
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`;
    let code: string | null = null;
    let details: Record<string, unknown> = {};
    try {
      const body = (await response.json()) as {
        error?: {
          code?: string;
          message?: string;
          details?: Record<string, unknown> & {
            problems?: Array<{ path?: string; message?: string } | string>;
          };
        };
        detail?: string | Array<{ loc?: Array<string | number>; msg?: string }>;
      };
      if (body.error?.code) code = body.error.code;
      if (body.error?.details && typeof body.error.details === "object") {
        details = body.error.details;
      }
      if (body.error?.message) {
        message = `${body.error.code ?? "error"}：${body.error.message}`;
        const problems = body.error.details?.problems;
        if (Array.isArray(problems) && problems.length > 0) {
          const text = problems
            .map((item) =>
              typeof item === "string"
                ? item
                : `${item.path ?? "字段"} ${item.message ?? ""}`.trim(),
            )
            .join("；");
          message = `${message}（${text}）`;
        }
      } else if (Array.isArray(body.detail)) {
        const text = body.detail
          .map((item) => `${(item.loc ?? []).join(".")}: ${item.msg ?? ""}`)
          .join("；");
        message = `请求校验失败：${text}`;
        code = "validation_error";
      } else if (typeof body.detail === "string") {
        message = body.detail;
      }
    } catch {
      // 非 JSON 错误体：保留 HTTP 状态即可
    }
    if (response.status === 402 || code === "quota_exceeded") {
      const used = details.used_tokens ?? details.used ?? "—";
      const limit = details.limit_tokens ?? details.limit ?? "—";
      const balance = details.token_balance;
      const suffix =
        balance !== undefined
          ? `当前钱包余额 ${String(balance)} Token，请兑换充值后重试。`
          : "请提升配额或等待额度刷新后重试。";
      message = `AI 调用配额已用尽（quota_exceeded）：已用 ${String(used)} / 上限 ${String(limit)} Token，${suffix}`;
      code = "quota_exceeded";
    }
    if (response.status === 429 || code === "rate_limit_exceeded") {
      const retryAfter =
        details.retry_after_seconds ?? response.headers.get("retry-after") ?? "稍后";
      message = `请求过于频繁（rate_limit_exceeded）：请在 ${String(retryAfter)} 秒后重试。`;
      code = "rate_limit_exceeded";
    }
    throw new ApiError(message, response.status, code, details);
  }
  return (await response.json()) as T;
}

/** 兼容旧调用名。 */
export const request = requestJson;

export function quotaErrorText(error: unknown): string {
  if (error instanceof ApiError && (error.status === 402 || error.code === "quota_exceeded")) {
    const used = error.details.used_tokens ?? error.details.used ?? "—";
    const limit = error.details.limit_tokens ?? error.details.limit ?? "—";
    return `AI 调用配额已用尽：已用 ${String(used)} / 上限 ${String(limit)} Token，请提升配额或等待额度刷新后重试。`;
  }
  if (error instanceof ApiError && (error.status === 429 || error.code === "rate_limit_exceeded")) {
    return error.message;
  }
  return error instanceof Error ? error.message : String(error);
}
