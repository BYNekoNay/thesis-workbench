"use client";

import { useMemo } from "react";
import { Pill } from "@/components/common/Pill";
import type { StructureDiagnosisController } from "@/hooks/useStructureDiagnosis";
import { openArtifactDownload } from "@/lib/access";
import { StructureCaptionGroup } from "./StructureCaptionGroup";

const ROLE_LABEL: Record<string, string> = {
  cover: "封面",
  front_matter: "前置",
  body: "正文",
  back_matter: "后置",
};

const ACTION_LABEL: Record<string, string> = {
  keep: "保持",
  restyle: "改层级",
  rename: "改编号",
  restyle_and_rename: "改层级+编号",
};

export function StructureOutlineCard({
  controller,
  onLocate,
}: {
  controller: StructureDiagnosisController;
  onLocate?: (locator: string) => void;
}) {
  const { diagnosis, rows, result, busy, error, checkedCount } = controller;
  const roleCounts = useMemo(() => {
    const counts: Record<string, number> = {};
    for (const section of diagnosis?.sections ?? []) {
      counts[section.role] = (counts[section.role] ?? 0) + 1;
    }
    return counts;
  }, [diagnosis]);

  return (
    <section
      className="rounded-xl border border-indigo-200 bg-white p-4 shadow-sm"
      data-testid="structure-outline-card"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-semibold text-slate-900">AI 全文结构诊断</h3>
            <Pill tone="blue">v1.4.0-alpha</Pill>
          </div>
          <p className="mt-1 text-xs leading-5 text-slate-600">
            AI 一次通读全文识别节角色、真实标题层级与编号笔误；代码做数学自检与零丢失安全落盘。
            确认大纲后批量应用，正文一个字都不会改。
          </p>
        </div>
        <button
          type="button"
          disabled={busy || !controller.taskId}
          onClick={() => void controller.runDiagnose()}
          data-testid="structure-diagnose-btn"
          className="rounded-lg bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
        >
          {busy && !diagnosis ? "诊断中…" : diagnosis ? "重新诊断全文结构" : "AI 全文结构诊断"}
        </button>
      </div>

      {error ? (
        <p
          className="mt-3 rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-xs leading-5 text-rose-800"
          data-testid="structure-error"
        >
          {error}
        </p>
      ) : null}

      {diagnosis ? (
        <>
          <div className="mt-3 flex flex-wrap items-center gap-2 text-[11px] text-slate-600">
            <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono">{diagnosis.model}</span>
            <span>{diagnosis.total_tokens} tokens</span>
            <span>{(diagnosis.latency_ms ?? 0).toFixed(0)} ms</span>
            <span>第 {diagnosis.attempts} 轮</span>
            {Object.entries(ROLE_LABEL).map(([role, label]) =>
              roleCounts[role] ? (
                <span key={role} className="rounded bg-indigo-50 px-1.5 py-0.5 text-indigo-700">
                  {label} {roleCounts[role]} 节
                </span>
              ) : null,
            )}
          </div>
          {(diagnosis.validation_warnings ?? []).length > 0 ? (
            <ul
              className="mt-2 space-y-1 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-5 text-amber-800"
              data-testid="structure-warnings"
            >
              {(diagnosis.validation_warnings ?? []).map((warning) => (
                <li key={warning}>⚠ {warning}</li>
              ))}
            </ul>
          ) : (
            <p className="mt-2 text-[11px] text-emerald-700">
              确定性数学/文本红线自检通过（0 告警）
            </p>
          )}

          <ul
            className="mt-3 max-h-80 space-y-1.5 overflow-auto rounded-lg border border-slate-100 p-2"
            data-testid="structure-outline-tree"
          >
            {rows.map((row) => {
              const changed = row.action !== "keep";
              return (
                <li
                  key={row.locator}
                  data-testid="structure-outline-row"
                  className={`rounded-lg border px-2 py-1.5 text-xs ${
                    row.checked && changed
                      ? "border-indigo-200 bg-indigo-50/40"
                      : "border-slate-200 bg-white"
                  }`}
                  style={{ marginLeft: `${Math.min(row.depth, 4) * 14}px` }}
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      type="checkbox"
                      aria-label={`勾选 ${row.currentText}`}
                      checked={row.checked}
                      disabled={busy}
                      onChange={() => controller.toggleRow(row.locator)}
                      data-testid="structure-row-checkbox"
                    />
                    <span className="min-w-0 flex-1 break-words">
                      {changed && row.currentText !== row.suggestedText ? (
                        <>
                          <span
                            className="text-rose-600 line-through"
                            data-testid="structure-old-text"
                          >
                            {row.currentText}
                          </span>
                          <span className="mx-1 text-slate-400">→</span>
                          <span
                            className="font-medium text-emerald-700"
                            data-testid="structure-new-text"
                          >
                            {row.suggestedText}
                          </span>
                        </>
                      ) : (
                        <span className={changed ? "font-medium text-slate-900" : "text-slate-700"}>
                          {row.suggestedText}
                        </span>
                      )}
                    </span>
                    {changed ? (
                      <span
                        className="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-700"
                        data-testid="structure-target-level"
                      >
                        → 标题{row.level}
                      </span>
                    ) : null}
                    <span
                      className={`rounded px-1.5 py-0.5 text-[10px] ${
                        changed ? "bg-amber-50 text-amber-700" : "bg-slate-100 text-slate-500"
                      }`}
                    >
                      {ACTION_LABEL[row.action] ?? row.action}
                    </span>
                    <select
                      aria-label={`调整 ${row.currentText} 的标题层级`}
                      value={row.level}
                      disabled={busy}
                      onChange={(event) =>
                        controller.updateRow(row.locator, {
                          level: Number(event.target.value) as 1 | 2 | 3,
                        })
                      }
                      data-testid="structure-level-select"
                      className="rounded border border-slate-300 bg-white px-1 py-0.5 text-[11px]"
                    >
                      <option value={1}>标题1</option>
                      <option value={2}>标题2</option>
                      <option value={3}>标题3</option>
                    </select>
                    {onLocate ? (
                      <button
                        type="button"
                        onClick={() => onLocate(row.locator)}
                        className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-500 hover:bg-slate-50"
                      >
                        定位
                      </button>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>

          <StructureCaptionGroup controller={controller} />

          <div className="mt-3 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-3">
            <button
              type="button"
              disabled={busy || checkedCount === 0}
              onClick={() => void controller.applySelected()}
              data-testid="structure-apply-btn"
              className="rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-50"
            >
              {busy ? "安全落盘中…" : `确认批量应用（已勾选 ${checkedCount} 项）`}
            </button>
            <span className="text-[11px] text-slate-500">
              仅修改标题样式/编号文本与已确认的图表题注/引用；正文删字必须为 0、媒体完整性必须为
              True。
            </span>
          </div>
        </>
      ) : (
        <p className="mt-3 text-xs leading-5 text-slate-500">
          点击「AI
          全文结构诊断」生成预测导航大纲；确认后可批量修正多节论文节角色、伪三级标题与编号笔误。
        </p>
      )}

      {result ? (
        <div
          className="mt-3 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs leading-5 text-emerald-900"
          data-testid="structure-apply-result"
        >
          <p className="font-medium">
            已安全落盘：应用 {result.applied_headings?.length ?? 0} 条标题修订、{" "}
            {result.applied_captions?.length ?? 0} 条题注、{" "}
            {result.applied_caption_references?.length ?? 0} 条正文引用；复审剩余{" "}
            {result.audit.total} 条（可自动修复 {result.audit.fixable_count} 条）。
          </p>
          <p className="mt-1 text-[11px]">
            媒体完整：{result.safety.media_intact ? "是" : "否"} · 正文删字：
            {result.safety.body_deleted_chars} · 对象丢失：
            {result.safety.object_loss_detected ? "是" : "否"} · 修订对比稿改动{" "}
            {result.redline.text_changes} 处文本 / {result.redline.format_changes} 处格式
          </p>
          {result.relations_summary ? (
            <p className="mt-1 text-[11px]" data-testid="structure-relations-summary">
              图表关系复检：重号 {result.relations_summary.duplicate_number} · 章号错位{" "}
              {result.relations_summary.caption_chapter_mismatch} · 跳号{" "}
              {result.relations_summary.numbering_gap}
            </p>
          ) : null}
          {result.toc_refresh_method === "dirty_flag_only" ? (
            <p className="mt-1 text-[11px] text-amber-800" data-testid="structure-toc-refresh-hint">
              目录域已写入脏标记但未实算刷新：请在 Word 中右键目录 → 更新域 → 更新整个目录。
            </p>
          ) : (
            <p
              className="mt-1 text-[11px] text-emerald-800"
              data-testid="structure-toc-refresh-result"
            >
              目录已通过 {result.toc_refresh_method === "word_com" ? "Word COM" : "LibreOffice"}{" "}
              实算刷新。
            </p>
          )}
          <div className="mt-1.5 flex flex-wrap gap-2">
            <button
              type="button"
              onClick={() =>
                void openArtifactDownload(result.artifact.id, result.artifact.download_path)
              }
              className="rounded border border-emerald-300 bg-white px-2 py-0.5 text-[11px] text-emerald-700 hover:bg-emerald-100"
            >
              下载 AI 修复稿
            </button>
            <button
              type="button"
              onClick={() =>
                void openArtifactDownload(result.redline.id, result.redline.download_path)
              }
              className="rounded border border-emerald-300 bg-white px-2 py-0.5 text-[11px] text-emerald-700 hover:bg-emerald-100"
            >
              下载红绿修订对比稿
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
