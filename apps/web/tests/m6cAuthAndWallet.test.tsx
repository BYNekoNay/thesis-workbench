import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { AuthDialog } from "../components/common/AuthDialog";
import { UsageSummaryDialog } from "../components/common/UsageSummaryDialog";
import type { MeOut, UsageSummaryOut, WalletOut, WalletTransactionsOut } from "../lib/types";
import { ApiError } from "../lib/workbench";
import {
  initialWalletDialogState,
  openWalletDialog,
  quotaWalletAction,
  subscribeWalletDialog,
  walletDialogReducer,
} from "../lib/workspace/walletDialogStore";

const localMe: MeOut = {
  id: "local-user",
  username: "local-user",
  email: null,
  role: "user",
  is_active: true,
  auth_mode: "local",
};

const onlineMe: MeOut = {
  id: "u-1",
  username: "alice",
  email: "alice@example.com",
  role: "user",
  is_active: true,
  auth_mode: "jwt",
};

const wallet: WalletOut = {
  owner_id: "local-user",
  token_balance: 125000,
  total_granted_tokens: 150000,
  total_consumed_tokens: 25000,
  wallet_enforce_balance: false,
  updated_at: "2026-12-28T00:00:00Z",
};

const transactions: WalletTransactionsOut = {
  items: [
    {
      id: "wtx-1",
      owner_id: "local-user",
      kind: "signup_bonus",
      delta_tokens: 50000,
      balance_after: 50000,
      note: "新用户注册体验 Token",
      created_at: "2026-12-28T00:00:00Z",
    },
    {
      id: "wtx-2",
      owner_id: "local-user",
      kind: "redeem",
      delta_tokens: 100000,
      balance_after: 150000,
      note: "兑换码充值",
      created_at: "2026-12-28T00:01:00Z",
    },
    {
      id: "wtx-3",
      owner_id: "local-user",
      kind: "consume",
      delta_tokens: -25000,
      balance_after: 125000,
      note: "AI 调用消费",
      created_at: "2026-12-28T00:02:00Z",
    },
  ],
  total: 3,
  limit: 20,
  offset: 0,
};

const summary: UsageSummaryOut = {
  by_feature: [],
  by_model: [],
  completion_tokens: 0,
  prompt_tokens: 0,
  total_calls: 0,
  total_tokens: 0,
  cost_amount: 0,
  currency: "CNY",
};

describe("M6-C 登录/注册弹窗", () => {
  it("auth_mode=local 时展示本地模式徽标且不强弹阻塞登录框", () => {
    const html = renderToStaticMarkup(
      <AuthDialog
        autoProbe={false}
        initialMe={localMe}
        initialRequiresLogin
        initialDialogOpen={false}
      />,
    );
    expect(html).toContain("本地模式");
    expect(html).toContain('data-testid="auth-badge"');
    expect(html).not.toContain('data-testid="auth-dialog"');
    expect(html).not.toContain("认证检测中");
  });

  it("线上未登录时渲染登录与注册双 Tab 表单、错误状态与用户名徽标", () => {
    const loginHtml = renderToStaticMarkup(
      <AuthDialog
        autoProbe={false}
        initialMe={null}
        initialRequiresLogin
        initialDialogOpen
        initialTab="login"
      />,
    );
    expect(loginHtml).toContain('data-testid="auth-dialog"');
    expect(loginHtml).toContain('data-testid="auth-tab-login"');
    expect(loginHtml).toContain('data-testid="auth-tab-register"');
    expect(loginHtml).toContain('data-testid="auth-username"');
    expect(loginHtml).toContain('data-testid="auth-password"');
    expect(loginHtml).toContain("用户名或邮箱");
    expect(loginHtml).toContain("登录工作台");

    const registerHtml = renderToStaticMarkup(
      <AuthDialog
        autoProbe={false}
        initialMe={null}
        initialDialogOpen
        initialTab="register"
        initialError="用户名已被占用（username_taken）"
      />,
    );
    expect(registerHtml).toContain("注册个人账号");
    expect(registerHtml).toContain('data-testid="auth-email"');
    expect(registerHtml).toContain("注册即赠初始体验 Token");
    expect(registerHtml).toContain("至少 8 位");
    expect(registerHtml).toContain('data-testid="auth-error"');
    expect(registerHtml).toContain("username_taken");

    const userHtml = renderToStaticMarkup(
      <AuthDialog autoProbe={false} initialMe={onlineMe} initialDialogOpen={false} />,
    );
    expect(userHtml).toContain("alice");
    expect(userHtml).toContain('data-testid="auth-logout"');
    expect(userHtml).not.toContain('data-testid="auth-dialog"');
  });
});

describe("M6-C 额度钱包与账单面板", () => {
  it("展示余额卡片、本地免限额提示、兑换码输入与最近额度流水", () => {
    const html = renderToStaticMarkup(
      <UsageSummaryDialog
        taskId={null}
        initialOpen
        initialSummary={summary}
        initialWallet={wallet}
        initialTransactions={transactions}
        initialRedeemMessage="已到账 +100,000 Token"
      />,
    );
    expect(html).toContain('data-testid="usage-dialog"');
    expect(html).toContain('data-testid="wallet-balance-card"');
    expect(html).toContain('data-testid="wallet-balance-value"');
    expect(html).toContain("125,000");
    expect(html).toContain('data-testid="wallet-total-granted"');
    expect(html).toContain("150,000");
    expect(html).toContain('data-testid="wallet-total-consumed"');
    expect(html).toContain("25,000");
    expect(html).toContain('data-testid="wallet-local-unlimited"');
    expect(html).toContain('data-testid="wallet-redeem-input"');
    expect(html).toContain('data-testid="wallet-redeem-submit"');
    expect(html).toContain("立即兑换");
    expect(html).toContain('data-testid="wallet-redeem-success"');
    expect(html).toContain("已到账 +100,000 Token");
    expect(html).toContain('data-testid="wallet-transactions"');
    expect(html).toContain("注册赠送");
    expect(html).toContain("兑换码充值");
    expect(html).toContain("AI 消费");
    expect(html).toContain("+50,000");
    expect(html).toContain("-25,000");
  });

  it("兑换失败时清晰展示中文错误提示", () => {
    const html = renderToStaticMarkup(
      <UsageSummaryDialog
        taskId={null}
        initialOpen
        initialSummary={summary}
        initialWallet={wallet}
        initialTransactions={transactions}
        initialRedeemError="兑换码已过期"
      />,
    );
    expect(html).toContain('data-testid="wallet-redeem-error"');
    expect(html).toContain("兑换码已过期");
  });

  it("402 quota_exceeded 映射为打开充值面板并聚焦兑换码输入框的状态流转", () => {
    const action = quotaWalletAction(new ApiError("余额不足", 402, "quota_exceeded"));
    expect(action).toEqual({ type: "open", focusRedeem: true, reason: "quota_exceeded" });
    expect(quotaWalletAction(new ApiError("参数错误", 422, "validation_error"))).toBeNull();
    if (!action) throw new Error("402 quota_exceeded 应产生打开钱包动作");

    const opened = walletDialogReducer(initialWalletDialogState, action);
    expect(opened).toMatchObject({ open: true, focusRedeem: true, reason: "quota_exceeded" });
    expect(walletDialogReducer(opened, { type: "close" })).toMatchObject({
      open: false,
      focusRedeem: false,
    });

    const listener = vi.fn();
    const unsubscribe = subscribeWalletDialog(listener);
    openWalletDialog({ focusRedeem: true, reason: "quota_exceeded" });
    expect(listener).toHaveBeenCalledWith({ focusRedeem: true, reason: "quota_exceeded" });
    unsubscribe();
    openWalletDialog();
    expect(listener).toHaveBeenCalledTimes(1);
  });
});
