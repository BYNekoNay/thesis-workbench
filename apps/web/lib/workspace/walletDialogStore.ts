/** 钱包充值面板状态机与全局打开意图（供 402 quota_exceeded 引导使用）。 */

export type WalletDialogReason = "manual" | "quota_exceeded";

export type WalletDialogState = {
  open: boolean;
  focusRedeem: boolean;
  reason: WalletDialogReason | null;
};

export type WalletDialogIntent = {
  focusRedeem: boolean;
  reason: WalletDialogReason;
};

export type WalletDialogAction =
  | { type: "toggle" }
  | { type: "open"; focusRedeem?: boolean; reason?: WalletDialogReason }
  | { type: "close" };

export const initialWalletDialogState: WalletDialogState = {
  open: false,
  focusRedeem: false,
  reason: null,
};

export function walletDialogReducer(
  state: WalletDialogState,
  action: WalletDialogAction,
): WalletDialogState {
  if (action.type === "toggle") {
    return {
      ...state,
      open: !state.open,
      focusRedeem: false,
      reason: state.open ? null : "manual",
    };
  }
  if (action.type === "close") return { ...state, open: false, focusRedeem: false, reason: null };
  return {
    open: true,
    focusRedeem: Boolean(action.focusRedeem),
    reason: action.reason ?? "manual",
  };
}

/** 将 402/quota_exceeded 错误映射为“打开充值面板并聚焦兑换码输入框”的动作。 */
export function quotaWalletAction(error: unknown): WalletDialogAction | null {
  if (!error || typeof error !== "object") return null;
  const candidate = error as { status?: number; code?: string | null; statusCode?: number };
  const status = candidate.status ?? candidate.statusCode;
  const code = candidate.code ?? null;
  if (status === 402 || code === "quota_exceeded") {
    return { type: "open", focusRedeem: true, reason: "quota_exceeded" };
  }
  return null;
}

type WalletDialogListener = (intent: WalletDialogIntent) => void;
const listeners = new Set<WalletDialogListener>();

export function subscribeWalletDialog(listener: WalletDialogListener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function openWalletDialog(detail: Partial<WalletDialogIntent> = {}): void {
  const intent: WalletDialogIntent = {
    focusRedeem: detail.focusRedeem ?? true,
    reason: detail.reason ?? "manual",
  };
  for (const listener of listeners) listener(intent);
}
