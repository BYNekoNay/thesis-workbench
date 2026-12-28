"use client";

import { useEffect, useMemo, useState } from "react";
import {
  type DraftConflict,
  type DraftController,
  type DraftDocument,
  useDraft,
} from "@/hooks/useDraft";
import type { TaskLoaderController } from "@/hooks/useTaskLoader";
import type { DraftBlock, DraftMeta, DraftPreviewAuditOut, DraftSection_Output } from "@/lib/types";
import {
  attachSection,
  countSections,
  emptyBlock,
  findSection,
  newSection,
  parseKeywords,
  parseRows,
  removeSection,
  rowsToText,
  updateSection,
} from "@/lib/workspace/draftTree";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

type DraftSection = DraftSection_Output;

type WriteThesisViewProps = {
  controller: Pick<
    DraftController,
    "draft" | "missing" | "loading" | "busy" | "error" | "noRulePack" | "conflict" | "preview"
  >;
  localDoc: DraftDocument | null;
  selected: string;
  dirty: boolean;
  onSelect: (key: string) => void;
  onScaffold: () => void;
  onSave: () => void;
  onCompile: () => void;
  onPreviewAudit: () => void;
  onRefreshDraft: () => void;
  onGoRules: () => void;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
};

const BLOCK_KIND_LABEL: Record<string, string> = {
  paragraph: "正文段落",
  table: "三线表",
  figure: "图题占位",
  equation: "公式",
};

function cloneDocument(doc: DraftDocument): DraftDocument {
  return JSON.parse(JSON.stringify(doc)) as DraftDocument;
}

function OutlineNode({
  section,
  depth,
  selected,
  onSelect,
  onAddChild,
  onRemove,
}: {
  section: DraftSection;
  depth: number;
  selected: string;
  onSelect: (key: string) => void;
  onAddChild: (section: DraftSection) => void;
  onRemove: (section: DraftSection) => void;
}) {
  const id = section.id ?? "";
  const key = `section:${id}`;
  const level = section.level ?? 1;
  const children = section.children ?? [];
  return (
    <li>
      <div
        className={`group flex items-center gap-1 rounded px-1.5 py-1 text-[11px] ${
          selected === key ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"
        }`}
        style={{ paddingLeft: `${6 + depth * 12}px` }}
      >
        <button
          type="button"
          className="min-w-0 flex-1 truncate text-left"
          onClick={() => onSelect(key)}
          title={section.title || "未命名章节"}
        >
          <span className="mr-1 opacity-60">H{level}</span>
          {section.title || "未命名章节"}
        </button>
        {level < 3 ? (
          <button
            type="button"
            aria-label="新增子章节"
            className={`rounded px-1 text-[10px] ${selected === key ? "hover:bg-white/15" : "hover:bg-slate-200"}`}
            onClick={() => onAddChild(section)}
          >
            +
          </button>
        ) : null}
        <button
          type="button"
          aria-label="删除章节"
          className={`rounded px-1 text-[10px] ${selected === key ? "text-rose-200 hover:bg-rose-500/30" : "text-rose-500 hover:bg-rose-50"}`}
          onClick={() => onRemove(section)}
        >
          ×
        </button>
      </div>
      {children.length > 0 ? (
        <ul>
          {children.map((child) => (
            <OutlineNode
              key={child.id ?? child.title}
              section={child}
              depth={depth + 1}
              selected={selected}
              onSelect={onSelect}
              onAddChild={onAddChild}
              onRemove={onRemove}
            />
          ))}
        </ul>
      ) : null}
    </li>
  );
}

function Field({
  label,
  value,
  onChange,
  placeholder,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
}) {
  return (
    <label className="block text-xs text-slate-600">
      <span className="mb-1 block font-medium text-slate-700">{label}</span>
      <input
        type="text"
        value={value}
        placeholder={placeholder}
        onChange={(event) => onChange(event.target.value)}
        className="w-full rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs text-slate-800 focus:border-slate-500 focus:outline-none"
      />
    </label>
  );
}

function BlockEditor({
  block,
  index,
  onChange,
  onRemove,
}: {
  block: DraftBlock;
  index: number;
  onChange: (patch: Partial<DraftBlock>) => void;
  onRemove: () => void;
}) {
  const kind = block.kind ?? "paragraph";
  return (
    <div
      className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5"
      data-testid={`draft-block-${index}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold text-slate-700">
          #{index + 1} {BLOCK_KIND_LABEL[kind] ?? kind}
        </span>
        <button
          type="button"
          onClick={onRemove}
          className="rounded px-1.5 py-0.5 text-[11px] text-rose-600 hover:bg-rose-50"
        >
          删除块
        </button>
      </div>
      <div className="mt-2 space-y-2">
        {kind === "paragraph" ? (
          <textarea
            aria-label="正文段落"
            value={block.text ?? ""}
            rows={4}
            onChange={(event) => onChange({ text: event.target.value })}
            className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs leading-6 text-slate-800 focus:border-slate-500 focus:outline-none"
            placeholder="输入正文段落…"
          />
        ) : null}
        {kind === "table" ? (
          <>
            <Field
              label="表题（编译时自动编号）"
              value={block.caption ?? ""}
              onChange={(value) => onChange({ caption: value })}
            />
            <Field
              label="表头（用 | 分隔列）"
              value={(block.headers ?? []).join(" | ")}
              onChange={(value) =>
                onChange({
                  headers: value
                    .split("|")
                    .map((item) => item.trim())
                    .filter(Boolean),
                })
              }
            />
            <label className="block text-xs text-slate-600">
              <span className="mb-1 block font-medium text-slate-700">
                表格数据（每行一条，单元格用 | 分隔）
              </span>
              <textarea
                value={rowsToText(block.rows)}
                rows={4}
                onChange={(event) => onChange({ rows: parseRows(event.target.value) })}
                className="w-full rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 font-mono text-[11px] leading-5 text-slate-800 focus:border-slate-500 focus:outline-none"
              />
            </label>
          </>
        ) : null}
        {kind === "figure" ? (
          <Field
            label="图题（编译时自动编号并生成占位图）"
            value={block.caption ?? block.text ?? ""}
            onChange={(value) => onChange({ caption: value, text: value })}
          />
        ) : null}
        {kind === "equation" ? (
          <Field
            label="公式内容"
            value={block.formula ?? ""}
            onChange={(value) => onChange({ formula: value })}
          />
        ) : null}
      </div>
    </div>
  );
}

function EditorPane({
  doc,
  selected,
  onChange,
}: {
  doc: DraftDocument;
  selected: string;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
}) {
  const meta = doc.meta ?? {};
  const setMeta = (field: keyof DraftMeta, value: string) => {
    onChange((prev) => ({ ...prev, meta: { ...(prev.meta ?? {}), [field]: value } }));
  };

  if (selected === "meta") {
    return (
      <div className="space-y-3" data-testid="draft-editor-meta">
        <div className="grid gap-3 sm:grid-cols-2">
          <Field
            label="中文题目"
            value={meta.title_zh ?? ""}
            onChange={(v) => setMeta("title_zh", v)}
          />
          <Field
            label="英文题目"
            value={meta.title_en ?? ""}
            onChange={(v) => setMeta("title_en", v)}
          />
          <Field label="作者" value={meta.author ?? ""} onChange={(v) => setMeta("author", v)} />
          <Field
            label="学号"
            value={meta.student_id ?? ""}
            onChange={(v) => setMeta("student_id", v)}
          />
          <Field label="学院" value={meta.college ?? ""} onChange={(v) => setMeta("college", v)} />
          <Field label="专业" value={meta.major ?? ""} onChange={(v) => setMeta("major", v)} />
          <Field
            label="指导教师"
            value={meta.advisor ?? ""}
            onChange={(v) => setMeta("advisor", v)}
          />
          <Field label="日期" value={meta.date ?? ""} onChange={(v) => setMeta("date", v)} />
        </div>
        <p className="text-[11px] leading-5 text-slate-500">
          封面元信息会自动编译到论文封面；编译引擎会按所选规则包补齐分节、页码与对齐。
        </p>
      </div>
    );
  }

  if (selected === "abstract_zh" || selected === "abstract_en") {
    const isZh = selected === "abstract_zh";
    const keywords = isZh ? doc.keywords_zh : doc.keywords_en;
    return (
      <div className="space-y-3" data-testid="draft-editor-abstract">
        <label className="block text-xs text-slate-600">
          <span className="mb-1 block font-medium text-slate-700">
            {isZh ? "中文摘要" : "English Abstract"}
          </span>
          <textarea
            value={(isZh ? doc.abstract_zh : doc.abstract_en) ?? ""}
            rows={12}
            onChange={(event) =>
              onChange((prev) =>
                isZh
                  ? { ...prev, abstract_zh: event.target.value }
                  : { ...prev, abstract_en: event.target.value },
              )
            }
            className="w-full rounded-lg border border-slate-300 px-2.5 py-2 text-xs leading-6 text-slate-800 focus:border-slate-500 focus:outline-none"
          />
        </label>
        <Field
          label={isZh ? "中文关键词（逗号分隔）" : "English Keywords (comma separated)"}
          value={(keywords ?? []).join("；")}
          onChange={(value) =>
            onChange((prev) =>
              isZh
                ? { ...prev, keywords_zh: parseKeywords(value) }
                : { ...prev, keywords_en: parseKeywords(value) },
            )
          }
        />
      </div>
    );
  }

  if (selected === "references") {
    const references = doc.references ?? [];
    return (
      <div className="space-y-2" data-testid="draft-editor-references">
        {references.map((entry, index) => (
          <div key={entry} className="flex items-start gap-2">
            <span className="mt-2 w-7 text-right text-[11px] text-slate-400">[{index + 1}]</span>
            <textarea
              aria-label={`参考文献 ${index + 1}`}
              value={entry}
              rows={2}
              onChange={(event) =>
                onChange((prev) => {
                  const next = [...(prev.references ?? [])];
                  next[index] = event.target.value;
                  return { ...prev, references: next };
                })
              }
              className="min-w-0 flex-1 rounded-lg border border-slate-300 px-2.5 py-1.5 text-xs leading-5 text-slate-800 focus:border-slate-500 focus:outline-none"
            />
            <button
              type="button"
              onClick={() =>
                onChange((prev) => ({
                  ...prev,
                  references: (prev.references ?? []).filter((_, i) => i !== index),
                }))
              }
              className="mt-1 rounded px-1.5 py-0.5 text-[11px] text-rose-600 hover:bg-rose-50"
            >
              删除
            </button>
          </div>
        ))}
        <button
          type="button"
          onClick={() =>
            onChange((prev) => ({
              ...prev,
              references: [...(prev.references ?? []), "[1] 作者. 文献题名[J]. 期刊, 2026."],
            }))
          }
          className="rounded border border-slate-300 bg-white px-2.5 py-1 text-xs text-slate-700 hover:bg-slate-50"
        >
          新增参考文献
        </button>
      </div>
    );
  }

  if (selected === "acknowledgement") {
    return (
      <div data-testid="draft-editor-ack">
        <label className="block text-xs text-slate-600">
          <span className="mb-1 block font-medium text-slate-700">致谢</span>
          <textarea
            value={doc.acknowledgement ?? ""}
            rows={10}
            onChange={(event) =>
              onChange((prev) => ({ ...prev, acknowledgement: event.target.value }))
            }
            className="w-full rounded-lg border border-slate-300 px-2.5 py-2 text-xs leading-6 text-slate-800 focus:border-slate-500 focus:outline-none"
          />
        </label>
      </div>
    );
  }

  const sectionId = selected.startsWith("section:") ? selected.slice("section:".length) : "";
  const section = findSection(doc.sections ?? [], sectionId);
  if (!section) {
    return <p className="text-xs text-slate-500">请选择左侧大纲中的章节目录或论文模块。</p>;
  }
  const blocks = section.blocks ?? [];
  const updateSectionDoc = (updater: (item: DraftSection) => DraftSection) => {
    onChange((prev) => ({
      ...prev,
      sections: updateSection(prev.sections ?? [], sectionId, updater),
    }));
  };

  return (
    <div className="space-y-3" data-testid="draft-editor-section">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[220px] flex-1">
          <Field
            label={`章节标题（${section.level ?? 1} 级标题）`}
            value={section.title ?? ""}
            onChange={(value) => updateSectionDoc((item) => ({ ...item, title: value }))}
          />
        </div>
        <span className="rounded-full bg-slate-100 px-2 py-1 text-[11px] text-slate-600">
          H{section.level ?? 1} · {blocks.length} 个内容块
        </span>
      </div>
      <div className="space-y-2">
        {blocks.map((block, index) => {
          const blockKey = `${selected}-block-${index}`;
          return (
            <BlockEditor
              key={blockKey}
              block={block}
              index={index}
              onChange={(patch) =>
                updateSectionDoc((item) => ({
                  ...item,
                  blocks: (item.blocks ?? []).map((current, i) =>
                    i === index ? { ...current, ...patch } : current,
                  ),
                }))
              }
              onRemove={() =>
                updateSectionDoc((item) => ({
                  ...item,
                  blocks: (item.blocks ?? []).filter((_, i) => i !== index),
                }))
              }
            />
          );
        })}
        {blocks.length === 0 ? (
          <p className="rounded-lg border border-dashed border-slate-300 px-3 py-4 text-center text-xs text-slate-400">
            当前章节还没有内容块，可在下方添加正文段落、三线表、图题或公式。
          </p>
        ) : null}
      </div>
      <div className="flex flex-wrap gap-2">
        {(["paragraph", "table", "figure", "equation"] as const).map((kind) => (
          <button
            key={kind}
            type="button"
            onClick={() =>
              updateSectionDoc((item) => ({
                ...item,
                blocks: [...(item.blocks ?? []), emptyBlock(kind)],
              }))
            }
            className="rounded border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-700 hover:bg-slate-50"
          >
            + {BLOCK_KIND_LABEL[kind]}
          </button>
        ))}
      </div>
    </div>
  );
}

function AuditSidebar({
  preview,
  busy,
  onPreviewAudit,
}: {
  preview: DraftPreviewAuditOut | null;
  busy: DraftController["busy"];
  onPreviewAudit: () => void;
}) {
  const counts = preview?.counts ?? {};
  const findings = preview?.findings ?? [];
  return (
    <aside className="rounded-xl border border-slate-200 bg-white p-3 shadow-sm">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-slate-900">实时合规</h3>
        <button
          type="button"
          data-testid="preview-audit-button"
          disabled={busy !== null}
          onClick={onPreviewAudit}
          className="rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {busy === "preview" ? "体检中…" : "即时体检"}
        </button>
      </div>
      {preview ? (
        <div className="mt-2 space-y-2" data-testid="preview-audit-result">
          <div className="flex items-center gap-2">
            <span
              className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                preview.compliant ? "bg-emerald-100 text-emerald-800" : "bg-rose-100 text-rose-800"
              }`}
            >
              {preview.compliant
                ? "合规 · 0 违规"
                : `存在违规 · ${preview.total ?? findings.length} 项`}
            </span>
            {preview.rule_pack_id ? (
              <span className="truncate text-[10px] text-slate-500">
                {preview.rule_pack_id} v{preview.rule_pack_version ?? "—"}
              </span>
            ) : null}
          </div>
          <div className="grid grid-cols-4 gap-1 text-center text-[11px]">
            {(["P0", "P1", "P2", "P3"] as const).map((severity) => (
              <div key={severity} className="rounded bg-slate-50 px-1 py-1">
                <div className="font-semibold text-slate-800">{counts[severity] ?? 0}</div>
                <div className="text-[10px] text-slate-500">{severity}</div>
              </div>
            ))}
          </div>
          <p className="text-[11px] text-slate-500">
            共解析 {preview.paragraph_count} 段 · 可自动修复 {preview.fixable_count ?? 0} 项
          </p>
          {findings.length > 0 ? (
            <ul className="max-h-96 space-y-1.5 overflow-auto">
              {findings.slice(0, 50).map((item) => (
                <li
                  key={`${String(item.rule_path ?? item.code ?? "finding")}-${String(item.message ?? "")}`}
                  className="rounded-lg border border-amber-200 bg-amber-50/60 px-2 py-1.5 text-[11px] leading-4 text-amber-900"
                >
                  <span className="mr-1 font-semibold">{String(item.severity ?? "P?")}</span>
                  <span>{String(item.message ?? "")}</span>
                  {item.rule_path ? (
                    <p className="mt-0.5 font-mono text-[10px] text-amber-700">
                      {String(item.rule_path)}
                    </p>
                  ) : null}
                </li>
              ))}
            </ul>
          ) : (
            <p className="rounded-lg border border-emerald-200 bg-emerald-50 px-2.5 py-2 text-[11px] text-emerald-800">
              当前草稿编译后未发现规则违规，可一键生成标准 Word 进入审阅。
            </p>
          )}
        </div>
      ) : (
        <p className="mt-2 text-[11px] leading-5 text-slate-500">
          点击「即时体检」会在内存中编译当前已保存草稿并跑轻量规则审计，不覆盖已编译原稿。
        </p>
      )}
    </aside>
  );
}

export function StepWriteThesisView({
  controller,
  localDoc,
  selected,
  dirty,
  onSelect,
  onScaffold,
  onSave,
  onCompile,
  onPreviewAudit,
  onRefreshDraft,
  onGoRules,
  onChange,
}: WriteThesisViewProps) {
  const draft = controller.draft;
  const sections = localDoc?.sections ?? [];
  const busy = controller.busy;
  const conflict: DraftConflict | null = controller.conflict;
  const showEmpty = !localDoc && (controller.missing || (!controller.loading && !controller.draft));

  return (
    <div className="space-y-4">
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">2. 写论文</h2>
            <p className="mt-1 text-xs leading-5 text-slate-600">
              在线编辑结构化论文草稿：封面元信息、中英文摘要、1~3
              级章节树、三线表/图题/公式块、参考文献与致谢；编译后按规则包生成标准 Word。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              data-testid="draft-version"
              className="rounded-full bg-slate-100 px-2 py-1 font-mono text-[11px] text-slate-600"
            >
              v{draft?.version ?? "—"}
            </span>
            <span data-testid="draft-save-status" className="text-[11px] text-slate-500">
              {dirty ? "有未保存修改" : draft ? "已保存" : "未保存"}
            </span>
            <button
              type="button"
              data-testid="save-draft"
              disabled={!localDoc || busy !== null}
              onClick={onSave}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {busy === "save" ? "保存中…" : "保存草稿"}
            </button>
            <button
              type="button"
              data-testid="compile-draft"
              disabled={!localDoc || busy !== null}
              onClick={onCompile}
              className="rounded bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {busy === "compile" ? "编译中…" : "一键生成标准 Word 并进入审阅"}
            </button>
          </div>
        </div>
        {draft?.compiled_artifact_id ? (
          <p className="mt-2 rounded bg-emerald-50 px-2.5 py-1.5 text-[11px] text-emerald-800">
            已编译为论文原稿（Artifact {draft.compiled_artifact_id}），可到审阅步骤继续体检与修复。
          </p>
        ) : null}
      </section>

      {controller.noRulePack ? (
        <div
          role="alert"
          data-testid="write-no-rule-pack"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-xs text-amber-900"
        >
          <span>任务尚未选择规则包（409 no_rule_pack）：请先返回第 1 步选择并确认学校规范。</span>
          <button
            type="button"
            onClick={onGoRules}
            className="rounded bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
          >
            返回第 1 步选择规范
          </button>
        </div>
      ) : null}

      {conflict ? (
        <div
          role="alert"
          data-testid="draft-conflict"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-300 bg-rose-50 px-3 py-2.5 text-xs text-rose-800"
        >
          <span>
            草稿已被其他编辑更新（409 draft_version_conflict）：当前最新版本为 v
            {conflict.currentVersion ?? draft?.version ?? "—"}，系统不会静默覆盖。
          </span>
          <button
            type="button"
            data-testid="refresh-draft"
            onClick={onRefreshDraft}
            className="rounded bg-rose-700 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-rose-600"
          >
            刷新最新版本
          </button>
        </div>
      ) : null}

      {controller.error && !controller.noRulePack && !conflict ? (
        <div
          role="alert"
          data-testid="write-error"
          className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs leading-5 text-rose-800"
        >
          {controller.error}
        </div>
      ) : null}

      {showEmpty ? (
        <section
          data-testid="write-empty-state"
          className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center"
        >
          <h3 className="text-sm font-semibold text-slate-800">还没有结构化论文草稿</h3>
          <p className="mx-auto mt-2 max-w-md text-xs leading-5 text-slate-500">
            你可以按当前规则包一键生成合规论文骨架，再在左侧大纲与中间编辑区逐章完善；也可以继续使用顶部上传已有
            Word 论文。
          </p>
          <button
            type="button"
            data-testid="scaffold-draft"
            disabled={busy !== null}
            onClick={onScaffold}
            className="mt-3 rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {busy === "scaffold" ? "生成中…" : "按当前规范生成论文骨架"}
          </button>
        </section>
      ) : null}

      {localDoc ? (
        <div
          data-testid="write-thesis-layout"
          className="grid gap-4 lg:grid-cols-[230px_minmax(0,1fr)_300px]"
        >
          <aside className="rounded-xl border border-slate-200 bg-white p-2.5 shadow-sm">
            <h3 className="px-1.5 pb-1 text-xs font-semibold text-slate-900">章节大纲树</h3>
            <ul className="space-y-0.5">
              {(
                [
                  ["meta", "封面元信息"],
                  ["abstract_zh", "中文摘要与关键词"],
                  ["abstract_en", "English Abstract & Keywords"],
                ] as const
              ).map(([key, label]) => (
                <li key={key}>
                  <button
                    type="button"
                    onClick={() => onSelect(key)}
                    className={`w-full rounded px-1.5 py-1 text-left text-[11px] ${
                      selected === key
                        ? "bg-slate-900 text-white"
                        : "text-slate-700 hover:bg-slate-100"
                    }`}
                  >
                    {label}
                  </button>
                </li>
              ))}
            </ul>
            <div className="mt-2 border-t border-slate-100 pt-2">
              <div className="flex items-center justify-between px-1.5">
                <span className="text-[11px] font-semibold text-slate-700">
                  章节（{countSections(sections)}）
                </span>
                <button
                  type="button"
                  data-testid="add-root-section"
                  onClick={() => {
                    const created = newSection(1);
                    onChange((prev) => ({
                      ...prev,
                      sections: attachSection(prev.sections ?? [], null, created),
                    }));
                    onSelect(`section:${created.id}`);
                  }}
                  className="rounded border border-slate-300 px-1.5 py-0.5 text-[10px] text-slate-600 hover:bg-slate-50"
                >
                  + 一级章节
                </button>
              </div>
              <ul className="mt-1 space-y-0.5">
                {sections.map((section) => (
                  <OutlineNode
                    key={section.id ?? section.title}
                    section={section}
                    depth={0}
                    selected={selected}
                    onSelect={onSelect}
                    onAddChild={(parent) => {
                      const created = newSection(Math.min((parent.level ?? 1) + 1, 3));
                      onChange((prev) => ({
                        ...prev,
                        sections: attachSection(prev.sections ?? [], parent.id ?? null, created),
                      }));
                      onSelect(`section:${created.id}`);
                    }}
                    onRemove={(target) => {
                      onChange((prev) => ({
                        ...prev,
                        sections: removeSection(prev.sections ?? [], target.id ?? ""),
                      }));
                      if (selected === `section:${target.id ?? ""}`) onSelect("meta");
                    }}
                  />
                ))}
              </ul>
            </div>
            <ul className="mt-2 space-y-0.5 border-t border-slate-100 pt-2">
              {(
                [
                  ["references", `参考文献（${(localDoc.references ?? []).length}）`],
                  ["acknowledgement", "致谢"],
                ] as const
              ).map(([key, label]) => (
                <li key={key}>
                  <button
                    type="button"
                    onClick={() => onSelect(key)}
                    className={`w-full rounded px-1.5 py-1 text-left text-[11px] ${
                      selected === key
                        ? "bg-slate-900 text-white"
                        : "text-slate-700 hover:bg-slate-100"
                    }`}
                  >
                    {label}
                  </button>
                </li>
              ))}
            </ul>
          </aside>

          <section className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
            <EditorPane doc={localDoc} selected={selected} onChange={onChange} />
          </section>

          <AuditSidebar preview={controller.preview} busy={busy} onPreviewAudit={onPreviewAudit} />
        </div>
      ) : null}
    </div>
  );
}

export function StepWriteThesis({ loader }: { loader: TaskLoaderController }) {
  const { state, dispatch } = useWorkspace();
  const taskId = state.task?.task.id ?? null;
  const controller = useDraft(taskId, {
    onCompiled: async (out) => {
      if (taskId) await loader.loadTask(taskId);
      dispatch({
        type: "patch",
        patch: {
          notice: `论文已编译为 ${out.filename}（${out.paragraph_count} 段，v${out.version}），已进入审阅修复。`,
        },
      });
      dispatch({ type: "setStep", step: "audit" });
    },
  });
  const [localDoc, setLocalDoc] = useState<DraftDocument | null>(null);
  const [selected, setSelected] = useState("meta");
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    if (controller.document) {
      setLocalDoc(cloneDocument(controller.document));
      setDirty(false);
    } else if (controller.missing) {
      setLocalDoc(null);
      setDirty(false);
    }
  }, [controller.document, controller.missing]);

  const sectionIds = useMemo(() => {
    const ids = new Set<string>();
    const walk = (items: DraftSection[]) => {
      for (const item of items) {
        if (item.id) ids.add(item.id);
        walk(item.children ?? []);
      }
    };
    walk(localDoc?.sections ?? []);
    return ids;
  }, [localDoc]);

  useEffect(() => {
    if (!selected.startsWith("section:")) return;
    const id = selected.slice("section:".length);
    if (!sectionIds.has(id)) setSelected("meta");
  }, [sectionIds, selected]);

  const onChange = (updater: (doc: DraftDocument) => DraftDocument) => {
    setLocalDoc((prev) => (prev ? updater(cloneDocument(prev)) : prev));
    setDirty(true);
  };

  const handleSave = async () => {
    if (!localDoc) return;
    const saved = await controller.saveDraft(localDoc);
    if (saved) setDirty(false);
  };

  const handleCompile = async () => {
    if (!localDoc) return;
    if (dirty) {
      const saved = await controller.saveDraft(localDoc);
      if (!saved) return;
      setDirty(false);
    }
    await controller.compileDraft();
  };

  const handleRefreshDraft = async () => {
    const latest = await controller.loadDraft();
    if (latest) {
      setDirty(false);
      setSelected("meta");
    }
  };

  return (
    <StepWriteThesisView
      controller={controller}
      localDoc={localDoc}
      selected={selected}
      dirty={dirty}
      onSelect={setSelected}
      onScaffold={() => {
        setSelected("meta");
        void controller.scaffoldDraft({});
      }}
      onSave={() => void handleSave()}
      onCompile={() => void handleCompile()}
      onPreviewAudit={() => void controller.previewAudit()}
      onRefreshDraft={() => void handleRefreshDraft()}
      onGoRules={() => dispatch({ type: "setStep", step: "rules" })}
      onChange={onChange}
    />
  );
}
