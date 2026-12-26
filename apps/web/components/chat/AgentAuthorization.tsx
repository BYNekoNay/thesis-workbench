import type { Confirmation } from "@/lib/types";

export function AgentAuthorization({
  confirmation,
  busy,
  onDecide,
}: {
  confirmation: Confirmation;
  busy: boolean;
  onDecide: (decision: "approved" | "rejected") => void;
}) {
  const payload = (confirmation.payload ?? {}) as Record<string, unknown>;
  return (
    <div className="mt-3 rounded-lg border border-amber-300 bg-amber-50 p-3">
      <p className="text-xs font-medium text-amber-900">这一步需要你授权</p>
      <p className="mt-1 text-xs leading-5 text-amber-800">{confirmation.summary}</p>
      <ul className="mt-2 space-y-0.5 text-[11px] text-amber-800">
        {confirmation.items.map((item, index) => (
          // biome-ignore lint/suspicious/noArrayIndexKey: 列表项可能缺少稳定 id，位置作兜底
          <li key={`${String(item.label ?? item.id ?? "item")}-${index}`}>
            {String(item.label ?? "")}：{String(item.detail ?? "")}
          </li>
        ))}
      </ul>
      {payload.destination ? (
        <p className="mt-2 text-[11px] text-amber-700">发送目的地：{String(payload.destination)}</p>
      ) : null}
      <div className="mt-2 flex gap-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide("approved")}
          className="rounded bg-amber-700 px-3 py-1.5 text-xs font-medium text-white hover:bg-amber-800 disabled:opacity-50"
        >
          授权并继续
        </button>
        <button
          type="button"
          disabled={busy}
          onClick={() => onDecide("rejected")}
          className="rounded border border-amber-300 bg-white px-3 py-1.5 text-xs text-amber-800 hover:bg-amber-100 disabled:opacity-50"
        >
          拒绝
        </button>
      </div>
    </div>
  );
}
