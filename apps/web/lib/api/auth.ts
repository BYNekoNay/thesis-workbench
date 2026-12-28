/** C 端个人账号、钱包与兑换码 SDK（为 M6-C 登录/充值 UI 铺路）。 */

import type {
  AuthTokenOut,
  LoginIn,
  MeOut,
  RedeemOut,
  RegisterIn,
  WalletOut,
  WalletTransactionsOut,
} from "@/lib/types";
import { queryString, requestJson } from "./client";

export function registerUser(payload: RegisterIn): Promise<AuthTokenOut> {
  return requestJson<AuthTokenOut>("/api/v1/auth/register", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function loginUser(payload: LoginIn): Promise<AuthTokenOut> {
  return requestJson<AuthTokenOut>("/api/v1/auth/login", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchMe(): Promise<MeOut> {
  return requestJson<MeOut>("/api/v1/auth/me");
}

export function fetchWallet(): Promise<WalletOut> {
  return requestJson<WalletOut>("/api/v1/wallet");
}

export function fetchWalletTransactions(limit = 50, offset = 0): Promise<WalletTransactionsOut> {
  return requestJson<WalletTransactionsOut>(
    `/api/v1/wallet/transactions${queryString({ limit, offset })}`,
  );
}

export function redeemWalletCode(code: string): Promise<RedeemOut> {
  return requestJson<RedeemOut>("/api/v1/wallet/redeem", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

export const authApi = {
  register: registerUser,
  login: loginUser,
  me: fetchMe,
  wallet: fetchWallet,
  walletTransactions: fetchWalletTransactions,
  redeemWallet: redeemWalletCode,
};
