"use client";

import { useEffect, useMemo, useState } from "react";
import { type DraftConflict, type DraftController, useDraft } from "@/hooks/useDraft";
import type { TaskLoaderController } from "@/hooks/useTaskLoader";
import type { DraftAiAssistMode, DraftSection_Output } from "@/lib/types";
import type { DraftDocument } from "@/lib/workspace/draftController";
import { adoptAiAssistRevision } from "@/lib/workspace/draftTree";
import { useWorkspace } from "@/lib/workspace/workspaceStore";
import { DraftAiAssistModal } from "./draft/DraftAiAssistModal";
import { DraftBlockEditor } from "./draft/DraftBlockEditor";
import { DraftComplianceSidebar } from "./draft/DraftComplianceSidebar";
import { DraftOutlineTree } from "./draft/DraftOutlineTree";

type DraftSection = DraftSection_Output;

type WriteThesisViewProps = {
  controller: Pick<
    DraftController,
    "draft" | "missing" | "loading" | "busy" | "error" | "noRulePack" | "conflict" | "preview"
  >;
  localDoc: DraftDocument | null;
  selected: string;
  dirty: boolean;
  onSelect: (key: string) => void;
  onScaffold: () => void;
  onSave: () => void;
  onCompile: () => void;
  onPreviewAudit: () => void;
  onRefreshDraft: () => void;
  onGoRules: () => void;
  onChange: (updater: (doc: DraftDocument) => DraftDocument) => void;
};

type AssistRequest = {
  section: DraftSection;
  blockIndex: number;
  text: string;
  mode: DraftAiAssistMode;
};

export function StepWriteThesisView({
  controller,
  localDoc,
  selected,
  dirty,
  onSelect,
  onScaffold,
  onSave,
  onCompile,
  onPreviewAudit,
  onRefreshDraft,
  onGoRules,
  onChange,
}: WriteThesisViewProps) {
  const draft = controller.draft;
  const busy = controller.busy;
  const conflict: DraftConflict | null = controller.conflict;
  const showEmpty = !localDoc && (controller.missing || (!controller.loading && !controller.draft));
  const [assistRequest, setAssistRequest] = useState<AssistRequest | null>(null);
  const sectionIds = useMemo(() => {
    const ids = new Set<string>();
    const walk = (items: DraftSection[]) => {
      for (const item of items) {
        if (item.id) ids.add(item.id);
        walk(item.children ?? []);
      }
    };
    walk(localDoc?.sections ?? []);
    return ids;
  }, [localDoc]);

  useEffect(() => {
    if (!selected.startsWith("section:")) return;
    const id = selected.slice("section:".length);
    if (!sectionIds.has(id)) onSelect("meta");
  }, [onSelect, sectionIds, selected]);

  useEffect(() => {
    if (!localDoc) setAssistRequest(null);
  }, [localDoc]);

  const sectionTitle = assistRequest?.section.title ?? null;

  return (
    <div className="space-y-4">
      <section className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-slate-900">2. 写论文</h2>
            <p className="mt-1 text-xs leading-5 text-slate-600">
              在线编辑结构化论文草稿：封面元信息、中英文摘要、1~3
              级章节树、三线表/图题/公式块、参考文献与致谢；编译后按规则包生成标准 Word。
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <span
              data-testid="draft-version"
              className="rounded-full bg-slate-100 px-2 py-1 font-mono text-[11px] text-slate-600"
            >
              v{draft?.version ?? "—"}
            </span>
            <span data-testid="draft-save-status" className="text-[11px] text-slate-500">
              {dirty ? "有未保存修改" : draft ? "已保存" : "未保存"}
            </span>
            <span data-testid="draft-autosave-hint" className="text-[10px] text-slate-400">
              {conflict ? "自动保存已暂停" : "停顿 2 秒自动保存/体检"}
            </span>
            <button
              type="button"
              data-testid="save-draft"
              disabled={!localDoc || busy !== null}
              onClick={onSave}
              className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              {busy === "save" ? "保存中…" : "保存草稿"}
            </button>
            <button
              type="button"
              data-testid="compile-draft"
              disabled={!localDoc || busy !== null}
              onClick={onCompile}
              className="rounded bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
            >
              {busy === "compile" ? "编译中…" : "一键生成标准 Word 并进入审阅"}
            </button>
          </div>
        </div>
        {draft?.compiled_artifact_id ? (
          <p className="mt-2 rounded bg-emerald-50 px-2.5 py-1.5 text-[11px] text-emerald-800">
            已编译为论文原稿（Artifact {draft.compiled_artifact_id}），可到审阅步骤继续体检与修复。
          </p>
        ) : null}
      </section>

      {controller.noRulePack ? (
        <div
          role="alert"
          data-testid="write-no-rule-pack"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2.5 text-xs text-amber-900"
        >
          <span>任务尚未选择规则包（409 no_rule_pack）：请先返回第 1 步选择并确认学校规范。</span>
          <button
            type="button"
            onClick={onGoRules}
            className="rounded bg-amber-600 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-amber-700"
          >
            返回第 1 步选择规范
          </button>
        </div>
      ) : null}

      {conflict ? (
        <div
          role="alert"
          data-testid="draft-conflict"
          className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-rose-300 bg-rose-50 px-3 py-2.5 text-xs text-rose-800"
        >
          <span>
            草稿已被其他编辑更新（409 draft_version_conflict）：当前最新版本为 v
            {conflict.currentVersion ?? draft?.version ?? "—"}，自动保存已暂停，系统不会静默覆盖。
          </span>
          <button
            type="button"
            data-testid="refresh-draft"
            onClick={onRefreshDraft}
            className="rounded bg-rose-700 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-rose-600"
          >
            刷新最新版本
          </button>
        </div>
      ) : null}

      {controller.error && !controller.noRulePack && !conflict ? (
        <div
          role="alert"
          data-testid="write-error"
          className="rounded-xl border border-rose-200 bg-rose-50 px-3 py-2 text-xs leading-5 text-rose-800"
        >
          {controller.error}
        </div>
      ) : null}

      {showEmpty ? (
        <section
          data-testid="write-empty-state"
          className="rounded-xl border border-dashed border-slate-300 bg-white p-10 text-center"
        >
          <h3 className="text-sm font-semibold text-slate-800">还没有结构化论文草稿</h3>
          <p className="mx-auto mt-2 max-w-md text-xs leading-5 text-slate-500">
            你可以按当前规则包一键生成合规论文骨架，再在左侧大纲与中间编辑区逐章完善；也可以继续使用顶部上传已有
            Word 论文。
          </p>
          <button
            type="button"
            data-testid="scaffold-draft"
            disabled={busy !== null}
            onClick={onScaffold}
            className="mt-3 rounded-lg bg-slate-900 px-4 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
          >
            {busy === "scaffold" ? "生成中…" : "按当前规范生成论文骨架"}
          </button>
        </section>
      ) : null}

      {localDoc ? (
        <div
          data-testid="write-thesis-layout"
          className="grid gap-4 lg:grid-cols-[230px_minmax(0,1fr)_300px]"
        >
          <DraftOutlineTree
            doc={localDoc}
            selected={selected}
            onSelect={onSelect}
            onChange={onChange}
          />
          <section className="min-w-0 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
            <DraftBlockEditor
              doc={localDoc}
              selected={selected}
              onChange={onChange}
              onOpenAiAssist={(request) => setAssistRequest(request)}
            />
          </section>
          <DraftComplianceSidebar
            preview={controller.preview}
            busy={busy}
            onPreviewAudit={onPreviewAudit}
          />
        </div>
      ) : null}

      {assistRequest && localDoc ? (
        <DraftAiAssistModal
          key={`${assistRequest.section.id ?? "section"}-${assistRequest.blockIndex}-${assistRequest.mode}`}
          open
          taskId={draft?.task_id ?? null}
          originalText={assistRequest.text}
          sectionTitle={sectionTitle}
          initialMode={assistRequest.mode}
          onAdopt={(revisedText) => {
            const sectionId = assistRequest.section.id ?? "";
            onChange((prev) =>
              adoptAiAssistRevision(prev, sectionId, assistRequest.blockIndex, revisedText),
            );
            setAssistRequest(null);
          }}
          onDiscard={() => setAssistRequest(null)}
        />
      ) : null}
    </div>
  );
}

export function StepWriteThesis({ loader }: { loader: TaskLoaderController }) {
  const { state, dispatch } = useWorkspace();
  const taskId = state.task?.task.id ?? null;
  const controller = useDraft(taskId, {
    onCompiled: async (out) => {
      if (taskId) await loader.loadTask(taskId);
      dispatch({
        type: "patch",
        patch: {
          notice: `论文已编译为 ${out.filename}（${out.paragraph_count} 段，v${out.version}），已进入审阅修复。`,
        },
      });
      dispatch({ type: "setStep", step: "audit" });
    },
  });
  const [selected, setSelected] = useState("meta");

  const handleSave = async () => {
    await controller.saveDraft();
  };

  const handleCompile = async () => {
    if (!controller.localDocument) return;
    if (controller.dirty) {
      const saved = await controller.saveDraft();
      if (!saved) return;
    }
    await controller.compileDraft();
  };

  const handleRefreshDraft = async () => {
    const latest = await controller.loadDraft();
    if (latest) setSelected("meta");
  };

  return (
    <StepWriteThesisView
      controller={controller}
      localDoc={controller.localDocument}
      selected={selected}
      dirty={controller.dirty}
      onSelect={setSelected}
      onScaffold={() => {
        setSelected("meta");
        void controller.scaffoldDraft({});
      }}
      onSave={() => void handleSave()}
      onCompile={() => void handleCompile()}
      onPreviewAudit={() => void controller.previewAudit()}
      onRefreshDraft={() => void handleRefreshDraft()}
      onGoRules={() => dispatch({ type: "setStep", step: "rules" })}
      onChange={controller.updateDocument}
    />
  );
}
