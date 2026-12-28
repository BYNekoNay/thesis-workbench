"use client";

import { useEffect, useState } from "react";
import { PendingConfirmations } from "@/components/task/PendingConfirmations";
import { SpecExtractPanel } from "@/components/task/SpecExtractPanel";
import type { AuditController } from "@/hooks/useAudit";
import type { ExportController } from "@/hooks/useExport";
import type { LocatorHighlightController } from "@/hooks/useLocatorHighlight";
import type { ProposalsController } from "@/hooks/useProposals";
import type { RulesController } from "@/hooks/useRules";
import type { ExtractRulesFromSpecResult, RulePackCatalogItem } from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";
import { useWorkspace } from "@/lib/workspace/workspaceStore";
import { Pill } from "../common/Pill";

const RULE_STATUS_LABEL: Record<string, string> = {
  draft: "草稿（未确认）",
  confirmed: "已确认",
  needs_review: "待复核",
  disabled: "已停用",
};

const CATEGORY_LABEL: Record<string, string> = {
  national: "国标",
  discipline: "学科通用",
  school: "校级规范",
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
  const [catalog, setCatalog] = useState<RulePackCatalogItem[]>([]);
  const [catalogError, setCatalogError] = useState<string | null>(null);
  const [applyingPackId, setApplyingPackId] = useState<string | null>(null);

  useEffect(() => {
    if (!task) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await workbench.rulePacks();
        if (!cancelled) {
          setCatalog(response.packs);
          setCatalogError(null);
        }
      } catch (err) {
        if (!cancelled) setCatalogError(err instanceof Error ? err.message : String(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [task]);

  async function applyCatalogPack(packId: string) {
    if (!task) return;
    setApplyingPackId(packId);
    setCatalogError(null);
    try {
      await workbench.applySchoolPack(task.task.id, packId);
      await rules.handleRulePackChanged();
      dispatch({
        type: "patch",
        patch: { notice: "已应用内置规则包，请确认规则包后再运行体检。" },
      });
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setCatalogError(`切换规则包需要先在规则包面板处理冲突：${err.message}`);
        rules.openRulePack();
      } else {
        setCatalogError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setApplyingPackId(null);
    }
  }

  async function handleSpecExtracted(result: ExtractRulesFromSpecResult) {
    await rules.handleRulePackChanged();
    dispatch({
      type: "patch",
      patch: {
        notice: `已从学校规范文档抽取 ${result.extracted_count} 条规则（草稿 v${result.pack.version}），请到规则包面板核对并确认。`,
      },
    });
  }

  if (!task) {
    return (
      <section className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center text-sm leading-6 text-slate-500">
        选好模板或论文后点顶部「上传并解析」。解析完成后先在这里确认规则包，再进入第 2
        步在线写论文或第 3 步体检勾选修复。
      </section>
    );
  }

  const hasThesis = task.artifacts.some(
    (artifact) => artifact.kind === "source_file" && artifact.role === "thesis",
  );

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
            {hasThesis ? (
              <button
                type="button"
                disabled={state.busy !== null}
                onClick={() => void audit.handleAudit()}
                className="rounded border border-slate-300 px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                确认规则后先跑一次体检
              </button>
            ) : null}
            {hasThesis ? (
              <button
                type="button"
                data-testid="go-audit-step"
                onClick={() => dispatch({ type: "setStep", step: "audit" })}
                className="rounded bg-slate-900 px-2.5 py-1 text-xs font-medium text-white hover:bg-slate-800"
              >
                进入第 3 步：体检勾选修复 →
              </button>
            ) : null}
            <button
              type="button"
              data-testid="go-write-step"
              onClick={() => dispatch({ type: "setStep", step: "write" })}
              className={`rounded px-2.5 py-1 text-xs ${
                hasThesis
                  ? "border border-slate-300 text-slate-700 hover:bg-slate-50"
                  : "bg-slate-900 font-medium text-white hover:bg-slate-800"
              }`}
            >
              在线写论文 →
            </button>
          </div>
          {pack?.status !== "confirmed" ? (
            <p className="mt-2 text-[11px] leading-5 text-amber-700">
              当前规则包尚未确认：运行体检或生成修复草稿会被后端拒绝（409），请先在规则包面板确认或批准规则确认单。
            </p>
          ) : null}
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <h2 className="text-sm font-semibold text-slate-900">内置规则包库</h2>
          <p className="mt-1 text-xs leading-5 text-slate-600">
            国标、工科、人文社科与校级规范包开箱即用；点击应用后会生成待确认规则包，确认后参与体检与修复。
          </p>
          {catalogError ? (
            <p className="mt-2 rounded border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] text-rose-700">
              {catalogError}
            </p>
          ) : null}
          <div className="mt-3 grid gap-2 sm:grid-cols-2">
            {catalog.map((item) => (
              <button
                key={item.id}
                type="button"
                disabled={state.busy !== null || applyingPackId !== null}
                onClick={() => void applyCatalogPack(item.id)}
                className="rounded-lg border border-slate-200 bg-slate-50/60 p-2.5 text-left transition hover:border-slate-400 hover:bg-white disabled:opacity-50"
              >
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] font-semibold text-slate-800">{item.name}</span>
                  <span className="rounded-full bg-slate-200/70 px-1.5 py-0.5 text-[10px] text-slate-600">
                    {CATEGORY_LABEL[item.category] ?? item.category}
                  </span>
                  <span className="ml-auto text-[10px] text-slate-500">{item.rule_count} 条</span>
                </div>
                <p className="mt-1 text-[10px] leading-4 text-slate-500">{item.description}</p>
                <p className="mt-1 text-[10px] text-slate-400">
                  {applyingPackId === item.id ? "应用中…" : `应用 · ${item.id}`}
                </p>
              </button>
            ))}
            {catalog.length === 0 && !catalogError ? (
              <p className="text-[11px] text-slate-500">内置规则包目录加载中…</p>
            ) : null}
          </div>
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <SpecExtractPanel
            taskId={task.task.id}
            artifacts={task.artifacts}
            onExtracted={handleSpecExtracted}
          />
        </section>

        <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
          <h2 className="text-sm font-semibold text-slate-900">涉及变更集的确认单</h2>
          <p className="mt-1 text-xs leading-5 text-slate-600">
            当生产环境要求审批时，确认卡会出现在这里。变更集卡（kind=changeset_review）展示关联
            changeset_id 与变更摘要，批准后自动刷新 ChangeSet 状态，可到第 3 步一键继续应用。
          </p>
          <button
            type="button"
            onClick={() => dispatch({ type: "setStep", step: "audit" })}
            className="mt-2 rounded border border-emerald-300 px-2.5 py-1 text-xs text-emerald-700 hover:bg-emerald-50"
          >
            查看当前 ChangeSet（第 3 步）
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
