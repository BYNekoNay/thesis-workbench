"use client";

import { useEffect, useMemo, useRef, useState } from "react";

export type PaletteCommandGroup = "快捷操作" | "工作流切换" | "目录大纲直达" | "最近任务切换";

export type PaletteCommand = {
  id: string;
  group: PaletteCommandGroup;
  label: string;
  hint?: string;
  keywords?: string;
  icon?: string;
  disabled?: boolean;
  active?: boolean;
  onRun: () => void;
};

export const PALETTE_GROUPS: PaletteCommandGroup[] = [
  "快捷操作",
  "工作流切换",
  "目录大纲直达",
  "最近任务切换",
];

export function fuzzyMatch(query: string, text: string): boolean {
  const q = query.trim().toLowerCase();
  if (!q) return true;
  const haystack = text.toLowerCase();
  if (haystack.includes(q)) return true;
  let cursor = 0;
  for (const char of q) {
    if (/\s/.test(char)) continue;
    const found = haystack.indexOf(char, cursor);
    if (found === -1) return false;
    cursor = found + char.length;
  }
  return true;
}

export function filterPaletteCommands(commands: PaletteCommand[], query: string): PaletteCommand[] {
  const q = query.trim();
  if (!q) return commands;
  return commands.filter((command) =>
    fuzzyMatch(
      q,
      `${command.group} ${command.label} ${command.hint ?? ""} ${command.keywords ?? ""}`,
    ),
  );
}

export function movePaletteIndex(current: number, total: number, delta: number): number {
  if (total <= 0) return 0;
  return (((current + delta) % total) + total) % total;
}

/** 共享的 Enter 执行逻辑：供组件与单测共同调用，确保搜索 + 执行路径一致。 */
export function executePaletteSelection(
  commands: PaletteCommand[],
  query: string,
  activeIndex: number,
): boolean {
  const visible = filterPaletteCommands(commands, query);
  const command = visible[activeIndex];
  if (!command || command.disabled) return false;
  command.onRun();
  return true;
}

export type GlobalShortcutAction = "toggle-palette" | "toggle-sidebar" | "toggle-drawer";

/** 全局快捷键判定：输入框、文本域、下拉框与 contenteditable 聚焦时一律跳过。 */
export function shortcutActionFromKey(
  event: {
    key: string;
    metaKey?: boolean;
    ctrlKey?: boolean;
    altKey?: boolean;
  },
  target: { tagName?: string; isContentEditable?: boolean | null } | null,
): GlobalShortcutAction | null {
  const tag = target?.tagName?.toLowerCase() ?? "";
  if (
    target?.isContentEditable ||
    tag === "input" ||
    tag === "textarea" ||
    tag === "select" ||
    tag === "option"
  ) {
    return null;
  }
  const key = event.key;
  if ((event.metaKey || event.ctrlKey) && !event.altKey && key.toLowerCase() === "k") {
    return "toggle-palette";
  }
  if (event.metaKey || event.ctrlKey || event.altKey) return null;
  if (key === "[") return "toggle-sidebar";
  if (key === "]") return "toggle-drawer";
  return null;
}

export function CommandPalette({
  open,
  commands,
  onClose,
}: {
  open: boolean;
  commands: PaletteCommand[];
  onClose: () => void;
}) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const visible = useMemo(() => filterPaletteCommands(commands, query), [commands, query]);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIndex(0);
    const timer = window.setTimeout(() => inputRef.current?.focus(), 0);
    return () => window.clearTimeout(timer);
  }, [open]);

  if (!open) return null;

  const grouped = PALETTE_GROUPS.map((group) => {
    const items = visible.filter((command) => command.group === group);
    if (items.length === 0) return null;
    return { group, items };
  }).filter((entry): entry is { group: PaletteCommandGroup; items: PaletteCommand[] } =>
    Boolean(entry),
  );

  function runCommand(command: PaletteCommand) {
    if (command.disabled) return;
    onClose();
    command.onRun();
  }

  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: 点击遮罩空白处关闭命令面板，键盘 Esc 同样可关闭
    <div
      className="fixed inset-0 z-[80] flex items-start justify-center bg-slate-950/40 px-4 pt-[11vh] backdrop-blur-sm"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="全局命令面板"
        data-testid="command-palette"
        className="glass-panel w-full max-w-[640px] overflow-hidden rounded-2xl border text-ink shadow-2xl"
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
            return;
          }
          if (event.key === "ArrowDown") {
            event.preventDefault();
            setActiveIndex((current) => movePaletteIndex(current, visible.length, 1));
            return;
          }
          if (event.key === "ArrowUp") {
            event.preventDefault();
            setActiveIndex((current) => movePaletteIndex(current, visible.length, -1));
            return;
          }
          if (event.key === "Enter") {
            event.preventDefault();
            const command = visible[activeIndex];
            if (command) runCommand(command);
          }
        }}
      >
        <div className="flex items-center gap-2.5 border-b border-line px-4 py-3">
          <span aria-hidden="true" className="text-sm text-ink-3">
            ⌕
          </span>
          <input
            ref={inputRef}
            data-testid="command-palette-input"
            value={query}
            onChange={(event) => {
              setQuery(event.target.value);
              setActiveIndex(0);
            }}
            placeholder="搜索命令、工作流、章节大纲或最近任务…"
            className="min-w-0 flex-1 bg-transparent text-sm text-ink outline-none placeholder:text-ink-3"
          />
          <kbd className="rounded border border-line bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-3">
            Esc
          </kbd>
        </div>

        <div className="max-h-[66vh] overflow-y-auto px-2 py-2">
          {visible.length === 0 ? (
            <p className="px-3 py-8 text-center text-xs text-ink-3">
              没有匹配「{query.trim()}」的命令或章节
            </p>
          ) : null}
          {grouped.map(({ group, items }) => (
            <div key={group} className="mb-1.5 last:mb-0">
              <p className="px-2.5 pb-1 pt-1.5 text-[10px] font-medium tracking-[0.12em] text-ink-3">
                {group}
              </p>
              <ul>
                {items.map((command) => {
                  const index = visible.indexOf(command);
                  const active = index === activeIndex;
                  return (
                    <li key={command.id}>
                      <button
                        type="button"
                        data-testid={`command-palette-item-${command.id}`}
                        data-active={active ? "true" : "false"}
                        disabled={command.disabled}
                        onMouseEnter={() => setActiveIndex(index)}
                        onClick={() => runCommand(command)}
                        className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-xs transition disabled:cursor-not-allowed disabled:opacity-40 ${
                          active
                            ? "bg-[var(--accent-soft)] text-ink ring-1 ring-[var(--accent)]/25"
                            : "text-ink-2 hover:bg-surface-2"
                        }`}
                      >
                        <span
                          aria-hidden="true"
                          className="flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-line bg-surface text-[11px] text-ink-3"
                        >
                          {command.icon ?? "›"}
                        </span>
                        <span className="min-w-0 flex-1 truncate font-medium">{command.label}</span>
                        {command.active ? (
                          <span className="rounded-full bg-emerald-500/15 px-1.5 py-0.5 text-[9px] text-emerald-500">
                            当前
                          </span>
                        ) : null}
                        {command.hint ? (
                          <span className="max-w-[180px] truncate text-[10px] text-ink-3">
                            {command.hint}
                          </span>
                        ) : null}
                      </button>
                    </li>
                  );
                })}
              </ul>
            </div>
          ))}
        </div>

        <div className="flex items-center justify-between border-t border-line px-4 py-2 text-[10px] text-ink-3">
          <span>↑ ↓ 选择 · Enter 执行 · Esc 关闭</span>
          <span>⌘K / Ctrl K</span>
        </div>
      </div>
    </div>
  );
}
