"use client";

import { useCallback, useEffect, useState } from "react";
import type { AuthTokenOut, LoginIn, MeOut, RegisterIn } from "@/lib/types";
import { ApiError, clearAuthToken, setAuthToken, workbench } from "@/lib/workbench";

const AUTH_ERROR_CODES = new Set(["authentication_required", "invalid_token"]);

export function authErrorText(err: unknown): string {
  if (err instanceof ApiError) {
    const code = err.code ?? "";
    if (code === "invalid_credentials") return "用户名/邮箱或密码错误（invalid_credentials）";
    if (code === "username_taken") return "用户名已被占用（username_taken）";
    if (code === "email_taken") return "邮箱已被注册（email_taken）";
    if (code === "rate_limit_exceeded" || err.status === 429) {
      return "请求过于频繁，请稍后重试（rate_limit_exceeded）";
    }
    if (code === "invalid_registration" || err.status === 422) {
      return `${err.message || "注册信息不符合要求"}（invalid_registration）`;
    }
    if (code === "user_inactive") return "账号已停用（user_inactive）";
    return code ? `${err.message}（${code}）` : err.message;
  }
  return err instanceof Error ? err.message : String(err);
}

function isAuthRequired(err: unknown): boolean {
  if (!(err instanceof ApiError)) return false;
  return err.status === 401 || err.status === 403 || AUTH_ERROR_CODES.has(err.code ?? "");
}

export type AuthController = {
  user: MeOut | null;
  authMode: string | null;
  loading: boolean;
  error: string | null;
  requiresLogin: boolean;
  dialogOpen: boolean;
  openDialog: () => void;
  closeDialog: () => void;
  login: (payload: LoginIn) => Promise<boolean>;
  register: (payload: RegisterIn) => Promise<boolean>;
  logout: () => Promise<void>;
  refreshMe: () => Promise<MeOut | null>;
};

export type UseAuthOptions = {
  autoProbe?: boolean;
  initialMe?: MeOut | null;
  initialRequiresLogin?: boolean;
  initialDialogOpen?: boolean;
  initialError?: string | null;
  onAuthChange?: () => void | Promise<void>;
};

export function useAuth(options: UseAuthOptions = {}): AuthController {
  const localInitial = options.initialMe?.auth_mode === "local";
  const [user, setUser] = useState<MeOut | null>(options.initialMe ?? null);
  const [authMode, setAuthMode] = useState<string | null>(options.initialMe?.auth_mode ?? null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(options.initialError ?? null);
  const [requiresLogin, setRequiresLogin] = useState(
    Boolean(options.initialRequiresLogin && !localInitial),
  );
  const [dialogOpen, setDialogOpen] = useState(
    options.initialDialogOpen ?? Boolean(options.initialRequiresLogin && !localInitial),
  );
  const onAuthChange = options.onAuthChange;

  const refreshMe = useCallback(async (): Promise<MeOut | null> => {
    try {
      const me = await workbench.me();
      setUser(me);
      setAuthMode(me.auth_mode);
      setRequiresLogin(false);
      if (me.auth_mode === "local") setDialogOpen(false);
      return me;
    } catch (err) {
      if (isAuthRequired(err)) {
        setUser(null);
        setAuthMode("jwt");
        setRequiresLogin(true);
        setDialogOpen(true);
      } else {
        setError(authErrorText(err));
      }
      return null;
    }
  }, []);

  useEffect(() => {
    if (options.autoProbe !== false) void refreshMe();
  }, [options.autoProbe, refreshMe]);

  const submitSession = useCallback(
    async (action: () => Promise<AuthTokenOut>): Promise<boolean> => {
      setLoading(true);
      setError(null);
      try {
        const out = await action();
        setAuthToken(out.access_token);
        let me: MeOut;
        try {
          me = await workbench.me();
        } catch {
          me = { ...out.user, auth_mode: "jwt" } as MeOut;
        }
        setUser(me);
        setAuthMode(me.auth_mode);
        setRequiresLogin(false);
        setDialogOpen(false);
        await onAuthChange?.();
        return true;
      } catch (err) {
        setError(authErrorText(err));
        return false;
      } finally {
        setLoading(false);
      }
    },
    [onAuthChange],
  );

  const login = useCallback(
    (payload: LoginIn) => submitSession(() => workbench.login(payload)),
    [submitSession],
  );
  const register = useCallback(
    (payload: RegisterIn) => submitSession(() => workbench.register(payload)),
    [submitSession],
  );
  const logout = useCallback(async () => {
    clearAuthToken();
    setUser(null);
    setError(null);
    if (authMode !== "local") {
      setAuthMode("jwt");
      setRequiresLogin(true);
      setDialogOpen(true);
    }
    await onAuthChange?.();
  }, [authMode, onAuthChange]);

  return {
    user,
    authMode,
    loading,
    error,
    requiresLogin,
    dialogOpen,
    openDialog: () => setDialogOpen(true),
    closeDialog: () => {
      if (!requiresLogin) setDialogOpen(false);
    },
    login,
    register,
    logout,
    refreshMe,
  };
}
