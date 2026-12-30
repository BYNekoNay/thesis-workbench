import type { Artifact } from "@/lib/types";

const ARTIFACT_KIND_LABEL: Record<string, string> = {
  source_file: "原稿",
  edited_docx: "修改稿",
  patched_docx: "排版稿",
  rewritten_docx: "润色稿",
  redline_docx: "红线稿",
  export_bundle: "导出包",
};

const OPERATION_LABEL: Record<string, string> = {
  rewrite_paragraph: "改写段落",
  replace_paragraph: "替换段落",
  insert_paragraph: "插入段落",
  delete_paragraph: "删除段落",
  rewrite_textbox: "改写文本框",
  set_style: "调整样式",
  set_paragraph_style: "调整段落样式",
  set_run_style: "调整文字样式",
  set_numbering: "调整编号",
  set_alignment: "调整对齐",
  set_spacing: "调整间距",
  set_indent: "调整缩进",
  set_margin: "调整页边距",
  set_page_number: "调整页码",
  set_header: "调整页眉",
  set_footer: "调整页脚",
  renumber_caption: "重排题注编号",
  update_reference: "更新交叉引用",
  restyle_heading: "调整标题层级",
  normalize_heading: "规范标题",
};

const CHANGESET_KIND_LABEL: Record<string, string> = {
  edit: "文本修改",
  layout: "排版修复",
  text: "文本修改",
  structure: "结构修复",
  mixed: "混合修改",
};

export function artifactKindLabel(kind: string): string {
  return ARTIFACT_KIND_LABEL[kind] ?? "文档";
}

/**
 * 界面展示用的干净文件名：去掉仓库产物常见的前导哈希（如 `69272605:论文.docx`），
 * 并把后端生成的 `edited-<hash>.docx` 之类技术名折叠成人话。
 */
export function displayArtifactName(name: string): string {
  const stripped = name.replace(/^[0-9a-f]{6,}:/i, "");
  const generated =
    /^(structure-redline|edited|rewrite|rewritten|patched|redline|layout|changeset|structure)-[0-9a-f]{6,}\.docx$/i.exec(
      stripped,
    );
  if (!generated) return stripped;
  const prefix = generated[1]?.toLowerCase();
  const label =
    prefix === "patched" || prefix === "layout"
      ? "排版稿"
      : prefix === "rewrite" || prefix === "rewritten"
        ? "润色稿"
        : prefix === "redline" || prefix === "structure-redline"
          ? "红线稿"
          : prefix === "structure"
            ? "结构修复稿"
            : "修改稿";
  return `${label}.docx`;
}

export function displayArtifactLabel(artifact: Pick<Artifact, "name" | "kind">): string {
  return displayArtifactName(artifact.name || artifactKindLabel(artifact.kind));
}

export function operationLabel(operation: unknown): string {
  const key = String(operation ?? "");
  return OPERATION_LABEL[key] ?? "调整内容";
}

export function changesetKindLabel(kind: unknown): string {
  const key = String(kind ?? "");
  return CHANGESET_KIND_LABEL[key] ?? "内容修改";
}

/** 把 locator 翻译成面向作者的人话位置，原始 locator 留给 title 悬停。 */
export function locatorLabel(locator: string): string {
  const paragraph = /^docx:body\/p\[(\d+)\](?:\/(figure|equation)\[(\d+)\])?$/.exec(locator);
  if (paragraph) {
    const p = `第 ${paragraph[1]} 段`;
    if (paragraph[2] === "figure") return `${p} · 图 ${paragraph[3]}`;
    if (paragraph[2] === "equation") return `${p} · 公式 ${paragraph[3]}`;
    return p;
  }
  const table = /^docx:body\/tbl\[(\d+)\]$/.exec(locator);
  if (table) return `第 ${table[1]} 个表格`;
  const section = /^docx:section\[(\d+)\]$/.exec(locator);
  if (section) return "页面设置";
  const header = /^docx:header\[(\d+)\]$/.exec(locator);
  if (header) return `页眉 ${header[1]}`;
  const footer = /^docx:footer\[(\d+)\]$/.exec(locator);
  if (footer) return `页脚 ${footer[1]}`;
  if (locator === "docx:references") return "参考文献区";
  return "文档位置";
}
