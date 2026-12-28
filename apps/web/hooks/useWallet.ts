"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import type { RedeemOut, WalletOut, WalletTransactionsOut } from "@/lib/types";
import { ApiError, workbench } from "@/lib/workbench";

export function walletErrorText(err: unknown): string {
  if (err instanceof ApiError) {
    const code = err.code ?? "";
    if (code === "invalid_redemption_code") return "兑换码无效、已失效或不存在";
    if (code === "redemption_code_expired") return "兑换码已过期";
    if (code === "redemption_code_exhausted") return "兑换码已被用完";
    if (code === "rate_limit_exceeded" || err.status === 429) {
      return "操作过于频繁，请稍后重试";
    }
    if (err.status === 401 || code === "authentication_required") {
      return "请先登录后再兑换额度";
    }
    return code ? `${err.message}（${code}）` : err.message;
  }
  return err instanceof Error ? err.message : String(err);
}

export type WalletController = {
  wallet: WalletOut | null;
  transactions: WalletTransactionsOut | null;
  loading: boolean;
  error: string | null;
  redeeming: boolean;
  redeemMessage: string | null;
  redeemError: string | null;
  refresh: () => Promise<void>;
  redeemCode: (code: string) => Promise<RedeemOut | null>;
};

export type UseWalletOptions = {
  initialWallet?: WalletOut | null;
  initialTransactions?: WalletTransactionsOut | null;
  initialRedeemMessage?: string | null;
  initialRedeemError?: string | null;
  autoLoad?: boolean;
  onRedeemed?: (result: RedeemOut) => void | Promise<void>;
};

export function useWallet(options: UseWalletOptions = {}): WalletController {
  const [wallet, setWallet] = useState<WalletOut | null>(options.initialWallet ?? null);
  const [transactions, setTransactions] = useState<WalletTransactionsOut | null>(
    options.initialTransactions ?? null,
  );
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [redeeming, setRedeeming] = useState(false);
  const [redeemMessage, setRedeemMessage] = useState<string | null>(
    options.initialRedeemMessage ?? null,
  );
  const [redeemError, setRedeemError] = useState<string | null>(options.initialRedeemError ?? null);
  const autoLoad = options.autoLoad !== false;
  const onRedeemed = options.onRedeemed;
  const onRedeemedRef = useRef(onRedeemed);
  onRedeemedRef.current = onRedeemed;
  const seqRef = useRef(0);

  const refresh = useCallback(async () => {
    const seq = ++seqRef.current;
    setLoading(true);
    setError(null);
    try {
      const [walletData, txData] = await Promise.all([
        workbench.wallet(),
        workbench.walletTransactions(20, 0),
      ]);
      if (seq !== seqRef.current) return;
      setWallet(walletData);
      setTransactions(txData);
    } catch (err) {
      if (seq !== seqRef.current) return;
      setError(walletErrorText(err));
    } finally {
      if (seq === seqRef.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (autoLoad) void refresh();
    return () => {
      seqRef.current += 1;
    };
  }, [autoLoad, refresh]);

  const redeemCode = useCallback(
    async (rawCode: string): Promise<RedeemOut | null> => {
      const code = rawCode.trim();
      if (!code) {
        setRedeemError("请输入兑换码");
        setRedeemMessage(null);
        return null;
      }
      setRedeeming(true);
      setRedeemError(null);
      setRedeemMessage(null);
      try {
        const result = await workbench.redeemWallet(code);
        // 先刷新钱包余额与流水，再通知账单/Token 看板刷新缓存，保证数字一致。
        await refresh();
        setRedeemMessage(`已到账 +${result.granted_tokens} Token`);
        await onRedeemedRef.current?.(result);
        return result;
      } catch (err) {
        setRedeemError(walletErrorText(err));
        return null;
      } finally {
        setRedeeming(false);
      }
    },
    [refresh],
  );

  return {
    wallet,
    transactions,
    loading,
    error,
    redeeming,
    redeemMessage,
    redeemError,
    refresh,
    redeemCode,
  };
}
