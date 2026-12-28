import type { DraftBlock, DraftSection_Output, ThesisDraftDocument_Output } from "@/lib/types";

export type DraftSection = DraftSection_Output;
export type DraftDocument = ThesisDraftDocument_Output;
export type CreatedSection = DraftSection & { id: string };

let sectionSeq = 0;

export function newSection(level = 1, title = "新章节"): CreatedSection {
  sectionSeq += 1;
  return {
    id: `sec-${Date.now().toString(36)}-${sectionSeq}`,
    title,
    level: Math.min(Math.max(level, 1), 3),
    blocks: [emptyBlock("paragraph")],
    children: [],
  };
}

export function emptyBlock(kind: NonNullable<DraftBlock["kind"]>): DraftBlock {
  if (kind === "table") {
    return { kind: "table", caption: "数据表", headers: ["列一", "列二"], rows: [["", ""]] };
  }
  if (kind === "figure") return { kind: "figure", caption: "示意图" };
  if (kind === "equation") return { kind: "equation", formula: "E = mc^2" };
  return { kind: "paragraph", text: "" };
}

export function findSection(sections: DraftSection[], id: string): DraftSection | null {
  for (const section of sections) {
    if (section.id === id) return section;
    const found = findSection(section.children ?? [], id);
    if (found) return found;
  }
  return null;
}

export function countSections(sections: DraftSection[]): number {
  return sections.reduce((total, section) => total + 1 + countSections(section.children ?? []), 0);
}

export function addSection(
  sections: DraftSection[],
  parentId: string | null,
  level = 1,
): { sections: DraftSection[]; created: CreatedSection } {
  const created = newSection(level);
  if (!parentId) return { sections: [...sections, created], created };
  const walk = (items: DraftSection[]): DraftSection[] =>
    items.map((section) => {
      if (section.id === parentId) {
        const childLevel = Math.min((section.level ?? 1) + 1, 3);
        const child = { ...created, level: childLevel };
        return { ...section, children: [...(section.children ?? []), child] };
      }
      return { ...section, children: walk(section.children ?? []) };
    });
  return { sections: walk(sections), created };
}

export function attachSection(
  sections: DraftSection[],
  parentId: string | null,
  child: DraftSection,
): DraftSection[] {
  if (!parentId) return [...sections, child];
  return sections.map((section) => {
    if (section.id === parentId) {
      const level = Math.min((section.level ?? 1) + 1, 3);
      return { ...section, children: [...(section.children ?? []), { ...child, level }] };
    }
    return { ...section, children: attachSection(section.children ?? [], parentId, child) };
  });
}

export function removeSection(sections: DraftSection[], id: string): DraftSection[] {
  return sections
    .filter((section) => section.id !== id)
    .map((section) => ({
      ...section,
      children: removeSection(section.children ?? [], id),
    }));
}

export function updateSection(
  sections: DraftSection[],
  id: string,
  update: (section: DraftSection) => DraftSection,
): DraftSection[] {
  return sections.map((section) => {
    if (section.id === id) return update(section);
    return { ...section, children: updateSection(section.children ?? [], id, update) };
  });
}

export function sectionPlainText(section: DraftSection): number {
  const blocks = section.blocks ?? [];
  const own = blocks.reduce((total, block) => {
    if (block.kind === "paragraph") return total + (block.text?.length ?? 0);
    return total + 1;
  }, 0);
  return own + (section.children ?? []).reduce((sum, child) => sum + sectionPlainText(child), 0);
}

export function parseRows(text: string): string[][] {
  return text
    .split(/\r?\n/)
    .map((line) =>
      line
        .split("|")
        .map((cell) => cell.trim())
        .filter((cell, _index, cells) => cells.length > 1 || cell.length > 0),
    )
    .filter((row) => row.length > 0);
}

export function rowsToText(rows: string[][] | undefined): string {
  return (rows ?? []).map((row) => row.join(" | ")).join("\n");
}

export function parseKeywords(text: string): string[] {
  return text
    .split(/[,，;；\n]/)
    .map((item) => item.trim())
    .filter(Boolean);
}

/** 仅当学生点击「采纳改写」时替换指定段落文本；返回新文档，不修改入参。 */
export function adoptAiAssistRevision(
  doc: DraftDocument,
  sectionId: string,
  blockIndex: number,
  revisedText: string,
): DraftDocument {
  return {
    ...doc,
    sections: updateSection(doc.sections ?? [], sectionId, (section) => ({
      ...section,
      blocks: (section.blocks ?? []).map((block, index) =>
        index === blockIndex ? { ...block, text: revisedText } : block,
      ),
    })),
  };
}
