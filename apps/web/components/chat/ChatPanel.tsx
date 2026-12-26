import type { RefObject } from "react";
import type { ChatMessage, Confirmation } from "@/lib/types";
import { ChatBubble } from "./ChatBubble";

const EXAMPLE_PROMPTS = [
  "这篇论文结构怎么样？",
  "格式上有什么问题？只说要紧的",
  "帮我把摘要润色一下",
];

export function ChatPanel({
  messages,
  chatBusy,
  input,
  chatEndRef,
  onInputChange,
  onSend,
  onLocate,
  confirmationFor,
  onDecide,
}: {
  messages: ChatMessage[];
  chatBusy: boolean;
  input: string;
  chatEndRef: RefObject<HTMLDivElement | null>;
  onInputChange: (val: string) => void;
  onSend: () => void;
  onLocate: (locator: string) => void;
  confirmationFor: (message: ChatMessage) => Confirmation | null;
  onDecide: (
    message: ChatMessage,
    confirmation: Confirmation,
    decision: "approved" | "rejected",
  ) => void;
}) {
  return (
    <section className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-xl border border-slate-200 bg-slate-50/40 shadow-sm">
      <div className="flex items-center justify-between border-b border-slate-200 bg-white px-3 py-2.5">
        <h2 className="text-sm font-semibold text-slate-900">对话</h2>
        <span className="text-[11px] text-slate-500">{messages.length} 条</span>
      </div>
      <div className="flex-1 space-y-3 overflow-y-auto px-3 py-3">
        {messages.length === 0 ? (
          <div className="rounded-lg border border-dashed border-slate-300 bg-white p-3 text-center">
            <p className="text-xs text-slate-600">直接提问，AI 会自己调用工具查证。</p>
            <div className="mt-2 flex flex-col gap-1.5">
              {EXAMPLE_PROMPTS.map((example) => (
                <button
                  key={example}
                  type="button"
                  onClick={() => onInputChange(example)}
                  className="rounded-full border border-slate-300 bg-white px-2.5 py-1 text-[11px] text-slate-600 hover:bg-slate-50"
                >
                  {example}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((message) => {
            const conf = confirmationFor(message);
            return (
              <ChatBubble
                key={message.id}
                message={message}
                confirmation={conf}
                busy={chatBusy}
                onLocate={onLocate}
                onDecide={(decision) => {
                  if (conf) onDecide(message, conf, decision);
                }}
              />
            );
          })
        )}
        {chatBusy ? (
          <p className="mx-auto w-fit rounded-full bg-slate-200 px-2.5 py-1 text-[11px] text-slate-600">
            AI 正在思考或调用工具…
          </p>
        ) : null}
        <div ref={chatEndRef} />
      </div>
      <div className="border-t border-slate-200 bg-white p-2.5">
        <textarea
          value={input}
          onChange={(event) => onInputChange(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.shiftKey) return;
            // 中文输入法组合态按 Enter 是上屏候选词，不能当作发送。
            if (event.nativeEvent.isComposing || event.keyCode === 229) return;
            event.preventDefault();
            if (!chatBusy && input.trim()) onSend();
          }}
          rows={2}
          placeholder="问点什么…（Enter 发送，Shift+Enter 换行）"
          className="block w-full resize-none rounded-lg border border-slate-300 px-2.5 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-slate-300"
        />
        <div className="mt-1.5 flex items-center justify-between">
          <span className="text-[10px] text-slate-400">外发或写文件会先请你授权</span>
          <button
            type="button"
            disabled={chatBusy || !input.trim()}
            onClick={onSend}
            className="rounded-lg bg-slate-900 px-3 py-1 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-40"
          >
            发送
          </button>
        </div>
      </div>
    </section>
  );
}
