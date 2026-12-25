import type { ChatMessage, Confirmation } from "@/lib/types";
import { MarkdownText } from "../common/MarkdownText";
import { AgentAuthorization } from "./AgentAuthorization";
import { ToolTraceChips } from "./ToolTraceChips";

export function ChatBubble({
  message,
  confirmation,
  busy,
  onDecide,
  onLocate,
}: {
  message: ChatMessage;
  confirmation?: Confirmation | null;
  busy: boolean;
  onDecide: (decision: "approved" | "rejected") => void;
  onLocate?: (locator: string) => void;
}) {
  if (message.role === "system") {
    return (
      <p className="mx-auto rounded-full bg-slate-100 px-3 py-1 text-xs text-slate-500">
        {message.content}
      </p>
    );
  }

  const isUser = message.role === "user";
  if (isUser) {
    return (
      <div className="flex justify-end">
        <div className="max-w-[85%] whitespace-pre-wrap rounded-2xl rounded-br-sm bg-slate-900 px-4 py-2 text-sm leading-6 text-white">
          {message.content}
        </div>
      </div>
    );
  }

  return (
    <div className="flex justify-start">
      <div className="max-w-full rounded-2xl rounded-bl-sm border border-slate-200 bg-white px-4 py-3 text-sm text-slate-800 shadow-sm">
        <MarkdownText content={message.content} onLocate={onLocate} />
        {message.tool_traces && message.tool_traces.length > 0 ? (
          <ToolTraceChips traces={message.tool_traces} />
        ) : null}
        {confirmation ? (
          <AgentAuthorization confirmation={confirmation} busy={busy} onDecide={onDecide} />
        ) : null}
      </div>
    </div>
  );
}
