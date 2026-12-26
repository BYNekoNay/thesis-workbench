import type { ReactNode } from "react";
import { LOCATOR_PATTERN, LocatorChip } from "./LocatorChip";

/** 行内 markdown：**粗体** 与 `代码`。刻意不渲染链接——AI 输出里的 URL 一律不可点；
 * locator 是例外：它是受控格式的原稿位置，点击后在预览中定位。 */
export function renderInline(
  text: string,
  keyPrefix: string,
  onLocate?: (locator: string) => void,
): ReactNode[] {
  const parts: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|docx:[^\s`*，。；：）】"'“”.,;:)\]}]+)/g;
  let last = 0;
  let index = 0;
  let match = pattern.exec(text);
  while (match !== null) {
    if (match.index > last) parts.push(text.slice(last, match.index));
    const token = match[0];
    if (token.startsWith("**")) {
      parts.push(
        <strong key={`${keyPrefix}-b${index}`} className="font-semibold text-slate-900">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith("`")) {
      const inner = token.slice(1, -1);
      if (LOCATOR_PATTERN.test(inner)) {
        parts.push(
          <LocatorChip key={`${keyPrefix}-c${index}`} locator={inner} onLocate={onLocate} />,
        );
      } else {
        // 普通行内代码：不是位置引用，保持原样式
        parts.push(
          <code
            key={`${keyPrefix}-c${index}`}
            className="rounded bg-slate-100 px-1 py-0.5 font-mono text-[12px] text-slate-700"
          >
            {inner}
          </code>,
        );
      }
    } else {
      parts.push(
        <LocatorChip key={`${keyPrefix}-l${index}`} locator={token} onLocate={onLocate} />,
      );
    }
    last = match.index + token.length;
    index += 1;
    match = pattern.exec(text);
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
}

/** 轻量 markdown：覆盖 AI 回复实际用到的子集（表格 / 标题 / 列表 / 段落）。 */
export function MarkdownText({
  content,
  onLocate,
}: {
  content: string;
  onLocate?: (locator: string) => void;
}) {
  const lines = content.split("\n");
  const blocks: ReactNode[] = [];
  let cursor = 0;

  const isTableDivider = (line: string) =>
    /^\s*\|/.test(line) && line.replace(/[|\s:-]/g, "").length === 0;

  while (cursor < lines.length) {
    const line = lines[cursor] ?? "";

    if (line.trim().startsWith("|")) {
      const rows: string[][] = [];
      while (cursor < lines.length) {
        const rowLine = lines[cursor] ?? "";
        if (!rowLine.trim().startsWith("|")) break;
        const cells = rowLine
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((cell) => cell.trim());
        if (!isTableDivider(rowLine)) rows.push(cells);
        cursor += 1;
      }
      const header = rows[0];
      const body = rows.slice(1);
      if (header !== undefined && header.length > 0) {
        blocks.push(
          <div key={`t${cursor}`} className="my-2 overflow-x-auto">
            <table className="w-full border-collapse text-xs">
              <thead>
                <tr>
                  {header.map((cell, cellIndex) => (
                    <th
                      // biome-ignore lint/suspicious/noArrayIndexKey: 表头位置即标识
                      key={`th${cursor}-${cellIndex}`}
                      className="border border-slate-300 bg-slate-50 px-2 py-1 text-left font-medium text-slate-700"
                    >
                      {renderInline(cell, `th${cursor}-${cellIndex}`, onLocate)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {body.map((cells, rowIndex) => (
                  // biome-ignore lint/suspicious/noArrayIndexKey: 表格行位置即标识
                  <tr key={`tr${cursor}-${rowIndex}`}>
                    {cells.map((cell, cellIndex) => (
                      <td
                        // biome-ignore lint/suspicious/noArrayIndexKey: 单元格位置即标识
                        key={`td${cursor}-${rowIndex}-${cellIndex}`}
                        className="border border-slate-200 px-2 py-1 align-top text-slate-700"
                      >
                        {renderInline(cell, `td${cursor}-${rowIndex}-${cellIndex}`, onLocate)}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>,
        );
      }
      continue;
    }

    const heading = /^(#{1,4})\s+(.*)$/.exec(line);
    if (heading !== null) {
      const depth = heading[1] ?? "1";
      const headingText = heading[2] ?? "";
      const sizes = ["text-base", "text-sm", "text-sm", "text-xs"];
      blocks.push(
        <p
          key={`h${cursor}`}
          className={`mt-3 mb-1 font-semibold text-slate-900 ${sizes[depth.length - 1] ?? "text-sm"}`}
        >
          {renderInline(headingText, `h${cursor}`, onLocate)}
        </p>,
      );
      cursor += 1;
      continue;
    }

    if (/^\s*[-*]\s+/.test(line)) {
      const items: string[] = [];
      while (cursor < lines.length) {
        const itemLine = lines[cursor] ?? "";
        if (!/^\s*[-*]\s+/.test(itemLine)) break;
        items.push(itemLine.replace(/^\s*[-*]\s+/, ""));
        cursor += 1;
      }
      blocks.push(
        <ul key={`l${cursor}`} className="my-1.5 ml-4 list-disc space-y-0.5">
          {items.map((item, itemIndex) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: 列表项位置即标识
            <li key={`li${cursor}-${itemIndex}`}>
              {renderInline(item, `li${cursor}-${itemIndex}`, onLocate)}
            </li>
          ))}
        </ul>,
      );
      continue;
    }

    if (!line.trim()) {
      cursor += 1;
      continue;
    }
    blocks.push(
      <p key={`p${cursor}`} className="my-1 leading-6">
        {renderInline(line, `p${cursor}`, onLocate)}
      </p>,
    );
    cursor += 1;
  }

  return <div>{blocks}</div>;
}
