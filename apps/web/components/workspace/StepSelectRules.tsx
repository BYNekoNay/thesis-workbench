"use client";

import { PendingConfirmations } from "@/components/task/PendingConfirmations";
import type { AuditController } from "@/hooks/useAudit";
import type { ExportController } from "@/hooks/useExport";
import type { LocatorHighlightController } from "@/hooks/useLocatorHighlight";
import type { ProposalsController } from "@/hooks/useProposals";
import type { RulesController } from "@/hooks/useRules";
import { useWorkspace } from "@/lib/workspace/workspaceStore";
import { Pill } from "../common/Pill";

const RULE_STATUS_LABEL: Record<string, string> = {
  draft: "草稿（未确认）",
  confirmed: "已确认",
  needs_review: "待复核",
  disabled: "已停用",
};

export function StepSelectRules({
  rules,
  audit,
  proposals,
  exportCtl,
  highlight,
}: {
  rules: RulesController;
  audit: AuditController;
  proposals: ProposalsController;
  exportCtl: ExportController;
  highlight: LocatorHighlightController;
}) {
  const { state, dispatch } = useWorkspace();
  const task = state.task;
  const pack = state.rulePack;

  if (!task) {
    return (
      <section className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm leading-6 text-slate-500">
        选好模板或论文后点顶部「上传并解析」。解析完成后先在这里确认规则包，再进入第二步体检勾选修复。
      </section>
    );
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <div className="space-y-3">
        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-sm font-semibold text-slate-900">1. 选规范</h2>
            <button
              type="button"
              onClick={rules.openRulePack}
              className="rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
            >
              打开规则包面板
            </button>
          </div>
          <p className="mt-2 text-xs leading-5 text-slate-600">
            上传学校模板或直接选择学校规范预设；在规则包面板中可查阅/修改规则、提取模板规则、导入导出规则包并确认版本。
            规则包确认后才能运行体检。
          </p>
          <div className="mt-3 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
            {pack ? (
              <div className="space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-slate-800">
                    {pack.school || "已加载规则包"} · v{pack.version}
                  </span>
                  <Pill tone={pack.status === "confirmed" ? "green" : "amber"}>
                    {RULE_STATUS_LABEL[pack.status] ?? pack.status}
                  </Pill>
                </div>
                <p>
                  规则 {pack.rules.length} 条 · 校验和{" "}
                  <span className="font-mono text-[11px]">{pack.checksum.slice(0, 12)}</span>
                </p>
              </div>
            ) : (
              <p>
                尚未加载规则包。点击右上角「打开规则包面板」选择学校规范（如攀枝花学院本科毕业论文预设）或上传模板提取规则。
              </p>
            )}
          </div>
          <div className="mt-3 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={state.busy !== null}
              onClick={() => void audit.handleAudit()}
              className="rounded border border-slate-300 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              确认规则后先跑一次体检
            </button>
            <button
              type="button"
              onClick={() => dispatch({ type: "setStep", step: "audit" })}
              className="rounded border border-slate-300 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
            >
              进入第二步：体检勾选修复 →
            </button>
          </div>
          {pack?.status !== "confirmed" ? (
            <p className="mt-2 text-[11px] leading-5 text-amber-700">
              当前规则包尚未确认：运行体检或生成修复草稿会被后端拒绝（409），请先在规则包面板确认或批准规则确认单。
            </p>
          ) : null}
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <h2 className="text-sm font-semibold text-slate-900">涉及变更集的确认单</h2>
          <p className="mt-1 text-xs leading-5 text-slate-600">
            当生产环境要求审批时，确认卡会出现在这里。变更集卡（kind=changeset_review）展示关联
            changeset_id 与变更摘要，批准后自动刷新 ChangeSet 状态，可到第二步一键继续应用。
          </p>
          <button
            type="button"
            onClick={() => dispatch({ type: "setStep", step: "audit" })}
            className="mt-2 rounded border border-emerald-300 px-2.5 py-1 text-xs text-emerald-700 hover:bg-emerald-50"
          >
            查看当前 ChangeSet（第二步）
          </button>
        </section>
      </div>

      <div>
        <PendingConfirmations
          task={task}
          messages={state.messages}
          audit={state.audit}
          relations={state.relations}
          exported={state.exported}
          manualItems={state.manualItems}
          busy={state.busy}
          onAudit={() => void audit.handleAudit()}
          onRelations={() => void audit.handleRelations()}
          onRequestExport={() => void exportCtl.handleRequestExport()}
          onOpenExportPreview={() => void exportCtl.handleOpenExportPreview()}
          onResolvePending={(conf, dec, items) => void proposals.resolvePending(conf, dec, items)}
          onDecideManualItem={(item, status, note) =>
            void audit.handleDecideManualItem(item, status, note)
          }
          onLocate={highlight.scrollToLocator}
          onOpenChangeset={(changesetId) => {
            void proposals.loadChangeset(changesetId).then((row) => {
              if (row) dispatch({ type: "setStep", step: "audit" });
            });
          }}
        />
      </div>
    </div>
  );
}
