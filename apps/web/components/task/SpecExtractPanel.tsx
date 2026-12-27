"use client";

import { useEffect, useMemo, useState } from "react";
import type { Artifact, ExtractRulesFromSpecResult } from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";
import { countHiddenThesisSpecs, pickSpecArtifacts } from "@/lib/workspace/specArtifacts";

function valueText(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value);
}

/**
 * 学校格式规范文档 → 草稿规则包入口。
 * 支持粘贴纯文本，或选择已上传 / 现场上传的 .docx / .pdf 规范文档；
 * 抽取结果展示命中数与逐条原文证据，供用户确认后走规则包确认门禁。
 */
export function SpecExtractPanel({
  taskId,
  artifacts,
  onExtracted,
}: {
  taskId: string;
  artifacts?: Artifact[];
  onExtracted?: (result: ExtractRulesFromSpecResult) => void | Promise<void>;
}) {
  const [mode, setMode] = useState<"text" | "artifact">("text");
  const [specText, setSpecText] = useState("");
  const [localArtifacts, setLocalArtifacts] = useState<Artifact[]>(artifacts ?? []);
  const [artifactId, setArtifactId] = useState("");
  const [useLlm, setUseLlm] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<ExtractRulesFromSpecResult | null>(null);

  useEffect(() => {
    setLocalArtifacts(artifacts ?? []);
  }, [artifacts]);

  useEffect(() => {
    if (artifacts) return;
    let cancelled = false;
    void (async () => {
      try {
        const detail = await workbench.task(taskId);
        if (!cancelled) setLocalArtifacts(detail.artifacts);
      } catch {
        // 规范文档列表加载失败不阻塞粘贴文本入口。
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [artifacts, taskId]);

  const specArtifacts = useMemo(() => pickSpecArtifacts(localArtifacts), [localArtifacts]);
  const hiddenThesisCount = useMemo(() => countHiddenThesisSpecs(localArtifacts), [localArtifacts]);

  useEffect(() => {
    if (specArtifacts.length === 0) {
      if (artifactId) setArtifactId("");
      return;
    }
    if (!specArtifacts.some((item) => item.id === artifactId)) {
      // 优先选中 guideline 规范文档，避免把论文源稿误当格式规范。
      setArtifactId(specArtifacts[0]?.id ?? "");
    }
  }, [artifactId, specArtifacts]);

  async function uploadSpec(file: File) {
    setBusy("上传规范文档");
    setError(null);
    try {
      const uploaded = await workbench.upload(taskId, file, "guideline");
      setLocalArtifacts((current) => [...current, uploaded]);
      setArtifactId(uploaded.id);
      setMode("artifact");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  }

  async function extract() {
    setError(null);
    if (mode === "text" && !specText.trim()) {
      setError("请先粘贴学校格式规范文本（如《XX大学本科毕业论文格式规范》）");
      return;
    }
    if (mode === "artifact" && !artifactId) {
      setError("请先选择或上传一份已上传的规范文档（.docx / .pdf）");
      return;
    }
    setBusy("抽取规则包");
    try {
      const response = await workbench.extractRulesFromSpec(
        taskId,
        mode === "text"
          ? { spec_text: specText, use_llm: useLlm }
          : { spec_artifact_id: artifactId, use_llm: useLlm },
      );
      setResult(response);
      await onExtracted?.(response);
    } catch (err) {
      if (err instanceof ApiError && Array.isArray(err.details.unresolved_clauses)) {
        const clauses = err.details.unresolved_clauses.map((item) => String(item)).join("；");
        setError(`${err.message}${clauses ? `（未识别条款：${clauses}）` : ""}`);
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setBusy(null);
    }
  }

  return (
    <div
      className="rounded-lg border border-slate-200 bg-slate-50/60 p-3"
      data-testid="spec-extract-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 className="text-xs font-semibold text-slate-800">从学校格式规范文档自动抽取规则包</h3>
          <p className="mt-0.5 text-[11px] leading-5 text-slate-500">
            确定性解析本地可用；每条命中附原文证据与置信度，生成 draft 后需确认才会参与体检。
          </p>
        </div>
        <div className="flex rounded-lg border border-slate-300 bg-white p-0.5 text-[11px]">
          <button
            type="button"
            onClick={() => setMode("text")}
            className={`rounded px-2 py-1 ${mode === "text" ? "bg-slate-900 text-white" : "text-slate-600"}`}
          >
            粘贴规范文本
          </button>
          <button
            type="button"
            onClick={() => setMode("artifact")}
            className={`rounded px-2 py-1 ${mode === "artifact" ? "bg-slate-900 text-white" : "text-slate-600"}`}
          >
            选择规范文档
          </button>
        </div>
      </div>

      {mode === "text" ? (
        <textarea
          aria-label="学校格式规范文本"
          value={specText}
          onChange={(event) => setSpecText(event.target.value)}
          rows={5}
          placeholder="粘贴规范正文，例如：正文小四号宋体，行距20磅，首行缩进2字符；一级标题三号黑体居中；表题置于表格上方……"
          className="mt-2 w-full rounded-lg border border-slate-300 bg-white px-2.5 py-2 text-xs leading-5 text-slate-700"
        />
      ) : (
        <div className="mt-2 space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="选择已上传的规范文档"
              value={artifactId}
              onChange={(event) => setArtifactId(event.target.value)}
              className="min-w-0 flex-1 rounded border border-slate-300 bg-white px-2 py-1.5 text-xs text-slate-700"
            >
              <option value="">选择已上传的规范文档…</option>
              {specArtifacts.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.filename ?? item.name}（{item.role ?? "文档"}）
                </option>
              ))}
            </select>
            <label className="cursor-pointer rounded border border-slate-300 bg-white px-2.5 py-1.5 text-xs text-slate-700 hover:bg-slate-50">
              {busy === "上传规范文档" ? "上传中…" : "上传新规范文档"}
              <input
                type="file"
                accept=".docx,.pdf"
                className="hidden"
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = "";
                  if (file) void uploadSpec(file);
                }}
              />
            </label>
          </div>
          <p className="text-[11px] text-slate-500">
            支持 .docx / .pdf；优先展示 guideline 规范文档
            {hiddenThesisCount > 0
              ? `，已自动隐藏 ${hiddenThesisCount} 份 thesis 论文源稿以避免误选`
              : ""}
            ；上传后会登记到当前任务的 guideline 产物中。
          </p>
        </div>
      )}

      <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
        <label className="flex items-center gap-1.5 text-[11px] text-slate-600">
          <input
            type="checkbox"
            checked={useLlm}
            onChange={(event) => setUseLlm(event.target.checked)}
          />
          可选 LLM 增强（经模型网关且需 allow_external 授权，未授权自动降级为本地解析）
        </label>
        <button
          type="button"
          disabled={busy !== null}
          onClick={() => void extract()}
          className="rounded bg-slate-900 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
        >
          {busy === "抽取规则包" ? "抽取中…" : "一键生成草稿规则包"}
        </button>
      </div>

      {error ? (
        <p className="mt-2 rounded border border-rose-200 bg-rose-50 px-2 py-1 text-[11px] leading-5 text-rose-700">
          {error}
        </p>
      ) : null}

      {result ? (
        <div className="mt-3 space-y-2 rounded-lg border border-emerald-200 bg-white p-2.5 text-[11px]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-emerald-800">
              已命中 {result.extracted_count} 条规则（草稿 v{result.pack.version}）
            </span>
            <span className="rounded-full bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
              {result.used_llm ? "确定性解析 + LLM 增强" : "本地确定性解析"}
            </span>
            <span className="text-slate-500">请到规则包面板核对并确认后参与体检</span>
          </div>
          {result.warnings.length > 0 ? (
            <p className="rounded bg-amber-50 px-2 py-1 leading-5 text-amber-800">
              提示：{result.warnings.join("；")}
            </p>
          ) : null}
          {result.unresolved_clauses.length > 0 ? (
            <div className="rounded bg-amber-50 px-2 py-1 leading-5 text-amber-800">
              <p className="font-medium">未自动建规则的条款（请人工核对）：</p>
              <ul className="mt-1 list-disc space-y-0.5 pl-4">
                {result.unresolved_clauses.slice(0, 8).map((clause) => (
                  <li key={clause}>{clause}</li>
                ))}
              </ul>
            </div>
          ) : null}
          <div className="max-h-56 overflow-y-auto rounded border border-slate-200">
            <table className="w-full table-fixed text-left text-[10px]">
              <thead className="bg-slate-50 text-slate-500">
                <tr>
                  <th className="w-[32%] px-2 py-1 font-medium">规则路径 / 取值</th>
                  <th className="w-[52%] px-2 py-1 font-medium">原文证据</th>
                  <th className="w-[16%] px-2 py-1 font-medium">置信度</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {result.evidence.map((item) => (
                  <tr key={item.path}>
                    <td className="px-2 py-1 align-top">
                      <p className="truncate font-mono text-slate-700">{item.path}</p>
                      <p className="truncate text-slate-500">{valueText(item.value)}</p>
                    </td>
                    <td className="px-2 py-1 align-top leading-4 text-slate-600">
                      {item.evidence}
                      {item.page ? `（第 ${item.page} 页）` : ""}
                    </td>
                    <td className="px-2 py-1 align-top text-slate-600">
                      {Math.round(item.confidence * 100)}%
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : null}
    </div>
  );
}
