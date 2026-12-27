import type { ChangeSet, CreateChangeSetInput, CreateChangeSetItemInput } from "@/lib/types";

const ITEM_SOURCES = new Set(["audit_rule", "layout_fix", "suggestion", "edit", "manual"]);

function stringList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string" && item.length > 0)
    : [];
}

/** 基线漂移后，按原 ChangeSet 来源（source_refs）重建同语义草稿。 */
export function rebuildPayloadFor(changeset: ChangeSet): CreateChangeSetInput {
  const refs = changeset.source_refs ?? {};
  const base = {
    title: changeset.title,
    summary: changeset.summary ?? undefined,
    source_refs: refs,
  };
  if (changeset.kind === "layout") {
    return { ...base, kind: "layout", rule_paths: stringList(refs.rule_paths) };
  }
  if (changeset.kind === "rewrite") {
    return { ...base, kind: "rewrite", suggestion_ids: stringList(refs.suggestion_ids) };
  }
  if (changeset.kind === "edit") {
    return { ...base, kind: "edit", edit_ids: stringList(refs.edit_ids) };
  }
  const items: CreateChangeSetItemInput[] = changeset.items.map((item, index) => {
    const risk = item.risk === "high" || item.risk === "low" ? item.risk : "medium";
    const source = ITEM_SOURCES.has(item.source)
      ? (item.source as CreateChangeSetItemInput["source"])
      : "manual";
    const status =
      item.status === "rejected"
        ? "rejected"
        : item.status === "proposed"
          ? "proposed"
          : "accepted";
    return {
      locator: item.locator,
      node_id: item.node_id,
      operation: item.operation,
      target: item.target,
      before: item.before,
      after: item.after,
      reason: item.reason,
      source,
      source_ref: item.source_ref,
      severity: item.severity,
      risk,
      status,
      diff: item.diff,
      order_no: index,
    };
  });
  return { ...base, kind: "mixed", items };
}
