import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import {
  clampSplitWidth,
  readStoredSplitWidth,
  SplitHandle,
  splitResetWidth,
  splitWidthFromDrag,
  storeSplitWidth,
} from "../components/common/SplitHandle";
import { DocumentPreview, selectionPayloadFrom } from "../components/preview/DocumentPreview";
import {
  CommandPalette,
  executePaletteSelection,
  filterPaletteCommands,
  fuzzyMatch,
  type PaletteCommand,
  shortcutActionFromKey,
} from "../components/workspace/CommandPalette";
import type { PreviewDocument } from "../lib/types";
import { applyTheme, getTheme, THEME_STORAGE_KEY, toggleTheme } from "../lib/workspace/theme";

const noop = () => {};

afterEach(() => {
  vi.unstubAllGlobals();
});

function stubBrowserWithStorage(initial: Record<string, string> = {}) {
  const store = new Map<string, string>(Object.entries(initial));
  const dataset: Record<string, string> = {};
  const fakeWindow = {
    localStorage: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => {
        store.set(key, String(value));
      },
      removeItem: (key: string) => {
        store.delete(key);
      },
    },
    document: { documentElement: { dataset } },
    addEventListener: noop,
    removeEventListener: noop,
  };
  vi.stubGlobal("window", fakeWindow);
  vi.stubGlobal("document", fakeWindow.document);
  return { store, dataset, fakeWindow };
}

describe("主题切换与持久化", () => {
  it("浅/深主题切换会同步 data-theme 并持久化到 localStorage", () => {
    const { store, dataset } = stubBrowserWithStorage();
    applyTheme("light");
    expect(dataset.theme).toBe("light");
    expect(store.get(THEME_STORAGE_KEY)).toBe("light");
    expect(getTheme()).toBe("light");

    const next = toggleTheme("light");
    expect(next).toBe("dark");
    expect(dataset.theme).toBe("dark");
    expect(store.get(THEME_STORAGE_KEY)).toBe("dark");
    expect(getTheme()).toBe("dark");

    expect(toggleTheme("dark")).toBe("light");
    expect(dataset.theme).toBe("light");
    expect(store.get(THEME_STORAGE_KEY)).toBe("light");
  });

  it("启动时优先恢复已保存的深色主题", () => {
    const { dataset } = stubBrowserWithStorage({ "tsw-theme": "dark" });
    dataset.theme = "dark";
    expect(getTheme()).toBe("dark");
  });
});

describe("Ctrl+K 命令面板搜索与执行", () => {
  const commands: PaletteCommand[] = [
    {
      id: "diagnose",
      group: "快捷操作",
      label: "运行 AI 全文结构诊断",
      icon: "✦",
      onRun: vi.fn(),
    },
    {
      id: "audit",
      group: "快捷操作",
      label: "重新体检",
      icon: "✓",
      onRun: vi.fn(),
    },
    {
      id: "step-audit",
      group: "工作流切换",
      label: "3 体检修复",
      icon: "3",
      onRun: vi.fn(),
    },
    {
      id: "outline-1",
      group: "目录大纲直达",
      label: "第1章 绪论",
      hint: "H1 · 第 1 段",
      onRun: vi.fn(),
    },
  ];

  it("实时模糊过滤并按回车执行当前高亮命令", () => {
    expect(fuzzyMatch("体检", "3 体检修复")).toBe(true);
    expect(fuzzyMatch("jx", "3 体检修复")).toBe(false);
    const filtered = filterPaletteCommands(commands, "体检");
    expect(filtered.map((item) => item.id)).toEqual(["audit", "step-audit"]);
    const targetIndex = filtered.findIndex((item) => item.id === "step-audit");
    const ran = executePaletteSelection(commands, "体检", targetIndex);
    expect(ran).toBe(true);
    expect(commands[2]?.onRun).toHaveBeenCalledTimes(1);
    expect(commands[1]?.onRun).not.toHaveBeenCalled();

    const outline = filterPaletteCommands(commands, "绪论");
    expect(outline.map((item) => item.id)).toEqual(["outline-1"]);
    expect(executePaletteSelection(commands, "不存在", 0)).toBe(false);
  });

  it("毛玻璃面板展示 4 组命令与搜索框", () => {
    const html = renderToStaticMarkup(<CommandPalette open commands={commands} onClose={noop} />);
    expect(html).toContain('data-testid="command-palette"');
    expect(html).toContain('data-testid="command-palette-input"');
    expect(html).toContain("快捷操作");
    expect(html).toContain("工作流切换");
    expect(html).toContain("目录大纲直达");
    expect(html).toContain("运行 AI 全文结构诊断");
    expect(
      renderToStaticMarkup(<CommandPalette open={false} commands={commands} onClose={noop} />),
    ).toBe("");
  });

  it("全局快捷键识别 Ctrl/Cmd+K、[ 与 ]，并跳过输入框聚焦态", () => {
    expect(shortcutActionFromKey({ key: "k", ctrlKey: true }, { tagName: "body" })).toBe(
      "toggle-palette",
    );
    expect(shortcutActionFromKey({ key: "K", metaKey: true }, { tagName: "div" })).toBe(
      "toggle-palette",
    );
    expect(shortcutActionFromKey({ key: "[", ctrlKey: false }, { tagName: "body" })).toBe(
      "toggle-sidebar",
    );
    expect(shortcutActionFromKey({ key: "]" }, { tagName: "div" })).toBe("toggle-drawer");
    expect(shortcutActionFromKey({ key: "k", ctrlKey: true }, { tagName: "input" })).toBeNull();
    expect(shortcutActionFromKey({ key: "[", ctrlKey: false }, { tagName: "textarea" })).toBeNull();
    expect(
      shortcutActionFromKey(
        { key: "]", ctrlKey: false },
        { tagName: "div", isContentEditable: true },
      ),
    ).toBeNull();
  });
});

describe("SplitHandle 拖拽与双击复位", () => {
  it("按面板方向计算拖拽宽度并夹紧在范围内", () => {
    expect(clampSplitWidth(999, 200, 340)).toBe(340);
    expect(clampSplitWidth(50, 200, 340)).toBe(200);
    expect(splitWidthFromDrag(240, 100, 180, "left", 200, 340)).toBe(320);
    expect(splitWidthFromDrag(380, 500, 440, "right", 320, 520)).toBe(440);
    expect(splitWidthFromDrag(380, 500, 600, "right", 320, 520)).toBe(320);
    expect(splitResetWidth(240, 200, 340)).toBe(240);
  });

  it("持久化宽度到 localStorage 并在读取时校验范围", () => {
    stubBrowserWithStorage();
    storeSplitWidth("tsw.split.test", 311);
    expect(readStoredSplitWidth("tsw.split.test", 240, 200, 340)).toBe(311);
    storeSplitWidth("tsw.split.test", 9999);
    expect(readStoredSplitWidth("tsw.split.test", 240, 200, 340)).toBe(340);
    expect(readStoredSplitWidth("tsw.split.missing", 240, 200, 340)).toBe(240);
  });

  it("渲染 4px 热区分割线与无障碍分隔器属性", () => {
    const html = renderToStaticMarkup(
      <SplitHandle
        storageKey="tsw.split.demo"
        width={300}
        min={200}
        max={340}
        defaultWidth={240}
        onResize={noop}
      />,
    );
    expect(html).toContain('data-testid="split-handle-tsw.split.demo"');
    expect(html).toContain('role="separator"');
    expect(html).toContain('aria-valuenow="300"');
    expect(html).toContain("cursor-col-resize");
    expect(html).toContain("w-1");
  });
});

describe("DocumentPreview 扫描态与划词浮窗触发", () => {
  const preview: PreviewDocument = {
    artifact_id: "art-1",
    role: "source",
    filename: "thesis.docx",
    format: "docx",
    blocks: [],
    stats: { paragraphs: 0 },
    warnings: [],
  };
  const baseProps = {
    preview,
    taskId: "task-1",
    previewScrollRef: { current: null },
    highlightLocator: null,
    locatorMiss: null,
    edits: [],
    busyEditId: null,
    applyingEdits: false,
    autoApply: false,
    unsupportedArtifact: null,
    auditWarnings: [],
    onDecideEdit: noop,
    onApplyEdits: noop,
    onApplyPending: noop,
    onToggleAutoApply: noop,
  };

  it("扫描态渲染纸面激光光束、状态角标与亮纸/暗纸开关", () => {
    const html = renderToStaticMarkup(
      <DocumentPreview {...baseProps} scanning scanLabel="AI 正在通读全文结构…" />,
    );
    expect(html).toContain('data-scanning="true"');
    expect(html).toContain('data-testid="scan-beam"');
    expect(html).toContain('data-testid="scan-status"');
    expect(html).toContain("AI 正在通读全文结构…");
    expect(html).toContain('data-testid="paper-tone-toggle"');
    expect(html).toContain("亮纸");
    expect(html).toContain("暗纸");
    expect(html).not.toContain('data-testid="selection-toolbar"');
  });

  it("划词浮窗触发：非空选区 ≥4 字且在预览容器内才生成定位载荷", () => {
    const node = {
      parentElement: {
        closest: (selector: string) =>
          selector === "[data-locator]" ? { getAttribute: () => "docx:body/p[3]" } : null,
      },
    } as unknown as Node;
    const range = {
      commonAncestorContainer: node,
      getBoundingClientRect: () => ({ top: 160, left: 220, width: 140, height: 22 }),
    };
    const selection = {
      isCollapsed: false,
      rangeCount: 1,
      toString: () => "  这是一段需要学术润色的文字  ",
      getRangeAt: () => range,
    };
    const payload = selectionPayloadFrom(selection, { contains: (target) => target === node });
    expect(payload).toMatchObject({
      text: "这是一段需要学术润色的文字",
      locator: "docx:body/p[3]",
      rect: { top: 160, left: 220, width: 140, height: 22 },
    });
    expect(
      selectionPayloadFrom({ ...selection, toString: () => "太短" }, { contains: () => true }),
    ).toBeNull();
    expect(
      selectionPayloadFrom({ ...selection, isCollapsed: true }, { contains: () => true }),
    ).toBeNull();
    expect(selectionPayloadFrom(selection, { contains: () => false })).toBeNull();
  });
});
