import { describe, expect, it } from "vitest";
import type { Artifact, AuditReport, TaskDetail } from "../lib/types";
import {
  activeArtifactOf,
  auditCountsOf,
  changesetConfirmationOf,
  findingsBySeverity,
  fixableRulePathsOf,
  latestEditedOf,
  pendingConfirmationsOf,
  previewTargetOf,
  previewThesisOf,
  versionArtifactsOf,
} from "../lib/workspace/selectors";

function artifact(overrides: Partial<Artifact> & { id: string }): Artifact {
  return {
    task_id: "task-1",
    kind: "source_file",
    origin: "uploaded",
    name: `${overrides.id}.docx`,
    filename: `${overrides.id}.docx`,
    role: "thesis",
    sha256: "a".repeat(64),
    size_bytes: 100,
    content: {},
    parent_artifact_id: null,
    download_path: `/api/v1/artifacts/${overrides.id}/download`,
    created_at: "2026-01-01T00:00:00Z",
    ...overrides,
  } as Artifact;
}

function detail(artifacts: Artifact[], activeId: string | null = null): TaskDetail {
  return {
    task: {
      id: "task-1",
      active_artifact_id: activeId,
      auto_apply_edits: false,
      content_review: true,
      status: "completed",
    },
    artifacts,
    confirmations: [],
    steps: [],
    events: [],
    counts: {},
  } as unknown as TaskDetail;
}

describe("workspace selectors", () => {
  it("previewThesisOf 只返回 thesis 的 source_file，空值安全", () => {
    const thesis = artifact({ id: "thesis" });
    const template = artifact({ id: "template", role: "template" });
    const derived = artifact({ id: "derived", kind: "patched_docx", origin: "derived" });
    expect(previewThesisOf(null)).toBeUndefined();
    expect(previewThesisOf(detail([]))).toBeUndefined();
    expect(previewThesisOf(detail([template, derived, thesis]))?.id).toBe("thesis");
  });

  it("activeArtifactOf / latestEditedOf / previewTargetOf 处理原稿与派生稿切换", () => {
    const thesis = artifact({ id: "thesis", created_at: "2026-01-01T00:00:00Z" });
    const derived = artifact({
      id: "derived",
      kind: "patched_docx",
      origin: "derived",
      created_at: "2026-01-02T00:00:00Z",
    });
    const noActive = detail([thesis, derived], null);
    expect(activeArtifactOf(noActive)).toBeUndefined();
    expect(previewTargetOf(noActive)?.id).toBe("derived");
    expect(latestEditedOf(noActive)?.id).toBe("derived");

    // 用户显式切回原稿：最新副本不再是“当前版本”，预览退回原稿。
    const activeThesis = detail([thesis, derived], "thesis");
    expect(activeArtifactOf(activeThesis)?.id).toBe("thesis");
    expect(latestEditedOf(activeThesis)).toBeUndefined();
    expect(previewTargetOf(activeThesis)?.id).toBe("thesis");

    // 选中派生稿：预览与最新副本一致。
    const activeDerived = detail([thesis, derived], "derived");
    expect(latestEditedOf(activeDerived)?.id).toBe("derived");
    expect(previewTargetOf(activeDerived)?.id).toBe("derived");

    // 没有派生稿且未选 active：退回原稿；空任务返回 undefined。
    expect(previewTargetOf(detail([thesis], null))?.id).toBe("thesis");
    expect(previewTargetOf(null)).toBeUndefined();
    expect(latestEditedOf(detail([thesis], null))).toBeUndefined();
  });

  it("latestEditedOf 在多个派生稿间按 created_at 倒序并带 id 稳定排序", () => {
    const thesis = artifact({ id: "thesis", created_at: "2026-01-01T00:00:00Z" });
    const older = artifact({
      id: "patched-b",
      kind: "patched_docx",
      origin: "derived",
      created_at: "2026-01-02T00:00:00Z",
    });
    const newer = artifact({
      id: "rewritten-a",
      kind: "rewritten_docx",
      origin: "derived",
      created_at: "2026-01-03T00:00:00Z",
    });
    const sameA = artifact({
      id: "edited-a",
      kind: "edited_docx",
      origin: "derived",
      created_at: "2026-01-02T00:00:00Z",
    });
    const sameB = artifact({
      id: "edited-b",
      kind: "edited_docx",
      origin: "derived",
      created_at: "2026-01-02T00:00:00Z",
    });
    expect(latestEditedOf(detail([thesis, older, newer, sameA, sameB]))?.id).toBe("rewritten-a");
    expect(latestEditedOf(detail([thesis, older, sameA, sameB]))?.id).toBe("patched-b");
  });

  it("versionArtifactsOf 只保留可下载的论文版本并升序排列", () => {
    const thesis = artifact({ id: "thesis", created_at: "2026-01-01T00:00:00Z" });
    const derived = artifact({
      id: "derived",
      kind: "rewritten_docx",
      origin: "derived",
      created_at: "2026-01-03T00:00:00Z",
    });
    const inline = artifact({
      id: "inline",
      kind: "document_ir",
      origin: "derived",
      download_path: null,
      created_at: "2026-01-02T00:00:00Z",
    });
    const noDownload = artifact({
      id: "nodl",
      kind: "patched_docx",
      origin: "derived",
      download_path: null,
    });
    const list = versionArtifactsOf(detail([derived, inline, thesis, noDownload]));
    expect(list.map((item) => item.id)).toEqual(["thesis", "derived"]);
    expect(versionArtifactsOf(null)).toEqual([]);
  });

  it("auditCountsOf 与 findingsBySeverity / fixableRulePathsOf 处理空报告和边界值", () => {
    expect(auditCountsOf(null)).toEqual({ P0: 0, P1: 0, P2: 0, P3: 0, total: 0 });
    expect(
      auditCountsOf({ counts: { P0: 2, P1: -1, P2: 3 }, findings: [] } as unknown as AuditReport),
    ).toEqual({ P0: 2, P1: 0, P2: 3, P3: 0, total: 5 });

    const report = {
      counts: { P0: 1, P1: 1, P2: 1 },
      checksum: "c",
      findings: [
        {
          id: "f1",
          severity: "P0",
          rule_path: "page.margin",
          message: "m1",
          locator: "docx:body/p[0]",
          fixable: true,
        },
        {
          id: "f2",
          severity: "P1",
          rule_path: "page.margin",
          message: "m2",
          locator: "docx:body/p[0]",
          fixable: true,
        },
        {
          id: "f3",
          severity: "P1",
          rule_path: "heading.h1",
          message: "m3",
          locator: "docx:body/p[1]",
          fixable: false,
        },
        {
          id: "f4",
          severity: "P2",
          rule_path: "caption.figure",
          message: "m4",
          locator: "docx:body/p[2]",
          fixable: true,
        },
      ],
    } as AuditReport;

    expect(findingsBySeverity(report, "all")).toHaveLength(4);
    expect(findingsBySeverity(report, "P1").map((item) => item.id)).toEqual(["f2", "f3"]);
    expect(findingsBySeverity(null, "P0")).toEqual([]);
    expect(fixableRulePathsOf(report)).toEqual(["page.margin", "caption.figure"]);
    expect(fixableRulePathsOf(report, new Set(["f4"]))).toEqual(["caption.figure"]);
    expect(fixableRulePathsOf(null)).toEqual([]);
  });

  it("pendingConfirmationsOf 过滤对话内绑定授权，并保留 changeset_review", () => {
    const base = detail([], null);
    const withConfirmations = {
      ...base,
      confirmations: [
        { id: "c1", kind: "changeset_review", status: "pending", payload: { changeset_id: "cs1" } },
        { id: "c2", kind: "agent_external_call", status: "pending", payload: { message_id: "m1" } },
        {
          id: "c3",
          kind: "agent_external_call",
          status: "pending",
          payload: { message_id: "m-other" },
        },
        { id: "c4", kind: "export_review", status: "approved", payload: {} },
        { id: "c5", kind: "changeset_review", status: "pending", payload: { changeset_id: "cs2" } },
      ],
    } as unknown as TaskDetail;
    const pending = pendingConfirmationsOf(withConfirmations, [{ id: "m1" } as never]);
    expect(pending.map((item) => item.id)).toEqual(["c1", "c3", "c5"]);
    expect(pendingConfirmationsOf(null)).toEqual([]);
  });

  it("changesetConfirmationOf 精确绑定 changeset_id 且优先返回 pending", () => {
    const base = detail([], null);
    const withConfirmations = {
      ...base,
      confirmations: [
        {
          id: "old-approved",
          kind: "changeset_review",
          status: "approved",
          payload: { changeset_id: "cs1" },
        },
        {
          id: "pending-one",
          kind: "changeset_review",
          status: "pending",
          payload: { changeset_id: "cs1" },
        },
        {
          id: "other",
          kind: "changeset_review",
          status: "pending",
          payload: { changeset_id: "cs2" },
        },
      ],
    } as unknown as TaskDetail;
    expect(changesetConfirmationOf(withConfirmations, "cs1")?.id).toBe("pending-one");
    expect(changesetConfirmationOf(withConfirmations, "missing")).toBeUndefined();
    expect(changesetConfirmationOf(withConfirmations, null)).toBeUndefined();
    expect(changesetConfirmationOf(null, "cs1")).toBeUndefined();
  });
});
