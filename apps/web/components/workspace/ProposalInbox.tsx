"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { ChatPanel } from "@/components/chat/ChatPanel";
import { LocatorChip } from "@/components/common/LocatorChip";
import { Pill } from "@/components/common/Pill";
import { SuggestionPanel } from "@/components/task/SuggestionPanel";
import { SkillsPanel } from "@/components/workspace/SkillsPanel";
import type { ChatController } from "@/hooks/useChat";
import type { LocatorHighlightController } from "@/hooks/useLocatorHighlight";
import type { ProposalsController } from "@/hooks/useProposals";
import type { DrawerTab } from "@/lib/workspace/workspaceStore";
import { useWorkspace } from "@/lib/workspace/workspaceStore";

const TABS: Array<{ key: DrawerTab; label: string }> = [
  { key: "chat", label: "对话 Agent" },
  { key: "suggestions", label: "润色建议" },
  { key: "edits", label: "修改提案" },
  { key: "skills", label: "扩展技能" },
];

export function ProposalInbox({
  chat,
  proposals,
  highlight,
}: {
  chat: ChatController;
  proposals: ProposalsController;
  highlight: LocatorHighlightController;
}) {
  const { state, dispatch } = useWorkspace();
  const chatEndRef = useRef<HTMLDivElement | null>(null);
  const editSignature = state.edits.map((edit) => `${edit.id}:${edit.status}`).join(",");
  const defaultSelectedEdits = useMemo(
    () =>
      state.edits
        .filter((edit) => edit.status === "accepted" || edit.status === "pending")
        .map((edit) => edit.id),
    [state.edits],
  );
  const [editSelection, setEditSelection] = useState<{
    signature: string;
    ids: Set<string>;
  }>(() => ({
    signature: editSignature,
    ids: new Set(defaultSelectedEdits),
  }));
  const selectedEdits =
    editSelection.signature === editSignature ? editSelection.ids : new Set(defaultSelectedEdits);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ block: "end" });
  });

  const activeTab =
    TABS.find((tab) => tab.key === state.drawerTab)?.key ?? ("chat" satisfies DrawerTab);
  const pendingEditCount = useMemo(
    () => state.edits.filter((edit) => edit.status === "pending").length,
    [state.edits],
  );
  const acceptedEditCount = useMemo(
    () => state.edits.filter((edit) => edit.status === "accepted").length,
    [state.edits],
  );

  function toggleEdit(id: string) {
    const next = new Set(selectedEdits);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setEditSelection({ signature: editSignature, ids: next });
  }

  return (
    <aside className="flex h-full min-h-0 flex-col overflow-hidden bg-white">
      <div className="flex items-center justify-between border-b border-slate-200 px-3 py-2">
        <div className="flex flex-wrap gap-1">
          {TABS.map((tab) => (
            <button
              key={tab.key}
              type="button"
              onClick={() => dispatch({ type: "setDrawerTab", tab: tab.key })}
              className={`rounded-md px-2 py-1 text-xs font-medium ${
                activeTab === tab.key
                  ? "bg-slate-900 text-white"
                  : "text-slate-600 hover:bg-slate-100"
              }`}
            >
              {tab.label}
              {tab.key === "suggestions" && state.suggestions.length > 0
                ? `（${state.suggestions.length}）`
                : tab.key === "edits" && state.edits.length > 0
                  ? `（${state.edits.length}）`
                  : ""}
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={() => dispatch({ type: "setDrawerOpen", open: false })}
          className="rounded px-1.5 py-0.5 text-xs text-slate-400 hover:bg-slate-100 hover:text-slate-600"
          title="收起右侧抽屉"
        >
          收起 ✕
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto p-3">
        {activeTab === "chat" ? (
          <ChatPanel
            messages={state.messages}
            chatBusy={state.chatBusy}
            input={state.input}
            chatEndRef={chatEndRef}
            onInputChange={chat.setInput}
            onSend={() => void chat.handleSend()}
            onLocate={highlight.scrollToLocator}
            confirmationFor={chat.confirmationFor}
            onDecide={(message, confirmation, decision) =>
              void chat.handleDecide(message, confirmation, decision)
            }
          />
        ) : null}

        {activeTab === "suggestions" ? (
          <SuggestionPanel
            suggestions={state.suggestions}
            busy={state.busy}
            hint={state.suggestionHint}
            onGenerate={() => void proposals.handleGenerateSuggestions()}
            onDecide={(suggestion, decision) =>
              void proposals.handleDecideSuggestion(suggestion, decision)
            }
            onApply={() => void proposals.handleApplySuggestions()}
            onLocate={highlight.scrollToLocator}
          />
        ) : null}

        {activeTab === "edits" ? (
          <div className="space-y-3 text-xs">
            <div className="rounded-lg bg-slate-50 px-2.5 py-2 text-[11px] leading-5 text-slate-600">
              修改提案由 AI
              在审计/润色过程中产生：先逐条接受或拒绝，再点击下方按钮生成变更集草稿（确认 → 批准 →
              应用）写入副本。 当前待决定 {pendingEditCount} 条，已接受 {acceptedEditCount} 条。
            </div>
            <div className="flex flex-wrap items-center gap-1.5">
              <button
                type="button"
                disabled={state.edits.length === 0}
                onClick={() =>
                  setEditSelection({
                    signature: editSignature,
                    ids: new Set(
                      state.edits
                        .filter((edit) => edit.status !== "rejected")
                        .map((edit) => edit.id),
                    ),
                  })
                }
                className="rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-40"
              >
                全选未拒绝
              </button>
              <button
                type="button"
                disabled={selectedEdits.size === 0 || state.changesetBusy}
                onClick={() => void proposals.startEditChangeset(Array.from(selectedEdits))}
                className="rounded bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white hover:bg-slate-800 disabled:opacity-40"
              >
                用所选生成 ChangeSet 并提交确认
              </button>
            </div>
            {state.edits.length === 0 ? (
              <p className="text-[11px] text-slate-400">
                暂无修改提案。可在对话中让 Agent 检查/润色论文，或先运行体检。
              </p>
            ) : (
              <ul className="space-y-2">
                {state.edits.map((edit) => (
                  <li key={edit.id} className="rounded-lg border border-slate-200 px-2.5 py-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={selectedEdits.has(edit.id)}
                        disabled={edit.status === "rejected"}
                        onChange={() => toggleEdit(edit.id)}
                      />
                      <Pill
                        tone={
                          edit.status === "accepted" || edit.status === "applied"
                            ? "green"
                            : edit.status === "rejected"
                              ? "red"
                              : edit.status === "pending"
                                ? "amber"
                                : "slate"
                        }
                      >
                        {edit.status}
                      </Pill>
                      <span className="text-[11px] text-slate-500">{edit.operation}</span>
                      <LocatorChip locator={edit.locator} onLocate={highlight.scrollToLocator} />
                    </div>
                    <div className="mt-1.5 grid gap-1 text-[11px] leading-5">
                      <p className="rounded bg-rose-50 px-2 py-1 text-rose-800">
                        原文：{edit.original}
                      </p>
                      <p className="rounded bg-emerald-50 px-2 py-1 text-emerald-800">
                        建议：{edit.suggested}
                      </p>
                    </div>
                    {edit.reason ? (
                      <p className="mt-1 text-[11px] text-slate-500">{edit.reason}</p>
                    ) : null}
                    {edit.status === "pending" ? (
                      <div className="mt-1.5 flex gap-1.5">
                        <button
                          type="button"
                          disabled={state.busyEditId === edit.id}
                          onClick={() => void proposals.handleDecideEdit(edit, "accepted")}
                          className="rounded bg-emerald-600 px-2 py-0.5 text-[11px] text-white hover:bg-emerald-700 disabled:opacity-50"
                        >
                          接受
                        </button>
                        <button
                          type="button"
                          disabled={state.busyEditId === edit.id}
                          onClick={() => void proposals.handleDecideEdit(edit, "rejected")}
                          className="rounded border border-slate-300 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-50 disabled:opacity-50"
                        >
                          拒绝
                        </button>
                      </div>
                    ) : null}
                  </li>
                ))}
              </ul>
            )}
            {state.suggestions.length > 0 ? (
              <p className="text-[11px] text-slate-400">
                提示：{state.suggestions.length} 条润色建议的状态可在相邻「润色建议」Tab
                查看，并在那里应用为 rewrite ChangeSet。
              </p>
            ) : null}
          </div>
        ) : null}

        {activeTab === "skills" ? (
          <SkillsPanel taskId={state.task?.task.id ?? ""} highlight={highlight} />
        ) : null}
      </div>
    </aside>
  );
}
