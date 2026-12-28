"use client";

import type { DraftDocument } from "@/hooks/useDraft";
import type { DraftSection_Output } from "@/lib/types";
import { attachSection, countSections, newSection, removeSection } from "@/lib/workspace/draftTree";

type DraftSection = DraftSection_Output;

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

export function DraftOutlineTree({
  doc,
  selected,
  onSelect,
  onChange,
}: {
  doc: DraftDocument;
  selected: string;
  onSelect: (key: string) => void;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
}) {
  const sections = doc.sections ?? [];
  const navItems = [
    ["meta", "封面元信息"],
    ["abstract_zh", "中文摘要与关键词"],
    ["abstract_en", "English Abstract & Keywords"],
  ] as const;

  return (
    <aside className="rounded-xl border border-slate-200 bg-white p-2.5 shadow-sm">
      <h3 className="px-1.5 pb-1 text-xs font-semibold text-slate-900">章节大纲树</h3>
      <ul className="space-y-0.5">
        {navItems.map(([key, label]) => (
          <li key={key}>
            <button
              type="button"
              onClick={() => onSelect(key)}
              className={`w-full rounded px-1.5 py-1 text-left text-[11px] ${
                selected === key ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"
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
            ["references", `参考文献（${(doc.references ?? []).length}）`],
            ["acknowledgement", "致谢"],
          ] as const
        ).map(([key, label]) => (
          <li key={key}>
            <button
              type="button"
              onClick={() => onSelect(key)}
              className={`w-full rounded px-1.5 py-1 text-left text-[11px] ${
                selected === key ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"
              }`}
            >
              {label}
            </button>
          </li>
        ))}
      </ul>
    </aside>
  );
}
