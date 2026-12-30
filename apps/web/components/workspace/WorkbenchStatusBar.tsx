import type { Artifact, AuditReport, HealthReport, RulePack, TaskDetail } from "@/lib/types";
import { apiBaseUrl } from "@/lib/workbench";
import { artifactKindLabel, displayArtifactName } from "@/lib/workspace/display";
import { auditCountsOf } from "@/lib/workspace/selectors";

function formatVersion(version: string): string {
  return version.startsWith("v") ? version : `v${version}`;
}

const RULE_STATUS_LABEL: Record<string, string> = {
  draft: "草稿",
  confirmed: "已确认",
  needs_review: "待复核",
  disabled: "已停用",
};

export function WorkbenchStatusBar({
  health,
  task,
  rulePack,
  audit,
  activeArtifact,
}: {
  health: HealthReport | null;
  task: TaskDetail | null;
  rulePack: RulePack | null;
  audit: AuditReport | null;
  activeArtifact: Artifact | null | undefined;
}) {
  const counts = auditCountsOf(audit);
  const healthOk = health?.status === "ok";
  const healthDegraded = health?.status === "degraded";
  const dotClass = healthOk
    ? "bg-emerald-500"
    : healthDegraded
      ? "bg-amber-400"
      : health
        ? "bg-rose-400"
        : "bg-slate-400";
  const healthLabel = !health
    ? "API 未连接"
    : healthOk
      ? `服务就绪 · ${formatVersion(health.version)}`
      : healthDegraded
        ? `本地轻量模式 · ${formatVersion(health.version)}`
        : `服务受限 · ${formatVersion(health.version)}`;
  const rendererNote =
    health?.capabilities?.render_pdf === false
      ? " · 页面渲染：未安装 LibreOffice，已启用 DOCX 预览与 Word 修订对比稿交付"
      : "";
  const apiTitle = health
    ? `后端地址：${apiBaseUrl()} · API ${health.status} · 版本：${health.version}${rendererNote}`
    : `后端地址：${apiBaseUrl()} · API 未连接`;

  return (
    <footer
      data-testid="workbench-status-bar"
      className="flex h-7 shrink-0 items-center justify-between gap-3 border-t border-slate-200 bg-slate-50 px-3 text-[11px] text-slate-500"
    >
      <div className="flex min-w-0 items-center gap-2">
        <span className={`h-2 w-2 shrink-0 rounded-full ${dotClass}`} title={apiTitle} />
        <span className="shrink-0 tabular-nums" title={apiTitle}>
          {healthLabel}
        </span>
        <span className="h-3 w-px shrink-0 bg-slate-200" aria-hidden="true" />
        <span
          className="min-w-0 truncate text-slate-600"
          title={task ? `当前任务：${task.task.goal}` : "当前任务：未选择"}
        >
          {task ? `当前任务：${task.task.goal}` : "当前任务：未选择"}
        </span>
      </div>

      <div className="flex shrink-0 items-center gap-2.5 tabular-nums">
        <span
          className="hidden max-w-[180px] truncate sm:inline"
          title={
            rulePack
              ? `${rulePack.school || "规则包"} · v${rulePack.version} · ${
                  RULE_STATUS_LABEL[rulePack.status] ?? rulePack.status
                }`
              : "尚未加载规则包"
          }
        >
          规则包：
          {rulePack
            ? `${rulePack.school || "默认"} · ${RULE_STATUS_LABEL[rulePack.status] ?? rulePack.status}`
            : "未加载"}
        </span>
        <span className="h-3 w-px bg-slate-200" aria-hidden="true" />
        <span
          title={`体检违规汇总：P0 ${counts.P0} · P1 ${counts.P1} · P2 ${counts.P2} · P3 ${counts.P3}`}
        >
          P0:{counts.P0} · P1:{counts.P1} · P2:{counts.P2} · P3:{counts.P3}
        </span>
        <span className="hidden h-3 w-px bg-slate-200 md:inline" aria-hidden="true" />
        <span
          className="hidden max-w-[190px] truncate md:inline"
          title={
            activeArtifact
              ? `${activeArtifact.name} · ${activeArtifact.kind} · sha256 ${activeArtifact.sha256} · ${activeArtifact.size_bytes} B`
              : "未激活版本"
          }
        >
          版本：
          {activeArtifact
            ? `${artifactKindLabel(activeArtifact.kind)} · ${displayArtifactName(activeArtifact.name)}`
            : "未激活"}
        </span>
      </div>
    </footer>
  );
}
