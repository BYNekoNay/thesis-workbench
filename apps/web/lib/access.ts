/**
 * 文件下载鉴权辅助：非 local/test 环境的下载端点要求 Bearer Token，
 * 但 `<a download>` 无法附带请求头，因此先换取短期票据再把票据拼进 URL。
 * 未配置 `NEXT_PUBLIC_TSW_API_TOKEN`（本地零配置）时直接使用原始链接。
 */

import { apiToken, fileUrl, workbench } from "./workbench";

export async function resolveDownloadUrl(
  artifactId: string,
  downloadPath: string,
): Promise<string> {
  if (!apiToken()) return fileUrl(downloadPath);
  const ticket = await workbench.downloadTicket(artifactId);
  return fileUrl(ticket.url);
}

/** 触发浏览器下载；异步取票后通过隐藏的 anchor 点击打开。 */
export async function openArtifactDownload(
  artifactId: string,
  downloadPath?: string | null,
): Promise<void> {
  if (!downloadPath) return;
  const url = await resolveDownloadUrl(artifactId, downloadPath);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
}

/** 拉取自包含 HTML 端点并通过 Blob URL 在新标签页打开（可打印/另存）。 */
export async function openHtmlReport(
  path: string,
  filename: string,
  failureLabel: string,
): Promise<void> {
  const headers: Record<string, string> = {};
  const token = apiToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  const response = await fetch(fileUrl(path), { headers });
  if (!response.ok) {
    throw new Error(`${failureLabel}（${response.status}）`);
  }
  const html = await response.text();
  const blobUrl = URL.createObjectURL(new Blob([html], { type: "text/html;charset=utf-8" }));
  const anchor = document.createElement("a");
  anchor.href = blobUrl;
  anchor.target = "_blank";
  anchor.rel = "noopener noreferrer";
  anchor.download = filename;
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 60_000);
}

/** 拉取自包含 HTML 审计报告并通过 Blob URL 在新标签页打开（可打印/另存）。 */
export async function openExportReport(taskId: string): Promise<void> {
  return openHtmlReport(
    `/api/v1/tasks/${encodeURIComponent(taskId)}/export-report`,
    "audit-report.html",
    "审计报告生成失败",
  );
}

/** 拉取《导师意见逐条修改回复表》并通过 Blob URL 在新标签页打开（可打印/另存）。 */
export async function openCommentResponseTable(taskId: string): Promise<void> {
  return openHtmlReport(
    `/api/v1/tasks/${encodeURIComponent(taskId)}/skills/comments/response-table`,
    "advisor-comment-response-table.html",
    "修改回复表生成失败",
  );
}
