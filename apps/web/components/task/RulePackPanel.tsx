import { useCallback, useEffect, useState } from "react";
import type {
  ExtractRulesFromSpecResult,
  Rule,
  RuleCompare,
  RulePack,
  RulePackCatalogItem,
  RuleVersion,
} from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";
import { Pill } from "../common/Pill";
import { SpecExtractPanel } from "./SpecExtractPanel";

const STATUS_OPTIONS = ["draft", "confirmed", "needs_review", "disabled"] as const;
const CATEGORY_LABEL: Record<string, string> = {
  national: "国家标准",
  discipline: "学科通用",
  school: "校级规范",
};

const STATUS_TONE: Record<string, "green" | "amber" | "blue" | "slate"> = {
  confirmed: "green",
  needs_review: "amber",
  disabled: "slate",
  draft: "amber",
};

function valueText(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}

function parseValue(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export function RulePackPanel({
  taskId,
  open,
  onClose,
  onChanged,
}: {
  taskId: string;
  open: boolean;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [pack, setPack] = useState<RulePack | null>(null);
  const [versions, setVersions] = useState<RuleVersion[]>([]);
  const [compare, setCompare] = useState<RuleCompare | null>(null);
  const [versionPick, setVersionPick] = useState({ from: 1, to: 1 });
  const [filter, setFilter] = useState("");
  const [catalog, setCatalog] = useState<RulePackCatalogItem[]>([]);
  const [preset, setPreset] = useState<string>("");
  const [drafts, setDrafts] = useState<Record<string, { value: string; status: string }>>({});
  const [working, setWorking] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  /** overwritePath 为空时全量刷新草稿；保存单条时只覆盖该条，保留其他未保存草稿。 */
  const reload = useCallback(
    async (overwritePath?: string) => {
      try {
        const current = await workbench.rules(taskId);
        setPack(current);
        setDrafts((previous) =>
          Object.fromEntries(
            current.rules.map((rule) => {
              const fresh = { value: valueText(rule.value), status: rule.status };
              const keep =
                overwritePath !== undefined && rule.path !== overwritePath
                  ? previous[rule.path]
                  : undefined;
              return [rule.path, keep ?? fresh];
            }),
          ),
        );
        const list = (await workbench.ruleVersions(current.pack_id)).versions;
        setVersions(list);
        if (list.length > 0) {
          const latest = list[list.length - 1]?.version ?? 1;
          const previous = list.length > 1 ? (list[list.length - 2]?.version ?? latest) : latest;
          setVersionPick({ from: previous, to: latest });
        }
        setCompare(null);
        setError(null);
      } catch (err) {
        setPack(null);
        setDrafts({});
        setError(err instanceof Error ? err.message : String(err));
      }
    },
    [taskId],
  );

  useEffect(() => {
    setCompare(null);
    if (open) void reload();
  }, [open, reload]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    void (async () => {
      try {
        const response = await workbench.rulePacks();
        if (cancelled) return;
        setCatalog(response.packs);
        setPreset((current) => {
          if (current && response.packs.some((item) => item.id === current)) return current;
          return response.packs[0]?.id ?? "";
        });
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : String(err));
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open]);

  async function handleSpecExtracted(result: ExtractRulesFromSpecResult) {
    await reload();
    onChanged();
    setNotice(
      `已从学校规范文档抽取 ${result.extracted_count} 条规则（草稿 v${result.pack.version}），请核对并确认。`,
    );
  }

  const changedRules =
    pack?.rules.filter((rule) => {
      const draft = drafts[rule.path];
      if (!draft) return false;
      return draft.value !== valueText(rule.value) || draft.status !== rule.status;
    }) ?? [];

  async function run(label: string, action: () => Promise<void>) {
    setWorking(label);
    setError(null);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setWorking(null);
    }
  }

  function draftOf(rule: Rule) {
    return drafts[rule.path] ?? { value: valueText(rule.value), status: rule.status };
  }

  function updateDraft(path: string, patch: Partial<{ value: string; status: string }>) {
    setDrafts((current) => ({
      ...current,
      [path]: { ...(current[path] ?? { value: "", status: "confirmed" }), ...patch },
    }));
  }

  async function saveRule(rule: Rule) {
    const draft = draftOf(rule);
    await run(`保存 ${rule.path}`, async () => {
      await workbench.updateRules(taskId, [
        { path: rule.path, value: parseValue(draft.value), status: draft.status },
      ]);
      await reload(rule.path);
      onChanged();
      setNotice(`已保存 ${rule.path}（生成新版本，其他未保存草稿已保留）`);
    });
  }

  async function saveAllRules() {
    if (changedRules.length === 0) return;
    const payload = changedRules.map((rule) => {
      const draft = draftOf(rule);
      return { path: rule.path, value: parseValue(draft.value), status: draft.status };
    });
    await run("保存全部修改", async () => {
      await workbench.updateRules(taskId, payload);
      await reload();
      onChanged();
      setNotice(`已批量保存 ${payload.length} 条修改（生成新版本）`);
    });
  }

  async function applyPreset(packId: string) {
    if (!packId) return;
    setPreset(packId);
    await run(`应用规则包 ${packId}`, async () => {
      await workbench.applySchoolPack(taskId, packId);
      await reload();
      onChanged();
      setNotice("已应用内置规则包（需发起并批准确认后才参与审计）");
    });
  }

  async function confirmPack() {
    if (!pack) return;
    await run("确认规则包", async () => {
      try {
        await workbench.confirmRules(taskId);
        await reload();
        onChanged();
        setNotice("规则包已确认，参与审计与自动修复");
      } catch (err) {
        if (
          err instanceof ApiError &&
          err.status === 409 &&
          err.code === "rule_approval_required"
        ) {
          // 不替用户代签：只发起确认单，由人工在「待确认」里查看摘要后批准。
          await workbench.requestRuleConfirmation(taskId);
          onChanged();
          setNotice(
            "已发起规则包确认，请在右侧「待确认」中核对摘要并批准，再回来点击「确认规则包」。",
          );
          return;
        }
        throw err;
      }
    });
  }

  async function exportPack() {
    if (!pack) return;
    await run("导出", async () => {
      const data = await workbench.exportRulePack(pack.pack_id);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${data.pack_id}-v${data.version}.json`;
      anchor.click();
      URL.revokeObjectURL(url);
    });
  }

  async function importPack(file: File) {
    await run("导入", async () => {
      const parsed = JSON.parse(await file.text()) as { pack?: Record<string, unknown> };
      const payload = (parsed.pack ?? parsed) as Record<string, unknown>;
      await workbench.importRulePack(taskId, payload, "draft");
      await reload();
      onChanged();
      setNotice("已导入为新版本（draft，需要确认后才会参与审计）");
    });
  }

  async function compareVersions(fromVersion: number, toVersion: number) {
    if (!pack) return;
    await run("比较版本", async () => {
      setCompare(null);
      setCompare(await workbench.compareRuleVersions(pack.pack_id, fromVersion, toVersion));
    });
  }

  if (!open) return null;

  const visibleRules = (pack?.rules ?? []).filter((rule) => {
    const needle = filter.trim().toLowerCase();
    if (!needle) return true;
    return `${rule.path} ${rule.source.quote ?? ""}`.toLowerCase().includes(needle);
  });

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4">
      <section className="flex max-h-[88vh] w-[min(1080px,96vw)] flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl">
        <header className="flex flex-wrap items-center gap-2 border-b border-slate-200 px-4 py-3">
          <h2 className="text-sm font-semibold text-slate-900">规则包</h2>
          {pack ? (
            <>
              <Pill tone={STATUS_TONE[pack.status] ?? "slate"}>{pack.status}</Pill>
              <span className="text-xs text-slate-500">
                {pack.school || "未命名"} · v{pack.version} · {pack.rules.length} 条 ·{" "}
                {pack.checksum.slice(0, 12)}
              </span>
            </>
          ) : null}
          <div className="ml-auto flex items-center gap-2">
            <button
              type="button"
              disabled={working !== null}
              onClick={() => void reload()}
              className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              刷新
            </button>
            {changedRules.length > 0 ? (
              <button
                type="button"
                disabled={working !== null}
                onClick={() => void saveAllRules()}
                className="rounded bg-sky-600 px-2 py-1 text-xs font-medium text-white hover:bg-sky-700 disabled:opacity-40"
              >
                保存全部修改（{changedRules.length}）
              </button>
            ) : null}
            <button
              type="button"
              disabled={working !== null || !pack}
              onClick={() => void confirmPack()}
              className="rounded bg-emerald-600 px-2 py-1 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
            >
              确认规则包
            </button>
            <button
              type="button"
              disabled={working !== null || !pack}
              onClick={() => void exportPack()}
              className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              导出
            </button>
            <label className="cursor-pointer rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50">
              导入
              <input
                type="file"
                accept=".json,application/json"
                className="hidden"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = "";
                  if (file) void importPack(file);
                }}
              />
            </label>
            <button
              type="button"
              onClick={onClose}
              className="rounded border border-slate-300 px-2 py-1 text-xs text-slate-700 hover:bg-slate-50"
            >
              关闭
            </button>
          </div>
        </header>

        {error ? (
          <p className="mx-4 mt-2 rounded bg-rose-50 px-2 py-1 text-xs text-rose-700">{error}</p>
        ) : null}
        {notice ? (
          <p className="mx-4 mt-2 rounded bg-emerald-50 px-2 py-1 text-xs text-emerald-700">
            {notice}
          </p>
        ) : null}

        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
          {!pack ? (
            <div className="space-y-4 py-4">
              <div className="text-center">
                <p className="text-sm text-slate-500">
                  该任务还没有规则包：从内置规则包库选择国标 / 工科 / 文科 /
                  校级规范，或从学校规范文档一键抽取草稿。
                </p>
              </div>
              <div className="grid gap-2 md:grid-cols-2">
                {catalog.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    disabled={working !== null}
                    onClick={() => void applyPreset(item.id)}
                    className={`rounded-lg border p-3 text-left transition hover:border-slate-400 hover:bg-slate-50 disabled:opacity-50 ${
                      preset === item.id
                        ? "border-slate-900 bg-slate-50"
                        : "border-slate-200 bg-white"
                    }`}
                  >
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-xs font-semibold text-slate-800">{item.name}</span>
                      <span className="rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                        {CATEGORY_LABEL[item.category] ?? item.category}
                      </span>
                      <span className="ml-auto text-[10px] text-slate-500">
                        {item.rule_count} 条规则
                      </span>
                    </div>
                    <p className="mt-1 text-[11px] leading-5 text-slate-500">{item.description}</p>
                    <p className="mt-1 text-[10px] text-slate-400">
                      {working === `应用规则包 ${item.id}` ? "应用中…" : `点击应用 · ${item.id}`}
                    </p>
                  </button>
                ))}
                {catalog.length === 0 ? (
                  <p className="text-xs text-slate-500">内置规则包目录加载中或暂不可用…</p>
                ) : null}
              </div>
              <SpecExtractPanel taskId={taskId} onExtracted={handleSpecExtracted} />
            </div>
          ) : (
            <>
              <details className="mb-3 rounded-lg border border-slate-200 bg-slate-50/60 p-2">
                <summary className="cursor-pointer text-xs font-medium text-slate-700">
                  从学校格式规范文档重新抽取草稿规则包
                </summary>
                <div className="mt-2">
                  <SpecExtractPanel taskId={taskId} onExtracted={handleSpecExtracted} />
                </div>
              </details>
              <input
                value={filter}
                onChange={(event) => setFilter(event.target.value)}
                placeholder="按规则路径或引文筛选"
                className="mb-2 w-full rounded border border-slate-300 px-2 py-1 text-xs text-slate-700"
              />
              <ul className="divide-y divide-slate-100">
                {visibleRules.map((rule) => {
                  const draft = draftOf(rule);
                  return (
                    <li key={rule.path} className="py-2">
                      <div className="flex flex-wrap items-center gap-2">
                        <Pill tone={STATUS_TONE[rule.status] ?? "slate"}>{rule.status}</Pill>
                        <span className="min-w-0 flex-1 truncate text-xs font-medium text-slate-800">
                          {rule.path}
                        </span>
                        <input
                          value={draft.value}
                          onChange={(event) =>
                            updateDraft(rule.path, { value: event.target.value })
                          }
                          className="w-64 rounded border border-slate-300 px-2 py-1 text-xs"
                        />
                        <select
                          value={draft.status}
                          onChange={(event) =>
                            updateDraft(rule.path, { status: event.target.value })
                          }
                          className="rounded border border-slate-300 px-2 py-1 text-xs"
                        >
                          {STATUS_OPTIONS.map((status) => (
                            <option key={status} value={status}>
                              {status}
                            </option>
                          ))}
                        </select>
                        <button
                          type="button"
                          disabled={working !== null}
                          onClick={() => void saveRule(rule)}
                          className="rounded bg-slate-900 px-2 py-1 text-xs text-white hover:bg-slate-800 disabled:opacity-40"
                        >
                          保存
                        </button>
                      </div>
                      <p className="mt-1 text-[11px] text-slate-500">
                        依据：{rule.source.quote || "无原文引文"}
                        {rule.source.file ? ` · ${rule.source.file}` : ""}
                        {rule.source.page ? ` · 第 ${rule.source.page} 页` : ""}
                      </p>
                    </li>
                  );
                })}
              </ul>

              <div className="mt-4 rounded-lg border border-slate-200 bg-slate-50/60 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-xs font-semibold text-slate-800">版本历史与比较</h3>
                  <span className="text-[11px] text-slate-500">{versions.length} 个版本</span>
                  <div className="ml-auto flex items-center gap-1 text-xs">
                    <select
                      value={versionPick.from}
                      onChange={(event) =>
                        setVersionPick((current) => ({
                          ...current,
                          from: Number(event.target.value),
                        }))
                      }
                      className="rounded border border-slate-300 px-2 py-1"
                    >
                      {versions.map((version) => (
                        <option key={version.version} value={version.version}>
                          v{version.version} · {version.status}
                        </option>
                      ))}
                    </select>
                    <span className="text-slate-400">→</span>
                    <select
                      value={versionPick.to}
                      onChange={(event) =>
                        setVersionPick((current) => ({
                          ...current,
                          to: Number(event.target.value),
                        }))
                      }
                      className="rounded border border-slate-300 px-2 py-1"
                    >
                      {versions.map((version) => (
                        <option key={version.version} value={version.version}>
                          v{version.version} · {version.status}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      disabled={working !== null}
                      onClick={() => void compareVersions(versionPick.from, versionPick.to)}
                      className="rounded border border-slate-300 bg-white px-2 py-1 text-slate-700 hover:bg-slate-100 disabled:opacity-40"
                    >
                      比较
                    </button>
                  </div>
                </div>
                {compare ? (
                  <div className="mt-2 space-y-1 text-[11px] text-slate-700">
                    <p>
                      新增 {compare.diff.added.length} 条
                      {compare.diff.added.length ? `：${compare.diff.added.join("、")}` : ""}
                    </p>
                    <p>
                      删除 {compare.diff.removed.length} 条
                      {compare.diff.removed.length ? `：${compare.diff.removed.join("、")}` : ""}
                    </p>
                    <p>修改 {compare.diff.modified.length} 条</p>
                    {compare.diff.modified.slice(0, 10).map((change) => (
                      <p key={change.path} className="text-slate-500">
                        {change.path}：{valueText(change.old)} → {valueText(change.new)}
                      </p>
                    ))}
                  </div>
                ) : (
                  <p className="mt-1 text-[11px] text-slate-500">选择两个版本查看差异</p>
                )}
              </div>
            </>
          )}
        </div>
      </section>
    </div>
  );
}
