import { apiBaseUrl, fetchHealth, type HealthCheck } from "@/lib/api";

// 每次请求都重新探测后端：这是“当前能力”面板，不是静态介绍页。
export const dynamic = "force-dynamic";

const CHECK_LABELS: Record<string, string> = {
  api: "API 进程",
  db: "数据库",
  redis: "Redis 队列",
  libreoffice: "LibreOffice 渲染",
  model: "模型网关",
};

const STATUS_STYLE: Record<HealthCheck["status"], string> = {
  ok: "bg-emerald-500",
  disabled: "bg-slate-300",
  unavailable: "bg-amber-500",
  error: "bg-rose-500",
};

function statusText(check: HealthCheck): string {
  switch (check.status) {
    case "ok":
      return "可用";
    case "disabled":
      return "未启用";
    case "unavailable":
      return "不可用";
    default:
      return "探测失败";
  }
}

export default async function Page() {
  const health = await fetchHealth();
  const checks = health ? Object.entries(health.checks) : [];

  return (
    <main className="mx-auto flex min-h-screen max-w-3xl flex-col gap-8 px-6 py-16">
      <header className="space-y-2">
        <p className="text-sm font-medium text-slate-500">本地优先 · 0.1 骨架</p>
        <h1 className="text-3xl font-semibold tracking-tight">论文规范工作台</h1>
        <p className="text-slate-600">
          把学校模板与规范变成带证据的规则包，把论文变成可审计的问题清单；确认之后只改副本。
        </p>
      </header>

      <section className="rounded-xl border border-slate-200 bg-white p-6 shadow-sm">
        <div className="flex items-center justify-between gap-4">
          <h2 className="text-lg font-medium">后端连接</h2>
          <span
            className={`rounded-full px-3 py-1 text-xs font-medium ${
              health ? "bg-emerald-50 text-emerald-700" : "bg-amber-50 text-amber-700"
            }`}
          >
            {health ? `已连接 · ${health.app_env}` : "未连接"}
          </span>
        </div>

        {health ? (
          <>
            <p className="mt-2 text-sm text-slate-500">
              版本 {health.version} · 综合状态 {health.status}
            </p>
            <ul className="mt-4 divide-y divide-slate-100">
              {checks.map(([name, check]) => (
                <li key={name} className="flex items-start gap-3 py-3">
                  <span
                    aria-hidden
                    className={`mt-2 h-2 w-2 shrink-0 rounded-full ${STATUS_STYLE[check.status]}`}
                  />
                  <div className="min-w-0">
                    <p className="text-sm font-medium">
                      {CHECK_LABELS[name] ?? name}
                      <span className="ml-2 text-xs font-normal text-slate-400">
                        {statusText(check)}
                        {check.required ? " · 必检" : " · 可选"}
                      </span>
                    </p>
                    <p className="mt-1 break-words text-sm text-slate-500">{check.detail}</p>
                  </div>
                </li>
              ))}
            </ul>
          </>
        ) : (
          <div className="mt-4 space-y-2 text-sm text-slate-600">
            <p>没有读到后端健康报告，页面不会显示任何推断出来的能力状态。</p>
            <p className="text-slate-500">
              先启动 API：
              <code className="rounded bg-slate-100 px-1.5 py-0.5">pwsh -File scripts/dev.ps1</code>
              ，当前探测地址{" "}
              <code className="rounded bg-slate-100 px-1.5 py-0.5">{apiBaseUrl()}</code>。
            </p>
          </div>
        )}
      </section>

      <section className="rounded-xl border border-dashed border-slate-300 p-6">
        <h2 className="text-lg font-medium">还没有任务</h2>
        <p className="mt-2 text-sm text-slate-600">
          U-001 只搭骨架与质量门禁。下一版（U-002）接入对话、任务状态机与确认卡片；
          文档接入、规则提取和格式审计分别在 0.2 与 0.3 到来。
        </p>
        <ul className="mt-4 grid gap-2 text-sm text-slate-600 sm:grid-cols-2">
          <li>· 原稿只读，修复只写派生文件</li>
          <li>· 每条规则带来源与置信度</li>
          <li>· 能力缺失如实显示，不静默降级</li>
          <li>· 外部模型默认不启用</li>
        </ul>
      </section>
    </main>
  );
}
