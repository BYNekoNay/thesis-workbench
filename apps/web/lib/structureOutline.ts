import type { CaptionDiagnosisOut, CaptionReferenceOut, OutlineNodeOut } from "@/lib/types";

export type StructureOutlineRow = {
  locator: string;
  level: 1 | 2 | 3;
  currentText: string;
  suggestedText: string;
  action: string;
  reason: string;
  checked: boolean;
  depth: number;
};

export type StructureCaptionRow = {
  id: string;
  locator: string;
  kind: "figure" | "table";
  textbox: boolean;
  textboxIndex: number | null;
  currentText: string;
  suggestedText: string;
  action: string;
  reason: string;
  checked: boolean;
};

export type StructureReferenceRow = {
  id: string;
  locator: string;
  kind: "figure" | "table";
  captionId: string;
  captionLocator: string;
  currentText: string;
  suggestedText: string;
  tokenCurrent: string;
  tokenSuggested: string;
  reason: string;
  checked: boolean;
};

export function flattenStructureOutline(nodes: OutlineNodeOut[], depth = 0): StructureOutlineRow[] {
  const rows: StructureOutlineRow[] = [];
  for (const node of nodes) {
    rows.push({
      locator: node.locator,
      level: node.level,
      currentText: node.current_text,
      suggestedText: node.suggested_text,
      action: node.action,
      reason: node.reason,
      checked: node.action !== "keep",
      depth,
    });
    if (node.children?.length) rows.push(...flattenStructureOutline(node.children, depth + 1));
  }
  return rows;
}

export function buildCaptionRows(items: CaptionDiagnosisOut[] | undefined): StructureCaptionRow[] {
  return (items ?? []).map((item) => ({
    id: item.id,
    locator: item.locator,
    kind: item.kind,
    textbox: Boolean(item.textbox),
    textboxIndex: item.textbox_index ?? null,
    currentText: item.current_text,
    suggestedText: item.suggested_text,
    action: item.action,
    reason: item.reason,
    // 题注默认全选，由用户在确认卡片中逐条勾选/取消。
    checked: true,
  }));
}

export function buildReferenceRows(
  items: CaptionReferenceOut[] | undefined,
): StructureReferenceRow[] {
  return (items ?? []).map((item) => ({
    id: item.id,
    locator: item.locator,
    kind: item.kind,
    captionId: item.caption_id,
    captionLocator: item.caption_locator,
    currentText: item.current_text,
    suggestedText: item.suggested_text,
    tokenCurrent: item.current_token,
    tokenSuggested: item.suggested_token,
    reason: item.reason,
    checked: true,
  }));
}
