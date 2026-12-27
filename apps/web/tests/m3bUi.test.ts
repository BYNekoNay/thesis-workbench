import { describe, expect, it } from "vitest";
import type { Artifact } from "../lib/types";
import { redlineDiffFromManifest, redlineReasonLabel } from "../lib/workspace/exportHelpers";
import { countHiddenThesisSpecs, pickSpecArtifacts } from "../lib/workspace/specArtifacts";

function artifact(id: string, filename: string, role: Artifact["role"] = "other"): Artifact {
  return {
    id,
    kind: "source_file",
    origin: "uploaded",
    name: filename,
    filename,
    role,
    sha256: "a".repeat(64),
    size_bytes: 100,
    confirmed: true,
    media_type: filename.endsWith(".pdf") ? "application/pdf" : "application/octet-stream",
    parent_artifact_id: null,
    download_path: `/api/v1/artifacts/${id}/download`,
    created_at: "2026-01-01T00:00:00Z",
  };
}

describe("M3-B 导出与规范文档体验辅助", () => {
  it("pickSpecArtifacts 过滤 thesis 并优先展示 guideline 规范文档", () => {
    const thesis = artifact("thesis", "毕业论文.docx", "thesis");
    const guidelinePdf = artifact("guide-pdf", "格式规范.pdf", "guideline");
    const guidelineDocx = artifact("guide-docx", "格式规范.docx", "guideline");
    const template = artifact("template", "模板.docx", "template");
    const otherPdf = artifact("other-pdf", "说明.pdf", "other");
    const image = artifact("image", "示意.png", "other");

    const picked = pickSpecArtifacts([
      template,
      thesis,
      otherPdf,
      guidelinePdf,
      image,
      guidelineDocx,
    ]);

    expect(picked.map((item) => item.id)).toEqual([
      "guide-pdf",
      "guide-docx",
      "template",
      "other-pdf",
    ]);
    expect(countHiddenThesisSpecs([thesis, guidelinePdf, image])).toBe(1);
  });

  it("redlineDiffFromManifest 透出修订统计并在缺失时安全返回 null", () => {
    const redline = redlineDiffFromManifest({
      redline_diff: {
        included: true,
        path: "documents/redline-diff.docx",
        text_changes: 3,
        format_changes: 2,
        skipped_complex: 1,
      },
    });
    expect(redline?.included).toBe(true);
    expect(redline?.text_changes).toBe(3);
    expect(redline?.format_changes).toBe(2);
    expect(redline?.skipped_complex).toBe(1);
    expect(redlineDiffFromManifest(null)).toBeNull();
    expect(redlineDiffFromManifest({ redline_diff: { included: false } })).toEqual({
      included: false,
    });
    expect(redlineReasonLabel("no_derived")).toBe("尚无派生稿");
    expect(redlineReasonLabel("custom_reason")).toBe("custom_reason");
  });
});
