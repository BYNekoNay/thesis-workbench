"use client";

import type { DraftAiAssistMode, DraftBlock, DraftMeta, DraftSection_Output } from "@/lib/types";
import type { DraftDocument } from "@/lib/workspace/draftController";
import {
  emptyBlock,
  findSection,
  parseKeywords,
  parseRows,
  rowsToText,
  updateSection,
} from "@/lib/workspace/draftTree";

type DraftSection = DraftSection_Output;

const BLOCK_KIND_LABEL: Record<string, string> = {
  paragraph: "正文段落",
  table: "三线表",
  figure: "图题占位",
  equation: "公式",
};

const AI_MODE_LABEL: Record<DraftAiAssistMode, string> = {
  polish: "AI 润色",
  expand: "AI 扩写",
  condense: "AI 压缩",
  academic: "AI 学术化",
};

function DraftField({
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
  onOpenAiAssist,
}: {
  block: DraftBlock;
  index: number;
  onChange: (patch: Partial<DraftBlock>) => void;
  onRemove: () => void;
  onOpenAiAssist?: (mode: DraftAiAssistMode) => void;
}) {
  const kind = block.kind ?? "paragraph";
  const paragraphText = (block.text ?? "").trim();
  return (
    <div
      className="rounded-lg border border-slate-200 bg-slate-50/70 p-2.5"
      data-testid={`draft-block-${index}`}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-semibold text-slate-700">
          #{index + 1} {BLOCK_KIND_LABEL[kind] ?? kind}
        </span>
        <div className="flex items-center gap-1">
          {kind === "paragraph"
            ? (Object.keys(AI_MODE_LABEL) as DraftAiAssistMode[]).map((mode) => (
                <button
                  key={mode}
                  type="button"
                  data-testid={`draft-ai-assist-${index}-${mode}`}
                  disabled={!paragraphText}
                  onClick={() => onOpenAiAssist?.(mode)}
                  className="rounded border border-indigo-200 bg-indigo-50 px-1.5 py-0.5 text-[10px] font-medium text-indigo-700 hover:bg-indigo-100 disabled:opacity-40"
                >
                  {AI_MODE_LABEL[mode]}
                </button>
              ))
            : null}
          <button
            type="button"
            onClick={onRemove}
            className="rounded px-1.5 py-0.5 text-[11px] text-rose-600 hover:bg-rose-50"
          >
            删除块
          </button>
        </div>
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
            <DraftField
              label="表题（编译时自动编号）"
              value={block.caption ?? ""}
              onChange={(value) => onChange({ caption: value })}
            />
            <DraftField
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
          <DraftField
            label="图题（编译时自动编号并生成占位图）"
            value={block.caption ?? block.text ?? ""}
            onChange={(value) => onChange({ caption: value, text: value })}
          />
        ) : null}
        {kind === "equation" ? (
          <DraftField
            label="公式内容"
            value={block.formula ?? ""}
            onChange={(value) => onChange({ formula: value })}
          />
        ) : null}
      </div>
    </div>
  );
}

function MetaEditor({
  doc,
  onChange,
}: {
  doc: DraftDocument;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
}) {
  const meta = doc.meta ?? {};
  const setMeta = (field: keyof DraftMeta, value: string) =>
    onChange((prev) => ({ ...prev, meta: { ...(prev.meta ?? {}), [field]: value } }));
  return (
    <div className="space-y-3" data-testid="draft-editor-meta">
      <div className="grid gap-3 sm:grid-cols-2">
        <DraftField
          label="中文题目"
          value={meta.title_zh ?? ""}
          onChange={(v) => setMeta("title_zh", v)}
        />
        <DraftField
          label="英文题目"
          value={meta.title_en ?? ""}
          onChange={(v) => setMeta("title_en", v)}
        />
        <DraftField label="作者" value={meta.author ?? ""} onChange={(v) => setMeta("author", v)} />
        <DraftField
          label="学号"
          value={meta.student_id ?? ""}
          onChange={(v) => setMeta("student_id", v)}
        />
        <DraftField
          label="学院"
          value={meta.college ?? ""}
          onChange={(v) => setMeta("college", v)}
        />
        <DraftField label="专业" value={meta.major ?? ""} onChange={(v) => setMeta("major", v)} />
        <DraftField
          label="指导教师"
          value={meta.advisor ?? ""}
          onChange={(v) => setMeta("advisor", v)}
        />
        <DraftField label="日期" value={meta.date ?? ""} onChange={(v) => setMeta("date", v)} />
      </div>
      <p className="text-[11px] leading-5 text-slate-500">
        封面元信息会自动编译到论文封面；编译引擎会按所选规则包补齐分节、页码与对齐。
      </p>
    </div>
  );
}

function AbstractEditor({
  doc,
  selected,
  onChange,
}: {
  doc: DraftDocument;
  selected: "abstract_zh" | "abstract_en";
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
}) {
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
      <DraftField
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

function ReferencesEditor({
  doc,
  onChange,
}: {
  doc: DraftDocument;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
}) {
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

function AcknowledgementEditor({
  doc,
  onChange,
}: {
  doc: DraftDocument;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
}) {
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

export function DraftBlockEditor({
  doc,
  selected,
  onChange,
  onOpenAiAssist,
}: {
  doc: DraftDocument;
  selected: string;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
  onOpenAiAssist?: (request: {
    section: DraftSection;
    blockIndex: number;
    text: string;
    mode: DraftAiAssistMode;
  }) => void;
}) {
  if (selected === "meta") return <MetaEditor doc={doc} onChange={onChange} />;
  if (selected === "abstract_zh" || selected === "abstract_en") {
    return <AbstractEditor doc={doc} selected={selected} onChange={onChange} />;
  }
  if (selected === "references") return <ReferencesEditor doc={doc} onChange={onChange} />;
  if (selected === "acknowledgement")
    return <AcknowledgementEditor doc={doc} onChange={onChange} />;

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
          <DraftField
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
              onOpenAiAssist={
                onOpenAiAssist
                  ? (mode) =>
                      onOpenAiAssist({
                        section,
                        blockIndex: index,
                        text: block.text ?? "",
                        mode,
                      })
                  : undefined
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
