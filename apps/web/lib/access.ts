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
